from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from mining_qa.deployment_approval import (
    DeploymentApprovalError,
    T096_DEPLOYMENT_APPROVAL_SCHEMA,
    T096_DEPLOYMENT_TARGET,
    validate_t096_deployment_approval,
)


RUNTIME_ID = "v4-hybrid-fixed20-structure-t096-v1"
NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)


class T096DeploymentApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.manifest = self.root / "runtime_manifest.json"
        self.manifest.write_text('{"runtime_id":"t096-synthetic"}\n', encoding="utf-8")
        self.approval = self.root / "approval.json"

    def tearDown(self) -> None:
        self.directory.cleanup()

    def payload(self) -> dict[str, object]:
        return {
            "schema_version": T096_DEPLOYMENT_APPROVAL_SCHEMA,
            "approval_id": "approval-t096-synthetic",
            "approved_by": "authorized-code-owner",
            "approved_at": "2026-08-08T11:00:00+00:00",
            "expires_at": "2026-08-08T13:00:00+00:00",
            "runtime_profile": "t096",
            "target_environment": T096_DEPLOYMENT_TARGET,
            "runtime_id": RUNTIME_ID,
            "runtime_manifest_sha256": hashlib.sha256(
                self.manifest.read_bytes()
            ).hexdigest(),
            "actions": {
                "deployment_authorized": True,
                "cloud_activation_authorized": True,
                "service_restart_authorized": True,
            },
        }

    def write(self, payload: dict[str, object]) -> None:
        self.approval.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )

    def test_exact_runtime_hash_and_action_scope_is_accepted(self) -> None:
        self.write(self.payload())

        approval = validate_t096_deployment_approval(
            self.approval,
            runtime_id=RUNTIME_ID,
            runtime_manifest_path=self.manifest,
            now=NOW,
        )

        self.assertEqual(approval.approval_id, "approval-t096-synthetic")
        self.assertEqual(approval.runtime_id, RUNTIME_ID)
        self.assertEqual(len(approval.record_sha256), 64)

    def test_missing_wrong_stale_or_partial_approval_fails_closed(self) -> None:
        cases: list[tuple[str, dict[str, object]]] = []
        wrong_runtime = self.payload()
        wrong_runtime["runtime_id"] = "runtime-other"
        cases.append(("runtime", wrong_runtime))
        wrong_manifest = self.payload()
        wrong_manifest["runtime_manifest_sha256"] = "0" * 64
        cases.append(("manifest", wrong_manifest))
        partial_actions = self.payload()
        partial_actions["actions"] = {
            "deployment_authorized": True,
            "cloud_activation_authorized": True,
            "service_restart_authorized": False,
        }
        cases.append(("actions", partial_actions))
        expired = self.payload()
        expired["expires_at"] = "2026-08-08T11:30:00+00:00"
        cases.append(("expired", expired))

        for name, payload in cases:
            with self.subTest(name=name):
                self.write(payload)
                with self.assertRaises(DeploymentApprovalError):
                    validate_t096_deployment_approval(
                        self.approval,
                        runtime_id=RUNTIME_ID,
                        runtime_manifest_path=self.manifest,
                        now=NOW,
                    )

        self.approval.unlink()
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                now=NOW,
            )


if __name__ == "__main__":
    unittest.main()
