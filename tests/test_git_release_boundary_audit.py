from __future__ import annotations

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
SCRIPT = ROOT / "scripts" / "audit_git_release_boundary.py"
SPEC = importlib.util.spec_from_file_location("audit_git_release_boundary", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


class GitReleaseBoundaryAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="geowiki-synthetic-release-boundary-"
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
        (self.root / ".gitignore").write_text(
            "private/\nignored-assets/\n", encoding="utf-8"
        )
        (self.root / "src").mkdir()
        (self.root / "src" / "release.py").write_text(
            "VALUE = 'synthetic-v1'\n", encoding="utf-8"
        )
        (self.root / "src" / "obsolete.py").write_text(
            "VALUE = 'obsolete'\n", encoding="utf-8"
        )
        subprocess.run(
            ["git", "-C", str(self.root), "add", ".gitignore", "src/release.py", "src/obsolete.py"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "commit", "-q", "-m", "synthetic base"],
            check=True,
        )
        (self.root / "src" / "release.py").write_text(
            "VALUE = 'synthetic-v2'\n", encoding="utf-8"
        )
        (self.root / "src" / "obsolete.py").unlink()
        (self.root / "notes.txt").write_text(
            "content words do not control classification\n", encoding="utf-8"
        )
        (self.root / "scratch").mkdir()
        (self.root / "scratch" / "one.txt").write_text("one\n", encoding="utf-8")
        (self.root / "scratch" / "two.txt").write_text("two\n", encoding="utf-8")
        (self.root / "ignored-assets").mkdir()
        (self.root / "ignored-assets" / "private.bin").write_bytes(b"private-fixture")
        self.spec_path = self.root / "private" / "boundary-spec.json"
        self.output = self.root / "private" / "inventory.json"
        write_json(self.spec_path, self.synthetic_spec())

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def synthetic_spec() -> dict:
        return {
            "schema_version": MODULE.SPEC_SCHEMA,
            "inventory_id": "synthetic-boundary-v1",
            "default_category": "owner_decision",
            "categories": {
                "release_candidate": {
                    "preservation_policy": "Review and retain until released.",
                    "release_disposition": "include_current_t096_release",
                },
                "private_asset": {
                    "preservation_policy": "Keep private and never publish.",
                    "release_disposition": "private_never_commit",
                },
                "owner_decision": {
                    "preservation_policy": "Preserve unchanged for owner review.",
                    "release_disposition": "owner_decision_required",
                },
            },
            "rules": [
                {
                    "id": "release_source",
                    "match": "prefix",
                    "pattern": "src/",
                    "category": "release_candidate",
                }
            ],
            "ignored_policy": [
                {
                    "path": "private/",
                    "ignored_root": "private/",
                    "entry_type": "directory",
                    "category": "private_asset",
                },
                {
                    "path": "ignored-assets/",
                    "ignored_root": "ignored-assets/",
                    "entry_type": "directory",
                    "category": "private_asset",
                },
            ],
        }

    def audit(self) -> dict:
        return MODULE.audit_boundary(
            repo_root=self.root,
            spec_path=self.spec_path,
            output=self.output,
        )

    def test_audit_uses_path_rules_and_inventorys_each_untracked_file(self) -> None:
        result = self.audit()
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        by_path = {row["path"]: row for row in payload["entries"]}
        self.assertEqual(by_path["src/release.py"]["git_state"], "tracked_modified")
        self.assertEqual(by_path["src/release.py"]["category"], "release_candidate")
        self.assertIn("src/release.py", payload["selective_staging_paths"])
        self.assertEqual(by_path["notes.txt"]["category"], "owner_decision")
        self.assertNotIn("scratch/", by_path)
        self.assertIn("scratch/one.txt", by_path)
        self.assertIn("scratch/two.txt", by_path)
        self.assertEqual(by_path["scratch/one.txt"]["entry_type"], "file")
        self.assertIsNotNone(by_path["scratch/one.txt"]["sha256"])
        self.assertEqual(by_path["src/obsolete.py"]["entry_type"], "missing")
        self.assertIn("src/obsolete.py", payload["selective_staging_paths"])
        self.assertEqual(by_path["ignored-assets/"]["git_state"], "ignored_policy")
        self.assertNotIn("ignored-assets/private.bin", by_path)
        self.assertEqual(result["inventory_sha256"], payload["inventory_sha256"])
        cleanliness = payload["tracked_production_cleanliness_rule"]
        self.assertIn("git diff --quiet", cleanliness["unstaged_command"])
        self.assertNotIn("git status", cleanliness["unstaged_command"])

    def test_inventory_verify_and_mirror_preserve_identity_and_modes(self) -> None:
        result = self.audit()
        verified = MODULE.verify_inventory(
            self.output,
            expected_inventory_sha256=result["inventory_sha256"],
        )
        mirror = self.root / "mirror" / "inventory.json"
        mirrored = MODULE.mirror_inventory(
            source=self.output,
            output=mirror,
            expected_inventory_sha256=result["inventory_sha256"],
        )
        self.assertEqual(result["inventory_sha256"], verified["inventory_sha256"])
        self.assertEqual(result["inventory_sha256"], mirrored["inventory_sha256"])
        self.assertEqual(self.output.read_bytes(), mirror.read_bytes())
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(mirror.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(mirror.parent.stat().st_mode), 0o700)

    def test_visible_specification_is_rejected(self) -> None:
        visible = self.root / "visible-spec.json"
        write_json(visible, self.synthetic_spec())
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.audit_boundary(
                repo_root=self.root,
                spec_path=visible,
                output=self.output,
            )

    def test_duplicate_json_keys_in_private_spec_fail_closed(self) -> None:
        encoded = json.dumps(self.synthetic_spec(), ensure_ascii=False, sort_keys=True)
        duplicate = '{"schema_version":"duplicate",' + encoded[1:]
        self.spec_path.write_text(duplicate, encoding="utf-8")
        with self.assertRaises(MODULE.BoundaryError):
            self.audit()

    def test_inventory_tampering_is_detected(self) -> None:
        result = self.audit()
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        payload["summary"]["entry_count"] += 1
        write_json(self.output, payload)
        os.chmod(self.output, 0o600)
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.verify_inventory(
                self.output,
                expected_inventory_sha256=result["inventory_sha256"],
            )

    def test_rehashed_inventory_still_fails_external_anchor(self) -> None:
        result = self.audit()
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        payload["selective_staging_paths"] = []
        core = dict(payload)
        core.pop("inventory_sha256")
        payload["inventory_sha256"] = MODULE._sha256_bytes(MODULE._stable_json(core))
        write_json(self.output, payload)
        os.chmod(self.output, 0o600)
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.verify_inventory(
                self.output,
                expected_inventory_sha256=result["inventory_sha256"],
            )

    def test_output_traversal_cannot_escape_private_root(self) -> None:
        visible = self.root / "visible"
        visible.mkdir()
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.audit_boundary(
                repo_root=self.root,
                spec_path=self.spec_path,
                output=self.root / "private" / ".." / "visible" / "inventory.json",
            )
        self.assertFalse((visible / "inventory.json").exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_symbolic_link_output_parent_cannot_escape_or_be_chmodded(self) -> None:
        external = self.root / "external"
        external.mkdir(mode=0o755)
        link = self.root / "private" / "escape"
        link.symlink_to(external, target_is_directory=True)
        original_mode = stat.S_IMODE(external.stat().st_mode)
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.audit_boundary(
                repo_root=self.root,
                spec_path=self.spec_path,
                output=link / "inventory.json",
            )
        self.assertFalse((external / "inventory.json").exists())
        self.assertEqual(stat.S_IMODE(external.stat().st_mode), original_mode)

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_release_candidate_symlink_fails_closed(self) -> None:
        (self.root / "src" / "unsafe-link.py").symlink_to(self.root / "notes.txt")
        with self.assertRaises(MODULE.BoundaryError):
            self.audit()

    def test_output_cannot_overwrite_private_specification(self) -> None:
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.audit_boundary(
                repo_root=self.root,
                spec_path=self.spec_path,
                output=self.spec_path,
            )
        self.assertEqual(
            json.loads(self.spec_path.read_text(encoding="utf-8"))["schema_version"],
            MODULE.SPEC_SCHEMA,
        )

    def test_output_cannot_overwrite_unrelated_private_file(self) -> None:
        unrelated = self.root / "private" / "unrelated.json"
        unrelated.write_text('{"private":"do not replace"}\n', encoding="utf-8")
        original = unrelated.read_bytes()
        with self.assertRaises(MODULE.BoundaryError):
            MODULE.audit_boundary(
                repo_root=self.root,
                spec_path=self.spec_path,
                output=unrelated,
            )
        self.assertEqual(unrelated.read_bytes(), original)

    def test_existing_inventory_target_is_immutable(self) -> None:
        first = self.audit()
        original = self.output.read_bytes()
        with self.assertRaises(MODULE.BoundaryError):
            self.audit()
        self.assertEqual(self.output.read_bytes(), original)
        MODULE.verify_inventory(
            self.output,
            expected_inventory_sha256=first["inventory_sha256"],
        )

    def test_more_specific_rule_wins_independently_of_list_order(self) -> None:
        spec = self.synthetic_spec()
        spec["rules"].insert(
            0,
            {
                "id": "broad_owner_rule",
                "match": "glob",
                "pattern": "**/*",
                "category": "owner_decision",
            },
        )
        write_json(self.spec_path, spec)
        self.audit()
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        release = next(row for row in payload["entries"] if row["path"] == "src/release.py")
        self.assertEqual(release["category"], "release_candidate")
        self.assertEqual(release["classification_rule"], "release_source")

    def test_equally_specific_conflicting_rules_fail_closed(self) -> None:
        spec = self.synthetic_spec()
        spec["rules"] = [
            {
                "id": "exact_private",
                "match": "exact",
                "pattern": "src/release.py",
                "category": "private_asset",
            },
            {
                "id": "exact_release",
                "match": "exact",
                "pattern": "src/release.py",
                "category": "release_candidate",
            },
        ]
        write_json(self.spec_path, spec)
        with self.assertRaises(MODULE.BoundaryError):
            self.audit()

    def test_staged_release_file_records_the_index_blob_identity(self) -> None:
        subprocess.run(
            ["git", "-C", str(self.root), "add", "--", "src/release.py"],
            check=True,
        )
        self.audit()
        payload = json.loads(self.output.read_text(encoding="utf-8"))
        release = next(row for row in payload["entries"] if row["path"] == "src/release.py")
        self.assertEqual(release["index_entry_type"], "file")
        self.assertEqual(len(release["index_sha256"]), 64)
        self.assertGreater(release["index_size"], 0)

    def test_staged_excluded_path_fails_closed(self) -> None:
        subprocess.run(
            ["git", "-C", str(self.root), "add", "--", "notes.txt"],
            check=True,
        )
        with self.assertRaises(MODULE.BoundaryError):
            self.audit()


if __name__ == "__main__":
    unittest.main()
