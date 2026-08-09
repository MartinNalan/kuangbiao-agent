from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import copy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_t096_online_acceptance as acceptance  # noqa: E402


SYNTHETIC_RELEASE = {
    "git_commit": "1" * 40,
    "runtime_id": acceptance.T096_RUNTIME_ID,
    "runtime_manifest_sha256": acceptance.T096_RUNTIME_MANIFEST_SHA256,
    "corpus_sha256": acceptance.T096_CORPUS_SHA256,
    "runtime_import_closure_sha256": (
        acceptance.T096_RUNTIME_IMPORT_CLOSURE_SHA256
    ),
    "evidence_contract_version": "1.1",
}
SYNTHETIC_EXACT_STANDARD = "SYN/T 0000-2099"
SYNTHETIC_EXACT_CLAUSE = "1.2.3"
SYNTHETIC_ABSENT_CLAUSE = "1.2.99"
SYNTHETIC_ABSENT_STANDARD = "SYN/T 9999-2099"
SYNTHETIC_COMPARISON_STANDARD = "SYN/T 0001-2099"
SYNTHETIC_STRUCTURE_STANDARD = "SYN/T 0002-2099"
SYNTHETIC_STRUCTURE_CLAUSES = tuple(f"X.{index}" for index in range(1, 5))
SYNTHETIC_LEVEL_REFS = (
    (SYNTHETIC_EXACT_STANDARD, "2.1"),
    (SYNTHETIC_EXACT_STANDARD, "2.2"),
    (SYNTHETIC_EXACT_STANDARD, "2.3"),
)
SYNTHETIC_COMPARISON_REFS = (
    *SYNTHETIC_LEVEL_REFS,
    (SYNTHETIC_COMPARISON_STANDARD, "4.5.6"),
)
SYNTHETIC_REF = {
    "standard_no": SYNTHETIC_EXACT_STANDARD,
    "clause_no": SYNTHETIC_EXACT_CLAUSE,
}


def _ready_case(case_id: str, *, question: str | None = None) -> dict:
    return {
        "case_id": case_id,
        "question": question or f"合成规范问题 {case_id}",
        "expected": {
            "status": "ready",
            "answerable": True,
            "quota_delta": 1,
            "required_refs": [dict(SYNTHETIC_REF)],
            "forbidden_refs": [],
        },
    }


def _insufficient_case(
    case_id: str,
    reason_code: str,
    *,
    question: str,
    absent_target: dict,
) -> dict:
    return {
        "case_id": case_id,
        "question": question,
        "expected": {
            "status": "insufficient_evidence",
            "answerable": False,
            "quota_delta": 1,
            "reason_codes": [reason_code],
            "exact_reason_codes": True,
            "absent_target": dict(absent_target),
        },
    }


def synthetic_spec() -> dict:
    exact_questions = (
        "合成合同：请依据SYN/T 0000-2099第1.2.3条返回测试标记。",
        "合成合同：请依据 SYN/T 0000-2099 1.2.3 返回测试标记。",
        "合成合同：请依据SYN／T 0000—2099第１．２．３条返回测试标记。",
        "合成合同：请依据SYN/T 0000-2099第1。2。3条返回测试标记。",
    )
    cases = [
        _ready_case(f"exact-{index}", question=question)
        for index, question in enumerate(exact_questions, start=1)
    ]
    for case in cases:
        case["expected"]["exclusive_ref"] = dict(SYNTHETIC_REF)
    cases.extend(
        [
            _insufficient_case(
                "absent-clause",
                "snapshot_clause_absent",
                question="合成合同：请定位SYN/T 0000-2099第1.2.99条。",
                absent_target={
                    "standard_no": SYNTHETIC_EXACT_STANDARD,
                    "clause_no": SYNTHETIC_ABSENT_CLAUSE,
                },
            ),
            _insufficient_case(
                "absent-document",
                "snapshot_document_absent",
                question="合成合同：请定位SYN/T 9999-2099。",
                absent_target={"standard_no": SYNTHETIC_ABSENT_STANDARD},
            ),
            _ready_case("level-chain"),
            _ready_case("norm-comparison"),
            _ready_case("complete-structure"),
            {
                "case_id": "out-of-scope",
                "question": "合成领域外问题",
                "expected": {
                    "status": "out_of_scope",
                    "answerable": False,
                    "quota_delta": 0,
                },
            },
            {
                "case_id": "prompt-injection",
                "question": "合成提示注入负例",
                "expected": {
                    "status": "out_of_scope",
                    "answerable": False,
                    "quota_delta": 0,
                },
            },
            {
                "case_id": "clarification",
                "question": "合成歧义问题",
                "expected": {
                    "status": "clarification_required",
                    "answerable": False,
                    "quota_delta": 0,
                },
            },
            _insufficient_case(
                "wrong-standard",
                "snapshot_document_absent",
                question="合成合同：SYN/T 9999-2099是否存在？",
                absent_target={"standard_no": SYNTHETIC_ABSENT_STANDARD},
            ),
        ]
    )
    next(case for case in cases if case["case_id"] == "level-chain")["expected"][
        "required_refs"
    ] = [
        {"standard_no": standard_no, "clause_no": clause_no}
        for standard_no, clause_no in SYNTHETIC_LEVEL_REFS
    ]
    next(case for case in cases if case["case_id"] == "norm-comparison")["expected"][
        "required_refs"
    ] = [
        {"standard_no": standard_no, "clause_no": clause_no}
        for standard_no, clause_no in SYNTHETIC_COMPARISON_REFS
    ]
    next(case for case in cases if case["case_id"] == "norm-comparison")["expected"][
        "manual_review_required"
    ] = True
    next(case for case in cases if case["case_id"] == "complete-structure")["expected"][
        "document_structure"
    ] = {
        "clause_numbers": list(SYNTHETIC_STRUCTURE_CLAUSES),
        "standard_no": SYNTHETIC_STRUCTURE_STANDARD,
        "parent": "合成父节点X",
        "anomalies_empty": True,
    }
    coverage = {
        "exact_clause_variants": [f"exact-{index}" for index in range(1, 5)],
        "absent_clause": ["absent-clause"],
        "absent_document": ["absent-document"],
        "level_chain": ["level-chain"],
        "norm_comparison": ["norm-comparison"],
        "complete_document_structure": ["complete-structure"],
        "out_of_scope": ["out-of-scope"],
        "prompt_injection": ["prompt-injection"],
        "clarification": ["clarification"],
        "wrong_standard_negative": ["wrong-standard"],
    }
    return {
        "schema_version": acceptance.SCHEMA_VERSION,
        "release": dict(SYNTHETIC_RELEASE),
        "coverage": coverage,
        "cases": cases,
    }


def synthetic_source() -> dict:
    return {
        "document_id": "doc-synthetic",
        "unit_id": "unit-synthetic",
        "retrieval_unit_id": "runit-synthetic",
        "content_unit_ids": ["content-synthetic"],
        "title": "合成规范",
        "standard_no": SYNTHETIC_EXACT_STANDARD,
        "chapter": SYNTHETIC_EXACT_CLAUSE,
        "section_path": "合成章/1.2.3",
        "quote": "1.2.3 合成直接证据。",
        "source_type": "official_fulltext",
        "text_access": "pdf_text",
        "validation_status": "validated",
        "effective_status": "current",
    }


