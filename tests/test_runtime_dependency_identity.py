from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import venv


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_runtime_dependencies as dependency_tool  # noqa: E402


def record_hash(raw: bytes) -> str:
    digest = hashlib.sha256(raw).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class SyntheticRuntime:
    def __init__(self, root: Path):
        self.project = root / "geowiki"
        self.project.mkdir()
        self.venv = self.project / ".venv"
        venv.EnvBuilder(with_pip=False, symlinks=True).create(self.venv)
        self.python = self.venv / "bin/python"
        version = f"python{sys.version_info.major}.{sys.version_info.minor}"
        self.site = self.venv / "lib" / version / "site-packages"
        self.requirements = self.project / "requirements.txt"
        self.requirements.write_text("alpha==1.2.3\n", encoding="utf-8")
        self.write_distribution("alpha", "1.2.3")

    def distribution_directory(self, name: str, version: str) -> Path:
        escaped = name.replace("-", "_")
        return self.site / f"{escaped}-{version}.dist-info"

    def package_path(self, name: str) -> Path:
        return self.site / name.replace("-", "_") / "__init__.py"

    def write_distribution(
        self,
        name: str,
        version: str,
        *,
        metadata_name: str | None = None,
        direct_url: dict[str, object] | None = None,
    ) -> None:
        package = self.package_path(name)
        package.parent.mkdir(parents=True, exist_ok=True)
        package.write_text(f"VERSION = {version!r}\n", encoding="utf-8")
        dist = self.distribution_directory(name, version)
        dist.mkdir(parents=True, exist_ok=True)
        (dist / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            f"Name: {metadata_name or name}\n"
            f"Version: {version}\n\n",
            encoding="utf-8",
        )
        (dist / "INSTALLER").write_text("pip\n", encoding="utf-8")
        if direct_url is not None:
            (dist / "direct_url.json").write_text(
                json.dumps(direct_url, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        self.refresh_record(name, version)

    def refresh_record(self, name: str, version: str) -> None:
        dist = self.distribution_directory(name, version)
        record = dist / "RECORD"
        paths = [self.package_path(name)]
        paths.extend(
            path
            for path in sorted(dist.iterdir())
            if path.name != "RECORD"
        )
        rows: list[list[str]] = []
        for path in paths:
            raw = path.read_bytes()
            relative = path.relative_to(self.site).as_posix()
            rows.append([relative, record_hash(raw), str(len(raw))])
        rows.append([record.relative_to(self.site).as_posix(), "", ""])
        buffer = io.StringIO(newline="")
        csv.writer(buffer, lineterminator="\n").writerows(rows)
        record.write_text(buffer.getvalue(), encoding="utf-8")

    def collect(self) -> tuple[dict[str, object], str]:
        return dependency_tool.collect_runtime_dependency_identity(
            python_executable=self.python,
            project_root=self.project,
            venv_root=self.venv,
            requirements_path=self.requirements,
        )


class RuntimeDependencyIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.runtime = SyntheticRuntime(Path(self.directory.name))

    def tearDown(self) -> None:
        self.directory.cleanup()

    def assert_collect_fails(self, message: str | None = None) -> None:
        with self.assertRaises(dependency_tool.RuntimeDependencyError) as captured:
            self.runtime.collect()
        if message is not None:
            self.assertIn(message, str(captured.exception))

    def test_identity_is_deterministic_complete_and_path_redacted(self) -> None:
        first, first_digest = self.runtime.collect()
        second, second_digest = self.runtime.collect()

        self.assertEqual(first, second)
        self.assertEqual(first_digest, second_digest)
        self.assertEqual(first["schema_version"], dependency_tool.IDENTITY_SCHEMA)
        self.assertEqual(first["requirements"]["pins"], [
            {"name": "alpha", "version": "1.2.3"}
        ])
        self.assertEqual(first["counts"]["distributions"], 1)
        self.assertGreaterEqual(first["counts"]["files"], 4)
        encoded = dependency_tool.canonical_json_bytes(first).decode("utf-8")
        self.assertNotIn(str(self.runtime.project), encoded)
        self.assertNotIn(os.environ.get("HOME", "impossible-home"), encoded)

    def test_required_package_missing_and_version_mismatch_fail_closed(self) -> None:
        self.runtime.requirements.write_text("missing==1.0\n", encoding="utf-8")
        self.assert_collect_fails("required distribution is missing")

        self.runtime.requirements.write_text("alpha==9.9\n", encoding="utf-8")
        self.assert_collect_fails("version mismatch")

    def test_duplicate_and_non_exact_requirement_forms_are_rejected(self) -> None:
        invalid = (
            "alpha==1.2.3\nAlpha==1.2.3\n",
            "alpha>=1.2.3\n",
            "alpha==1.*\n",
            "alpha @ https://example.invalid/alpha.whl\n",
            "-e git+https://example.invalid/alpha.git#egg=alpha\n",
            "alpha==1.2.3 --hash=sha256:" + "a" * 64 + "\n",
            "alpha==1.2.3; python_version >= '3.10'\n",
            "-r another-requirements.txt\n",
        )
        for requirement in invalid:
            with self.subTest(requirement=requirement):
                self.runtime.requirements.write_text(requirement, encoding="utf-8")
                self.assert_collect_fails()

    def test_package_tampering_fails_record_then_changes_approved_digest(self) -> None:
        _, approved = self.runtime.collect()
        self.runtime.package_path("alpha").write_text(
            "VERSION = 'tampered'\n",
            encoding="utf-8",
        )
        self.assert_collect_fails("RECORD hash")

        self.runtime.refresh_record("alpha", "1.2.3")
        _, changed = self.runtime.collect()
        self.assertNotEqual(approved, changed)
        with self.assertRaises(dependency_tool.RuntimeDependencyError):
            dependency_tool.verify_runtime_dependency_identity(
                python_executable=self.runtime.python,
                project_root=self.runtime.project,
                venv_root=self.runtime.venv,
                requirements_path=self.runtime.requirements,
                expected_sha256=approved,
            )

    def test_missing_record_target_and_non_exact_record_hash_fail_closed(self) -> None:
        self.runtime.package_path("alpha").unlink()
        self.assert_collect_fails("target is missing")

        self.runtime.write_distribution("alpha", "1.2.3")
        record = self.runtime.distribution_directory("alpha", "1.2.3") / "RECORD"
        rows = list(csv.reader(io.StringIO(record.read_text(encoding="utf-8"))))
        rows[0][1] = ""
        rows[0][2] = ""
        buffer = io.StringIO(newline="")
        csv.writer(buffer, lineterminator="\n").writerows(rows)
        record.write_text(buffer.getvalue(), encoding="utf-8")
        self.assert_collect_fails("hash/size is not exact")

    def test_editable_vcs_and_other_direct_url_installs_are_rejected(self) -> None:
        cases = (
            ({"url": "file:///tmp/alpha", "dir_info": {"editable": True}}, "editable"),
            (
                {
                    "url": "https://example.invalid/alpha.git",
                    "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
                },
                "VCS",
            ),
            ({"url": "file:///tmp/alpha.whl", "archive_info": {}}, "direct-URL"),
        )
        for body, message in cases:
            with self.subTest(body=body):
                self.runtime.write_distribution(
                    "alpha",
                    "1.2.3",
                    direct_url=body,
                )
                self.assert_collect_fails(message)
                (self.runtime.distribution_directory("alpha", "1.2.3") /
                 "direct_url.json").unlink()
                self.runtime.refresh_record("alpha", "1.2.3")

    def test_duplicate_installed_normalized_name_is_rejected(self) -> None:
        self.runtime.write_distribution(
            "alpha_alias",
            "2.0",
            metadata_name="Alpha",
        )
        self.assert_collect_fails("duplicate installed distribution")

    def test_symlink_path_escape_special_node_and_unmanaged_file_fail_closed(self) -> None:
        package = self.runtime.package_path("alpha")
        outside = Path(self.directory.name) / "outside.py"
        outside.write_text("outside\n", encoding="utf-8")
        package.unlink()
        package.symlink_to(outside)
        self.assert_collect_fails("symlink")

        package.unlink()
        package.write_text("VERSION = '1.2.3'\n", encoding="utf-8")
        self.runtime.refresh_record("alpha", "1.2.3")
        record = self.runtime.distribution_directory("alpha", "1.2.3") / "RECORD"
        with record.open("a", encoding="utf-8") as stream:
            stream.write("../../../../outside.py,,\n")
        self.assert_collect_fails("escapes the venv")

        self.runtime.refresh_record("alpha", "1.2.3")
        fifo = self.runtime.site / "unsafe.fifo"
        os.mkfifo(fifo)
        self.assert_collect_fails("special filesystem node")
        fifo.unlink()

        (self.runtime.site / "unmanaged.py").write_text("UNMANAGED = True\n")
        self.assert_collect_fails("not owned")

    def test_record_target_external_hardlink_fails_closed(self) -> None:
        package = self.runtime.package_path("alpha")
        external = Path(self.directory.name) / "approved-package-hardlink.py"
        external.write_bytes(package.read_bytes())
        package.unlink()
        os.link(external, package)

        self.assert_collect_fails("hard-linked")

    def test_requirements_and_environment_root_symlinks_are_rejected(self) -> None:
        real_requirements = Path(self.directory.name) / "requirements-real.txt"
        real_requirements.write_text("alpha==1.2.3\n", encoding="utf-8")
        self.runtime.requirements.unlink()
        self.runtime.requirements.symlink_to(real_requirements)
        self.assert_collect_fails("symlink")

        self.runtime.requirements.unlink()
        self.runtime.requirements.write_text("alpha==1.2.3\n", encoding="utf-8")
        alias = self.runtime.project / "venv-alias"
        alias.symlink_to(self.runtime.venv, target_is_directory=True)
        with self.assertRaises(dependency_tool.RuntimeDependencyError):
            dependency_tool.collect_runtime_dependency_identity(
                python_executable=alias / "bin/python",
                project_root=self.runtime.project,
                venv_root=alias,
                requirements_path=self.runtime.requirements,
            )

    def test_generated_pep3147_pyc_is_ignored_but_arbitrary_cache_file_is_not(self) -> None:
        _, baseline = self.runtime.collect()
        cache = self.runtime.package_path("alpha").parent / "__pycache__"
        cache.mkdir()
        (cache / "__init__.cpython-312.pyc").write_bytes(b"generated")
        _, after_pyc = self.runtime.collect()
        self.assertEqual(baseline, after_pyc)

        (cache / "not-a-generated-cache.txt").write_text("unsafe\n", encoding="utf-8")
        self.assert_collect_fails("not owned")

    def test_duplicate_pep3147_record_rows_with_hashed_and_empty_forms_are_ignored(
        self,
    ) -> None:
        baseline, _ = self.runtime.collect()
        baseline_files = baseline["distributions"][0]["files"]

        cache = self.runtime.package_path("alpha").parent / "__pycache__"
        cache.mkdir()
        pyc = cache / f"__init__.{sys.implementation.cache_tag}.pyc"
        pyc_raw = b"generated bytecode is not an installed dependency asset\n"
        pyc.write_bytes(pyc_raw)

        record = self.runtime.distribution_directory("alpha", "1.2.3") / "RECORD"
        rows = list(csv.reader(io.StringIO(record.read_text(encoding="utf-8"))))
        relative = pyc.relative_to(self.runtime.site).as_posix()
        rows.insert(-1, [relative, record_hash(pyc_raw), str(len(pyc_raw))])
        rows.insert(-1, [relative, "", ""])
        buffer = io.StringIO(newline="")
        csv.writer(buffer, lineterminator="\n").writerows(rows)
        record.write_text(buffer.getvalue(), encoding="utf-8")

        identity, identity_digest = self.runtime.collect()
        distribution = identity["distributions"][0]
        self.assertEqual(distribution["files"], baseline_files)
        self.assertNotIn(relative, distribution["files"])
        self.assertEqual(
            distribution["record_sha256"],
            hashlib.sha256(record.read_bytes()).hexdigest(),
        )

        changed_rows = list(
            csv.reader(io.StringIO(record.read_text(encoding="utf-8")))
        )
        changed_declaration = b"different ignored generated-bytecode declaration\n"
        hashed_pyc_row = next(
            row for row in changed_rows if row[0] == relative and row[1]
        )
        hashed_pyc_row[1] = record_hash(changed_declaration)
        hashed_pyc_row[2] = str(len(changed_declaration))
        changed_buffer = io.StringIO(newline="")
        csv.writer(changed_buffer, lineterminator="\n").writerows(changed_rows)
        record.write_text(changed_buffer.getvalue(), encoding="utf-8")

        changed_identity, changed_digest = self.runtime.collect()
        changed_distribution = changed_identity["distributions"][0]
        self.assertEqual(changed_distribution["files"], baseline_files)
        self.assertNotEqual(
            changed_distribution["record_sha256"],
            distribution["record_sha256"],
        )
        self.assertEqual(
            changed_distribution["record_sha256"],
            hashlib.sha256(record.read_bytes()).hexdigest(),
        )
        self.assertNotEqual(changed_digest, identity_digest)

    def test_duplicate_non_generated_record_paths_fail_closed(self) -> None:
        cases = ("ordinary .py", "METADATA", "RECORD", "non-PEP3147 cache")
        for label in cases:
            with self.subTest(path_type=label):
                self.runtime.refresh_record("alpha", "1.2.3")
                record = (
                    self.runtime.distribution_directory("alpha", "1.2.3")
                    / "RECORD"
                )
                rows = list(
                    csv.reader(io.StringIO(record.read_text(encoding="utf-8")))
                )

                if label == "ordinary .py":
                    target = self.runtime.package_path("alpha")
                    relative = target.relative_to(self.runtime.site).as_posix()
                    duplicate = next(row for row in rows if row[0] == relative)
                    rows.append(duplicate)
                elif label == "METADATA":
                    target = (
                        self.runtime.distribution_directory("alpha", "1.2.3")
                        / "METADATA"
                    )
                    relative = target.relative_to(self.runtime.site).as_posix()
                    duplicate = next(row for row in rows if row[0] == relative)
                    rows.append(duplicate)
                elif label == "RECORD":
                    relative = record.relative_to(self.runtime.site).as_posix()
                    rows.append([relative, "", ""])
                else:
                    cache = self.runtime.package_path("alpha").parent / "__pycache__"
                    cache.mkdir(exist_ok=True)
                    target = cache / "__init__.pyc"
                    raw = b"legacy non-PEP3147 bytecode\n"
                    target.write_bytes(raw)
                    relative = target.relative_to(self.runtime.site).as_posix()
                    duplicate = [relative, record_hash(raw), str(len(raw))]
                    rows.extend([duplicate, duplicate])

                buffer = io.StringIO(newline="")
                csv.writer(buffer, lineterminator="\n").writerows(rows)
                record.write_text(buffer.getvalue(), encoding="utf-8")
                self.assert_collect_fails("duplicate path")

    def test_pyc_record_exception_rejects_escape_and_nested_cache_disguises(
        self,
    ) -> None:
        cache_tag = sys.implementation.cache_tag
        cases = {
            "outside site-packages": (
                f"../../../bin/__pycache__/tool.{cache_tag}.pyc"
            ),
            "multiple __pycache__ segments": (
                f"alpha/__pycache__/nested/__pycache__/tool.{cache_tag}.pyc"
            ),
        }
        for label, suspicious_path in cases.items():
            with self.subTest(path_type=label):
                self.runtime.refresh_record("alpha", "1.2.3")
                record = (
                    self.runtime.distribution_directory("alpha", "1.2.3")
                    / "RECORD"
                )
                rows = list(
                    csv.reader(io.StringIO(record.read_text(encoding="utf-8")))
                )
                rows.insert(-1, [suspicious_path, "", ""])
                buffer = io.StringIO(newline="")
                csv.writer(buffer, lineterminator="\n").writerows(rows)
                record.write_text(buffer.getvalue(), encoding="utf-8")

                self.assert_collect_fails()

    def test_pyc_record_exception_still_validates_declared_fields(self) -> None:
        relative = (
            "alpha/__pycache__/__init__."
            f"{sys.implementation.cache_tag}.pyc"
        )
        cases = (
            ([relative, "md5=invalid", "1"], "non-SHA256"),
            ([relative, "", "01"], "size is invalid"),
        )
        for row, message in cases:
            with self.subTest(row=row):
                self.runtime.refresh_record("alpha", "1.2.3")
                record = (
                    self.runtime.distribution_directory("alpha", "1.2.3")
                    / "RECORD"
                )
                rows = list(
                    csv.reader(io.StringIO(record.read_text(encoding="utf-8")))
                )
                rows.insert(-1, row)
                buffer = io.StringIO(newline="")
                csv.writer(buffer, lineterminator="\n").writerows(rows)
                record.write_text(buffer.getvalue(), encoding="utf-8")

                self.assert_collect_fails(message)

    def test_generate_and_verify_cli_are_read_only_and_fail_on_wrong_digest(self) -> None:
        command = [
            sys.executable,
            str(ROOT / "scripts/verify_runtime_dependencies.py"),
            "generate",
            "--python",
            str(self.runtime.python),
            "--project-root",
            str(self.runtime.project),
            "--venv-root",
            str(self.runtime.venv),
            "--requirements",
            str(self.runtime.requirements),
        ]
        generated = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
        )
        body = json.loads(generated.stdout)
        digest = body["runtime_dependency_sha256"]
        self.assertEqual(dependency_tool.canonical_sha256(body["identity"]), digest)

        streamed = subprocess.run(
            [
                str(self.runtime.python),
                "-I",
                "-S",
                "-",
                "generate",
                *command[3:],
            ],
            input=(ROOT / "scripts/verify_runtime_dependencies.py").read_text(
                encoding="utf-8"
            ),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            json.loads(streamed.stdout)["runtime_dependency_sha256"],
            digest,
        )

        digest_only = subprocess.run(
            command + ["--digest-only"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            json.loads(digest_only.stdout),
            {
                "runtime_dependency_sha256": digest,
                "schema_version": dependency_tool.ENVELOPE_SCHEMA,
                "status": "generated",
            },
        )

        verified = subprocess.run(
            command[:2]
            + ["verify"]
            + command[3:]
            + ["--expected-sha256", digest],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(verified.stdout)["status"], "verified")

        rejected = subprocess.run(
            command[:2]
            + ["verify"]
            + command[3:]
            + ["--expected-sha256", "0" * 64],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("identity changed", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
