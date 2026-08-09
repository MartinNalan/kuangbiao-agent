from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SCRIPT = ROOT / "scripts" / "deploy_v4_cloud.sh"
ENV_EXAMPLE = ROOT / ".env.example"
DEPLOY_README = ROOT / "deploy" / "README.md"
PYTHON_COMPAT = ROOT / "src" / "sitecustomize.py"


class VersionedV4ActivationDeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        cls.env_example = ENV_EXAMPLE.read_text(encoding="utf-8")
        cls.deploy_readme = DEPLOY_README.read_text(encoding="utf-8")

    def test_deployment_script_has_valid_shell_syntax(self) -> None:
        result = subprocess.run(
            ["bash", "-n", str(DEPLOY_SCRIPT)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_embedded_python_preflights_are_syntactically_valid(self) -> None:
        snippets = re.findall(r"<<'PY'\n(.*?)\nPY\n", self.script, re.DOTALL)
        self.assertGreaterEqual(len(snippets), 6)
        for position, snippet in enumerate(snippets, start=1):
            try:
                compile(snippet, f"deploy_v4_cloud.sh:python-{position}", "exec")
            except SyntaxError as exc:
                self.fail(f"embedded Python #{position} is invalid: {exc}")

    def test_profiles_pin_each_runtime_and_the_shared_decision(self) -> None:
        expected_pairs = (
            (
                'hybrid_fixed20_t094_v1/runtime_manifest.json"',
                'EXPECTED_RUNTIME_ID="v4-hybrid-fixed20-p1fix-t094-v1"',
                "EXPECTED_RETRIEVAL_LEAF_COUNT=23250",
            ),
            (
                'hybrid_fixed20_t096_v1/runtime_manifest.json"',
                'EXPECTED_RUNTIME_ID="v4-hybrid-fixed20-structure-t096-v1"',
                "EXPECTED_RETRIEVAL_LEAF_COUNT=23256",
            ),
        )
        for manifest, runtime_id, leaf_count in expected_pairs:
            self.assertIn(manifest, self.script)
            self.assertIn(runtime_id, self.script)
            self.assertIn(leaf_count, self.script)
        self.assertIn('EXPECTED_DECISION_VERSION="t092"', self.script)
        self.assertIn(
            'TECHNICAL_SUFFICIENCY_DECISION_VERSION="${expected_decision_version}"',
            self.script,
        )

    def test_profile_asset_allowlists_are_explicit(self) -> None:
        t094_required = (
            "data/knowledge_base_v4/db/corpus.sqlite",
            "retrieval_preprocessing_t088_v1/retrieval_units_v1.jsonl",
            "runtime_private/hybrid_fixed20_t088_v1/fts.sqlite",
            "runtime_private/hybrid_fixed20_t094_v1/runtime_manifest.json",
            "embedding_artifacts_private/qwen37_text_embedding_1024_t088_v1/manifest.json",
            "embedding_artifacts_private/qwen37_text_embedding_1024_t088_v1/document_embeddings.npy",
            "embedding_artifacts_private/qwen37_text_embedding_1024_t088_v1/row_mapping.jsonl",
            "schemas/v4_governed_concept_families_v1.json",
        )
        t096_required = (
            "snapshots_private/t095_structure_v1/corpus.sqlite",
            "retrieval_preprocessing_t095_v1/retrieval_units_v1.jsonl",
            "runtime_private/hybrid_fixed20_t095_v1/fts.sqlite",
            "runtime_private/hybrid_fixed20_t096_v1/runtime_manifest.json",
            "runtime_private/hybrid_fixed20_t096_v1/private_reference_registry.json",
            "qwen37_text_embedding_1024_t095_v1/document_embeddings.npy",
            "qwen37_text_embedding_1024_t095_v1/row_mapping.jsonl",
            "snapshots_private/t095_structure_v1/structure_nodes.jsonl",
            "snapshots_private/t095_structure_v1/migration_manifest.json",
        )
        for path in (*t094_required, *t096_required):
            self.assertIn(path, self.script)
        self.assertNotIn("qwen37_text_embedding_1024_t027_v1", self.script)

    def test_import_closure_is_recomputed_and_hash_checked_locally_and_remotely(self) -> None:
        self.assertGreaterEqual(
            self.script.count('runtime_sources.get("python_import_closure")'),
            2,
        )
        self.assertGreaterEqual(
            self.script.count('"repository_static_python_import_closure"'),
            2,
        )
        self.assertGreaterEqual(
            self.script.count(
                'runtime_sources.get("gold_or_report_used_for_selection") is not False'
            ),
            2,
        )
        self.assertGreaterEqual(self.script.count('closure.get("file_count") != len(files)'), 2)
        self.assertGreaterEqual(self.script.count('closure.get("bundle_sha256")'), 2)
        self.assertGreaterEqual(self.script.count('closure_body.pop("closure_sha256", None)'), 2)
        for validator in (
            "validate_t094_runtime_import_closure(closure, root)",
            "validate_t096_runtime_import_closure(closure, root)",
        ):
            self.assertGreaterEqual(self.script.count(validator), 2)
        self.assertIn(
            '["git", "ls-files", "--error-unmatch", "--", relative]',
            self.script,
        )
        self.assertIn("Local {runtime_profile} closure hash mismatch", self.script)
        self.assertIn("Remote {runtime_profile} closure hash mismatch", self.script)

    def test_import_closure_excludes_scripts_and_historical_stores(self) -> None:
        self.assertGreaterEqual(
            self.script.count('str(relative).startswith("scripts/")'),
            2,
        )
        for forbidden in (
            "src/mining_qa/v4_retrieval_store_t090.py",
            "src/mining_qa/v4_retrieval_store_t092.py",
        ):
            self.assertGreaterEqual(self.script.count(forbidden), 2)
        self.assertIn("production closure must contain scripts=0", self.script)

    def test_rollback_restores_shared_corpus_before_kb_restart(self) -> None:
        restore = self.script.index('install -m 0600 "${backup}/corpus.sqlite"')
        kb_restart = self.script.index(
            'systemctl restart kuangbiao-kb.service', restore
        )
        self.assertLess(restore, kb_restart)
        self.assertIn('"application": app / "data/app/application.sqlite"', self.script)
        self.assertIn(
            '"candidates": app / "data/knowledge_base_v4/runtime_private/candidates.sqlite"',
            self.script,
        )
        self.assertIn("source_connection.backup(destination_connection)", self.script)

    def test_deeptutor_is_observed_but_never_restarted_or_stopped(self) -> None:
        self.assertIn("systemctl is-active --quiet deeptutor-cloud.service", self.script)
        self.assertIn("http://127.0.0.1:8001/", self.script)
        self.assertNotIn("systemctl restart deeptutor-cloud.service", self.script)
        self.assertNotIn("systemctl stop deeptutor-cloud.service", self.script)

    def test_preflight_and_deploy_require_an_explicit_profile(self) -> None:
        environment = dict(os.environ)
        environment["CLOUD_CONFIG"] = "/definitely/missing/geowiki-cloud-config"
        for arguments in (("preflight",), ("deploy",)):
            result = subprocess.run(
                ["bash", str(DEPLOY_SCRIPT), *arguments],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("preflight t094|t096", result.stderr)
            self.assertNotIn("Missing cloud configuration", result.stderr)

    def test_unconfirmed_t096_stops_before_cloud_configuration(self) -> None:
        environment = dict(os.environ)
        environment["CLOUD_CONFIG"] = "/definitely/missing/geowiki-cloud-config"
        result = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), "deploy", "t096"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("explicit production-cutover confirmation", result.stderr)
        self.assertNotIn("Missing cloud configuration", result.stderr)

    def test_t096_external_approval_gate_precedes_credentials_and_network(self) -> None:
        authorization_gate = self.script.index(
            'if mode == "deploy" and runtime_profile == "t096":'
        )
        cloud_load = self.script.index(
            "# Credentials and network state are needed only after"
        )
        self.assertLess(authorization_gate, cloud_load)
        gated_source = self.script[authorization_gate:cloud_load]
        self.assertIn("validate_t096_deployment_approval", gated_source)
        self.assertIn("runtime_manifest_path=manifest_path", gated_source)
        self.assertIn("T096 deployment approval must not be Git-tracked", gated_source)
        self.assertNotIn("Manifest does not authorize production deployment", self.script)

    def test_t096_confirmation_without_approval_file_stops_before_cloud(self) -> None:
        environment = dict(os.environ)
        environment["CLOUD_CONFIG"] = "/definitely/missing/geowiki-cloud-config"
        result = subprocess.run(
            [
                "bash",
                str(DEPLOY_SCRIPT),
                "deploy",
                "t096",
                "--confirm-t096-production-cutover",
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("runtime-hash-bound deployment approval", result.stderr)
        self.assertNotIn("Missing cloud configuration", result.stderr)

    def test_preflight_exits_before_cloud_configuration_is_loaded(self) -> None:
        preflight_exit = self.script.index('echo "deployment_preflight=passed"')
        cloud_load = self.script.index(
            "# Credentials and network state are needed only after"
        )
        self.assertLess(preflight_exit, cloud_load)

    def test_deploy_requires_a_clean_git_tracked_production_scope(self) -> None:
        preflight_exit = self.script.index('echo "deployment_preflight=passed"')
        clean_gate = self.script.index("DEPLOY_TRACKED_SCOPE=(", preflight_exit)
        cloud_load = self.script.index("load_cloud_config", clean_gate)

        self.assertIn(
            'git -C "${PROJECT_ROOT}" diff --quiet -- "${DEPLOY_TRACKED_SCOPE[@]}"',
            self.script,
        )
        self.assertIn(
            'git -C "${PROJECT_ROOT}" diff --cached --quiet -- "${DEPLOY_TRACKED_SCOPE[@]}"',
            self.script,
        )
        self.assertIn(
            "Deployment requires a clean Git-tracked production scope.",
            self.script,
        )
        self.assertLess(clean_gate, cloud_load)

    def test_example_configuration_selects_local_t096_candidate_pair(self) -> None:
        self.assertIn(
            "V4_RUNTIME_MANIFEST=data/knowledge_base_v4/runtime_private/"
            "hybrid_fixed20_t096_v1/runtime_manifest.json",
            self.env_example,
        )
        self.assertIn("TECHNICAL_SUFFICIENCY_DECISION_VERSION=t092", self.env_example)

    def test_python310_compatibility_hook_is_deployed_with_application_source(self) -> None:
        self.assertTrue(PYTHON_COMPAT.is_file())
        self.assertIn("enum.StrEnum = StrEnum", PYTHON_COMPAT.read_text(encoding="utf-8"))

    def test_public_deployment_documentation_describes_both_profiles_and_gates(self) -> None:
        for marker in (
            "v4-hybrid-fixed20-p1fix-t094-v1",
            "v4-hybrid-fixed20-structure-t096-v1",
            "preflight t094",
            "preflight t096",
            "deploy t094",
            "deploy t096 --confirm-t096-production-cutover",
            "--approval-file",
            "does not read\n`.cloud.env`",
            "TECHNICAL_SUFFICIENCY_DECISION_VERSION=t092",
            "runtime_sources.python_import_closure",
            "zero `scripts/` files",
            "T090 or T092 Store",
            "runtime_manifest_sha256",
            "external approval",
        ):
            self.assertIn(marker, self.deploy_readme)


if __name__ == "__main__":
    unittest.main()