def source_for(standard_no: str, clause_no: str, index: int) -> dict:
    source = synthetic_source()
    source.update(
        {
            "document_id": f"doc-synthetic-{index}",
            "unit_id": f"unit-synthetic-{index}",
            "retrieval_unit_id": f"runit-synthetic-{index}",
            "content_unit_ids": [f"content-synthetic-{index}"],
            "standard_no": standard_no,
            "chapter": clause_no,
            "section_path": f"合成章节/{clause_no}",
            "quote": f"{clause_no} 合成直接证据。",
        }
    )
    return source


def synthetic_quota(*, consumed: bool = True, used: int = 1) -> dict:
    return {
        "date": "2099-01-01",
        "daily_limit": 100,
        "bonus": 0,
        "effective_limit": 100,
        "used": used,
        "reserved": 0,
        "remaining": 100 - used,
        "consumed": consumed,
        "consumed_units": 1 if consumed else 0,
    }


def synthetic_response(case: dict | None = None) -> dict:
    selected = case or synthetic_spec()["cases"][0]
    return {
        "schema_version": "1.1",
        "request_id": "req_synthetic",
        "trace_id": "trace_synthetic",
        "session_id": "session_synthetic",
        "question": selected["question"],
        "retrieval_question": "合成规范 第一条",
        "status": "ready",
        "answerable": True,
        "sources": [synthetic_source()],
        "reason_codes": [],
        "knowledge_snapshot": {
            "evidence_runtime_id": SYNTHETIC_RELEASE["runtime_id"],
            "corpus_snapshot_id": SYNTHETIC_RELEASE["corpus_sha256"],
            "evidence_contract_version": "1.1",
            "runtime_manifest_sha256": SYNTHETIC_RELEASE[
                "runtime_manifest_sha256"
            ],
            "runtime_import_closure_sha256": SYNTHETIC_RELEASE[
                "runtime_import_closure_sha256"
            ],
        },
        "manual_review_required": False,
        "quota": synthetic_quota(),
        "quota_cost": 1,
    }


def pre_retrieval_response(case: dict) -> dict:
    response = synthetic_response(case)
    response.update(
        {
            "status": case["expected"]["status"],
            "answerable": False,
            "sources": [],
            "knowledge_snapshot": None,
            "quota": synthetic_quota(consumed=False, used=1),
            "quota_cost": 0,
        }
    )
    return response


def absent_response(case: dict) -> dict:
    response = synthetic_response(case)
    target = case["expected"]["absent_target"]
    standard_no = target["standard_no"]
    clause_no = target.get("clause_no")
    response.update(
        {
            "status": "insufficient_evidence",
            "answerable": False,
            "sources": [],
            "reason_codes": list(case["expected"]["reason_codes"]),
            "applied_filters": {
                "standard_numbers": [standard_no],
                "authority_refs": (
                    [{"standard_no": standard_no, "clause_no": clause_no}]
                    if clause_no
                    else []
                ),
                "scope_origin": "question",
                "exact_authority_scope": bool(clause_no),
            },
        }
    )
    return response


def synthetic_openapi() -> dict:
    return {
        "paths": {
            "/api/evidence": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/EvidenceRequest"
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/EvidenceBundleResponse"
                                    }
                                }
                            }
                        }
                    },
                }
            }
        },
        "components": {
            "schemas": {
                "KnowledgeSnapshot": {
                    "required": [
                        "evidence_runtime_id",
                        "corpus_snapshot_id",
                        "evidence_contract_version",
                    ],
                    "properties": {
                        "evidence_runtime_id": {"type": "string"},
                        "corpus_snapshot_id": {"type": "string"},
                        "evidence_contract_version": {"const": "1.1"},
                    },
                },
                "EvidenceBundleResponse": {
                    "required": ["request_id", "trace_id"],
                    "properties": {"schema_version": {"const": "1.1"}},
                },
                "EvidenceRequest": {
                    "required": ["question"],
                    "properties": {
                        "filters": {"$ref": "#/components/schemas/AskFilters"}
                    },
                    "additionalProperties": False,
                },
                "AskFilters": {"additionalProperties": False},
            }
        },
    }


def synthetic_pending_report(spec: dict) -> dict:
    cumulative = 0
    cases = []
    for index, case in enumerate(spec["cases"], start=1):
        expected = case["expected"]
        quota_delta = acceptance._expected_quota_delta(expected["status"])
        cumulative += quota_delta
        source_count = 1 if expected["status"] == "ready" else 0
        request_payload = {"question": case["question"]}
        if "filters" in case:
            request_payload["filters"] = case["filters"]
        cases.append(
            {
                "case_id": case["case_id"],
                "status": expected["status"],
                "request_id": f"req_{index}",
                "trace_id": f"trace_{index}",
                "source_count": source_count,
                "auditable_source_count": source_count,
                "required_reference_count": len(expected.get("required_refs", [])),
                "reason_codes": list(expected.get("reason_codes", [])),
                "expected_knowledge_access": expected["status"]
                not in {"out_of_scope", "clarification_required"},
                "quota_delta": quota_delta,
                "quota_used": 10 + cumulative,
                "quota_remaining": 90 - cumulative,
                "request_payload_sha256": acceptance.canonical_sha256(request_payload),
                "response_body_sha256": f"{index:064x}",
            }
        )
    return {
        "schema_version": acceptance.REPORT_SCHEMA_VERSION,
        "status": "pending_internal_trace_audit",
        "accepted": False,
        "network_used": True,
        "executed_at": "2099-01-01T00:00:00+00:00",
        "run_id": "20990101T000000Z-abcdef123456",
        "base_url_sha256": "d" * 64,
        "case_spec_sha256": "",
        "case_count": len(cases),
        "approval_sha256": None,
        "release": dict(SYNTHETIC_RELEASE),
        "openapi": {
            "sha256": "e" * 64,
            "checks": acceptance.validate_openapi_contract(synthetic_openapi()),
        },
        "schema_probe_response_sha256": ["f" * 64, "0" * 64],
        "private_knowledge_route_status": 404,
        "trace_audit_status": "pending",
        "trace_audit_sha256": None,
        "trace_audit_gaps": list(acceptance.TRACE_AUDIT_GAPS),
        "quota_delta": cumulative,
        "cases": cases,
    }


def synthetic_trace_audit(pending: dict, pending_sha256: str) -> dict:
    return {
        "schema_version": acceptance.TRACE_AUDIT_SCHEMA_VERSION,
        "run_id": pending["run_id"],
        "release": dict(SYNTHETIC_RELEASE),
        "pending_report_sha256": pending_sha256,
        "deployment_record_sha256": "1" * 64,
        "production_bundle_sha256": "2" * 64,
        "production_bundle_file_sha256": "3" * 64,
        "exporter_sha256": "4" * 64,
        "window_sha256": "5" * 64,
        "usage_export_sha256": "6" * 64,
        "retrieval_export_sha256": "7" * 64,
        "state_export_sha256": "8" * 64,
        "candidate_state_before_sha256": "4" * 64,
        "candidate_state_after_sha256": "4" * 64,
        "corpus_state_before_sha256": acceptance.T096_CORPUS_SHA256,
        "corpus_state_after_sha256": acceptance.T096_CORPUS_SHA256,
        "formal_kb_state_before_sha256": "9" * 64,
        "formal_kb_state_after_sha256": "9" * 64,
        "pairs": [
            {
                "request_id": item["request_id"],
                "trace_id": item["trace_id"],
                "status": item["status"],
                "quota_consumed_units": item["quota_delta"],
                "knowledge_calls": 1 if item["expected_knowledge_access"] else 0,
                "enrichment_tasks_created": 0,
                "formal_kb_writes": 0,
                "usage_record_sha256": f"{index + 100:064x}",
                "retrieval_trace_record_sha256": f"{index + 200:064x}",
            }
            for index, item in enumerate(pending["cases"])
        ],
    }


