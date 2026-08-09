from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from mining_qa.deployment_approval import (
    PRODUCTION_BUNDLE_SCHEMA,
    DeploymentApprovalError,
    T096_DEPLOYMENT_APPROVAL_SCHEMA,
    T096_DEPLOYMENT_TARGET,
    canonical_production_bundle_sha256,
    compute_git_production_identity,
    production_bundle_document,
    validate_t096_deployment_approval,
)


RUNTIME_ID = "v4-hybrid-fixed20-structure-t096-v1"
GIT_COMMIT = "1" * 40
PRODUCTION_BUNDLE_SHA256 = "2" * 64
CLOSURE_SHA256 = "3" * 64
CORPUS_SHA256 = "4" * 64
ONLINE_ACCEPTANCE_SUITE_SHA256 = "5" * 64
RUNTIME_DEPENDENCY_SHA256 = "6" * 64
NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)


class T096DeploymentApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.manifest = self.root / "runtime_manifest.json"
        self.manifest.write_text(
            json.dumps(
                {
                    "runtime_id": RUNTIME_ID,
                    "runtime_sources": {
                        "python_import_closure": {
                            "closure_sha256": CLOSURE_SHA256,
                        }
                    },
                    "artifacts": {"corpus": {"sha256": CORPUS_SHA256}},
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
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
            "git_commit": GIT_COMMIT,
            "production_bundle_sha256": PRODUCTION_BUNDLE_SHA256,
            "runtime_manifest_sha256": hashlib.sha256(
                self.manifest.read_bytes()
            ).hexdigest(),
            "runtime_import_closure_sha256": CLOSURE_SHA256,
            "corpus_sha256": CORPUS_SHA256,
            "runtime_dependency_sha256": RUNTIME_DEPENDENCY_SHA256,
            "online_acceptance_suite_sha256": ONLINE_ACCEPTANCE_SUITE_SHA256,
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
        self.approval.chmod(0o600)

    def test_exact_runtime_hash_and_action_scope_is_accepted(self) -> None:
        self.write(self.payload())

        approval = validate_t096_deployment_approval(
            self.approval,
            runtime_id=RUNTIME_ID,
            runtime_manifest_path=self.manifest,
            git_commit=GIT_COMMIT,
            production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
            runtime_dependency_sha256=RUNTIME_DEPENDENCY_SHA256,
            now=NOW,
        )

        self.assertEqual(approval.approval_id, "approval-t096-synthetic")
        self.assertEqual(approval.runtime_id, RUNTIME_ID)
        self.assertEqual(approval.git_commit, GIT_COMMIT)
        self.assertEqual(
            approval.production_bundle_sha256,
            PRODUCTION_BUNDLE_SHA256,
        )
        self.assertEqual(approval.runtime_import_closure_sha256, CLOSURE_SHA256)
        self.assertEqual(approval.corpus_sha256, CORPUS_SHA256)
        self.assertEqual(
            approval.runtime_dependency_sha256,
            RUNTIME_DEPENDENCY_SHA256,
        )
        self.assertEqual(
            approval.online_acceptance_suite_sha256,
            ONLINE_ACCEPTANCE_SUITE_SHA256,
        )
        self.assertEqual(len(approval.record_sha256), 64)

    def test_missing_wrong_stale_or_partial_approval_fails_closed(self) -> None:
        cases: list[tuple[str, dict[str, object]]] = []
        wrong_runtime = self.payload()
        wrong_runtime["runtime_id"] = "runtime-other"
        cases.append(("runtime", wrong_runtime))
        wrong_manifest = self.payload()
        wrong_manifest["runtime_manifest_sha256"] = "0" * 64
        cases.append(("manifest", wrong_manifest))
        wrong_commit = self.payload()
        wrong_commit["git_commit"] = "0" * 40
        cases.append(("commit", wrong_commit))
        wrong_bundle = self.payload()
        wrong_bundle["production_bundle_sha256"] = "0" * 64
        cases.append(("bundle", wrong_bundle))
        wrong_closure = self.payload()
        wrong_closure["runtime_import_closure_sha256"] = "0" * 64
        cases.append(("closure", wrong_closure))
        wrong_corpus = self.payload()
        wrong_corpus["corpus_sha256"] = "0" * 64
        cases.append(("corpus", wrong_corpus))
        wrong_suite = self.payload()
        wrong_suite["online_acceptance_suite_sha256"] = "not-a-digest"
        cases.append(("online_suite", wrong_suite))
        wrong_dependency = self.payload()
        wrong_dependency["runtime_dependency_sha256"] = "not-a-digest"
        cases.append(("dependency", wrong_dependency))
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
                        git_commit=GIT_COMMIT,
                        production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                        now=NOW,
                    )

        self.approval.unlink()
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

    def test_bundle_hash_is_order_independent_and_binds_paths(self) -> None:
        entries = {"src/b.py": "b" * 64, "src/a.py": "a" * 64}
        modes = {"src/b.py": "100644", "src/a.py": "100755"}
        first = canonical_production_bundle_sha256(entries, modes)
        second = canonical_production_bundle_sha256(
            {"src/a.py": "a" * 64, "src/b.py": "b" * 64},
            {"src/a.py": "100755", "src/b.py": "100644"},
        )
        changed_path = canonical_production_bundle_sha256(
            {"src/c.py": "a" * 64, "src/b.py": "b" * 64},
            {"src/c.py": "100755", "src/b.py": "100644"},
        )
        changed_mode = canonical_production_bundle_sha256(
            entries,
            {"src/a.py": "100644", "src/b.py": "100644"},
        )
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed_path)
        self.assertNotEqual(first, changed_mode)
        self.assertEqual(PRODUCTION_BUNDLE_SCHEMA, "geowiki.git-production-bundle.v2")

    def test_unknown_approval_or_action_fields_fail_closed(self) -> None:
        unknown = self.payload()
        unknown["unreviewed_note"] = "must not expand approval semantics"
        self.write(unknown)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

        unknown_action = self.payload()
        unknown_action["actions"] = {
            **unknown_action["actions"],
            "database_replacement_authorized": True,
        }
        self.write(unknown_action)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

    def test_approval_file_identity_permissions_and_window_fail_closed(self) -> None:
        payload = self.payload()
        payload["expires_at"] = "2026-08-10T12:00:01+00:00"
        self.write(payload)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

    def test_approval_revalidation_binds_record_dependency_and_remaining_window(self) -> None:
        self.write(self.payload())
        accepted = validate_t096_deployment_approval(
            self.approval,
            runtime_id=RUNTIME_ID,
            runtime_manifest_path=self.manifest,
            git_commit=GIT_COMMIT,
            production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
            runtime_dependency_sha256=RUNTIME_DEPENDENCY_SHA256,
            minimum_remaining=timedelta(minutes=30),
            now=NOW,
        )
        validate_t096_deployment_approval(
            self.approval,
            runtime_id=RUNTIME_ID,
            runtime_manifest_path=self.manifest,
            git_commit=GIT_COMMIT,
            production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
            runtime_dependency_sha256=RUNTIME_DEPENDENCY_SHA256,
            approval_record_sha256=accepted.record_sha256,
            minimum_remaining=timedelta(minutes=59),
            now=NOW,
        )
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                runtime_dependency_sha256=RUNTIME_DEPENDENCY_SHA256,
                approval_record_sha256=accepted.record_sha256,
                minimum_remaining=timedelta(minutes=61),
                now=NOW,
            )
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                runtime_dependency_sha256="0" * 64,
                approval_record_sha256=accepted.record_sha256,
                now=NOW,
            )

    def test_duplicate_json_keys_and_parent_symlinks_fail_closed(self) -> None:
        raw = json.dumps(self.payload(), sort_keys=True)
        raw = raw.replace(
            '"approval_id": "approval-t096-synthetic"',
            '"approval_id": "first", "approval_id": "second"',
        )
        self.approval.write_text(raw, encoding="utf-8")
        self.approval.chmod(0o600)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

    def test_approval_hardlink_parent_mode_and_symlink_attacks_fail_closed(self) -> None:
        self.write(self.payload())
        approval_alias = self.root / "approval-hardlink.json"
        os.link(self.approval, approval_alias)
        try:
            with self.assertRaises(DeploymentApprovalError):
                validate_t096_deployment_approval(
                    self.approval,
                    runtime_id=RUNTIME_ID,
                    runtime_manifest_path=self.manifest,
                    git_commit=GIT_COMMIT,
                    production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                    now=NOW,
                )
        finally:
            approval_alias.unlink()

        real_parent = self.root / "real-parent"
        real_parent.mkdir()
        real_approval = real_parent / "approval.json"
        real_approval.write_text(
            json.dumps(self.payload(), sort_keys=True),
            encoding="utf-8",
        )
        real_approval.chmod(0o600)
        linked_parent = self.root / "linked-parent"
        linked_parent.symlink_to(real_parent, target_is_directory=True)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                linked_parent / "approval.json",
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

        payload = self.payload()
        payload["approved_by"] = "owner\u202eunsafe"
        self.write(payload)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

        self.write(self.payload())
        self.approval.chmod(0o640)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

        target = self.root / "real-approval.json"
        self.approval.replace(target)
        self.approval.symlink_to(target)
        with self.assertRaises(DeploymentApprovalError):
            validate_t096_deployment_approval(
                self.approval,
                runtime_id=RUNTIME_ID,
                runtime_manifest_path=self.manifest,
                git_commit=GIT_COMMIT,
                production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                now=NOW,
            )

    def test_malformed_manifest_containers_fail_with_controlled_error(self) -> None:
        for key in ("runtime_sources", "artifacts"):
            malformed = {
                "runtime_id": RUNTIME_ID,
                "runtime_sources": {
                    "python_import_closure": {"closure_sha256": CLOSURE_SHA256}
                },
                "artifacts": {"corpus": {"sha256": CORPUS_SHA256}},
            }
            malformed[key] = ["not", "a", "mapping"]
            self.manifest.write_text(
                json.dumps(malformed, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            self.write(self.payload())
            with self.subTest(key=key), self.assertRaises(DeploymentApprovalError):
                validate_t096_deployment_approval(
                    self.approval,
                    runtime_id=RUNTIME_ID,
                    runtime_manifest_path=self.manifest,
                    git_commit=GIT_COMMIT,
                    production_bundle_sha256=PRODUCTION_BUNDLE_SHA256,
                    now=NOW,
                )

class GitProductionIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "src").mkdir()
        (self.root / "scripts").mkdir()
        (self.root / "src/app.py").write_bytes(b"print('approved')\n")
        (self.root / "scripts/run.sh").write_bytes(b"#!/bin/sh\nexit 0\n")
        (self.root / "requirements.txt").write_bytes(b"fastapi==1\n")
        (self.root / "README.md").write_bytes(b"outside production scope\n")
        (self.root / "src/app.py").chmod(0o644)
        (self.root / "scripts/run.sh").chmod(0o755)
        (self.root / "requirements.txt").chmod(0o644)
        (self.root / "README.md").chmod(0o644)
        self.git("init", "-q")
        self.git("config", "user.email", "synthetic@example.invalid")
        self.git("config", "user.name", "Synthetic Test")
        self.git("add", ".")
        self.git("commit", "-qm", "synthetic baseline")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def git(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *arguments],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_identity_binds_exact_tracked_bytes_and_ignores_untracked(self) -> None:
        expected = {
            "requirements.txt": hashlib.sha256(b"fastapi==1\n").hexdigest(),
            "scripts/run.sh": hashlib.sha256(b"#!/bin/sh\nexit 0\n").hexdigest(),
            "src/app.py": hashlib.sha256(b"print('approved')\n").hexdigest(),
        }
        identity = compute_git_production_identity(self.root, require_clean=True)
        self.assertEqual(identity.file_count, 3)
        self.assertEqual(dict(identity.files), expected)
        expected_modes = {
            "requirements.txt": "100644",
            "scripts/run.sh": "100755",
            "src/app.py": "100644",
        }
        self.assertEqual(dict(identity.git_modes), expected_modes)
        self.assertEqual(
            identity.production_bundle_sha256,
            canonical_production_bundle_sha256(expected, expected_modes),
        )
        self.assertEqual(
            production_bundle_document(expected, expected_modes)["schema_version"],
            PRODUCTION_BUNDLE_SCHEMA,
        )

        (self.root / "src/untracked.py").write_text("UNTRACKED = True\n", encoding="utf-8")
        unchanged = compute_git_production_identity(self.root, require_clean=True)
        self.assertEqual(unchanged, identity)

        (self.root / "README.md").write_text("dirty but out of scope\n", encoding="utf-8")
        unchanged = compute_git_production_identity(self.root, require_clean=True)
        self.assertEqual(unchanged, identity)

    def test_dirty_or_staged_tracked_scope_cannot_ride_approved_commit(self) -> None:
        original = compute_git_production_identity(self.root, require_clean=True)
        (self.root / "src/app.py").write_bytes(b"print('dirty')\n")
        (self.root / "src/app.py").chmod(0o644)
        with self.assertRaises(DeploymentApprovalError):
            compute_git_production_identity(self.root, require_clean=True)
        working = compute_git_production_identity(self.root, require_clean=False)
        self.assertEqual(working.git_commit, original.git_commit)
        self.assertNotEqual(
            working.production_bundle_sha256,
            original.production_bundle_sha256,
        )
        self.git("add", "src/app.py")
        with self.assertRaises(DeploymentApprovalError):
            compute_git_production_identity(self.root, require_clean=True)

    def test_git_mode_and_group_write_are_part_of_the_release_gate(self) -> None:
        identity = compute_git_production_identity(self.root, require_clean=True)
        (self.root / "src/app.py").chmod(0o664)
        with self.assertRaises(DeploymentApprovalError):
            compute_git_production_identity(self.root, require_clean=True)
        (self.root / "src/app.py").chmod(0o755)
        with self.assertRaises(DeploymentApprovalError):
            compute_git_production_identity(self.root, require_clean=True)
        (self.root / "src/app.py").chmod(0o644)
        self.assertEqual(
            compute_git_production_identity(self.root, require_clean=True),
            identity,
        )

    def test_symlink_and_path_escape_boundaries_fail_closed(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside.py"
        outside.write_text("SECRET = True\n", encoding="utf-8")
        try:
            link = self.root / "src/external.py"
            os.symlink(outside, link)
            self.git("add", "src/external.py")
            self.git("commit", "-qm", "tracked unsafe symlink")
            with self.assertRaises(DeploymentApprovalError):
                compute_git_production_identity(self.root, require_clean=True)
        finally:
            outside.unlink(missing_ok=True)

        for path in (
            "../escape.py",
            "/absolute.py",
            "src/../escape.py",
            "src/control\n.py",
            "data/private.sqlite",
        ):
            with self.subTest(path=path), self.assertRaises(DeploymentApprovalError):
                canonical_production_bundle_sha256(
                    {path: "a" * 64},
                    {path: "100644"},
                )

    def test_tracked_production_file_cannot_alias_an_external_hardlink(self) -> None:
        source = self.root / "src/app.py"
        external = self.root.parent / f"{self.root.name}-approved-app.py"
        external.write_bytes(source.read_bytes())
        external.chmod(0o644)
        source.unlink()
        os.link(external, source)
        try:
            with self.assertRaises(DeploymentApprovalError):
                compute_git_production_identity(self.root, require_clean=True)
        finally:
            external.unlink(missing_ok=True)

if __name__ == "__main__":
    unittest.main()
