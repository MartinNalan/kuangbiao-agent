from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_private_acceptance_bundle.py"
SPEC = importlib.util.spec_from_file_location("build_private_acceptance_bundle", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


class PrivateAcceptanceBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="geowiki-synthetic-private-bundle-"
        )
        self.root = Path(self.temporary.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.email", "qa@example.invalid"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.name", "QA Fixture"],
            check=True,
        )
        (self.root / ".gitignore").write_text("private/\n", encoding="utf-8")
        (self.root / "src").mkdir()
        (self.root / "src" / "contract.txt").write_text(
            "synthetic contract\n", encoding="utf-8"
        )
        (self.root / "runtime.bin").write_bytes(b"synthetic-runtime")
        (self.root / "corpus.bin").write_bytes(b"synthetic-corpus")
        subprocess.run(
            ["git", "-C", str(self.root), "add", ".gitignore", "src", "runtime.bin", "corpus.bin"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "commit", "-q", "-m", "synthetic base"],
            check=True,
        )
        self.commit = subprocess.check_output(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True
        ).strip()
        self.spec_path = self.root / "private" / "spec.json"
        self.output = self.root / "private" / "bundle-a"
        self.spec = self.synthetic_spec()
        write_json(self.spec_path, self.spec)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def synthetic_spec(self) -> dict:
        runtime = self.root / "runtime.bin"
        corpus = self.root / "corpus.bin"
        contract = self.root / "src" / "contract.txt"
        return {
            "schema_version": MODULE.SPEC_SCHEMA,
            "bundle_id": "synthetic-private-acceptance-v1",
            "base_git_commit": self.commit,
            "runtime_identity": {
                "runtime_id": "synthetic-runtime-v1",
                "runtime_manifest_sha256": sha256(runtime),
                "corpus_sha256": sha256(corpus),
                "runtime_import_closure_sha256": "a" * 64,
            },
            "commands": [
                {
                    "id": "synthetic_contract",
                    "command": "python -m unittest synthetic.contract",
                    "expected_tests": 1,
                }
            ],
            "owner": "synthetic code owner",
            "custodian": "synthetic asset custodian",
            "retention": {"policy": "synthetic fixture only"},
            "files": [
                {
                    "path": "src/contract.txt",
                    "category": "synthetic_contract",
                    "expected_sha256": sha256(contract),
                }
            ],
            "dependencies": [
                {
                    "id": "runtime",
                    "path": "runtime.bin",
                    "category": "synthetic_runtime",
                    "sha256": sha256(runtime),
                },
                {
                    "id": "corpus",
                    "path": "corpus.bin",
                    "category": "synthetic_corpus",
                    "sha256": sha256(corpus),
                },
            ],
        }

    def build(self, *, output: Path | None = None, replace: bool = False) -> dict:
        return MODULE.build_bundle(
            repo_root=self.root,
            spec_path=self.spec_path,
            output=output or self.output,
            replace=replace,
        )

    def test_build_and_verify_are_deterministic_and_private(self) -> None:
        first = self.build()
        second_output = self.root / "private" / "bundle-b"
        second = self.build(output=second_output)
        self.assertEqual(first["bundle_sha256"], second["bundle_sha256"])
        verified = MODULE.verify_bundle(
            bundle=self.output,
            source_root=self.root,
            verify_dependencies=True,
            expected_bundle_sha256=first["bundle_sha256"],
        )
        self.assertEqual(verified["bundle_sha256"], first["bundle_sha256"])
        manifest = json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["files"][0]["path"], "src/contract.txt")
        self.assertEqual(manifest["files"][0]["category"], "synthetic_contract")
        for current, _, files in os.walk(self.output):
            self.assertEqual(stat.S_IMODE(Path(current).stat().st_mode), 0o700)
            for filename in files:
                self.assertEqual(
                    stat.S_IMODE((Path(current) / filename).stat().st_mode),
                    0o600,
                )

    def test_traversal_in_explicit_file_fails_closed(self) -> None:
        self.spec["files"][0]["path"] = "../contract.txt"
        write_json(self.spec_path, self.spec)
        with self.assertRaises(MODULE.BundleError):
            self.build()

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_symbolic_link_source_fails_closed(self) -> None:
        link = self.root / "src" / "linked.txt"
        link.symlink_to(self.root / "src" / "contract.txt")
        self.spec["files"] = [
            {
                "path": "src/linked.txt",
                "category": "synthetic_contract",
                "expected_sha256": sha256(self.root / "src" / "contract.txt"),
            }
        ]
        write_json(self.spec_path, self.spec)
        with self.assertRaises(MODULE.BundleError):
            self.build()

    def test_unignored_specification_is_rejected(self) -> None:
        visible = self.root / "visible-spec.json"
        write_json(visible, self.spec)
        with self.assertRaises(MODULE.BundleError):
            MODULE.build_bundle(
                repo_root=self.root,
                spec_path=visible,
                output=self.output,
            )

    def test_unignored_repository_output_is_rejected(self) -> None:
        with self.assertRaises(MODULE.BundleError):
            self.build(output=self.root / "visible-bundle")

    def test_verify_detects_payload_tampering(self) -> None:
        self.build()
        payload = self.output / "payload" / "src" / "contract.txt"
        payload.write_text("tampered\n", encoding="utf-8")
        os.chmod(payload, 0o600)
        with self.assertRaises(MODULE.BundleError):
            MODULE.verify_bundle(
                bundle=self.output,
                source_root=self.root,
                verify_dependencies=False,
                expected_bundle_sha256=json.loads(
                    (self.output / "manifest.json").read_text(encoding="utf-8")
                )["bundle_sha256"],
            )

    def test_verify_detects_undeclared_payload(self) -> None:
        self.build()
        extra = self.output / "payload" / "extra.txt"
        extra.write_text("synthetic extra\n", encoding="utf-8")
        os.chmod(extra, 0o600)
        with self.assertRaises(MODULE.BundleError):
            MODULE.verify_bundle(
                bundle=self.output,
                source_root=self.root,
                verify_dependencies=False,
                expected_bundle_sha256=json.loads(
                    (self.output / "manifest.json").read_text(encoding="utf-8")
                )["bundle_sha256"],
            )

    def test_explicit_files_must_be_hash_pinned(self) -> None:
        self.spec["files"][0].pop("expected_sha256")
        write_json(self.spec_path, self.spec)
        with self.assertRaises(MODULE.BundleError):
            self.build()

    def test_duplicate_json_keys_in_spec_fail_closed(self) -> None:
        encoded = json.dumps(self.spec, ensure_ascii=False, sort_keys=True)
        duplicate = '{"schema_version":"duplicate",' + encoded[1:]
        self.spec_path.write_text(duplicate, encoding="utf-8")
        with self.assertRaises(MODULE.BundleError):
            self.build()

    def test_malformed_manifest_artifact_is_not_silently_skipped(self) -> None:
        manifest_path = self.root / "runtime-manifest.json"
        write_json(manifest_path, {"artifacts": {"bad": "not-an-object"}})
        self.spec["dependency_manifests"] = [
            {
                "id": "malformed-runtime",
                "path": "runtime-manifest.json",
                "kind": "runtime_manifest",
                "expected_sha256": sha256(manifest_path),
            }
        ]
        write_json(self.spec_path, self.spec)
        with self.assertRaises(MODULE.BundleError):
            self.build()

    def test_output_traversal_cannot_escape_an_ignored_root(self) -> None:
        visible = self.root / "visible"
        visible.mkdir()
        output = self.root / "private" / ".." / "visible" / "bundle"
        with self.assertRaises(MODULE.BundleError):
            self.build(output=output)
        self.assertFalse((visible / "bundle").exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_symbolic_link_output_parent_cannot_escape(self) -> None:
        external = self.root / "external"
        external.mkdir()
        private = self.root / "private"
        private.mkdir(exist_ok=True)
        (private / "escape").symlink_to(external, target_is_directory=True)
        original_mode = stat.S_IMODE(external.stat().st_mode)
        with self.assertRaises(MODULE.BundleError):
            self.build(output=private / "escape" / "bundle")
        self.assertFalse((external / "bundle").exists())
        self.assertEqual(stat.S_IMODE(external.stat().st_mode), original_mode)

    def test_output_cannot_replace_the_specification_tree(self) -> None:
        with self.assertRaises(MODULE.BundleError):
            self.build(output=self.root / "private", replace=True)
        self.assertTrue(self.spec_path.is_file())

    def test_existing_bundle_is_immutable_even_with_replace_flag(self) -> None:
        built = self.build()
        original_manifest = (self.output / "manifest.json").read_bytes()
        with self.assertRaises(MODULE.BundleError):
            self.build(replace=True)
        self.assertEqual((self.output / "manifest.json").read_bytes(), original_manifest)
        MODULE.verify_bundle(
            bundle=self.output,
            source_root=self.root,
            verify_dependencies=False,
            expected_bundle_sha256=built["bundle_sha256"],
        )

    def test_rehashed_tampered_bundle_fails_external_anchor(self) -> None:
        built = self.build()
        manifest_path = self.output / "manifest.json"
        payload = self.output / "payload" / "src" / "contract.txt"
        payload.write_text("attacker replacement\n", encoding="utf-8")
        os.chmod(payload, 0o600)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"][0]["sha256"] = sha256(payload)
        manifest["files"][0]["size"] = payload.stat().st_size
        core = dict(manifest)
        core.pop("bundle_sha256")
        manifest["bundle_sha256"] = MODULE._sha256_bytes(MODULE._stable_json(core))
        write_json(manifest_path, manifest)
        os.chmod(manifest_path, 0o600)
        with self.assertRaises(MODULE.BundleError):
            MODULE.verify_bundle(
                bundle=self.output,
                source_root=self.root,
                verify_dependencies=False,
                expected_bundle_sha256=built["bundle_sha256"],
            )

    def test_verify_rejects_undeclared_empty_directory(self) -> None:
        built = self.build()
        extra = self.output / "payload" / "covert-directory-name"
        extra.mkdir(mode=0o700)
        with self.assertRaises(MODULE.BundleError):
            MODULE.verify_bundle(
                bundle=self.output,
                source_root=self.root,
                verify_dependencies=False,
                expected_bundle_sha256=built["bundle_sha256"],
            )

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs are unavailable")
    def test_verify_rejects_special_files_without_opening_them(self) -> None:
        built = self.build()
        fifo = self.output / "payload" / "covert-fifo"
        os.mkfifo(fifo, mode=0o600)
        with self.assertRaises(MODULE.BundleError):
            MODULE.verify_bundle(
                bundle=self.output,
                source_root=self.root,
                verify_dependencies=False,
                expected_bundle_sha256=built["bundle_sha256"],
            )


if __name__ == "__main__":
    unittest.main()
