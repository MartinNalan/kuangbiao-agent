from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import v4_cutover_backup as backup_tool  # noqa: E402


BACKUP_ID = "20260809T120000Z"


def write_sqlite(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("create table marker(value text not null)")
        connection.execute("insert into marker values (?)", (value,))
        connection.commit()
    finally:
        connection.close()


def marker(path: Path) -> str:
    connection = sqlite3.connect(path)
    try:
        return str(connection.execute("select value from marker").fetchone()[0])
    finally:
        connection.close()


class V4CutoverBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.app = Path(self.directory.name) / "geowiki"
        self.app.mkdir()
        self.backup = backup_tool.backup_path(self.app, BACKUP_ID)
        self.backup.mkdir(parents=True)
        (self.app / "data/backups").chmod(0o700)
        self.backup.chmod(0o700)

        code = Path(self.directory.name) / "code"
        (code / "src").mkdir(parents=True)
        (code / "src/app.py").write_text("VERSION = 'old'\n", encoding="utf-8")
        with tarfile.open(self.backup / "application-code.tar.gz", "w:gz") as stream:
            stream.add(code / "src", arcname="src")

        venv = Path(self.directory.name) / ".venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin/python").write_text("synthetic\n", encoding="utf-8")
        with tarfile.open(self.backup / "virtualenv.tar.gz", "w:gz") as stream:
            stream.add(venv, arcname=".venv")

        runtime_relative = Path("data/runtime/corpus.sqlite")
        runtime_backup = self.backup / "runtime-assets" / runtime_relative
        write_sqlite(runtime_backup, "old-runtime")
        self.runtime_destination = self.app / runtime_relative
        write_sqlite(self.runtime_destination, "new-runtime")

        self.live_application = self.app / "data/app/application.sqlite"
        self.live_candidates = self.app / "data/runtime/candidates.sqlite"
        write_sqlite(self.live_application, "live-application")
        write_sqlite(self.live_candidates, "live-candidates")
        write_sqlite(self.backup / "application.sqlite", "backup-application")
        write_sqlite(self.backup / "candidates.sqlite", "backup-candidates")
        (self.backup / "runtime.env").write_text("SECRET=redacted\n", encoding="utf-8")
        (self.backup / "runtime.env").chmod(0o600)
        (self.backup / "dependency_state.json").write_text("{}\n", encoding="utf-8")

        files = {
            path.relative_to(self.backup).as_posix(): backup_tool.sha256(path)
            for path in sorted(self.backup.rglob("*"))
            if path.is_file()
        }
        record = {
            "schema_version": backup_tool.BACKUP_SCHEMA,
            "backup_id": BACKUP_ID,
            "source_runtime_id": "synthetic-old-runtime",
            "source_runtime_env_sha256": backup_tool.sha256(
                self.backup / "runtime.env"
            ),
            "source_runtime_env_uid": backup_tool.os.geteuid(),
            "source_runtime_env_gid": backup_tool.os.getegid(),
            "source_runtime_env_mode": "0600",
            "runtime_env_restore_policy": backup_tool.RUNTIME_ENV_RESTORE_POLICY,
            "runtime_assets": [
                {
                    "path": runtime_relative.as_posix(),
                    "sha256": backup_tool.sha256(runtime_backup),
                }
            ],
            "files": files,
        }
        manifest = self.backup / "backup_manifest.json"
        manifest.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
        (self.backup / "backup_manifest.sha256").write_text(
            backup_tool.sha256(manifest) + "  backup_manifest.json\n",
            encoding="utf-8",
        )
        for directory in [
            self.backup,
            *(path for path in self.backup.rglob("*") if path.is_dir()),
        ]:
            directory.chmod(0o700)
        for path in self.backup.rglob("*"):
            if path.is_file():
                path.chmod(0o600)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def refresh_record(self, record: dict[str, object] | None = None) -> None:
        manifest = self.backup / "backup_manifest.json"
        if record is None:
            record = json.loads(manifest.read_text(encoding="utf-8"))
        record["files"] = {
            path.relative_to(self.backup).as_posix(): backup_tool.sha256(path)
            for path in sorted(self.backup.rglob("*"))
            if path.is_file()
            and path.name not in {"backup_manifest.json", "backup_manifest.sha256"}
        }
        manifest.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
        (self.backup / "backup_manifest.sha256").write_text(
            backup_tool.sha256(manifest) + "  backup_manifest.json\n",
            encoding="utf-8",
        )

    def replace_application_archive(self, members: list[tarfile.TarInfo]) -> None:
        with tarfile.open(self.backup / "application-code.tar.gz", "w:gz") as stream:
            for member in members:
                payload = b"synthetic\n" if member.isreg() else None
                if payload is not None:
                    member.size = len(payload)
                    stream.addfile(member, io.BytesIO(payload))
                else:
                    stream.addfile(member)
        self.refresh_record()

    def test_verified_restore_replaces_only_runtime_assets(self) -> None:
        record = backup_tool.verify_backup(self.app, BACKUP_ID)
        self.assertEqual(record["source_runtime_id"], "synthetic-old-runtime")

        backup_tool.restore_runtime_assets(self.app, BACKUP_ID)

        self.assertEqual(marker(self.runtime_destination), "old-runtime")
        self.assertEqual(marker(self.live_application), "live-application")
        self.assertEqual(marker(self.live_candidates), "live-candidates")

    def test_restore_rehashes_runtime_asset_immediately_before_copy(self) -> None:
        original_verify = backup_tool.verify_backup
        runtime_source = (
            self.backup / "runtime-assets/data/runtime/corpus.sqlite"
        )

        def verify_then_replace(app: Path, backup_id: str) -> dict[str, object]:
            record = original_verify(app, backup_id)
            runtime_source.unlink()
            write_sqlite(runtime_source, "unverified-replacement")
            runtime_source.chmod(0o600)
            return record

        with mock.patch.object(
            backup_tool,
            "verify_backup",
            side_effect=verify_then_replace,
        ), self.assertRaises(backup_tool.BackupError):
            backup_tool.restore_runtime_assets(self.app, BACKUP_ID)

        self.assertEqual(marker(self.runtime_destination), "new-runtime")
        self.assertFalse(
            any(self.runtime_destination.parent.glob(".*.rollback.*.tmp"))
        )

    def test_corrupt_package_fails_before_restore(self) -> None:
        with (self.backup / "application-code.tar.gz").open("ab") as stream:
            stream.write(b"corrupt")

        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)
        self.assertEqual(marker(self.runtime_destination), "new-runtime")
        self.assertEqual(marker(self.live_application), "live-application")

    def test_backup_id_path_traversal_is_rejected(self) -> None:
        for value in (
            "../../outside",
            "/absolute",
            "20260809T120000Z/child",
            "20260809T120000Z..",
            "2026-08-09T12:00:00Z",
            "",
        ):
            with self.subTest(value=value), self.assertRaises(backup_tool.BackupError):
                backup_tool.backup_path(self.app, value)

    def test_backup_root_directory_and_runtime_asset_symlinks_fail_closed(self) -> None:
        real_backup = self.backup
        real_backup.rename(self.backup.with_name(self.backup.name + "-real"))
        self.backup.symlink_to(
            self.backup.with_name(self.backup.name + "-real"),
            target_is_directory=True,
        )
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)

        app = Path(self.directory.name) / "asset-symlink"
        app.mkdir()
        (app / "data").mkdir()
        real = app / "real"
        real.mkdir()
        (real / "asset.bin").write_bytes(b"asset")
        (app / "data/linked").symlink_to(real, target_is_directory=True)
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.relative_file(app, "data/linked/asset.bin")

    def test_manifest_and_declared_file_tampering_fail_closed(self) -> None:
        manifest = self.backup / "backup_manifest.json"
        with manifest.open("ab") as stream:
            stream.write(b"tamper")
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)

        self.setUp_manifest_again()
        with (self.backup / "runtime.env").open("ab") as stream:
            stream.write(b"tamper")
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)

    def setUp_manifest_again(self) -> None:
        record = {
            "schema_version": backup_tool.BACKUP_SCHEMA,
            "backup_id": BACKUP_ID,
            "source_runtime_id": "synthetic-old-runtime",
            "source_runtime_env_sha256": backup_tool.sha256(
                self.backup / "runtime.env"
            ),
            "source_runtime_env_uid": backup_tool.os.geteuid(),
            "source_runtime_env_gid": backup_tool.os.getegid(),
            "source_runtime_env_mode": "0600",
            "runtime_env_restore_policy": backup_tool.RUNTIME_ENV_RESTORE_POLICY,
            "runtime_assets": [
                {
                    "path": "data/runtime/corpus.sqlite",
                    "sha256": backup_tool.sha256(
                        self.backup / "runtime-assets/data/runtime/corpus.sqlite"
                    ),
                }
            ],
            "files": {},
        }
        self.refresh_record(record)

    def test_archive_member_traversal_links_and_special_files_fail_closed(self) -> None:
        cases: list[tuple[str, list[tarfile.TarInfo]]] = []

        traversal = tarfile.TarInfo("../escape")
        traversal.type = tarfile.REGTYPE
        cases.append(("traversal", [traversal]))

        absolute = tarfile.TarInfo("/absolute")
        absolute.type = tarfile.REGTYPE
        cases.append(("absolute", [absolute]))

        escaping_link = tarfile.TarInfo("src/link")
        escaping_link.type = tarfile.SYMTYPE
        escaping_link.linkname = "../../etc"
        cases.append(("escaping_symlink", [escaping_link]))

        parent_link = tarfile.TarInfo("src/link")
        parent_link.type = tarfile.SYMTYPE
        parent_link.linkname = "target"
        child = tarfile.TarInfo("src/link/payload")
        child.type = tarfile.REGTYPE
        cases.append(("symlink_descendant", [parent_link, child]))

        fifo = tarfile.TarInfo("src/pipe")
        fifo.type = tarfile.FIFOTYPE
        cases.append(("fifo", [fifo]))

        for name, members in cases:
            with self.subTest(name=name):
                self.replace_application_archive(members)
                with self.assertRaises(backup_tool.BackupError):
                    backup_tool.verify_backup(self.app, BACKUP_ID)

    def test_virtualenv_archive_rejects_absolute_symlink(self) -> None:
        archive = self.backup / "virtualenv.tar.gz"
        root = tarfile.TarInfo(".venv")
        root.type = tarfile.DIRTYPE
        link = tarfile.TarInfo(".venv/bin/python")
        link.type = tarfile.SYMTYPE
        link.linkname = "/usr/bin/python3"
        with tarfile.open(archive, "w:gz") as stream:
            stream.addfile(root)
            stream.addfile(link)
        self.refresh_record()

        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)

    def test_sqlite_integrity_is_checked_after_hash_manifest_validation(self) -> None:
        corrupt = self.backup / "application.sqlite"
        corrupt.write_bytes(b"not a sqlite database")
        self.refresh_record()
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)

    def test_candidate_table_counts_cover_every_user_table(self) -> None:
        self.assertEqual(
            backup_tool.sqlite_table_counts(self.live_candidates),
            {"marker": 1},
        )
        corrupt = self.app / "data/runtime/corrupt-candidates.sqlite"
        corrupt.write_bytes(b"not sqlite")
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.sqlite_table_counts(corrupt)

    def test_sqlite_logical_identity_is_order_independent_and_change_sensitive(self) -> None:
        first = Path(self.directory.name) / "first.sqlite"
        second = Path(self.directory.name) / "second.sqlite"
        for path, values in ((first, ("a", "b")), (second, ("b", "a"))):
            connection = sqlite3.connect(path)
            try:
                connection.execute("create table sample(id integer, value text)")
                connection.executemany(
                    "insert into sample values (?, ?)",
                    [(index, value) for index, value in enumerate(values)],
                )
                connection.commit()
            finally:
                connection.close()
        # Row identities differ because the id/value pairs differ, even though
        # table insertion order is not itself significant.
        self.assertNotEqual(
            backup_tool.sqlite_logical_identity(first)["identity_sha256"],
            backup_tool.sqlite_logical_identity(second)["identity_sha256"],
        )

        third = Path(self.directory.name) / "third.sqlite"
        connection = sqlite3.connect(third)
        try:
            connection.execute("create table sample(id integer, value text)")
            connection.executemany(
                "insert into sample values (?, ?)",
                [(1, "b"), (0, "a")],
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(
            backup_tool.sqlite_logical_identity(first)["identity_sha256"],
            backup_tool.sqlite_logical_identity(third)["identity_sha256"],
        )

    def test_stopped_and_pre_public_database_snapshots_must_match_exactly(self) -> None:
        app = Path(self.directory.name) / "logical-app"
        app.mkdir()
        application = app / "data/app/application.sqlite"
        candidates = (
            app
            / "data/knowledge_base_v4/runtime_private/candidates.sqlite"
        )
        write_sqlite(application, "application")
        write_sqlite(candidates, "candidate")
        stopped = "data/deployments/stopped.json"
        pre_public = "data/deployments/pre-public.json"
        backup_tool.write_live_database_snapshot(app, stopped)
        backup_tool.write_live_database_snapshot(app, pre_public)
        first_sha, second_sha = backup_tool.compare_database_snapshots(
            app,
            stopped,
            pre_public,
        )
        self.assertRegex(first_sha, r"^[0-9a-f]{64}$")
        self.assertRegex(second_sha, r"^[0-9a-f]{64}$")

        (app / pre_public).unlink()
        connection = sqlite3.connect(application)
        try:
            connection.execute("insert into marker values ('changed')")
            connection.commit()
        finally:
            connection.close()
        backup_tool.write_live_database_snapshot(app, pre_public)
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.compare_database_snapshots(app, stopped, pre_public)

    def create_live_runtime(self, name: str) -> tuple[Path, str, str, str, str]:
        app = Path(self.directory.name) / name
        (app / "src/mining_qa").mkdir(parents=True)
        source_relative = "src/mining_qa/runtime_source.py"
        source = app / source_relative
        source.write_text("RUNTIME = 'frozen'\n", encoding="utf-8")
        source_files = {source_relative: backup_tool.sha256(source)}
        closure: dict[str, object] = {
            "file_count": 1,
            "files": source_files,
            "bundle_sha256": backup_tool.canonical_sha256(source_files),
        }
        closure["closure_sha256"] = backup_tool.canonical_sha256(closure)
        corpus_relative = "data/runtime/corpus.sqlite"
        corpus = app / corpus_relative
        write_sqlite(corpus, "frozen-corpus")
        corpus_sha256 = backup_tool.sha256(corpus)
        manifest_relative = "data/runtime/runtime_manifest.json"
        manifest = app / manifest_relative
        manifest.write_text(
            json.dumps(
                {
                    "runtime_id": "frozen-runtime",
                    "artifacts": {
                        "corpus": {
                            "path": corpus_relative,
                            "sha256": corpus_sha256,
                        }
                    },
                    "runtime_sources": {"python_import_closure": closure},
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        (app / ".env").write_text(
            "KNOWLEDGE_RUNTIME_VERSION=v4\n"
            f"V4_RUNTIME_MANIFEST={manifest_relative}\n",
            encoding="utf-8",
        )
        (app / ".env").chmod(0o600)
        return (
            app,
            manifest_relative,
            backup_tool.sha256(manifest),
            str(closure["closure_sha256"]),
            corpus_sha256,
        )

    def validate_live(self, fixture: tuple[Path, str, str, str, str]) -> None:
        app, manifest_relative, manifest_sha, closure_sha, corpus_sha = fixture
        response = io.BytesIO(
            json.dumps({"status": "ok", "runtime_id": "frozen-runtime"}).encode(
                "utf-8"
            )
        )
        with mock.patch.object(
            backup_tool.urllib.request,
            "urlopen",
            return_value=response,
        ):
            backup_tool.validate_live_runtime(
                app,
                manifest_relative=manifest_relative,
                expected_runtime_id="frozen-runtime",
                expected_manifest_sha256=manifest_sha,
                expected_closure_sha256=closure_sha,
                expected_corpus_sha256=corpus_sha,
            )

    def test_live_runtime_manifest_closure_asset_and_health_are_verified(self) -> None:
        valid = self.create_live_runtime("valid-live")
        self.validate_live(valid)

        asset_tamper = self.create_live_runtime("asset-tamper")
        tampered_corpus = asset_tamper[0] / "data/runtime/corpus.sqlite"
        tampered_corpus.unlink()
        write_sqlite(tampered_corpus, "replacement")
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(asset_tamper)

        closure_tamper = self.create_live_runtime("closure-tamper")
        (closure_tamper[0] / "src/mining_qa/runtime_source.py").write_text(
            "RUNTIME = 'tampered'\n",
            encoding="utf-8",
        )
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(closure_tamper)

        wrong_manifest = list(self.create_live_runtime("manifest-tamper"))
        wrong_manifest[2] = "0" * 64
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(tuple(wrong_manifest))

        wrong_closure = list(self.create_live_runtime("identity-tamper"))
        wrong_closure[3] = "0" * 64
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(tuple(wrong_closure))

    def test_live_runtime_health_identity_fails_closed(self) -> None:
        fixture = self.create_live_runtime("health-tamper")
        app, manifest_relative, manifest_sha, closure_sha, corpus_sha = fixture
        response = io.BytesIO(
            json.dumps({"status": "ok", "runtime_id": "other-runtime"}).encode(
                "utf-8"
            )
        )
        with mock.patch.object(
            backup_tool.urllib.request,
            "urlopen",
            return_value=response,
        ), self.assertRaises(backup_tool.BackupError):
            backup_tool.validate_live_runtime(
                app,
                manifest_relative=manifest_relative,
                expected_runtime_id="frozen-runtime",
                expected_manifest_sha256=manifest_sha,
                expected_closure_sha256=closure_sha,
                expected_corpus_sha256=corpus_sha,
            )

    def test_live_runtime_environment_rejects_symlink_mode_and_wrong_owner(self) -> None:
        symlink_fixture = self.create_live_runtime("env-symlink")
        symlink_env = symlink_fixture[0] / ".env"
        real_env = symlink_fixture[0] / "runtime.env.real"
        symlink_env.replace(real_env)
        symlink_env.symlink_to(real_env)
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(symlink_fixture)

        mode_fixture = self.create_live_runtime("env-mode")
        (mode_fixture[0] / ".env").chmod(0o640)
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(mode_fixture)

        owner_fixture = self.create_live_runtime("env-owner")
        app, manifest_relative, manifest_sha, closure_sha, corpus_sha = owner_fixture
        response = io.BytesIO(
            json.dumps({"status": "ok", "runtime_id": "frozen-runtime"}).encode(
                "utf-8"
            )
        )
        with mock.patch.object(
            backup_tool.urllib.request,
            "urlopen",
            return_value=response,
        ), self.assertRaises(backup_tool.BackupError):
            backup_tool.validate_live_runtime(
                app,
                manifest_relative=manifest_relative,
                expected_runtime_id="frozen-runtime",
                expected_manifest_sha256=manifest_sha,
                expected_closure_sha256=closure_sha,
                expected_corpus_sha256=corpus_sha,
                expected_env_uid=backup_tool.os.geteuid() + 1,
            )

        group_fixture = self.create_live_runtime("env-group")
        app, manifest_relative, manifest_sha, closure_sha, corpus_sha = group_fixture
        response = io.BytesIO(
            json.dumps({"status": "ok", "runtime_id": "frozen-runtime"}).encode(
                "utf-8"
            )
        )
        with mock.patch.object(
            backup_tool.urllib.request,
            "urlopen",
            return_value=response,
        ), self.assertRaises(backup_tool.BackupError):
            backup_tool.validate_live_runtime(
                app,
                manifest_relative=manifest_relative,
                expected_runtime_id="frozen-runtime",
                expected_manifest_sha256=manifest_sha,
                expected_closure_sha256=closure_sha,
                expected_corpus_sha256=corpus_sha,
                expected_env_gid=backup_tool.os.getegid() + 1,
            )

        hardlink_fixture = self.create_live_runtime("env-hardlink")
        hardlink_env = hardlink_fixture[0] / ".env"
        (hardlink_fixture[0] / "runtime.env.link").hardlink_to(hardlink_env)
        with self.assertRaises(backup_tool.BackupError):
            self.validate_live(hardlink_fixture)

        self.assertEqual(
            backup_tool.RUNTIME_ENV_RESTORE_POLICY,
            "root_owned_kuangbiao_group_readable_0640_atomic_replace",
        )

    def test_backup_runtime_environment_requires_0600_and_declared_hash(self) -> None:
        (self.backup / "runtime.env").chmod(0o640)
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)

        (self.backup / "runtime.env").chmod(0o600)
        record = json.loads(
            (self.backup / "backup_manifest.json").read_text(encoding="utf-8")
        )
        record["source_runtime_env_sha256"] = "0" * 64
        self.refresh_record(record)
        with self.assertRaises(backup_tool.BackupError):
            backup_tool.verify_backup(self.app, BACKUP_ID)


if __name__ == "__main__":
    unittest.main()
