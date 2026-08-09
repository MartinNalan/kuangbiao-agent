from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import verify_deployment_record as binding


DEPLOYMENT_ID = "20260809T120000Z"


class DeploymentRecordBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.app = Path(self.temporary.name) / "app"
        self.records = self.app / "data/deployments"
        self.backup = self.app / f"data/backups/v4-cutover-{DEPLOYMENT_ID}"
        for directory in (self.records, self.backup):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o700)

        self.bundle_path = self.records / f"{DEPLOYMENT_ID}.production_bundle.json"
        self.bundle = {
            "schema_version": binding.BUNDLE_SCHEMA,
            "files": [
                {
                    "path": path,
                    "sha256": hashlib.sha256(path.encode("utf-8")).hexdigest(),
                    "git_mode": "100755" if path.endswith(".sh") else "100644",
                }
                for path in binding.REQUIRED_OPERATIONAL_FILES
            ],
        }
        self.write_json(self.bundle_path, self.bundle)
        self.manifest_path = self.backup / "backup_manifest.json"
        self.write_json(
            self.manifest_path,
            {
                "schema_version": binding.BACKUP_SCHEMA,
                "backup_id": DEPLOYMENT_ID,
            },
        )
        self.manifest_sha256 = self.sha256(self.manifest_path)
        digest = self.backup / "backup_manifest.sha256"
        digest.write_text(
            f"{self.manifest_sha256}  backup_manifest.json\n",
            encoding="ascii",
        )
        digest.chmod(0o600)
        self.record_path = self.records / f"{DEPLOYMENT_ID}.json"
        self.record = {
            "schema_version": binding.RECORD_SCHEMA,
            "deployment_id": DEPLOYMENT_ID,
            "backup_id": DEPLOYMENT_ID,
            "status": "cutover_complete_pending_online_acceptance",
            "git_commit": "1" * 40,
            "production_bundle_sha256": binding.canonical_sha256(self.bundle),
            "deployment_approval_sha256": "2" * 64,
            "backup_manifest_sha256": self.manifest_sha256,
            "production_bundle_manifest": {
                "path": f"data/deployments/{DEPLOYMENT_ID}.production_bundle.json",
                "sha256": self.sha256(self.bundle_path),
                "extra_file_policy": "fail_closed_owner_review_no_recursive_delete",
            },
        }
        self.write_json(self.record_path, self.record)
        self.record_sha256 = self.sha256(self.record_path)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def sha256(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def write_json(path: Path, value: object) -> None:
        path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
        path.chmod(0o600)

    def refresh_record(self) -> None:
        self.record["production_bundle_sha256"] = binding.canonical_sha256(self.bundle)
        self.record["production_bundle_manifest"]["sha256"] = self.sha256(
            self.bundle_path
        )
        self.write_json(self.record_path, self.record)
        self.record_sha256 = self.sha256(self.record_path)

    def test_valid_binding_returns_original_release_and_helper_hashes(self) -> None:
        result = binding.inspect_rollback_binding(
            self.app,
            DEPLOYMENT_ID,
            expected_record_sha256=self.record_sha256,
        )
        self.assertEqual(result["git_commit"], "1" * 40)
        self.assertEqual(
            set(result["operational_file_sha256"]),
            set(binding.REQUIRED_OPERATIONAL_FILES),
        )
        self.assertEqual(result["backup_manifest_sha256"], self.manifest_sha256)

    def test_record_bundle_and_backup_anchor_tampering_fail_closed(self) -> None:
        cases = ("record", "bundle", "backup")
        for case in cases:
            with self.subTest(case=case):
                if case == "record":
                    self.record["git_commit"] = "3" * 40
                    self.write_json(self.record_path, self.record)
                    with self.assertRaises(binding.DeploymentRecordError):
                        binding.inspect_rollback_binding(
                            self.app,
                            DEPLOYMENT_ID,
                            expected_record_sha256=self.record_sha256,
                        )
                elif case == "bundle":
                    with self.bundle_path.open("ab") as stream:
                        stream.write(b"tamper")
                    with self.assertRaises(binding.DeploymentRecordError):
                        binding.inspect_rollback_binding(
                            self.app,
                            DEPLOYMENT_ID,
                            expected_record_sha256=self.record_sha256,
                        )
                else:
                    with self.manifest_path.open("ab") as stream:
                        stream.write(b"tamper")
                    with self.assertRaises(binding.DeploymentRecordError):
                        binding.inspect_rollback_binding(
                            self.app,
                            DEPLOYMENT_ID,
                            expected_record_sha256=self.record_sha256,
                        )
                self.tearDown()
                self.setUp()

    def test_missing_approved_helper_is_rejected(self) -> None:
        self.bundle["files"] = self.bundle["files"][:-1]
        self.write_json(self.bundle_path, self.bundle)
        self.refresh_record()
        with self.assertRaises(binding.DeploymentRecordError):
            binding.inspect_rollback_binding(
                self.app,
                DEPLOYMENT_ID,
                expected_record_sha256=self.record_sha256,
            )

    def test_symlink_mode_and_hardlink_private_records_are_rejected(self) -> None:
        self.record_path.chmod(0o640)
        with self.assertRaises(binding.DeploymentRecordError):
            binding.inspect_rollback_binding(
                self.app,
                DEPLOYMENT_ID,
                expected_record_sha256=self.record_sha256,
            )
        self.record_path.chmod(0o600)

        hardlink = self.records / "record-hardlink.json"
        os.link(self.record_path, hardlink)
        with self.assertRaises(binding.DeploymentRecordError):
            binding.inspect_rollback_binding(
                self.app,
                DEPLOYMENT_ID,
                expected_record_sha256=self.record_sha256,
            )
        hardlink.unlink()

        real_manifest = self.backup / "backup_manifest.real.json"
        self.manifest_path.replace(real_manifest)
        self.manifest_path.symlink_to(real_manifest)
        with self.assertRaises(binding.DeploymentRecordError):
            binding.inspect_rollback_binding(
                self.app,
                DEPLOYMENT_ID,
                expected_record_sha256=self.record_sha256,
            )


if __name__ == "__main__":
    unittest.main()
