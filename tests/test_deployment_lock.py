from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT / "scripts"))

import deployment_lock as lock_tool  # noqa: E402


DEPLOYMENT_ID = "20260809T120000Z"
APPROVAL_SHA256 = "a" * 64


class DeploymentLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.app = self.root / "opt/geowiki"
        self.app.mkdir(parents=True)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def acquire(self) -> str:
        return lock_tool.acquire(
            self.app,
            deployment_id=DEPLOYMENT_ID,
            authorization_sha256=APPROVAL_SHA256,
            purpose="deploy",
        )

    def assert_held(self, token: str) -> dict[str, object]:
        return lock_tool.assert_held(
            self.app,
            deployment_id=DEPLOYMENT_ID,
            authorization_sha256=APPROVAL_SHA256,
            purpose="deploy",
            token=token,
        )

    def test_atomic_lock_spans_assert_and_token_bound_release(self) -> None:
        token = self.acquire()
        self.assertEqual(self.assert_held(token)["deployment_id"], DEPLOYMENT_ID)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.assert_held("0" * 64)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.acquire()
        lock_tool.release(
            self.app,
            deployment_id=DEPLOYMENT_ID,
            authorization_sha256=APPROVAL_SHA256,
            purpose="deploy",
            token=token,
        )
        _, lock, uses = lock_tool.control_paths(self.app)
        self.assertFalse(lock.exists())
        self.assertTrue((uses / f"{APPROVAL_SHA256}.json").is_file())

    def test_approval_is_one_time_even_after_successful_release(self) -> None:
        token = self.acquire()
        lock_tool.release(
            self.app,
            deployment_id=DEPLOYMENT_ID,
            authorization_sha256=APPROVAL_SHA256,
            purpose="deploy",
            token=token,
        )
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.acquire()
        _, lock, _ = lock_tool.control_paths(self.app)
        self.assertFalse(lock.exists())

    def test_stale_or_tampered_lock_is_never_automatically_cleared(self) -> None:
        token = self.acquire()
        _, lock, _ = lock_tool.control_paths(self.app)
        record = lock / "lock.json"
        payload = json.loads(record.read_text(encoding="utf-8"))
        payload["token_sha256"] = "0" * 64
        record.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        record.chmod(0o600)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.assert_held(token)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.acquire()
        self.assertTrue(lock.is_dir())

    def test_symlink_root_control_and_record_fail_closed(self) -> None:
        real_app = self.app
        linked_app = self.root / "linked-app"
        linked_app.symlink_to(real_app, target_is_directory=True)
        with self.assertRaises(lock_tool.DeploymentLockError):
            lock_tool.acquire(
                linked_app,
                deployment_id=DEPLOYMENT_ID,
                authorization_sha256=APPROVAL_SHA256,
                purpose="deploy",
            )

        token = self.acquire()
        _, lock, _ = lock_tool.control_paths(self.app)
        record = lock / "lock.json"
        target = lock / "real.json"
        record.replace(target)
        record.symlink_to(target)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.assert_held(token)

    def test_lock_record_external_hardlink_fails_closed(self) -> None:
        token = self.acquire()
        _, lock, _ = lock_tool.control_paths(self.app)
        record = lock / "lock.json"
        alias = self.root / "lock-record-hardlink.json"
        os.link(record, alias)
        try:
            with self.assertRaises(lock_tool.DeploymentLockError):
                self.assert_held(token)
        finally:
            alias.unlink()

    def test_duplicate_record_keys_and_unexpected_entries_fail_closed(self) -> None:
        token = self.acquire()
        _, lock, _ = lock_tool.control_paths(self.app)
        record = lock / "lock.json"
        raw = record.read_text(encoding="utf-8")
        raw = raw.replace(
            f'"deployment_id":"{DEPLOYMENT_ID}"',
            f'"deployment_id":"{DEPLOYMENT_ID}","deployment_id":"{DEPLOYMENT_ID}"',
        )
        record.write_text(raw, encoding="utf-8")
        record.chmod(0o600)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.assert_held(token)

        self.directory.cleanup()
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.app = self.root / "opt/geowiki"
        self.app.mkdir(parents=True)
        token = self.acquire()
        _, lock, _ = lock_tool.control_paths(self.app)
        (lock / "extra").write_text("unexpected\n", encoding="utf-8")
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.assert_held(token)

    def test_rollback_uses_same_lock_and_root_cli_is_mandatory(self) -> None:
        rollback_id = "rollback-20260809T120000Z"
        rollback_authorization = "b" * 64
        token = lock_tool.acquire(
            self.app,
            deployment_id=rollback_id,
            authorization_sha256=rollback_authorization,
            purpose="rollback",
        )
        lock_tool.assert_held(
            self.app,
            deployment_id=rollback_id,
            authorization_sha256=rollback_authorization,
            purpose="rollback",
            token=token,
        )
        with mock.patch.object(lock_tool.os, "geteuid", return_value=1000):
            with self.assertRaises(lock_tool.DeploymentLockError):
                lock_tool.main(
                    [
                        "deployment_lock.py",
                        "assert-held",
                        str(self.app),
                        rollback_id,
                        rollback_authorization,
                        "rollback",
                        token,
                    ]
                )

    def test_invalid_ids_paths_and_modes_fail_closed(self) -> None:
        for deployment_id, digest, purpose in (
            ("../../escape", APPROVAL_SHA256, "deploy"),
            (DEPLOYMENT_ID, "bad", "deploy"),
            (DEPLOYMENT_ID, APPROVAL_SHA256, "unknown"),
            ("rollback-20260809T120000Z", APPROVAL_SHA256, "deploy"),
        ):
            with self.subTest(
                deployment_id=deployment_id,
                digest=digest,
                purpose=purpose,
            ), self.assertRaises(lock_tool.DeploymentLockError):
                lock_tool.acquire(
                    self.app,
                    deployment_id=deployment_id,
                    authorization_sha256=digest,
                    purpose=purpose,
                )

        token = self.acquire()
        control, _, _ = lock_tool.control_paths(self.app)
        control.chmod(0o755)
        with self.assertRaises(lock_tool.DeploymentLockError):
            self.assert_held(token)
        control.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