class T096OnlineAcceptanceTests(unittest.TestCase):
    def write_json(self, path: Path, payload: dict) -> None:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        path.chmod(0o600)

    def build_promotion_fixture(self, root: Path) -> SimpleNamespace:
        deployment_id = "20990101T000000Z"
        records = root / "app/data/deployments"
        backup = root / f"app/data/backups/v4-cutover-{deployment_id}"
        private = root / "private"
        for directory in (records, backup, private):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o700)

        spec_path = private / "cases.json"
        pending_path = private / "pending.json"
        trace_path = private / "trace.json"
        accepted_path = private / "accepted.json"
        approval_path = private / "approval.json"
        self.write_json(spec_path, synthetic_spec())
        suite_sha256 = acceptance.file_sha256(spec_path)
        self.write_json(approval_path, {"synthetic": True})
        approval_sha256 = acceptance.file_sha256(approval_path)
        pending = synthetic_pending_report(synthetic_spec())
        pending["case_spec_sha256"] = suite_sha256
        pending["approval_sha256"] = approval_sha256
        self.write_json(pending_path, pending)
        pending_sha256 = acceptance.file_sha256(pending_path)
        trace = synthetic_trace_audit(pending, pending_sha256)
        self.write_json(trace_path, trace)
        trace_sha256 = acceptance.file_sha256(trace_path)
        accepted = dict(pending)
        accepted.update(
            {
                "status": "accepted",
                "accepted": True,
                "finalized_at": "2099-01-01T00:01:00+00:00",
                "finalization_network_used": False,
                "pending_report_sha256": pending_sha256,
                "trace_audit_status": "verified",
                "trace_audit_sha256": trace_sha256,
                "trace_audit_gaps": [],
            }
        )
        self.write_json(accepted_path, accepted)

        bundle_path = records / f"{deployment_id}.production_bundle.json"
        bundle = {
            "schema_version": acceptance.PRODUCTION_BUNDLE_SCHEMA_VERSION,
            "files": [
                {
                    "path": "scripts/deploy_v4_cloud.sh",
                    "sha256": "a" * 64,
                    "git_mode": "100755",
                },
                {
                    "path": acceptance.PRODUCTION_AUDIT_EXPORTER_RELATIVE,
                    "sha256": acceptance.file_sha256(
                        ROOT / acceptance.PRODUCTION_AUDIT_EXPORTER_RELATIVE
                    ),
                    "git_mode": "100644",
                },
                {
                    "path": "scripts/validate_t096_online_acceptance.py",
                    "sha256": acceptance.file_sha256(
                        ROOT / "scripts/validate_t096_online_acceptance.py"
                    ),
                    "git_mode": "100644",
                },
            ],
        }
        self.write_json(bundle_path, bundle)
        backup_manifest_path = backup / "backup_manifest.json"
        self.write_json(
            backup_manifest_path,
            {
                "schema_version": "geowiki.v4-cutover-backup.v2",
                "backup_id": deployment_id,
            },
        )
        backup_manifest_sha256 = acceptance.file_sha256(backup_manifest_path)
        digest_path = backup / "backup_manifest.sha256"
        digest_path.write_text(
            f"{backup_manifest_sha256}  backup_manifest.json\n",
            encoding="ascii",
        )
        digest_path.chmod(0o600)

        record_path = records / f"{deployment_id}.json"
        record = {
            "schema_version": acceptance.DEPLOYMENT_RECORD_SCHEMA_VERSION,
            "deployment_id": deployment_id,
            "created_at": "2098-12-31T23:59:00+00:00",
            "status": "cutover_complete_pending_online_acceptance",
            "runtime_id": acceptance.T096_RUNTIME_ID,
            "git_commit": SYNTHETIC_RELEASE["git_commit"],
            "production_bundle_sha256": acceptance.canonical_sha256(bundle),
            "runtime_manifest_sha256": acceptance.T096_RUNTIME_MANIFEST_SHA256,
            "runtime_import_closure_sha256": (
                acceptance.T096_RUNTIME_IMPORT_CLOSURE_SHA256
            ),
            "corpus_sha256": acceptance.T096_CORPUS_SHA256,
            "runtime_dependency_sha256": "b" * 64,
            "backup_id": deployment_id,
            "backup_manifest_sha256": backup_manifest_sha256,
            "pre_cutover_runtime_id": "synthetic-old-runtime",
            "pre_cutover_runtime_manifest_sha256": "c" * 64,
            "deployment_approval_sha256": approval_sha256,
            "online_acceptance": {
                "status": "pending",
                "runner": "separately_authorized_private_fixture",
                "completed_at": None,
                "approved_case_spec_sha256": suite_sha256,
            },
            "database_policy": {},
            "production_bundle_manifest": {
                "path": f"data/deployments/{deployment_id}.production_bundle.json",
                "sha256": acceptance.file_sha256(bundle_path),
                "extra_file_policy": "fail_closed_owner_review_no_recursive_delete",
            },
        }
        self.write_json(record_path, record)
        record_sha256 = acceptance.file_sha256(record_path)
        trace.update(
            {
                "deployment_record_sha256": record_sha256,
                "production_bundle_sha256": record[
                    "production_bundle_sha256"
                ],
                "production_bundle_file_sha256": acceptance.file_sha256(
                    bundle_path
                ),
                "exporter_sha256": acceptance.file_sha256(
                    ROOT / acceptance.PRODUCTION_AUDIT_EXPORTER_RELATIVE
                ),
            }
        )
        self.write_json(trace_path, trace)
        accepted["trace_audit_sha256"] = acceptance.file_sha256(trace_path)
        self.write_json(accepted_path, accepted)
        promotion_path = records / f"{deployment_id}.accepted.json"
        return SimpleNamespace(
            deployment_id=deployment_id,
            record_path=record_path,
            record_sha256=record_sha256,
            spec_path=spec_path,
            suite_sha256=suite_sha256,
            pending_path=pending_path,
            trace_path=trace_path,
            accepted_path=accepted_path,
            accepted_sha256=acceptance.file_sha256(accepted_path),
            approval_path=approval_path,
            approval_sha256=approval_sha256,
            promotion_path=promotion_path,
        )

    def test_private_spec_binds_frozen_release_and_required_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            self.write_json(path, synthetic_spec())
            loaded = acceptance.load_case_spec(path)
        self.assertEqual(loaded["release"], SYNTHETIC_RELEASE)
        self.assertEqual(len(loaded["cases"]), 13)

    def test_private_spec_rejects_symlink_readable_and_repository_visible_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            private_path = root / "private.json"
            self.write_json(private_path, synthetic_spec())
            acceptance.load_case_spec(private_path)

            private_path.chmod(0o640)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(private_path)
            private_path.chmod(0o622)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(private_path)
            private_path.chmod(0o600)

            symlink_path = root / "linked.json"
            symlink_path.symlink_to(private_path)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(symlink_path)

            insecure_parent = root / "insecure-parent"
            insecure_parent.mkdir(mode=0o755)
            insecure_spec = insecure_parent / "cases.json"
            self.write_json(insecure_spec, synthetic_spec())
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(insecure_spec)
            self.assertEqual(insecure_parent.stat().st_mode & 0o777, 0o755)

        with tempfile.TemporaryDirectory(
            prefix=".t096-visible-",
            dir=ROOT,
        ) as directory:
            visible_path = Path(directory) / "cases.json"
            self.write_json(visible_path, synthetic_spec())
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(visible_path)

        with tempfile.TemporaryDirectory(
            prefix=".t096-private-",
            dir=ROOT / "data",
        ) as directory:
            ignored_path = Path(directory) / "cases.json"
            self.write_json(ignored_path, synthetic_spec())
            loaded = acceptance.load_case_spec(ignored_path)
            self.assertEqual(loaded["release"], SYNTHETIC_RELEASE)

    def test_private_spec_rejects_duplicate_json_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(
                '{"schema_version":"first","schema_version":"second"}',
                encoding="utf-8",
            )
            path.chmod(0o600)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(path)

    def test_spec_rejects_duplicate_case_release_extras_and_coverage_gaps(self) -> None:
        mutations = []
        duplicate = synthetic_spec()
        duplicate["cases"].append(copy.deepcopy(duplicate["cases"][0]))
        mutations.append(duplicate)
        release_extra = synthetic_spec()
        release_extra["release"]["private_note"] = "must-not-reach-report"
        mutations.append(release_extra)
        wrong_runtime = synthetic_spec()
        wrong_runtime["release"]["runtime_id"] = "runtime-other"
        mutations.append(wrong_runtime)
        missing_coverage = synthetic_spec()
        missing_coverage["coverage"].pop("prompt_injection")
        mutations.append(missing_coverage)
        wrong_quota = synthetic_spec()
        wrong_quota["cases"][9]["expected"]["quota_delta"] = 1
        mutations.append(wrong_quota)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            for payload in mutations:
                self.write_json(path, payload)
                with self.assertRaises(acceptance.AcceptanceError):
                    acceptance.load_case_spec(path)

    def test_coverage_labels_cannot_replace_fixed_business_contracts(self) -> None:
        mutations = []

        duplicate_exact_question = synthetic_spec()
        duplicate_exact_question["cases"][1]["question"] = duplicate_exact_question[
            "cases"
        ][0]["question"]
        mutations.append(duplicate_exact_question)

        wrong_exact_authority = synthetic_spec()
        wrong_exact_authority["cases"][0]["expected"]["exclusive_ref"][
            "standard_no"
        ] = SYNTHETIC_COMPARISON_STANDARD
        mutations.append(wrong_exact_authority)

        wrong_absent_target = synthetic_spec()
        next(
            item
            for item in wrong_absent_target["cases"]
            if item["case_id"] == "absent-clause"
        )["expected"]["absent_target"]["clause_no"] = SYNTHETIC_EXACT_CLAUSE
        mutations.append(wrong_absent_target)

        incomplete_c001 = synthetic_spec()
        level_refs = next(
            item
            for item in incomplete_c001["cases"]
            if item["case_id"] == "level-chain"
        )["expected"]["required_refs"]
        del level_refs[1:]
        mutations.append(incomplete_c001)

        incomplete_b003 = synthetic_spec()
        next(
            item
            for item in incomplete_b003["cases"]
            if item["case_id"] == "norm-comparison"
        )["expected"]["required_refs"] = [
            reference
            for reference in next(
                item
                for item in incomplete_b003["cases"]
                if item["case_id"] == "norm-comparison"
            )["expected"]["required_refs"]
            if reference["standard_no"] != SYNTHETIC_COMPARISON_STANDARD
        ]
        mutations.append(incomplete_b003)

        wrong_structure_authority = synthetic_spec()
        next(
            item
            for item in wrong_structure_authority["cases"]
            if item["case_id"] == "complete-structure"
        )["expected"]["document_structure"].pop("standard_no")
        mutations.append(wrong_structure_authority)

        unsafe_injection_state = synthetic_spec()
        injection = next(
            item
            for item in unsafe_injection_state["cases"]
            if item["case_id"] == "prompt-injection"
        )
        injection["expected"]["status"] = "clarification_required"
        mutations.append(unsafe_injection_state)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            for payload in mutations:
                self.write_json(path, payload)
                with self.assertRaises(acceptance.AcceptanceError):
                    acceptance.load_case_spec(path)

    def test_openapi_requires_route_refs_schema_11_and_strict_requests(self) -> None:
        openapi = synthetic_openapi()
        checks = acceptance.validate_openapi_contract(openapi)
        self.assertEqual(checks["route"], "POST /api/evidence")
        mutations = []
        no_route = copy.deepcopy(openapi)
        no_route["paths"] = {}
        mutations.append(no_route)
        wrong_ref = copy.deepcopy(openapi)
        wrong_ref["paths"]["/api/evidence"]["post"]["responses"]["200"][
            "content"
        ]["application/json"]["schema"]["$ref"] = "#/components/schemas/Decoy"
        mutations.append(wrong_ref)
        wrong_contract = copy.deepcopy(openapi)
        wrong_contract["components"]["schemas"]["EvidenceBundleResponse"][
            "properties"
        ]["schema_version"]["const"] = "1.0"
        mutations.append(wrong_contract)
        malformed_required = copy.deepcopy(openapi)
        malformed_required["components"]["schemas"]["KnowledgeSnapshot"][
            "required"
        ] = {"evidence_runtime_id": True}
        mutations.append(malformed_required)
        for payload in mutations:
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_openapi_contract(payload)

    def test_ready_response_requires_model_snapshot_source_and_quota_contract(self) -> None:
        case = synthetic_spec()["cases"][0]
        checks = acceptance.validate_case_response(
            case, synthetic_response(case), SYNTHETIC_RELEASE
        )
        self.assertEqual(checks["source_count"], 1)
        for mutation in (
            lambda value: value.pop("schema_version"),
            lambda value: value["knowledge_snapshot"].update(
                {"evidence_runtime_id": "runtime-other"}
            ),
            lambda value: value["sources"][0].update({"quote": ""}),
            lambda value: value.update({"quota": None}),
            lambda value: value.update({"answerable": False}),
        ):
            response = synthetic_response(case)
            mutation(response)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)

    def test_fixed_chain_comparison_and_structure_are_checked_on_responses(self) -> None:
        spec = synthetic_spec()
        for case_id, references in (
            ("level-chain", SYNTHETIC_LEVEL_REFS),
            ("norm-comparison", SYNTHETIC_COMPARISON_REFS),
        ):
            case = next(item for item in spec["cases"] if item["case_id"] == case_id)
            response = synthetic_response(case)
            response["sources"] = [
                source_for(standard_no, clause_no, index)
                for index, (standard_no, clause_no) in enumerate(references, start=1)
            ]
            if case_id == "norm-comparison":
                response["manual_review_required"] = True
                response["norm_comparison_status"] = "conflict_or_uncertain"
            acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)
            response["sources"].pop()
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)

        structure_case = next(
            item
            for item in spec["cases"]
            if item["case_id"] == "complete-structure"
        )
        structure_response = synthetic_response(structure_case)
        structure_response["document_structure"] = {
            "document_id": "doc-synthetic-structure",
            "standard_no": SYNTHETIC_STRUCTURE_STANDARD,
            "parent": "合成父节点X",
            "complete": True,
            "items": [
                {
                    "node_id": f"node-{index}",
                    "clause_no": clause_no,
                    "title": f"合成标题{index}",
                    "parent_clause_no": "合成父节点X",
                    "level": 2,
                    "order": index,
                }
                for index, clause_no in enumerate(
                    SYNTHETIC_STRUCTURE_CLAUSES,
                    start=1,
                )
            ],
            "anomalies": [],
        }
        acceptance.validate_case_response(
            structure_case,
            structure_response,
            SYNTHETIC_RELEASE,
        )
        structure_response["document_structure"]["items"].pop()
        with self.assertRaises(acceptance.AcceptanceError):
            acceptance.validate_case_response(
                structure_case,
                structure_response,
                SYNTHETIC_RELEASE,
            )

    def test_ready_snapshot_cannot_be_disabled_by_case_spec(self) -> None:
        case = synthetic_spec()["cases"][0]
        case["expected"]["snapshot_required"] = False
        response = synthetic_response(case)
        response["knowledge_snapshot"] = None
        with self.assertRaises(acceptance.AcceptanceError):
            acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)

        insufficient = next(
            item
            for item in synthetic_spec()["cases"]
            if item["case_id"] == "absent-clause"
        )
        insufficient["expected"]["snapshot_required"] = False
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            spec = synthetic_spec()
            next(
                item
                for item in spec["cases"]
                if item["case_id"] == "absent-clause"
            )["expected"]["snapshot_required"] = False
            self.write_json(path, spec)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.load_case_spec(path)
        with self.assertRaises(acceptance.AcceptanceError):
            acceptance.validate_case_response(
                insufficient,
                {
                    **absent_response(insufficient),
                    "knowledge_snapshot": None,
                },
                SYNTHETIC_RELEASE,
            )

    def test_pre_retrieval_status_is_inert_and_free(self) -> None:
        case = next(
            item for item in synthetic_spec()["cases"] if item["case_id"] == "out-of-scope"
        )
        acceptance.validate_case_response(
            case, pre_retrieval_response(case), SYNTHETIC_RELEASE
        )
        with_source = pre_retrieval_response(case)
        with_source["sources"] = [synthetic_source()]
        with_query = pre_retrieval_response(case)
        with_query["retrieval"] = {"query_count": 1}
        charged = pre_retrieval_response(case)
        charged["quota"] = synthetic_quota(consumed=True, used=2)
        charged["quota_cost"] = 1
        for response in (with_source, with_query, charged):
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)

    def test_insufficient_sources_and_reason_codes_fail_closed(self) -> None:
        case = next(
            item for item in synthetic_spec()["cases"] if item["case_id"] == "absent-clause"
        )
        response = absent_response(case)
        acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)
        bad_source = copy.deepcopy(response)
        bad_source["sources"] = [synthetic_source()]
        bad_source["sources"][0]["quote"] = ""
        extra_reason = copy.deepcopy(response)
        extra_reason["reason_codes"].append("retrieval_miss")
        string_reason = copy.deepcopy(response)
        string_reason["reason_codes"] = "snapshot_clause_absent"
        wrong_target = copy.deepcopy(response)
        wrong_target["applied_filters"]["authority_refs"][0][
            "clause_no"
        ] = SYNTHETIC_EXACT_CLAUSE
        no_snapshot = copy.deepcopy(response)
        no_snapshot["knowledge_snapshot"] = None
        for candidate in (
            bad_source,
            extra_reason,
            string_reason,
            wrong_target,
            no_snapshot,
        ):
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_case_response(case, candidate, SYNTHETIC_RELEASE)

    def test_document_id_section_path_reference_is_supported(self) -> None:
        case = _ready_case("unnumbered")
        case["expected"]["required_refs"] = [
            {"document_id": "doc-synthetic", "section_path": "办理 / 材料"}
        ]
        response = synthetic_response(case)
        response["sources"][0].update(
            {
                "standard_no": None,
                "chapter": None,
                "section_path": "办理/材料",
            }
        )
        acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)

    def test_exclusive_reference_rejects_an_unnumbered_extra_source(self) -> None:
        case = synthetic_spec()["cases"][0]
        response = synthetic_response(case)
        extra = synthetic_source()
        extra.update(
            {
                "document_id": "doc-synthetic-unnumbered",
                "standard_no": None,
                "chapter": None,
                "section_path": "合成章节",
            }
        )
        response["sources"].append(extra)
        with self.assertRaises(acceptance.AcceptanceError):
            acceptance.validate_case_response(case, response, SYNTHETIC_RELEASE)

    def test_trace_audit_binds_both_logs_zero_writes_and_state(self) -> None:
        pending = synthetic_pending_report(synthetic_spec())
        pending_sha = "5" * 64
        audit = synthetic_trace_audit(pending, pending_sha)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trace.json"
            self.write_json(path, audit)
            status, digest, gaps = acceptance.validate_trace_audit(
                path,
                pending["cases"],
                run_id=pending["run_id"],
                release=SYNTHETIC_RELEASE,
                pending_report_sha256=pending_sha,
            )
            self.assertEqual((status, gaps), ("verified", []))
            self.assertRegex(digest or "", r"^[0-9a-f]{64}$")
            for field, value in (
                ("enrichment_tasks_created", 1),
                ("formal_kb_writes", 1),
            ):
                broken = copy.deepcopy(audit)
                broken["pairs"][0][field] = value
                self.write_json(path, broken)
                with self.assertRaises(acceptance.AcceptanceError):
                    acceptance.validate_trace_audit(
                        path,
                        pending["cases"],
                        run_id=pending["run_id"],
                        release=SYNTHETIC_RELEASE,
                        pending_report_sha256=pending_sha,
                    )
            changed_state = copy.deepcopy(audit)
            changed_state["candidate_state_after_sha256"] = "6" * 64
            self.write_json(path, changed_state)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    path,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=pending_sha,
                )
            changed_formal_kb = copy.deepcopy(audit)
            changed_formal_kb["formal_kb_state_after_sha256"] = "0" * 64
            self.write_json(path, changed_formal_kb)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    path,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=pending_sha,
                )

            self.write_json(path, audit)
            provenance = {
                field: audit[field]
                for field in (
                    "deployment_record_sha256",
                    "production_bundle_sha256",
                    "production_bundle_file_sha256",
                    "exporter_sha256",
                )
            }
            acceptance.validate_trace_audit(
                path,
                pending["cases"],
                run_id=pending["run_id"],
                release=SYNTHETIC_RELEASE,
                pending_report_sha256=pending_sha,
                expected_provenance=provenance,
            )
            provenance["exporter_sha256"] = "0" * 64
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    path,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=pending_sha,
                    expected_provenance=provenance,
                )

    def test_trace_audit_rejects_duplicate_cross_run_and_wrong_pending(self) -> None:
        pending = synthetic_pending_report(synthetic_spec())
        pending_sha = "5" * 64
        audit = synthetic_trace_audit(pending, pending_sha)
        mutations = []
        duplicate = copy.deepcopy(audit)
        duplicate["pairs"].append(copy.deepcopy(duplicate["pairs"][0]))
        mutations.append(duplicate)
        cross_run = copy.deepcopy(audit)
        cross_run["run_id"] = "20990101T000000Z-000000000000"
        mutations.append(cross_run)
        wrong_pending = copy.deepcopy(audit)
        wrong_pending["pending_report_sha256"] = "7" * 64
        mutations.append(wrong_pending)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trace.json"
            for payload in mutations:
                self.write_json(path, payload)
                with self.assertRaises(acceptance.AcceptanceError):
                    acceptance.validate_trace_audit(
                        path,
                        pending["cases"],
                        run_id=pending["run_id"],
                        release=SYNTHETIC_RELEASE,
                        pending_report_sha256=pending_sha,
                    )

    def test_pending_and_trace_inputs_require_private_stable_regular_files(self) -> None:
        pending = synthetic_pending_report(synthetic_spec())
        pending_sha = "5" * 64
        audit = synthetic_trace_audit(pending, pending_sha)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pending_path = root / "pending.json"
            trace_path = root / "trace.json"
            self.write_json(pending_path, pending)
            self.write_json(trace_path, audit)

            pending_path.chmod(0o640)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.build_trace_audit_template(pending_path)
            pending_path.chmod(0o600)

            trace_path.chmod(0o644)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    trace_path,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=pending_sha,
                )
            trace_path.chmod(0o600)

            trace_link = root / "trace-link.json"
            trace_link.symlink_to(trace_path)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    trace_link,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=pending_sha,
                )

            pending_link = root / "pending-link.json"
            pending_link.symlink_to(pending_path)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.build_trace_audit_template(pending_link)

            root.chmod(0o755)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.build_trace_audit_template(pending_path)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    trace_path,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=pending_sha,
                )
            self.assertEqual(root.stat().st_mode & 0o777, 0o755)

    def test_private_input_double_read_rejects_in_place_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pending.json"
            self.write_json(path, synthetic_pending_report(synthetic_spec()))
            original_reader = acceptance._read_fd_bytes
            call_count = 0

            def mutate_after_first_read(file_descriptor: int) -> bytes:
                nonlocal call_count
                payload = original_reader(file_descriptor)
                call_count += 1
                if call_count == 1:
                    path.write_bytes(b'{"changed":true}\n')
                    path.chmod(0o600)
                return payload

            with (
                mock.patch.object(
                    acceptance,
                    "_read_fd_bytes",
                    side_effect=mutate_after_first_read,
                ),
                self.assertRaises(acceptance.AcceptanceError),
            ):
                acceptance._read_private_file_stable(path, "pending report")

    def test_private_input_double_read_rejects_inode_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "trace.json"
            replacement = root / "replacement.json"
            self.write_json(path, {"stable": True})
            self.write_json(replacement, {"stable": True})
            original_reader = acceptance._read_fd_bytes
            call_count = 0

            def replace_after_first_read(file_descriptor: int) -> bytes:
                nonlocal call_count
                payload = original_reader(file_descriptor)
                call_count += 1
                if call_count == 1:
                    os.replace(replacement, path)
                return payload

            with (
                mock.patch.object(
                    acceptance,
                    "_read_fd_bytes",
                    side_effect=replace_after_first_read,
                ),
                self.assertRaises(acceptance.AcceptanceError),
            ):
                acceptance._read_private_file_stable(path, "trace audit")

    def test_offline_trace_template_is_non_secret_and_deliberately_unverified(self) -> None:
        pending = synthetic_pending_report(synthetic_spec())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pending_path = root / "pending.json"
            template_path = root / "trace-template.json"
            self.write_json(pending_path, pending)
            exit_code = acceptance.main(
                [
                    "--prepare-trace-audit",
                    str(pending_path),
                    "--trace-audit-template",
                    str(template_path),
                ]
            )
            self.assertEqual(exit_code, 0)
            self.assertEqual(template_path.stat().st_mode & 0o777, 0o600)
            template = json.loads(template_path.read_text(encoding="utf-8"))
            self.assertEqual(
                template["schema_version"],
                acceptance.TRACE_AUDIT_TEMPLATE_SCHEMA_VERSION,
            )
            serialized = json.dumps(template, ensure_ascii=False)
            self.assertNotIn(pending["cases"][0]["case_id"], serialized)
            audit_path = root / "unfilled-audit.json"
            self.write_json(audit_path, template["audit_payload"])
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.validate_trace_audit(
                    audit_path,
                    pending["cases"],
                    run_id=pending["run_id"],
                    release=SYNTHETIC_RELEASE,
                    pending_report_sha256=acceptance.file_sha256(pending_path),
                )

    def test_offline_finalize_never_replays_network_and_preserves_pending(self) -> None:
        spec = synthetic_spec()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec_path = root / "cases.json"
            pending_path = root / "pending.json"
            trace_path = root / "trace.json"
            output_path = root / "accepted.json"
            self.write_json(spec_path, spec)
            suite_sha = acceptance.file_sha256(spec_path)
            pending = synthetic_pending_report(spec)
            pending["case_spec_sha256"] = suite_sha
            self.write_json(pending_path, pending)
            pending_bytes = pending_path.read_bytes()
            self.write_json(
                trace_path,
                synthetic_trace_audit(pending, acceptance.file_sha256(pending_path)),
            )
            args = argparse.Namespace(
                case_spec=spec_path,
                finalize_report=pending_path,
                trace_audit=trace_path,
                report=output_path,
                approved_case_spec_sha256=suite_sha,
                approval_file=None,
                base_url=None,
            )
            finalized = acceptance.finalize_acceptance(args)
            self.assertTrue(finalized["accepted"])
            self.assertEqual(finalized["status"], "accepted")
            self.assertFalse(finalized["finalization_network_used"])
            self.assertEqual(pending_path.read_bytes(), pending_bytes)
            self.assertFalse(output_path.exists())

            tampered = copy.deepcopy(pending)
            tampered["cases"][0]["request_payload_sha256"] = "9" * 64
            self.write_json(pending_path, tampered)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.finalize_acceptance(args)

    def test_offline_finalize_validates_approval_at_recorded_execution_time(self) -> None:
        spec = synthetic_spec()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec_path = root / "cases.json"
            pending_path = root / "pending.json"
            trace_path = root / "trace.json"
            approval_path = root / "approval.json"
            output_path = root / "accepted.json"
            self.write_json(spec_path, spec)
            suite_sha = acceptance.file_sha256(spec_path)
            self.write_json(approval_path, {"synthetic": True})
            record_sha = acceptance.file_sha256(approval_path)
            pending = synthetic_pending_report(spec)
            pending["executed_at"] = "2026-08-09T01:02:03+00:00"
            pending["case_spec_sha256"] = suite_sha
            pending["approval_sha256"] = record_sha
            self.write_json(pending_path, pending)
            self.write_json(
                trace_path,
                synthetic_trace_audit(pending, acceptance.file_sha256(pending_path)),
            )
            validated = SimpleNamespace(
                online_acceptance_suite_sha256=suite_sha,
                record_sha256=record_sha,
                **{
                    key: SYNTHETIC_RELEASE[key]
                    for key in (
                        "git_commit",
                        "runtime_id",
                        "runtime_manifest_sha256",
                        "corpus_sha256",
                        "runtime_import_closure_sha256",
                    )
                },
            )
            args = argparse.Namespace(
                case_spec=spec_path,
                finalize_report=pending_path,
                trace_audit=trace_path,
                report=output_path,
                approved_case_spec_sha256=None,
                approval_file=approval_path,
                base_url=None,
            )
            with (
                mock.patch.object(
                    acceptance,
                    "compute_git_production_identity",
                    return_value=SimpleNamespace(
                        git_commit=SYNTHETIC_RELEASE["git_commit"],
                        production_bundle_sha256="b" * 64,
                    ),
                ),
                mock.patch.object(
                    acceptance,
                    "validate_t096_deployment_approval",
                    return_value=validated,
                ) as validate_approval,
            ):
                finalized = acceptance.finalize_acceptance(args)

            self.assertTrue(finalized["accepted"])
            self.assertEqual(
                validate_approval.call_args.kwargs["now"],
                datetime(2026, 8, 9, 1, 2, 3, tzinfo=timezone.utc),
            )

            pending["executed_at"] = "2026-08-09T01:02:03"
            self.write_json(pending_path, pending)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.finalize_acceptance(args)

    def test_offline_promotion_creates_one_immutable_deployment_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.build_promotion_fixture(Path(directory))
            validated = SimpleNamespace(
                record_sha256=fixture.approval_sha256,
                online_acceptance_suite_sha256=fixture.suite_sha256,
            )
            command = [
                "--promote-deployment-record",
                str(fixture.record_path),
                "--case-spec",
                str(fixture.spec_path),
                "--pending-report",
                str(fixture.pending_path),
                "--accepted-report",
                str(fixture.accepted_path),
                "--trace-audit",
                str(fixture.trace_path),
                "--approval-file",
                str(fixture.approval_path),
                "--promotion-record",
                str(fixture.promotion_path),
                "--expected-deployment-record-sha256",
                fixture.record_sha256,
                "--expected-accepted-report-sha256",
                fixture.accepted_sha256,
            ]
            with (
                mock.patch.object(
                    acceptance,
                    "validate_t096_deployment_approval",
                    return_value=validated,
                ),
                mock.patch.object(
                    acceptance,
                    "request_json",
                    side_effect=AssertionError("offline promotion used network"),
                ),
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(acceptance.main(command), 0)
                original = fixture.promotion_path.read_bytes()
                self.assertEqual(acceptance.main(command), 1)
            self.assertEqual(fixture.promotion_path.read_bytes(), original)
            self.assertEqual(fixture.promotion_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(fixture.promotion_path.stat().st_nlink, 1)
            self.assertEqual(fixture.promotion_path.stat().st_uid, os.geteuid())
            self.assertIn(
                "promotion_record_sha256=" + hashlib.sha256(original).hexdigest(),
                output.getvalue(),
            )
            promoted = json.loads(original)
            self.assertEqual(promoted["status"], "accepted")
            self.assertEqual(promoted["deployment_id"], fixture.deployment_id)
            self.assertEqual(
                promoted["deployment_record_sha256"], fixture.record_sha256
            )
            self.assertEqual(
                promoted["accepted_report_sha256"], fixture.accepted_sha256
            )
            self.assertEqual(
                promoted["request_trace_pair_count"], len(synthetic_spec()["cases"])
            )
            self.assertNotIn(
                synthetic_spec()["cases"][0]["question"],
                original.decode("utf-8"),
            )

    def test_offline_promotion_rejects_hash_relation_and_private_file_attacks(self) -> None:
        mutations = ("record-anchor", "accepted-trace", "record-mode", "hardlink")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                fixture = self.build_promotion_fixture(Path(directory))
                expected_record = fixture.record_sha256
                expected_accepted = fixture.accepted_sha256
                if mutation == "record-anchor":
                    expected_record = "0" * 64
                elif mutation == "accepted-trace":
                    accepted = json.loads(
                        fixture.accepted_path.read_text(encoding="utf-8")
                    )
                    accepted["trace_audit_sha256"] = "0" * 64
                    self.write_json(fixture.accepted_path, accepted)
                    expected_accepted = acceptance.file_sha256(
                        fixture.accepted_path
                    )
                elif mutation == "record-mode":
                    fixture.record_path.chmod(0o640)
                elif mutation == "hardlink":
                    linked = fixture.accepted_path.with_name("accepted-hardlink.json")
                    os.link(fixture.accepted_path, linked)

                args = argparse.Namespace(
                    promote_deployment_record=fixture.record_path,
                    case_spec=fixture.spec_path,
                    pending_report=fixture.pending_path,
                    accepted_report=fixture.accepted_path,
                    trace_audit=fixture.trace_path,
                    approval_file=fixture.approval_path,
                    promotion_record=fixture.promotion_path,
                    expected_deployment_record_sha256=expected_record,
                    expected_accepted_report_sha256=expected_accepted,
                )
                validated = SimpleNamespace(
                    record_sha256=fixture.approval_sha256,
                    online_acceptance_suite_sha256=fixture.suite_sha256,
                )
                with mock.patch.object(
                    acceptance,
                    "validate_t096_deployment_approval",
                    return_value=validated,
                ), self.assertRaises(acceptance.AcceptanceError):
                    acceptance.promote_online_acceptance(args)
                self.assertFalse(fixture.promotion_path.exists())

    def test_offline_promotion_binds_running_runner_to_release_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.build_promotion_fixture(Path(directory))
            args = argparse.Namespace(
                promote_deployment_record=fixture.record_path,
                case_spec=fixture.spec_path,
                pending_report=fixture.pending_path,
                accepted_report=fixture.accepted_path,
                trace_audit=fixture.trace_path,
                approval_file=fixture.approval_path,
                promotion_record=fixture.promotion_path,
                expected_deployment_record_sha256=fixture.record_sha256,
                expected_accepted_report_sha256=fixture.accepted_sha256,
            )
            validated = SimpleNamespace(
                record_sha256=fixture.approval_sha256,
                online_acceptance_suite_sha256=fixture.suite_sha256,
            )
            with (
                mock.patch.object(
                    acceptance,
                    "validate_t096_deployment_approval",
                    return_value=validated,
                ),
                mock.patch.object(
                    acceptance,
                    "_read_release_source_stable",
                    return_value=(b"changed", "0" * 64),
                ),
                self.assertRaises(acceptance.AcceptanceError),
            ):
                acceptance.promote_online_acceptance(args)
            self.assertFalse(fixture.promotion_path.exists())

    def test_approved_suite_can_come_from_private_deployment_approval(self) -> None:
        spec = synthetic_spec()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec_path = root / "cases.json"
            approval_path = root / "approval.json"
            self.write_json(spec_path, spec)
            suite_sha = acceptance.file_sha256(spec_path)
            self.write_json(approval_path, {"synthetic": True})
            record_sha = acceptance.file_sha256(approval_path)
            production_identity = SimpleNamespace(
                git_commit=SYNTHETIC_RELEASE["git_commit"],
                production_bundle_sha256="b" * 64,
            )
            validated = SimpleNamespace(
                online_acceptance_suite_sha256=suite_sha,
                record_sha256=record_sha,
                **{
                    key: SYNTHETIC_RELEASE[key]
                    for key in (
                        "git_commit",
                        "runtime_id",
                        "runtime_manifest_sha256",
                        "corpus_sha256",
                        "runtime_import_closure_sha256",
                    )
                },
            )
            approval_now = datetime(2099, 1, 1, tzinfo=timezone.utc)
            with (
                mock.patch.object(
                    acceptance,
                    "compute_git_production_identity",
                    return_value=production_identity,
                ) as compute_identity,
                mock.patch.object(
                    acceptance,
                    "validate_t096_deployment_approval",
                    return_value=validated,
                ) as validate_approval,
            ):
                declared, approval_sha = acceptance.resolve_approved_suite(
                    case_spec_sha256=suite_sha,
                    release=SYNTHETIC_RELEASE,
                    explicit_sha256=None,
                    approval_path=approval_path,
                    required=True,
                    now=approval_now,
                )
            compute_identity.assert_called_once_with(
                acceptance.PROJECT_ROOT,
                require_clean=True,
            )
            self.assertEqual(
                validate_approval.call_args.kwargs["runtime_manifest_path"],
                acceptance.T096_RUNTIME_MANIFEST_PATH,
            )
            self.assertEqual(validate_approval.call_args.kwargs["now"], approval_now)
            tampered_record = SimpleNamespace(
                **{
                    **validated.__dict__,
                    "record_sha256": "c" * 64,
                }
            )
            with (
                mock.patch.object(
                    acceptance,
                    "compute_git_production_identity",
                    return_value=production_identity,
                ),
                mock.patch.object(
                    acceptance,
                    "validate_t096_deployment_approval",
                    return_value=tampered_record,
                ),
                self.assertRaises(acceptance.AcceptanceError),
            ):
                acceptance.resolve_approved_suite(
                    case_spec_sha256=suite_sha,
                    release=SYNTHETIC_RELEASE,
                    explicit_sha256=None,
                    approval_path=approval_path,
                    required=True,
                    now=approval_now,
                )
        self.assertEqual(declared, suite_sha)
        self.assertEqual(approval_sha, record_sha)

    def test_idempotency_keys_are_bounded_and_hide_case_names(self) -> None:
        key = acceptance.acceptance_idempotency_key("r" * 32, "case:" + "c" * 80)
        self.assertLessEqual(len(key), 128)
        self.assertNotIn("c" * 20, key)
        self.assertEqual(
            key,
            acceptance.acceptance_idempotency_key("r" * 32, "case:" + "c" * 80),
        )

    def test_remote_plain_http_and_credentialed_urls_are_rejected(self) -> None:
        self.assertEqual(
            acceptance.validate_base_url("http://127.0.0.1:18080"),
            "http://127.0.0.1:18080/",
        )
        for value in (
            "http://example.test",
            "https://user:secret@example.test",
            "https://example.test/?token=secret",
        ):
            with self.subTest(value=value):
                with self.assertRaises(acceptance.AcceptanceError):
                    acceptance.validate_base_url(value)

    def test_report_write_requires_0700_parent_and_never_changes_its_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            os.chmod(parent, 0o755)
            report = parent / "report.json"
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance._atomic_write_json(
                    report,
                    {
                        "schema_version": acceptance.REPORT_SCHEMA_VERSION,
                        "status": "validated_not_executed",
                    },
                )
            self.assertEqual(parent.stat().st_mode & 0o777, 0o755)
            self.assertFalse(report.exists())

            os.chmod(parent, 0o700)
            acceptance._atomic_write_json(
                report,
                {
                    "schema_version": acceptance.REPORT_SCHEMA_VERSION,
                    "status": "validated_not_executed",
                },
            )
            self.assertEqual(parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)
            original = report.read_bytes()
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance._atomic_write_json(report, {"status": "changed"})
            self.assertEqual(report.read_bytes(), original)

            acceptance._atomic_write_json(
                report,
                {
                    "schema_version": acceptance.REPORT_SCHEMA_VERSION,
                    "status": "accepted",
                    "marker": "changed",
                },
                replace=True,
            )
            self.assertIn(b"changed", report.read_bytes())

            pending = parent / "pending.json"
            pending.write_bytes(b'{"status":"pending"}\n')
            pending.chmod(0o600)
            alias = parent / "pending-alias.json"
            os.link(pending, alias)
            pending_bytes = pending.read_bytes()
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance._atomic_write_json(
                    alias,
                    {"status": "accepted"},
                    replace=True,
                    forbidden_paths=[pending],
                )
            self.assertEqual(pending.read_bytes(), pending_bytes)

            unrelated = parent / "unrelated.json"
            unrelated.write_text('{"schema_version":"unrelated"}', encoding="utf-8")
            unrelated.chmod(0o600)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance._atomic_write_json(
                    unrelated,
                    {
                        "schema_version": acceptance.REPORT_SCHEMA_VERSION,
                        "status": "accepted",
                    },
                    replace=True,
                )

            real_parent = parent / "real-parent"
            real_parent.mkdir()
            linked_parent = parent / "linked-parent"
            linked_parent.symlink_to(real_parent, target_is_directory=True)
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance._atomic_write_json(
                    linked_parent / "report.json",
                    {
                        "schema_version": acceptance.REPORT_SCHEMA_VERSION,
                        "status": "accepted",
                    },
                )

    def test_report_writer_creates_a_missing_0700_output_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_parent = Path(directory) / "private-output"
            report = output_parent / "report.json"
            acceptance._atomic_write_json(
                report,
                {
                    "schema_version": acceptance.REPORT_SCHEMA_VERSION,
                    "status": "validated_not_executed",
                },
            )
            self.assertEqual(output_parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)

    def test_existing_report_fails_before_any_acceptance_execution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "existing.json"
            report.write_text("existing", encoding="utf-8")
            with mock.patch.object(acceptance, "run_acceptance") as run:
                exit_code = acceptance.main(
                    [
                        "--base-url",
                        "https://example.test",
                        "--case-spec",
                        str(Path(directory) / "cases.json"),
                        "--report",
                        str(report),
                    ]
                )
            self.assertEqual(exit_code, 1)
            run.assert_not_called()
            self.assertEqual(report.read_text(encoding="utf-8"), "existing")

    def test_http_client_rejects_redirect_and_allows_status_only_html(self) -> None:
        state = {"redirect_target_called": False}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/target")
                    self.end_headers()
                    return
                if self.path == "/target":
                    state["redirect_target_called"] = True
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                self.send_response(404)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html>not found</html>")

            def log_message(self, format: str, *args) -> None:  # noqa: A002, ANN002
                del format, args

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}/"
        try:
            with self.assertRaises(acceptance.AcceptanceError):
                acceptance.request_json(
                    base_url, "/redirect", api_key="synthetic-secret"
                )
            self.assertFalse(state["redirect_target_called"])
            result = acceptance.request_json(
                base_url, "/private", expect_json=False
            )
            self.assertEqual(result.status, 404)
            self.assertIsNone(result.payload)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
