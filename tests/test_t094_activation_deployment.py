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
CUTOVER_BACKUP = ROOT / "scripts" / "v4_cutover_backup.py"
PRODUCTION_BUNDLE_VERIFIER = ROOT / "scripts" / "verify_production_bundle.py"
DEPLOYMENT_RECORD_VERIFIER = ROOT / "scripts" / "verify_deployment_record.py"
SYSTEMD_UNITS = (
    ROOT / "deploy/systemd/kuangbiao-api.service",
    ROOT / "deploy/systemd/kuangbiao-kb.service",
)


class VersionedV4ActivationDeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        cls.env_example = ENV_EXAMPLE.read_text(encoding="utf-8")
        cls.deploy_readme = DEPLOY_README.read_text(encoding="utf-8")
        cls.cutover_backup = CUTOVER_BACKUP.read_text(encoding="utf-8")
        cls.production_bundle_verifier = PRODUCTION_BUNDLE_VERIFIER.read_text(
            encoding="utf-8"
        )
        cls.deployment_record_verifier = DEPLOYMENT_RECORD_VERIFIER.read_text(
            encoding="utf-8"
        )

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

    def test_rollback_validates_complete_package_before_stop_and_runtime_restore(self) -> None:
        validation = self.script.index("rollback_package_pre_stop_validation=passed")
        stop = self.script.index(
            "systemctl stop kuangbiao-api.service kuangbiao-kb.service",
            validation,
        )
        restore = self.script.index('manifest["runtime_assets"]', stop)
        kb_restart = self.script.index(
            'systemctl restart kuangbiao-kb.service', restore
        )
        self.assertLess(validation, stop)
        self.assertLess(restore, kb_restart)
        self.assertIn('"application": "preserved_live"', self.script)
        self.assertIn(
            '"candidates": "preserved_live"',
            self.script,
        )
        self.assertIn("virtualenv.tar.gz", self.script)
        self.assertIn("runtime-assets", self.script)

    def test_backup_builder_is_self_contained_and_fails_before_service_stop(self) -> None:
        for marker in (
            "validate_live_runtime(",
            "insufficient backup space",
            '"application-code.tar.gz"',
            '"virtualenv.tar.gz"',
            'backup / "runtime-assets"',
            "sqlite_integrity(destination)",
            "verify_backup(app, backup_id)",
            "snapshot_retained_not_restored_automatically",
        ):
            self.assertIn(marker, self.cutover_backup)
        create = self.script.index('python3 - create \\\n')
        stop = self.script.index(
            "systemctl stop kuangbiao-api.service kuangbiao-kb.service",
            create,
        )
        self.assertLess(create, stop)
        self.assertIn(
            "source_connection.backup(destination_connection)",
            self.cutover_backup,
        )
        self.assertIn(
            '"${EXPECTED_PRE_CUTOVER_CORPUS_SHA256}" "kuangbiao"',
            self.script,
        )
        self.assertIn("source_runtime_env_gid", self.cutover_backup)
        self.assertIn(
            "root_owned_kuangbiao_group_readable_0640_atomic_replace",
            self.cutover_backup,
        )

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

    def test_rollback_id_rejects_path_like_values_before_cloud_configuration(self) -> None:
        environment = dict(os.environ)
        environment["CLOUD_CONFIG"] = "/definitely/missing/geowiki-cloud-config"
        result = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), "rollback", "../../etc"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("YYYYMMDDTHHMMSSZ", result.stderr)
        self.assertNotIn("Missing cloud configuration", result.stderr)

    def test_rollback_requires_an_independent_record_hash_before_cloud(self) -> None:
        environment = dict(os.environ)
        environment["CLOUD_CONFIG"] = "/definitely/missing/geowiki-cloud-config"
        result = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), "rollback", "20260809T120000Z"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("independently retained deployment-record SHA-256", result.stderr)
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
        self.assertIn("git_commit=production_identity.git_commit", gated_source)
        self.assertIn("production_bundle_sha256=(", gated_source)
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
        self.assertIn("release-and-runtime-bound deployment approval", result.stderr)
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

    def test_release_identity_and_pending_online_acceptance_are_explicit(self) -> None:
        for marker in (
            "production_bundle_sha256",
            "runtime_import_closure_sha256",
            "corpus_sha256",
            "public_evidence_openapi_1_1=passed",
            "cutover_complete_pending_online_acceptance",
            "geowiki.production-cutover-record.v1",
            'app / "data/deployments"',
        ):
            self.assertIn(marker, self.script)
        self.assertNotIn('echo "deployment_status=complete"', self.script)

    def test_frozen_t094_pre_cutover_identity_is_not_self_reported(self) -> None:
        for marker in (
            "a396b105b9695366a7e23036299190624be6df55f77b45787b71e1fe212d81ee",
            "e4a145a1ad5e92b60b5cec963e2f3818af21f531142404c6bf547b0f3c1bc139",
            "87d103460c9bf885c80d1aedcebceab62110df161a63b8292e7ac3796ece0269",
            "Frozen T094 pre-cutover Manifest identity changed.",
            "frozen_t094_pre_cutover_identity=verified",
        ):
            self.assertIn(marker, self.script)
        for marker in (
            '"${EXPECTED_PRE_CUTOVER_MANIFEST_SHA256}"',
            '"${EXPECTED_PRE_CUTOVER_CLOSURE_SHA256}"',
            '"${EXPECTED_PRE_CUTOVER_CORPUS_SHA256}"',
        ):
            self.assertIn(marker, self.script)

    def test_remote_bundle_is_checked_before_stop_and_again_before_enable(self) -> None:
        precheck = self.script.index('python3 - precheck \\\n')
        stop = self.script.index(
            "systemctl stop kuangbiao-api.service kuangbiao-kb.service",
            precheck,
        )
        seal = self.script.index('python3 - seal \\\n', stop)
        first_full = self.script.index('python3 - full \\\n', seal)
        restart = self.script.index(
            "systemctl restart kuangbiao-kb.service",
            first_full,
        )
        self.assertLess(precheck, stop)
        self.assertLess(seal, first_full)
        self.assertLess(first_full, restart)
        self.assertGreaterEqual(self.script.count('python3 - full \\\n'), 2)
        self.assertIn("unapproved remote production files", self.production_bundle_verifier)
        self.assertIn('"__pycache__" in relative.parts', self.production_bundle_verifier)
        self.assertNotIn("--delete", self.script)
        self.assertIn(
            "inspect_or_seal_virtualenv(app, seal=True)",
            self.production_bundle_verifier,
        )
        self.assertIn(
            "production bytecode cache remains after sealing",
            self.production_bundle_verifier,
        )

    def test_explicit_rollback_is_bound_to_the_original_release_record(self) -> None:
        rollback = self.script.index('if [[ "${MODE}" == "rollback" ]]; then', 1000)
        lock = self.script.index("run_remote_lock_helper acquire", rollback)
        initial_inspection = self.script.index(
            'ROLLBACK_BINDING_JSON="$(inspect_remote_rollback_binding', rollback
        )
        self.assertLess(initial_inspection, lock)
        for marker in (
            "--deployment-record-sha256",
            "scripts/verify_deployment_record.py",
            "ROLLBACK_LOCAL_GIT_COMMIT",
            "ROLLBACK_LOCAL_PRODUCTION_BUNDLE_SHA256",
            '"deployment_record_sha256": sys.argv[2]',
            '"deployment_approval_sha256": sys.argv[3]',
            '"backup_manifest_sha256": sys.argv[4]',
            "rollback_record_post_lock_revalidation=passed",
            "rollback_record_immediate_pre_stop_revalidation=passed",
        ):
            self.assertIn(marker, self.script)
        self.assertIn(
            "deployment record differs from the independent external anchor",
            self.deployment_record_verifier,
        )

    def test_env_activation_restore_and_release_records_are_exclusive_and_atomic(self) -> None:
        for marker in (
            "O_NOFOLLOW",
            "os.O_EXCL",
            "secrets.token_hex(8)",
            "os.replace(temporary, path)",
            "os.replace(temporary, destination)",
            "os.fchown(descriptor, 0, group_gid)",
            "os.fchmod(descriptor, 0o640)",
            "write_exclusive(\n    bundle_path",
            "write_exclusive(\n    record_path",
        ):
            self.assertIn(marker, self.script)
        self.assertNotIn('install -m 0600 "${backup}/runtime.env"', self.script)
        self.assertNotIn('chown kuangbiao:kuangbiao "${app}/.env"', self.script)
        record_section = self.script[
            self.script.index('records = app / "data/deployments"') :
        ]
        self.assertNotIn("record_path.exists()", record_section)
        self.assertNotIn("bundle_path.exists()", record_section)
        self.assertNotIn(".replace(record_path)", record_section)
        self.assertNotIn(".replace(bundle_path)", record_section)

    def test_systemd_and_runtime_permissions_keep_only_data_writable(self) -> None:
        for unit_path in SYSTEMD_UNITS:
            unit = unit_path.read_text(encoding="utf-8")
            self.assertIn("Environment=PYTHONDONTWRITEBYTECODE=1", unit)
            self.assertIn("ProtectSystem=strict", unit)
            self.assertIn("ReadWritePaths=/opt/geowiki/data", unit)
            self.assertIn(
                "ReadOnlyPaths=/opt/geowiki/data/knowledge_base_v4",
                unit,
            )

        api_unit = SYSTEMD_UNITS[0].read_text(encoding="utf-8")
        for fixed_state_path in (
            "Environment=APP_DB_PATH=/opt/geowiki/data/app/application.sqlite",
            "Environment=USAGE_LOG_PATH=/opt/geowiki/data/api_calls.jsonl",
            "Environment=RETRIEVAL_TRACE_PATH=/opt/geowiki/data/app/retrieval_traces.jsonl",
            "Environment=KNOWLEDGE_GAP_TASKS_PATH=/opt/geowiki/data/knowledge_gap_tasks.jsonl",
        ):
            self.assertIn(fixed_state_path, api_unit)
            self.assertGreater(
                api_unit.index(fixed_state_path),
                api_unit.index("EnvironmentFile=/opt/geowiki/.env"),
            )

        kb_unit = SYSTEMD_UNITS[1].read_text(encoding="utf-8")
        fixed_candidate_path = (
            "Environment=V4_CANDIDATE_DB_PATH="
            "/opt/geowiki/data/knowledge_base_v4/runtime_private/candidates.sqlite"
        )
        self.assertIn(fixed_candidate_path, kb_unit)
        self.assertIn(
            "ReadWritePaths=/opt/geowiki/data/knowledge_base_v4/"
            "runtime_private/candidates.sqlite",
            kb_unit,
        )
        self.assertEqual(kb_unit.count("ReadWritePaths="), 2)
        self.assertEqual(api_unit.count("ReadWritePaths="), 1)
        self.assertGreater(
            kb_unit.index(fixed_candidate_path),
            kb_unit.index("EnvironmentFile=/opt/geowiki/.env"),
        )
        self.assertNotIn(
            'chown -R kuangbiao:kuangbiao "${app}/src"',
            self.script,
        )
        self.assertIn(
            'chown -R kuangbiao:kuangbiao "${app}/data/knowledge_base_v4"',
            self.script,
        )

    def test_openapi_gate_binds_the_actual_evidence_route_not_decoy_schemas(self) -> None:
        for marker in (
            'paths.get("/api/evidence")',
            'evidence_path.get("post")',
            '"#/components/schemas/EvidenceRequest"',
            '"#/components/schemas/EvidenceBundleResponse"',
            "KnowledgeSnapshot required is invalid",
            "response required is invalid",
        ):
            self.assertIn(marker, self.script)

    def test_approval_binds_online_suite_and_release_record_keeps_only_digest(self) -> None:
        for marker in (
            "online_acceptance_suite_sha256",
            "approved_case_spec_sha256",
            "production_bundle_manifest",
            "fail_closed_owner_review_no_recursive_delete",
        ):
            self.assertIn(marker, self.script)

    def test_candidate_database_is_integrity_checked_and_count_bound(self) -> None:
        for marker in (
            '"candidate_tables": candidate_table_counts',
            "pre-cutover candidate database is missing",
            "candidate database integrity failed",
            "candidate records disappeared",
            "candidate_table_counts_after_cutover",
            "candidate_table_counts_sha256",
            '"candidates": "preserved_live"',
        ):
            self.assertTrue(
                marker in self.script or marker in self.cutover_backup,
                marker,
            )

    def test_exit_state_machine_rolls_back_once_and_always_cleans_up(self) -> None:
        start = self.script.index("deployment_exit_handler() {")
        trap_end = self.script.index("trap 'exit 129' HUP", start) + len(
            "trap 'exit 129' HUP"
        )
        state_machine = self.script[start:trap_end]

        def run(trigger: str, *, complete: bool = False) -> subprocess.CompletedProcess[str]:
            harness = "\n".join(
                (
                    "set -Eeuo pipefail",
                    "remote_rollback() { echo rollback:$1; }",
                    "run_remote_lock_helper() { echo lock:$1; }",
                    "cleanup() { echo cleanup; }",
                    'DEPLOY_ID="20260809T120000Z"',
                    'BACKUP_CREATED="true"',
                    'BACKUP_MANIFEST_SHA256="cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"',
                    f'DEPLOY_COMPLETE="{str(complete).lower()}"',
                    'ROLLBACK_IN_PROGRESS="false"',
                    'ROLLBACK_FAILED="false"',
                    'DEPLOY_LOCK_ACQUIRED="true"',
                    'DEPLOY_LOCK_AUTHORIZATION_SHA256="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"',
                    'DEPLOY_LOCK_TOKEN="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"',
                    state_machine,
                    trigger,
                )
            )
            return subprocess.run(
                ["bash", "-c", harness],
                check=False,
                capture_output=True,
                text=True,
            )

        for name, trigger, expected_code in (
            ("err", "false", 1),
            ("term", "kill -TERM $$", 143),
            ("explicit_exit", "exit 23", 23),
        ):
            with self.subTest(name=name):
                result = run(trigger)
                self.assertEqual(result.returncode, expected_code)
                self.assertEqual(result.stdout.count("rollback:"), 1)
                self.assertEqual(result.stdout.count("cleanup"), 1)

        completed = run("exit 0", complete=True)
        self.assertEqual(completed.returncode, 0)
        self.assertNotIn("rollback:", completed.stdout)
        self.assertEqual(completed.stdout.count("cleanup"), 1)

    def test_approval_dependency_and_lock_gates_span_the_entire_cutover(self) -> None:
        lock_acquire = self.script.index("run_remote_lock_helper acquire")
        first_remote_health = self.script.index(
            'systemctl is-active --quiet kuangbiao-api.service',
            lock_acquire,
        )
        backup = self.script.index('python3 - create \\\n', first_remote_health)
        pre_stop = self.script.index(
            "revalidate_deployment_approval pre_stop 900",
            backup,
        )
        stop = self.script.index(
            "systemctl stop kuangbiao-api.service kuangbiao-kb.service",
            pre_stop,
        )
        pre_enable = self.script.index(
            "revalidate_deployment_approval pre_enable 300",
            stop,
        )
        restart = self.script.index(
            "systemctl restart kuangbiao-kb.service",
            pre_enable,
        )
        self.assertLess(lock_acquire, first_remote_health)
        self.assertLess(backup, pre_stop)
        self.assertLess(pre_stop, stop)
        self.assertLess(pre_enable, restart)
        self.assertIn("minimum_remaining=timedelta(minutes=30)", self.script)
        self.assertIn("approval_record_sha256=sys.argv[7]", self.script)
        self.assertIn("runtime_dependency_sha256=sys.argv[6]", self.script)
        self.assertIn("rollback_lock_retained=manual_audit_required", self.script)
        self.assertIn("automatic_rollback_status=failed_lock_retained", self.script)

    def test_automatic_and_explicit_rollback_bind_backup_manifest_at_stop(self) -> None:
        self.assertIn('BACKUP_MANIFEST_SHA256="$(awk -F=', self.script)
        self.assertIn(
            '"${ANCHORED_ROLLBACK_BACKUP_MANIFEST_SHA256}"',
            self.script,
        )
        self.assertIn(
            '"${DEPLOY_ID}" "" "" "${BACKUP_MANIFEST_SHA256}"',
            self.script,
        )
        manifest_recheck = self.script.index(
            "rollback_manifest_immediate_pre_stop_revalidation=passed"
        )
        stop = self.script.index(
            "systemctl stop kuangbiao-api.service kuangbiao-kb.service",
            manifest_recheck,
        )
        self.assertLess(manifest_recheck, stop)

    def test_env_archive_and_release_record_use_create_time_backup_anchor(self) -> None:
        for marker in (
            'backup_manifest_sha256="${20}"',
            "backup Manifest differs from its create-time anchor",
            "approved_source_identities",
            '(account.pw_uid, group_gid, "0600")',
            '(0, group_gid, "0640")',
            "root_owned_kuangbiao_group_readable_0640_atomic_replace",
            "backup Manifest differs from its external anchor",
            "rollback_archives_hash_bound_at_extraction=passed",
            "rollback Runtime asset destination is unsafe",
            "release record backup Manifest anchor changed",
            "expected_backup_manifest_sha256 = sys.argv[15]",
        ):
            self.assertIn(marker, self.script)
        self.assertNotIn('tar -xzf "${backup}/application-code.tar.gz"', self.script)
        self.assertNotIn('tar -xzf "${backup}/virtualenv.tar.gz"', self.script)

    def test_online_acceptance_tools_are_git_bound_operational_sources(self) -> None:
        for marker, digest_variable in (
            (
                '"scripts/validate_t096_online_acceptance.py"',
                "LOCAL_ACCEPTANCE_RUNNER_SHA256",
            ),
            (
                '"scripts/export_t096_production_audit.py"',
                "LOCAL_AUDIT_EXPORTER_SHA256",
            ),
        ):
            self.assertGreaterEqual(self.script.count(marker), 2)
            self.assertIn(digest_variable, self.script)

    def test_cutover_never_installs_dependencies_and_has_read_only_inspection(self) -> None:
        self.assertNotRegex(self.script, r"pip[^\n]*install")
        for marker in (
            "inspect-dependencies t096",
            "--confirm-read-only-remote-inspection",
            "dependency_inspection=read_only_complete",
            "verify_remote_runtime_dependencies pre_backup",
            "verify_remote_runtime_dependencies post_seal",
            "verify_remote_runtime_dependencies pre_enable",
            "runtime_dependency_sha256",
        ):
            self.assertIn(marker, self.script)

    def test_dependency_inspection_proves_read_only_preseal_before_digest(self) -> None:
        inspection = self.script.index('if [[ "${MODE}" == "inspect-dependencies" ]]')
        inspection_end = self.script.index("revalidate_deployment_approval()", inspection)
        block = self.script[inspection:inspection_end]
        preseal = block.index("python3 -B - preseal")
        digest = block.index("verify_runtime_dependencies.py")
        self.assertLess(preseal, digest)
        self.assertIn('"${LOCAL_PRODUCTION_BUNDLE_SHA256}"', block)
        self.assertIn('"${LOCAL_PRODUCTION_BUNDLE_B64}"', block)
        self.assertNotIn("python3 - seal", block)

    def test_t096_dependency_inspection_isolated_from_deploy_and_bytecode(self) -> None:
        inspection = self.script.index(
            'if [[ "${MODE}" == "inspect-dependencies" ]]'
        )
        deploy_functions = self.script.index(
            "revalidate_deployment_approval()", inspection
        )
        block = self.script[inspection:deploy_functions]

        # A successful inspection terminates before any approval revalidation,
        # backup, lock, service stop, or deployment branch can be reached.
        self.assertRegex(block, r"exit 0\nfi\n\n\Z")
        for forbidden in (
            "DEPLOY_APPROVAL_FILE",
            "validate_t096_deployment_approval",
            "revalidate_deployment_approval",
            "run_remote_lock_helper",
            "v4_cutover_backup.py",
            "systemctl ",
            "rsync ",
        ):
            self.assertNotIn(forbidden, block)

        # All three Python interpreters executed remotely by this branch must
        # suppress __pycache__ writes: the host interpreter used for the path
        # check, the streamed preseal verifier, and the virtualenv verifier.
        for command in (
            'python3 -B - "${app}" "${expected_requirements_sha256}"',
            '"${SSH[@]}" "${REMOTE}" python3 -B - preseal',
            '"${SSH[@]}" "${REMOTE}" "${CLOUD_APP_DIR}/.venv/bin/python" -I -S -B -',
        ):
            self.assertIn(command, block)
        self.assertNotRegex(block, r"python3\s+-(?:\s|$)")
        self.assertNotRegex(block, r'bin/python"\s+-I\s+-S\s+-(?:\s|$)')

    def test_database_logic_guard_runs_while_public_api_is_stopped(self) -> None:
        stop = self.script.index(
            "systemctl stop kuangbiao-api.service kuangbiao-kb.service"
        )
        stopped_snapshot = self.script.index(
            "snapshot-databases \\\n",
            stop,
        )
        kb_restart = self.script.index(
            "systemctl restart kuangbiao-kb.service",
            stopped_snapshot,
        )
        compare = self.script.index(
            "compare-databases \\\n",
            kb_restart,
        )
        api_restart = self.script.index(
            "systemctl restart kuangbiao-api.service",
            compare,
        )
        self.assertLess(stop, stopped_snapshot)
        self.assertLess(stopped_snapshot, kb_restart)
        self.assertLess(kb_restart, compare)
        self.assertLess(compare, api_restart)
        self.assertIn('"logical_content_whitelist": []', self.script)
        self.assertIn("release record backup Manifest anchor changed", self.script)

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
            "geowiki.t096-deployment-approval.v2",
            "geowiki.git-production-bundle.v2",
            "cutover_complete_pending_online_acceptance",
            "virtual-environment archive",
            "scripts/verify_production_bundle.py",
            "scripts/verify_deployment_record.py",
            "inspect-dependencies t096",
            "runtime_dependency_sha256",
            "global lock",
            "--promote-deployment-record",
            ".accepted.json",
            "--expected-deployment-record-sha256",
            "--expected-accepted-report-sha256",
        ):
            self.assertIn(marker, self.deploy_readme)


if __name__ == "__main__":
    unittest.main()
