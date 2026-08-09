from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import export_t096_production_audit as exporter  # noqa: E402
import validate_t096_online_acceptance as acceptance  # noqa: E402


DEPLOYMENT_ID = "20260809T120000Z"
RUN_ID = "synthetic-run"
CORPUS_BYTES = b"synthetic frozen T096 corpus\n"
CORPUS_SHA256 = hashlib.sha256(CORPUS_BYTES).hexdigest()
CLOSURE_SHA256 = "c" * 64
PRIVATE_SENTINEL = "PRIVATE_QUESTION_QUOTE_API_KEY_SENTINEL"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, payload: object, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )
    path.chmod(mode)


class SyntheticProduction:
    def __init__(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.app = Path(self.temporary.name) / "geowiki"
        self.audit = Path(self.temporary.name) / "audit"
        self.audit.mkdir(mode=0o700)
        self._create_application()
        exporter.SCRIPT_PATH = self.exporter_path
        exporter.T096_CORPUS_SHA256 = CORPUS_SHA256
        exporter.T096_RUNTIME_IMPORT_CLOSURE_SHA256 = CLOSURE_SHA256
        exporter.T096_RUNTIME_MANIFEST_SHA256 = self.manifest_sha256
        self.release = {
            "git_commit": "1" * 40,
            "runtime_id": exporter.T096_RUNTIME_ID,
            "runtime_manifest_sha256": self.manifest_sha256,
            "corpus_sha256": CORPUS_SHA256,
            "runtime_import_closure_sha256": CLOSURE_SHA256,
            "evidence_contract_version": exporter.EVIDENCE_CONTRACT_VERSION,
        }
        self._create_deployment_record()
        self.window_path = self.audit / "window.json"
        self.pending_path = self.audit / "pending.json"
        self.usage_export_path = self.audit / "usage.json"
        self.retrieval_export_path = self.audit / "retrieval.json"
        self.state_export_path = self.audit / "state.json"
        self.trace_audit_path = self.audit / "trace.json"
        self.window_sha256: str | None = None
        self.pending_sha256: str | None = None

    def close(self) -> None:
        self.temporary.cleanup()

    @property
    def exporter_path(self) -> Path:
        return self.app / exporter.EXPORTER_RELATIVE

    @property
    def usage_log(self) -> Path:
        return self.app / exporter.USAGE_LOG_RELATIVE

    @property
    def retrieval_log(self) -> Path:
        return self.app / exporter.RETRIEVAL_LOG_RELATIVE

    @property
    def candidate_db(self) -> Path:
        return self.app / exporter.CANDIDATE_DB_RELATIVE

    @property
    def application_db(self) -> Path:
        return self.app / exporter.APPLICATION_DB_RELATIVE

    @property
    def corpus_path(self) -> Path:
        return self.app / "data/knowledge_base_v4/db/corpus.sqlite"

    @property
    def formal_asset_path(self) -> Path:
        return self.app / "data/knowledge_base_v4/runtime_private/synthetic-fts.sqlite"

    @property
    def record_path(self) -> Path:
        return self.app / f"data/deployments/{DEPLOYMENT_ID}.json"

    @property
    def bundle_path(self) -> Path:
        return self.app / (
            f"data/deployments/{DEPLOYMENT_ID}.production_bundle.json"
        )

    def _create_application(self) -> None:
        (self.app / "scripts").mkdir(parents=True)
        shutil.copyfile(ROOT / exporter.EXPORTER_RELATIVE, self.exporter_path)
        self.exporter_path.chmod(0o644)

        self.corpus_path.parent.mkdir(parents=True)
        self.corpus_path.write_bytes(CORPUS_BYTES)
        self.corpus_path.chmod(0o600)
        self.formal_asset_path.parent.mkdir(parents=True, exist_ok=True)
        self.formal_asset_path.write_bytes(b"synthetic immutable FTS asset\n")
        self.formal_asset_path.chmod(0o600)
        formal_asset_sha256 = sha256_file(self.formal_asset_path)

        manifest_path = self.app / exporter.RUNTIME_MANIFEST_RELATIVE
        manifest = {
            "runtime_id": exporter.T096_RUNTIME_ID,
            "runtime_sources": {
                "python_import_closure": {"closure_sha256": CLOSURE_SHA256}
            },
            "artifacts": {
                "corpus": {
                    "path": self.corpus_path.relative_to(self.app).as_posix(),
                    "sha256": CORPUS_SHA256,
                },
                "fts": {
                    "path": self.formal_asset_path.relative_to(self.app).as_posix(),
                    "sha256": formal_asset_sha256,
                },
            },
        }
        write_json(manifest_path, manifest, mode=0o600)
        self.manifest_sha256 = sha256_file(manifest_path)

        self.candidate_db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.candidate_db) as connection:
            connection.execute(
                "create table candidates (candidate_id text primary key, status text)"
            )
            connection.execute(
                "insert into candidates values ('candidate-synthetic', 'pending')"
            )
        self.candidate_db.chmod(0o600)

        self.application_db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.application_db) as connection:
            connection.execute(
                """
                create table qa_requests (
                    request_id text primary key,
                    status text not null,
                    quota_consumed integer not null,
                    quota_units integer not null,
                    quota_consumed_units integer not null,
                    request_mode text not null,
                    created_at text not null,
                    finished_at text
                )
                """
            )
        self.application_db.chmod(0o600)

        self.usage_log.write_text(
            json.dumps(
                {
                    "timestamp": "2026-08-09T00:00:00+00:00",
                    "request_id": "req_before_window",
                    "trace_id": "trace_before_window",
                },
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        self.usage_log.chmod(0o600)
        self.retrieval_log.write_text(
            json.dumps(
                {
                    "timestamp": "2026-08-09T00:00:00+00:00",
                    "request_id": "req_before_window",
                    "trace_id": "trace_before_window",
                },
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        self.retrieval_log.chmod(0o600)
        enrichment = self.app / exporter.ENRICHMENT_LOG_RELATIVE
        enrichment.write_bytes(b"")
        enrichment.chmod(0o600)

    def _create_deployment_record(self) -> None:
        records = self.app / "data/deployments"
        records.mkdir(parents=True, exist_ok=True)
        records.chmod(0o700)
        exporter_digest = sha256_file(self.exporter_path)
        self.bundle = {
            "schema_version": exporter.PRODUCTION_BUNDLE_SCHEMA,
            "files": [
                {
                    "path": exporter.EXPORTER_RELATIVE.as_posix(),
                    "sha256": exporter_digest,
                    "git_mode": "100644",
                }
            ],
        }
        write_json(self.bundle_path, self.bundle)
        self.record = {
            "schema_version": exporter.DEPLOYMENT_RECORD_SCHEMA,
            "deployment_id": DEPLOYMENT_ID,
            "backup_id": DEPLOYMENT_ID,
            "created_at": "2026-08-09T00:00:00+00:00",
            "status": "cutover_complete_pending_online_acceptance",
            "git_commit": self.release["git_commit"],
            "runtime_id": self.release["runtime_id"],
            "runtime_manifest_sha256": self.release[
                "runtime_manifest_sha256"
            ],
            "corpus_sha256": self.release["corpus_sha256"],
            "runtime_import_closure_sha256": self.release[
                "runtime_import_closure_sha256"
            ],
            "runtime_dependency_sha256": "9" * 64,
            "backup_manifest_sha256": "a" * 64,
            "pre_cutover_runtime_id": "synthetic-old-runtime",
            "pre_cutover_runtime_manifest_sha256": "b" * 64,
            "deployment_approval_sha256": "d" * 64,
            "production_bundle_sha256": exporter.canonical_sha256(self.bundle),
            "production_bundle_manifest": {
                "path": self.bundle_path.relative_to(self.app).as_posix(),
                "sha256": sha256_file(self.bundle_path),
                "extra_file_policy": "fail_closed_owner_review_no_recursive_delete",
            },
            "online_acceptance": {
                "status": "pending",
                "runner": "separately_authorized_private_fixture",
                "completed_at": None,
                "approved_case_spec_sha256": "2" * 64,
            },
            "database_policy": {},
        }
        write_json(self.record_path, self.record)
        self.record_sha256 = sha256_file(self.record_path)

    @staticmethod
    def case_pairs() -> list[dict[str, object]]:
        return [
            {
                "case_id": "ready",
                "status": "ready",
                "request_id": "req_ready",
                "trace_id": "trace_ready",
                "quota_delta": 1,
                "expected_knowledge_access": True,
            },
            {
                "case_id": "absent-document",
                "status": "insufficient_evidence",
                "request_id": "req_absent",
                "trace_id": "trace_absent",
                "quota_delta": 1,
                "expected_knowledge_access": True,
            },
            {
                "case_id": "out-of-scope",
                "status": "out_of_scope",
                "request_id": "req_out",
                "trace_id": "trace_out",
                "quota_delta": 0,
                "expected_knowledge_access": False,
            },
            {
                "case_id": "clarification",
                "status": "clarification_required",
                "request_id": "req_clarify",
                "trace_id": "trace_clarify",
                "quota_delta": 0,
                "expected_knowledge_access": False,
            },
        ]

    def begin(self, *, expected_record_sha256: str | None = None) -> None:
        _window, self.window_sha256 = exporter.begin_window(
            app=self.app,
            deployment_id=DEPLOYMENT_ID,
            run_id=RUN_ID,
            expected_deployment_record_sha256=(
                expected_record_sha256 or self.record_sha256
            ),
            window_path=self.window_path,
        )

    def _pending_case(self, pair: dict[str, object], index: int) -> dict[str, object]:
        quota_used = min(index + 1, 2)
        return {
            **pair,
            "source_count": 1 if pair["status"] == "ready" else 0,
            "auditable_source_count": 1 if pair["status"] == "ready" else 0,
            "required_reference_count": 1 if pair["status"] == "ready" else 0,
            "reason_codes": (
                ["snapshot_document_absent"]
                if pair["status"] == "insufficient_evidence"
                else []
            ),
            "quota_used": quota_used,
            "quota_remaining": 100 - quota_used,
            "request_payload_sha256": hashlib.sha256(
                f"payload-{pair['case_id']}".encode("utf-8")
            ).hexdigest(),
            "response_body_sha256": hashlib.sha256(
                f"response-{pair['case_id']}".encode("utf-8")
            ).hexdigest(),
        }

    def write_pending(self, pairs: list[dict[str, object]] | None = None) -> list[dict]:
        selected = pairs or self.case_pairs()
        cases = [self._pending_case(pair, index) for index, pair in enumerate(selected)]
        pending = {
            "schema_version": exporter.PENDING_REPORT_SCHEMA,
            "status": "pending_internal_trace_audit",
            "accepted": False,
            "network_used": True,
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "run_id": RUN_ID,
            "base_url_sha256": "3" * 64,
            "case_spec_sha256": "4" * 64,
            "case_count": len(cases),
            "approval_sha256": "5" * 64,
            "release": dict(self.release),
            "openapi": {"sha256": "6" * 64, "checks": {}},
            "schema_probe_response_sha256": ["7" * 64, "8" * 64],
            "private_knowledge_route_status": 404,
            "trace_audit_status": "pending",
            "trace_audit_sha256": None,
            "trace_audit_gaps": list(acceptance.TRACE_AUDIT_GAPS),
            "quota_delta": sum(int(pair["quota_delta"]) for pair in selected),
            "cases": cases,
        }
        write_json(self.pending_path, pending)
        self.pending_sha256 = sha256_file(self.pending_path)
        return cases

    def append_records(
        self,
        pairs: list[dict[str, object]] | None = None,
        *,
        duplicate_usage: bool = False,
        cross_bind_usage: bool = False,
        quota_mismatch: bool = False,
    ) -> None:
        selected = pairs or self.case_pairs()
        timestamp = datetime.now(timezone.utc).isoformat()
        usage_records: list[dict[str, object]] = []
        retrieval_records: list[dict[str, object]] = []
        for index, pair in enumerate(selected):
            trace_id = str(pair["trace_id"])
            if cross_bind_usage and index == 0 and len(selected) > 1:
                trace_id = str(selected[1]["trace_id"])
            usage_records.append(
                {
                    "timestamp": timestamp,
                    "endpoint": "/api/evidence",
                    "method": "POST",
                    "request_id": pair["request_id"],
                    "trace_id": trace_id,
                    "status": pair["status"],
                    "quota_consumed": bool(pair["quota_delta"]),
                    "quota_consumed_units": pair["quota_delta"],
                    "question": PRIVATE_SENTINEL,
                    "api_key": PRIVATE_SENTINEL,
                }
            )
            if pair["status"] == "ready":
                rounds: list[dict[str, object]] = [
                    {
                        "candidate_sources": [
                            {"quote": PRIVATE_SENTINEL, "document_id": "private"}
                        ]
                    }
                ]
                authority = None
            elif pair["status"] == "insufficient_evidence":
                rounds = []
                authority = {
                    "anchor": {
                        "mode": "strict_authority",
                        "standard_numbers": ["SYN/T 9999-2099"],
                    }
                }
            else:
                rounds = []
                authority = None
            retrieval_records.append(
                {
                    "timestamp": timestamp,
                    "request_id": pair["request_id"],
                    "trace_id": pair["trace_id"],
                    "status": pair["status"],
                    "question": PRIVATE_SENTINEL,
                    "knowledge_rounds": rounds,
                    "knowledge_errors": [],
                    "authority_anchor": authority,
                    "retrieval": {"query_count": len(rounds)},
                }
            )

        if duplicate_usage:
            usage_records.append(dict(usage_records[0]))
        with self.usage_log.open("a", encoding="utf-8") as stream:
            for item in usage_records:
                stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
        with self.retrieval_log.open("a", encoding="utf-8") as stream:
            for item in retrieval_records:
                stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")

        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.application_db) as connection:
            for pair in selected:
                if int(pair["quota_delta"]) == 0:
                    continue
                status_value = (
                    "answered" if pair["status"] == "ready" else "insufficient_evidence"
                )
                units = 0 if quota_mismatch and pair is selected[0] else 1
                connection.execute(
                    "insert into qa_requests values (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pair["request_id"],
                        status_value,
                        units,
                        1,
                        units,
                        "basic",
                        now,
                        now,
                    ),
                )

    def finish(
        self,
        *,
        expected_window_sha256: str | None = None,
        expected_pending_sha256: str | None = None,
    ) -> dict[str, str]:
        assert self.window_sha256 is not None
        assert self.pending_sha256 is not None
        return exporter.finish_window(
            app=self.app,
            window_path=self.window_path,
            expected_window_sha256=(expected_window_sha256 or self.window_sha256),
            pending_path=self.pending_path,
            expected_pending_sha256=(
                expected_pending_sha256 or self.pending_sha256
            ),
            usage_export_path=self.usage_export_path,
            retrieval_export_path=self.retrieval_export_path,
            state_export_path=self.state_export_path,
            trace_audit_path=self.trace_audit_path,
        )

    def prepare_success(self) -> list[dict]:
        self.begin()
        self.append_records()
        cases = self.write_pending()
        return cases


class T096ProductionAuditExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_constants = {
            "SCRIPT_PATH": exporter.SCRIPT_PATH,
            "T096_CORPUS_SHA256": exporter.T096_CORPUS_SHA256,
            "T096_RUNTIME_IMPORT_CLOSURE_SHA256": (
                exporter.T096_RUNTIME_IMPORT_CLOSURE_SHA256
            ),
            "T096_RUNTIME_MANIFEST_SHA256": exporter.T096_RUNTIME_MANIFEST_SHA256,
        }
        self.fixture = SyntheticProduction()

    def tearDown(self) -> None:
        self.fixture.close()
        for key, value in self.original_constants.items():
            setattr(exporter, key, value)

    def test_begin_finish_exports_are_accepted_and_deidentified(self) -> None:
        cases = self.fixture.prepare_success()
        digests = self.fixture.finish()
        self.assertEqual(
            set(digests),
            {
                "usage_export_sha256",
                "retrieval_export_sha256",
                "state_export_sha256",
                "trace_audit_sha256",
            },
        )
        for path in (
            self.fixture.window_path,
            self.fixture.usage_export_path,
            self.fixture.retrieval_export_path,
            self.fixture.state_export_path,
            self.fixture.trace_audit_path,
        ):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.stat().st_nlink, 1)

        status_value, trace_digest, gaps = acceptance.validate_trace_audit(
            self.fixture.trace_audit_path,
            cases,
            run_id=RUN_ID,
            release=self.fixture.release,
            pending_report_sha256=str(self.fixture.pending_sha256),
        )
        self.assertEqual(status_value, "verified")
        self.assertEqual(trace_digest, digests["trace_audit_sha256"])
        self.assertEqual(gaps, [])
        window_text = self.fixture.window_path.read_text(encoding="utf-8")
        self.assertNotIn("app_root", window_text)
        self.assertNotIn(str(self.fixture.app), window_text)
        for path in (
            self.fixture.usage_export_path,
            self.fixture.retrieval_export_path,
            self.fixture.state_export_path,
            self.fixture.trace_audit_path,
        ):
            self.assertNotIn(PRIVATE_SENTINEL, path.read_text(encoding="utf-8"))

    def test_window_unknown_fields_fail_closed_even_with_a_rehashed_body(self) -> None:
        self.fixture.begin()
        window = json.loads(self.fixture.window_path.read_text(encoding="utf-8"))
        window["unexpected"] = True
        body = dict(window)
        body.pop("content_sha256")
        window["content_sha256"] = exporter.canonical_sha256(body)
        write_json(self.fixture.window_path, window)
        self.fixture.window_sha256 = sha256_file(self.fixture.window_path)
        self.fixture.append_records()
        self.fixture.write_pending()

        with self.assertRaisesRegex(exporter.AuditExportError, "field set changed"):
            self.fixture.finish()
        self.assertFalse(self.fixture.usage_export_path.exists())

    def test_external_sha_anchors_fail_before_output(self) -> None:
        with self.assertRaises(exporter.AuditExportError):
            self.fixture.begin(expected_record_sha256="0" * 64)
        self.assertFalse(self.fixture.window_path.exists())

        self.fixture.prepare_success()
        for field in ("window", "pending"):
            with self.subTest(field=field):
                kwargs = {
                    "expected_window_sha256": "0" * 64
                    if field == "window"
                    else None,
                    "expected_pending_sha256": "0" * 64
                    if field == "pending"
                    else None,
                }
                with self.assertRaises(exporter.AuditExportError):
                    self.fixture.finish(**kwargs)
                self.assertFalse(self.fixture.usage_export_path.exists())

    def test_pending_completion_must_be_inside_the_audit_window(self) -> None:
        self.fixture.begin()
        self.fixture.append_records()
        self.fixture.write_pending()
        pending = json.loads(self.fixture.pending_path.read_text(encoding="utf-8"))
        pending["executed_at"] = "2026-08-09T00:00:00+00:00"
        write_json(self.fixture.pending_path, pending)
        self.fixture.pending_sha256 = sha256_file(self.fixture.pending_path)
        with self.assertRaisesRegex(exporter.AuditExportError, "outside the audit window"):
            self.fixture.finish()
        self.assertFalse(self.fixture.usage_export_path.exists())

    def test_deployment_and_bundle_unknown_fields_fail_closed(self) -> None:
        for target in ("record", "bundle"):
            with self.subTest(target=target):
                fixture = SyntheticProduction()
                try:
                    if target == "record":
                        fixture.record["unexpected"] = True
                        write_json(fixture.record_path, fixture.record)
                    else:
                        fixture.bundle["unexpected"] = True
                        write_json(fixture.bundle_path, fixture.bundle)
                        fixture.record["production_bundle_sha256"] = (
                            exporter.canonical_sha256(fixture.bundle)
                        )
                        fixture.record["production_bundle_manifest"]["sha256"] = (
                            sha256_file(fixture.bundle_path)
                        )
                        write_json(fixture.record_path, fixture.record)
                    fixture.record_sha256 = sha256_file(fixture.record_path)
                    with self.assertRaises(exporter.AuditExportError):
                        fixture.begin()
                    self.assertFalse(fixture.window_path.exists())
                finally:
                    fixture.close()

    def test_window_excludes_old_records_and_rejects_missing_records(self) -> None:
        pairs = self.fixture.case_pairs()
        old_timestamp = "2026-08-09T00:00:00+00:00"
        for log in (self.fixture.usage_log, self.fixture.retrieval_log):
            with log.open("a", encoding="utf-8") as stream:
                for pair in pairs:
                    stream.write(
                        json.dumps(
                            {
                                "timestamp": old_timestamp,
                                "endpoint": "/api/evidence",
                                "method": "POST",
                                "request_id": pair["request_id"],
                                "trace_id": pair["trace_id"],
                                "status": pair["status"],
                                "quota_consumed": bool(pair["quota_delta"]),
                                "quota_consumed_units": pair["quota_delta"],
                            },
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
        self.fixture.begin()
        self.fixture.write_pending()
        with self.assertRaisesRegex(exporter.AuditExportError, "missing"):
            self.fixture.finish()

    def test_duplicate_and_cross_bound_log_records_fail_closed(self) -> None:
        for mode in ("duplicate", "cross-bind"):
            with self.subTest(mode=mode):
                fixture = SyntheticProduction()
                try:
                    fixture.begin()
                    fixture.append_records(
                        duplicate_usage=mode == "duplicate",
                        cross_bind_usage=mode == "cross-bind",
                    )
                    fixture.write_pending()
                    with self.assertRaises(exporter.AuditExportError):
                        fixture.finish()
                    self.assertFalse(fixture.usage_export_path.exists())
                finally:
                    fixture.close()

    def test_quota_ledger_mismatch_fails_closed(self) -> None:
        self.fixture.begin()
        self.fixture.append_records(quota_mismatch=True)
        self.fixture.write_pending()
        with self.assertRaisesRegex(exporter.AuditExportError, "quota ledger"):
            self.fixture.finish()

    def test_candidate_enrichment_and_corpus_changes_fail_closed(self) -> None:
        for changed in ("candidate", "enrichment", "corpus", "formal-asset"):
            with self.subTest(changed=changed):
                fixture = SyntheticProduction()
                try:
                    fixture.prepare_success()
                    if changed == "candidate":
                        with sqlite3.connect(fixture.candidate_db) as connection:
                            connection.execute(
                                "insert into candidates values ('changed', 'pending')"
                            )
                    elif changed == "enrichment":
                        with (fixture.app / exporter.ENRICHMENT_LOG_RELATIVE).open(
                            "ab"
                        ) as stream:
                            stream.write(b'{"task":"changed"}\n')
                    else:
                        target = (
                            fixture.formal_asset_path
                            if changed == "formal-asset"
                            else fixture.corpus_path
                        )
                        target.write_bytes(b"changed formal asset\n")
                    with self.assertRaises(exporter.AuditExportError):
                        fixture.finish()
                    self.assertFalse(fixture.usage_export_path.exists())
                finally:
                    fixture.close()

    def test_log_truncation_replacement_and_prefix_tampering_fail_closed(self) -> None:
        for changed in ("truncate", "replace", "prefix"):
            with self.subTest(changed=changed):
                fixture = SyntheticProduction()
                try:
                    fixture.prepare_success()
                    if changed == "truncate":
                        fixture.usage_log.write_bytes(b"")
                    elif changed == "replace":
                        replacement = fixture.usage_log.with_suffix(".replacement")
                        replacement.write_bytes(fixture.usage_log.read_bytes())
                        replacement.chmod(0o600)
                        replacement.replace(fixture.usage_log)
                    else:
                        raw = bytearray(fixture.usage_log.read_bytes())
                        raw[0] ^= 1
                        fixture.usage_log.write_bytes(raw)
                    with self.assertRaises(exporter.AuditExportError):
                        fixture.finish()
                    self.assertFalse(fixture.usage_export_path.exists())
                finally:
                    fixture.close()

    def test_symlink_hardlink_permissions_and_no_replace_are_rejected(self) -> None:
        fixture = self.fixture
        fixture.record_path.chmod(0o640)
        with self.assertRaises(exporter.AuditExportError):
            fixture.begin()
        fixture.record_path.chmod(0o600)

        hardlink = fixture.record_path.with_name("record-hardlink.json")
        os.link(fixture.record_path, hardlink)
        try:
            with self.assertRaises(exporter.AuditExportError):
                fixture.begin()
        finally:
            hardlink.unlink()

        fixture.begin()
        fixture.append_records()
        fixture.write_pending()
        fixture.usage_export_path.write_text("occupied\n", encoding="utf-8")
        fixture.usage_export_path.chmod(0o600)
        with self.assertRaisesRegex(exporter.AuditExportError, "already exists"):
            fixture.finish()
        self.assertEqual(
            fixture.usage_export_path.read_text(encoding="utf-8"), "occupied\n"
        )
        self.assertFalse(fixture.retrieval_export_path.exists())


if __name__ == "__main__":
    unittest.main()
