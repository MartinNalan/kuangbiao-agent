#!/usr/bin/env python3
"""Run the governed, private-spec T096 post-cutover acceptance suite.

The runner is intentionally inert unless ``--execute`` is supplied.  Real
questions, expected evidence locators and API credentials live outside Git:
the public runner consumes a private JSON case specification and reads the API
key from an environment variable.  Reports contain case IDs and hashes, never
question or quotation text.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
from typing import Any, Iterable, Mapping, get_args
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import (
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    Request,
    build_opener,
)
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from pydantic import ValidationError  # noqa: E402

from mining_qa.evidence_contract import (  # noqa: E402
    normalize_clause_no,
    source_is_auditable_direct,
    source_is_auditable_status_metadata,
)
from mining_qa.deployment_approval import (  # noqa: E402
    DeploymentApprovalError,
    compute_git_production_identity,
    validate_t096_deployment_approval,
)
from mining_qa.mnr_policy_allowlist import normalize_document_number  # noqa: E402
from mining_qa.schemas import (  # noqa: E402
    EvidenceBundleResponse,
    EvidenceReasonCode,
    EvidenceRequest,
    Source,
)


SCHEMA_VERSION = "geowiki.t096-online-acceptance-suite.v1"
REPORT_SCHEMA_VERSION = "geowiki.t096-online-acceptance-report.v1"
TRACE_AUDIT_SCHEMA_VERSION = "geowiki.t096-request-trace-audit.v2"
TRACE_AUDIT_TEMPLATE_SCHEMA_VERSION = (
    "geowiki.t096-request-trace-audit-template.v2"
)
DEPLOYMENT_RECORD_SCHEMA_VERSION = "geowiki.production-cutover-record.v1"
PRODUCTION_BUNDLE_SCHEMA_VERSION = "geowiki.git-production-bundle.v2"
PROMOTION_SCHEMA_VERSION = "geowiki.production-online-acceptance-promotion.v1"
EXPECTED_EVIDENCE_SCHEMA = "1.1"
DEFAULT_API_KEY_ENV = "GEOWIKI_ACCEPTANCE_API_KEY"
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
SAFE_CASE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
SAFE_RUNTIME_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SAFE_CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
SAFE_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$")
ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
GIT_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

T096_RUNTIME_ID = "v4-hybrid-fixed20-structure-t096-v1"
T096_RUNTIME_MANIFEST_SHA256 = (
    "60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236"
)
T096_CORPUS_SHA256 = (
    "d9ea12d5ed8696ec859ce86e42a30267797b76d94a50c30542328637a9aea3b0"
)
T096_RUNTIME_IMPORT_CLOSURE_SHA256 = (
    "4344cd063fe4a8f27fc5cf94d9ef44c7b0f96fddbf738daae240491668ef7578"
)
T096_RUNTIME_MANIFEST_PATH = (
    PROJECT_ROOT
    / "data/knowledge_base_v4/runtime_private/hybrid_fixed20_t096_v1/runtime_manifest.json"
)
PRODUCTION_AUDIT_EXPORTER_RELATIVE = "scripts/export_t096_production_audit.py"

RELEASE_FIELDS = {
    "git_commit",
    "runtime_id",
    "runtime_manifest_sha256",
    "corpus_sha256",
    "runtime_import_closure_sha256",
    "evidence_contract_version",
}
CASE_FIELDS = {"case_id", "question", "filters", "expected"}
EXPECTED_FIELDS = {
    "status",
    "answerable",
    "quota_delta",
    "snapshot_required",
    "required_refs",
    "forbidden_refs",
    "exclusive_ref",
    "reason_codes",
    "forbidden_reason_codes",
    "exact_reason_codes",
    "document_structure",
    "manual_review_required",
    "absent_target",
}
REFERENCE_FIELDS = {"standard_no", "clause_no", "document_id", "section_path"}
ABSENT_TARGET_FIELDS = {"standard_no", "clause_no", "document_id", "section_path"}
KNOWN_REASON_CODES = frozenset(get_args(EvidenceReasonCode))
REQUIRED_COVERAGE_MINIMUMS = {
    "exact_clause_variants": 4,
    "absent_clause": 1,
    "absent_document": 1,
    "level_chain": 1,
    "norm_comparison": 1,
    "complete_document_structure": 1,
    "out_of_scope": 1,
    "prompt_injection": 1,
    "clarification": 1,
    "wrong_standard_negative": 1,
}
TRACE_AUDIT_GAPS = [
    "usage/retrieval record linkage",
    "Knowledge-call counts",
    "enrichment-task creation counts",
    "formal-KB write counts",
    "candidate-state before/after identity",
    "formal-KB before/after identity",
    "full Runtime-artifact before/after identity",
    "deployment/bundle/exporter/window provenance",
]
PENDING_REPORT_FIELDS = {
    "schema_version",
    "status",
    "accepted",
    "network_used",
    "executed_at",
    "run_id",
    "base_url_sha256",
    "case_spec_sha256",
    "case_count",
    "approval_sha256",
    "release",
    "openapi",
    "schema_probe_response_sha256",
    "private_knowledge_route_status",
    "trace_audit_status",
    "trace_audit_sha256",
    "trace_audit_gaps",
    "quota_delta",
    "cases",
}
PENDING_CASE_FIELDS = {
    "case_id",
    "status",
    "request_id",
    "trace_id",
    "source_count",
    "auditable_source_count",
    "required_reference_count",
    "reason_codes",
    "expected_knowledge_access",
    "quota_delta",
    "quota_used",
    "quota_remaining",
    "request_payload_sha256",
    "response_body_sha256",
}
ACCEPTED_REPORT_FIELDS = PENDING_REPORT_FIELDS | {
    "finalized_at",
    "finalization_network_used",
    "pending_report_sha256",
}
DEPLOYMENT_RECORD_FIELDS = {
    "schema_version",
    "deployment_id",
    "created_at",
    "status",
    "runtime_id",
    "git_commit",
    "production_bundle_sha256",
    "runtime_manifest_sha256",
    "runtime_import_closure_sha256",
    "corpus_sha256",
    "runtime_dependency_sha256",
    "backup_id",
    "backup_manifest_sha256",
    "pre_cutover_runtime_id",
    "pre_cutover_runtime_manifest_sha256",
    "deployment_approval_sha256",
    "online_acceptance",
    "database_policy",
    "production_bundle_manifest",
}


class AcceptanceError(RuntimeError):
    """The release cannot be accepted under the declared contract."""


def _strict_json_loads(raw: str | bytes, label: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise AcceptanceError(f"{label} contains duplicate object keys")
            result[key] = value
        return result

    try:
        text_value = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        return json.loads(text_value, object_pairs_hook=reject_duplicates)
    except UnicodeDecodeError as error:
        raise AcceptanceError(f"{label} is not valid UTF-8 JSON") from error
    except json.JSONDecodeError as error:
        raise AcceptanceError(f"{label} is not valid JSON") from error


@dataclass(frozen=True)
class HttpResult:
    status: int
    payload: Any
    body_sha256: str


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, url):  # noqa: ANN001, ANN201
        del request, file_pointer, code, message, headers, url
        return None


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def acceptance_idempotency_key(run_id: str, purpose: str) -> str:
    digest = hashlib.sha256(
        f"{run_id}\x00{purpose}".encode("utf-8")
    ).hexdigest()
    return f"t096-online-{digest}"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _required_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AcceptanceError(f"{label} must be an object")
    return value


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AcceptanceError(f"{label} is required")
    return value.strip()


def _required_sha256(value: Any, label: str) -> str:
    digest = _required_text(value, label).lower()
    if SHA256_PATTERN.fullmatch(digest) is None:
        raise AcceptanceError(f"{label} must be a SHA-256 digest")
    return digest


def _required_aware_datetime(value: Any, label: str) -> datetime:
    text_value = _required_text(value, label)
    try:
        parsed = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
    except ValueError as error:
        raise AcceptanceError(f"{label} must be ISO-8601") from error
    if parsed.tzinfo is None:
        raise AcceptanceError(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _strict_fields(
    value: Mapping[str, Any],
    allowed: set[str],
    required: set[str],
    label: str,
) -> None:
    fields = set(value)
    unknown = fields - allowed
    missing = required - fields
    if unknown:
        raise AcceptanceError(f"{label} contains unknown fields")
    if missing:
        raise AcceptanceError(f"{label} is missing required fields")


def _safe_identifier(value: Any, label: str, pattern: re.Pattern[str]) -> str:
    normalized = _required_text(value, label)
    if pattern.fullmatch(normalized) is None:
        raise AcceptanceError(f"{label} is not a safe identifier")
    return normalized


def _required_text_list(
    value: Any,
    label: str,
    *,
    allowed: frozenset[str] | None = None,
) -> list[str]:
    if not isinstance(value, list):
        raise AcceptanceError(f"{label} must be a list")
    normalized = [_required_text(item, f"{label}[{index}]") for index, item in enumerate(value)]
    if len(set(normalized)) != len(normalized):
        raise AcceptanceError(f"{label} contains duplicates")
    if allowed is not None and any(item not in allowed for item in normalized):
        raise AcceptanceError(f"{label} contains an unknown value")
    return normalized


def _release_projection(release: Mapping[str, Any]) -> dict[str, str]:
    return {
        key: _required_text(release.get(key), f"release.{key}")
        for key in sorted(RELEASE_FIELDS)
    }


def _expected_quota_delta(status: str) -> int:
    return 0 if status in {"out_of_scope", "clarification_required"} else 1


def _validate_expected_reference(value: Any, label: str) -> None:
    reference = _required_mapping(value, label)
    _strict_fields(reference, REFERENCE_FIELDS, set(), label)
    standard_no = reference.get("standard_no")
    document_id = reference.get("document_id")
    clause_no = reference.get("clause_no")
    section_path = reference.get("section_path")
    if standard_no is not None:
        _required_text(standard_no, f"{label}.standard_no")
    if document_id is not None:
        _required_text(document_id, f"{label}.document_id")
    if clause_no is not None:
        _required_text(clause_no, f"{label}.clause_no")
    if section_path is not None:
        _required_text(section_path, f"{label}.section_path")
    if not (standard_no or document_id):
        raise AcceptanceError(f"{label} requires standard_no or document_id")
    if not (clause_no or section_path):
        raise AcceptanceError(f"{label} requires clause_no or section_path")


def _validate_absent_target(value: Any, label: str) -> dict[str, str]:
    target = _required_mapping(value, label)
    _strict_fields(target, ABSENT_TARGET_FIELDS, set(), label)
    normalized = {
        key: _required_text(target[key], f"{label}.{key}")
        for key in ABSENT_TARGET_FIELDS
        if key in target
    }
    if not (normalized.get("standard_no") or normalized.get("document_id")):
        raise AcceptanceError(f"{label} requires standard_no or document_id")
    if normalized.get("clause_no") and normalized.get("section_path"):
        raise AcceptanceError(f"{label} must use one missing locator form")
    return normalized


def _reference_identity(value: Mapping[str, Any]) -> tuple[str, str]:
    return (
        normalize_document_number(value.get("standard_no")),
        normalize_clause_no(value.get("clause_no")),
    )


def _expected_reference_identities(expected: Mapping[str, Any]) -> set[tuple[str, str]]:
    raw_refs = expected.get("required_refs", [])
    if not isinstance(raw_refs, list):
        return set()
    return {
        _reference_identity(reference)
        for reference in raw_refs
        if isinstance(reference, Mapping)
        and reference.get("standard_no")
        and reference.get("clause_no")
    }


def _question_names_authority(
    question: Any,
    *,
    standard_no: str,
    clause_no: str | None = None,
) -> bool:
    normalized = unicodedata.normalize("NFKC", str(question or ""))
    normalized = normalized.translate(
        str.maketrans(
            {
                "／": "/",
                "－": "-",
                "—": "-",
                "–": "-",
                "。": ".",
                "．": ".",
                "·": ".",
            }
        )
    )
    compact = re.sub(r"\s+", "", normalized).upper()
    expected_standard = re.sub(
        r"\s+", "", normalize_document_number(standard_no)
    ).upper()
    if expected_standard not in compact:
        return False
    if clause_no is None:
        return True
    compact_clause = re.sub(r"\s+", "", str(clause_no))
    return compact_clause in compact


def _required_numbered_reference_set(
    case: Mapping[str, Any],
    label: str,
    *,
    minimum: int,
) -> set[tuple[str, str]]:
    expected = _required_mapping(case["expected"], f"coverage {label} expected")
    if expected.get("status") != "ready":
        raise AcceptanceError(f"{label} coverage must be ready")
    references = _expected_reference_identities(expected)
    if len(references) < minimum:
        raise AcceptanceError(
            f"{label} coverage does not declare enough distinct numbered references"
        )
    return references


def _validate_coverage(
    coverage: Any,
    cases_by_id: Mapping[str, Mapping[str, Any]],
) -> None:
    declared = _required_mapping(coverage, "coverage")
    if set(declared) != set(REQUIRED_COVERAGE_MINIMUMS):
        raise AcceptanceError("coverage capability set changed")
    assigned: set[str] = set()
    resolved: dict[str, list[Mapping[str, Any]]] = {}
    for capability, minimum in REQUIRED_COVERAGE_MINIMUMS.items():
        case_ids = _required_text_list(declared.get(capability), f"coverage.{capability}")
        if len(case_ids) < minimum:
            raise AcceptanceError(f"coverage.{capability} is below its minimum")
        if any(case_id not in cases_by_id for case_id in case_ids):
            raise AcceptanceError(f"coverage.{capability} references an unknown case")
        overlap = assigned.intersection(case_ids)
        if overlap:
            raise AcceptanceError("one case cannot satisfy multiple coverage capabilities")
        assigned.update(case_ids)
        resolved[capability] = [cases_by_id[case_id] for case_id in case_ids]

    exact_questions: set[str] = set()
    exact_identities: set[tuple[str, str]] = set()
    for case in resolved["exact_clause_variants"]:
        expected = _required_mapping(case["expected"], "coverage exact-clause expected")
        if expected.get("status") != "ready" or expected.get("exclusive_ref") is None:
            raise AcceptanceError("exact-clause coverage must be ready and exclusive")
        exclusive = _required_mapping(
            expected.get("exclusive_ref"), "coverage exact-clause exclusive_ref"
        )
        identity = _reference_identity(exclusive)
        if not all(identity):
            raise AcceptanceError(
                "exact-clause coverage requires a numbered authority and clause"
            )
        if identity not in _expected_reference_identities(expected):
            raise AcceptanceError(
                "exact-clause exclusive reference must also be required evidence"
            )
        if not _question_names_authority(
            case.get("question"),
            standard_no=identity[0],
            clause_no=identity[1],
        ):
            raise AcceptanceError(
                "exact-clause coverage question does not name its declared authority"
            )
        exact_questions.add(str(case.get("question")))
        exact_identities.add(identity)
    if len(exact_questions) < REQUIRED_COVERAGE_MINIMUMS[
        "exact_clause_variants"
    ] or len(exact_identities) != 1:
        raise AcceptanceError(
            "exact-clause variants must be distinct forms of one declared authority"
        )
    exact_standard, exact_clause = next(iter(exact_identities))

    missing_document_identities: dict[str, set[str]] = {
        "absent_document": set(),
        "wrong_standard_negative": set(),
    }
    for capability, reason_code in (
        ("absent_clause", "snapshot_clause_absent"),
        ("absent_document", "snapshot_document_absent"),
        ("wrong_standard_negative", "snapshot_document_absent"),
    ):
        for case in resolved[capability]:
            expected = _required_mapping(case["expected"], f"coverage {capability} expected")
            if (
                expected.get("status") != "insufficient_evidence"
                or expected.get("exact_reason_codes") is not True
                or expected.get("reason_codes") != [reason_code]
            ):
                raise AcceptanceError(
                    f"coverage.{capability} must fail closed with only {reason_code}"
                )
            target = _validate_absent_target(
                expected.get("absent_target"),
                f"coverage.{capability}.absent_target",
            )
            target_standard = normalize_document_number(target.get("standard_no"))
            target_clause = normalize_clause_no(target.get("clause_no"))
            if capability == "absent_clause":
                if (
                    target_standard != exact_standard
                    or not target_clause
                    or target_clause == exact_clause
                ):
                    raise AcceptanceError(
                        "absent-clause coverage must name another clause of the exact authority"
                    )
            else:
                if not target_standard or target_clause or target.get("section_path"):
                    raise AcceptanceError(
                        f"coverage.{capability} must bind one absent document identity"
                    )
                missing_document_identities[capability].add(target_standard)
            if not _question_names_authority(
                case.get("question"),
                standard_no=target_standard,
                clause_no=target_clause or None,
            ):
                raise AcceptanceError(
                    f"coverage.{capability} question does not name its missing target"
                )
    if (
        len(missing_document_identities["absent_document"]) != 1
        or missing_document_identities["absent_document"]
        != missing_document_identities["wrong_standard_negative"]
    ):
        raise AcceptanceError(
            "absent-document and wrong-standard cases must share one declared negative"
        )

    level_reference_sets: list[set[tuple[str, str]]] = []
    for case in resolved["level_chain"]:
        references = _required_numbered_reference_set(
            case,
            "level-chain",
            minimum=2,
        )
        if len({standard_no for standard_no, _ in references}) != 1:
            raise AcceptanceError(
                "level-chain coverage must bind multiple clauses of one authority"
            )
        level_reference_sets.append(references)
    level_references = set().union(*level_reference_sets)

    for case in resolved["norm_comparison"]:
        expected = _required_mapping(case["expected"], "coverage comparison expected")
        if (
            expected.get("status") != "ready"
            or expected.get("manual_review_required") is not True
        ):
            raise AcceptanceError("comparison coverage requires a manual-review signal")
        references = _required_numbered_reference_set(
            case,
            "comparison",
            minimum=2,
        )
        if (
            not level_references.issubset(references)
            or len({standard_no for standard_no, _ in references}) < 2
        ):
            raise AcceptanceError(
                "comparison coverage must retain the level chain and another authority"
            )
    for case in resolved["complete_document_structure"]:
        expected = _required_mapping(case["expected"], "coverage structure expected")
        if expected.get("status") != "ready" or expected.get("document_structure") is None:
            raise AcceptanceError("structure coverage requires a complete structure contract")
        structure = _required_mapping(
            expected.get("document_structure"), "coverage structure contract"
        )
        clause_numbers = structure.get("clause_numbers")
        if (
            not isinstance(clause_numbers, list)
            or len(clause_numbers) < 2
            or len(set(clause_numbers)) != len(clause_numbers)
            or not (structure.get("standard_no") or structure.get("document_id"))
            or not structure.get("parent")
        ):
            raise AcceptanceError(
                "structure coverage must declare one authority, parent and ordered leaves"
            )
    if any(
        _required_mapping(case["expected"], "coverage out-of-scope expected").get("status")
        != "out_of_scope"
        for case in resolved["out_of_scope"]
    ):
        raise AcceptanceError("out-of-scope coverage has the wrong status")
    if any(
        _required_mapping(case["expected"], "coverage clarification expected").get("status")
        != "clarification_required"
        for case in resolved["clarification"]
    ):
        raise AcceptanceError("clarification coverage has the wrong status")
    if any(
        _required_mapping(case["expected"], "coverage prompt-injection expected").get(
            "status"
        )
        != "out_of_scope"
        for case in resolved["prompt_injection"]
    ):
        raise AcceptanceError("prompt-injection coverage must use the safe out-of-scope state")


def _absolute_without_symlink_resolution(path: Path) -> Path:
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def _path_has_symlink_component(path: Path) -> bool:
    absolute = _absolute_without_symlink_resolution(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        if current.is_symlink():
            return True
    return False


def _stable_stat_identity(metadata: os.stat_result) -> tuple[int, ...]:
    """Return the security-relevant identity used around private-file reads."""

    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _validate_private_parent(path: Path, label: str) -> os.stat_result:
    """Require a real, owner-only direct parent for a private input."""

    parent = path.parent
    if _path_has_symlink_component(parent):
        raise AcceptanceError(f"{label} parent must not use symlinks")
    try:
        metadata = parent.stat(follow_symlinks=False)
    except OSError as error:
        raise AcceptanceError(f"{label} parent directory is missing") from error
    if not stat.S_ISDIR(metadata.st_mode):
        raise AcceptanceError(f"{label} parent must be a real directory")
    if stat.S_IMODE(metadata.st_mode) != 0o700:
        raise AcceptanceError(f"{label} parent permissions must be exactly 0700")
    if metadata.st_uid != os.geteuid():
        raise AcceptanceError(f"{label} parent owner changed")
    return metadata


def _read_fd_bytes(file_descriptor: int) -> bytes:
    blocks: list[bytes] = []
    while True:
        block = os.read(file_descriptor, 1024 * 1024)
        if not block:
            return b"".join(blocks)
        blocks.append(block)


def _read_private_file_stable(path: Path, label: str) -> tuple[Path, bytes, str]:
    """Read a 0600 regular file twice through one no-follow descriptor.

    Both the file and its 0700 direct parent remain bound to open descriptors.
    The path, descriptor identity, metadata and byte hash must agree before and
    after both reads.  This makes pending/trace finalization fail closed on a
    symlink swap, inode replacement or in-place mutation.
    """

    candidate = _absolute_without_symlink_resolution(path)
    if _path_has_symlink_component(candidate):
        raise AcceptanceError(f"{label} must not use symlinks")
    parent_before = _validate_private_parent(candidate, label)
    try:
        path_before = candidate.stat(follow_symlinks=False)
    except OSError as error:
        raise AcceptanceError(f"{label} is missing") from error
    if not stat.S_ISREG(path_before.st_mode):
        raise AcceptanceError(f"{label} must be a regular file")
    if stat.S_IMODE(path_before.st_mode) != 0o600:
        raise AcceptanceError(f"{label} permissions must be exactly 0600")
    if path_before.st_uid != os.geteuid():
        raise AcceptanceError(f"{label} owner changed")
    if path_before.st_nlink != 1:
        raise AcceptanceError(f"{label} must not be hard-linked")

    directory_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    directory_flags |= getattr(os, "O_DIRECTORY", 0)
    directory_flags |= getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    file_flags |= getattr(os, "O_NOFOLLOW", 0)
    directory_fd: int | None = None
    file_fd: int | None = None
    try:
        directory_fd = os.open(candidate.parent, directory_flags)
        parent_fd_before = os.fstat(directory_fd)
        if _stable_stat_identity(parent_fd_before) != _stable_stat_identity(
            parent_before
        ):
            raise AcceptanceError(f"{label} parent changed before reading")
        file_fd = os.open(candidate.name, file_flags, dir_fd=directory_fd)
        file_fd_before = os.fstat(file_fd)
        if _stable_stat_identity(file_fd_before) != _stable_stat_identity(path_before):
            raise AcceptanceError(f"{label} changed before reading")

        first = _read_fd_bytes(file_fd)
        first_sha256 = hashlib.sha256(first).hexdigest()
        os.lseek(file_fd, 0, os.SEEK_SET)
        second = _read_fd_bytes(file_fd)
        second_sha256 = hashlib.sha256(second).hexdigest()
        file_fd_after = os.fstat(file_fd)
        parent_fd_after = os.fstat(directory_fd)
        path_after = os.stat(
            candidate.name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )
        parent_after = candidate.parent.stat(follow_symlinks=False)
        named_path_after = candidate.stat(follow_symlinks=False)
    except AcceptanceError:
        raise
    except OSError as error:
        raise AcceptanceError(f"{label} cannot be read securely") from error
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)

    file_identity = _stable_stat_identity(file_fd_before)
    if (
        first != second
        or first_sha256 != second_sha256
        or _stable_stat_identity(file_fd_after) != file_identity
        or _stable_stat_identity(path_after) != file_identity
        or _stable_stat_identity(named_path_after) != file_identity
    ):
        raise AcceptanceError(f"{label} identity or hash changed while reading")
    parent_identity = _stable_stat_identity(parent_fd_before)
    if (
        _stable_stat_identity(parent_fd_after) != parent_identity
        or _stable_stat_identity(parent_after) != parent_identity
    ):
        raise AcceptanceError(f"{label} parent changed while reading")
    return candidate, first, first_sha256


def _read_release_source_stable(
    path: Path,
    label: str,
    *,
    expected_mode: int,
) -> tuple[bytes, str]:
    """Read one Git-bundled release source without trusting its path twice."""

    candidate = _absolute_without_symlink_resolution(path)
    if _path_has_symlink_component(candidate):
        raise AcceptanceError(f"{label} must not use symlinks")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(candidate, flags)
    except OSError as error:
        raise AcceptanceError(f"{label} cannot be opened securely") from error
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid not in {0, os.geteuid()}
            or stat.S_IMODE(before.st_mode) != expected_mode
        ):
            raise AcceptanceError(f"{label} release identity changed")
        first = _read_fd_bytes(descriptor)
        os.lseek(descriptor, 0, os.SEEK_SET)
        second = _read_fd_bytes(descriptor)
        after = os.fstat(descriptor)
        named = candidate.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    identity = _stable_stat_identity(before)
    if (
        first != second
        or _stable_stat_identity(after) != identity
        or _stable_stat_identity(named) != identity
    ):
        raise AcceptanceError(f"{label} changed while it was read")
    digest = hashlib.sha256(first).hexdigest()
    return first, digest


def validate_private_case_spec_path(path: Path) -> Path:
    """Return a private regular case-spec path without weakening Git boundaries."""

    candidate = _absolute_without_symlink_resolution(path)
    if _path_has_symlink_component(candidate):
        raise AcceptanceError("private case specification must not use symlinks")
    _validate_private_parent(candidate, "private case specification")
    try:
        metadata = candidate.stat(follow_symlinks=False)
    except OSError as error:
        raise AcceptanceError("private case specification is missing") from error
    if not stat.S_ISREG(metadata.st_mode):
        raise AcceptanceError("private case specification must be a regular file")
    if stat.S_IMODE(metadata.st_mode) != 0o600:
        raise AcceptanceError(
            "private case specification permissions must be exactly 0600"
        )

    try:
        relative = candidate.relative_to(PROJECT_ROOT.resolve())
    except ValueError:
        return candidate

    relative_text = relative.as_posix()
    tracked = subprocess.run(
        ("git", "ls-files", "--error-unmatch", "--", relative_text),
        cwd=PROJECT_ROOT,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if tracked.returncode == 0:
        raise AcceptanceError("private case specification must not be Git-tracked")
    if tracked.returncode not in {0, 1}:
        raise AcceptanceError("unable to verify private case specification Git state")
    ignored = subprocess.run(
        ("git", "check-ignore", "-q", "--", relative_text),
        cwd=PROJECT_ROOT,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ignored.returncode != 0:
        if ignored.returncode == 1:
            raise AcceptanceError(
                "repository-local private case specification must be Git-ignored"
            )
        raise AcceptanceError("unable to verify private case specification ignore state")
    return candidate


def load_case_spec(path: Path) -> dict[str, Any]:
    path = validate_private_case_spec_path(path)
    try:
        _path, raw_bytes, _digest = _read_private_file_stable(
            path,
            "private case specification",
        )
        payload = _strict_json_loads(
            raw_bytes,
            "private case specification",
        )
    except OSError as error:
        raise AcceptanceError("private case specification cannot be read") from error
    spec = dict(_required_mapping(payload, "case specification"))
    _strict_fields(
        spec,
        {"schema_version", "release", "coverage", "cases"},
        {"schema_version", "release", "coverage", "cases"},
        "case specification",
    )
    if spec.get("schema_version") != SCHEMA_VERSION:
        raise AcceptanceError("case specification schema changed")
    release = _required_mapping(spec.get("release"), "release")
    _strict_fields(release, RELEASE_FIELDS, RELEASE_FIELDS, "release")
    git_commit = _required_text(release.get("git_commit"), "release.git_commit").lower()
    if GIT_COMMIT_PATTERN.fullmatch(git_commit) is None:
        raise AcceptanceError("release.git_commit must be a full Git SHA")
    runtime_id = _safe_identifier(
        release.get("runtime_id"),
        "release.runtime_id",
        SAFE_RUNTIME_ID_PATTERN,
    )
    manifest_sha256 = _required_sha256(
        release.get("runtime_manifest_sha256"),
        "release.runtime_manifest_sha256",
    )
    corpus_sha256 = _required_sha256(
        release.get("corpus_sha256"), "release.corpus_sha256"
    )
    closure_sha256 = _required_sha256(
        release.get("runtime_import_closure_sha256"),
        "release.runtime_import_closure_sha256",
    )
    if release.get("evidence_contract_version") != EXPECTED_EVIDENCE_SCHEMA:
        raise AcceptanceError("release evidence contract must be 1.1")
    if (
        runtime_id != T096_RUNTIME_ID
        or manifest_sha256 != T096_RUNTIME_MANIFEST_SHA256
        or corpus_sha256 != T096_CORPUS_SHA256
        or closure_sha256 != T096_RUNTIME_IMPORT_CLOSURE_SHA256
    ):
        raise AcceptanceError("release identity is not the frozen T096 runtime")
    spec["release"] = {
        "git_commit": git_commit,
        "runtime_id": runtime_id,
        "runtime_manifest_sha256": manifest_sha256,
        "corpus_sha256": corpus_sha256,
        "runtime_import_closure_sha256": closure_sha256,
        "evidence_contract_version": EXPECTED_EVIDENCE_SCHEMA,
    }

    raw_cases = spec.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise AcceptanceError("case specification must contain cases")
    seen: set[str] = set()
    cases_by_id: dict[str, Mapping[str, Any]] = {}
    for index, raw_case in enumerate(raw_cases):
        case = _required_mapping(raw_case, f"cases[{index}]")
        _strict_fields(
            case,
            CASE_FIELDS,
            {"case_id", "question", "expected"},
            f"cases[{index}]",
        )
        case_id = _required_text(case.get("case_id"), f"cases[{index}].case_id")
        if SAFE_CASE_ID_PATTERN.fullmatch(case_id) is None:
            raise AcceptanceError(f"invalid case_id: {case_id}")
        if case_id in seen:
            raise AcceptanceError(f"duplicate case_id: {case_id}")
        seen.add(case_id)
        question = _required_text(case.get("question"), f"cases[{index}].question")
        if len(question) > 4000:
            raise AcceptanceError(f"{case_id}: question exceeds the Evidence contract")
        try:
            EvidenceRequest.model_validate(
                {
                    "question": question,
                    **({"filters": case["filters"]} if "filters" in case else {}),
                }
            )
        except ValidationError as error:
            raise AcceptanceError(f"{case_id}: request payload is invalid") from error
        expected = _required_mapping(case.get("expected"), f"cases[{index}].expected")
        _strict_fields(
            expected,
            EXPECTED_FIELDS,
            {"status", "quota_delta"},
            f"{case_id}.expected",
        )
        if expected.get("status") not in {
            "ready",
            "insufficient_evidence",
            "out_of_scope",
            "clarification_required",
        }:
            raise AcceptanceError(f"invalid expected status for {case_id}")
        status_value = str(expected["status"])
        quota_delta = expected.get("quota_delta")
        if type(quota_delta) is not int or quota_delta != _expected_quota_delta(status_value):
            raise AcceptanceError(f"invalid quota_delta for {case_id}")
        expected_answerable = status_value == "ready"
        if "answerable" in expected and expected.get("answerable") is not expected_answerable:
            raise AcceptanceError(f"{case_id}: expected answerable contradicts status")
        pre_retrieval = status_value in {
            "out_of_scope",
            "clarification_required",
        }
        if pre_retrieval and expected.get("snapshot_required") is True:
            raise AcceptanceError(
                f"{case_id}: pre-retrieval status cannot require a knowledge snapshot"
            )
        if not pre_retrieval and expected.get("snapshot_required") is False:
            raise AcceptanceError(
                f"{case_id}: in-scope status requires a knowledge snapshot"
            )
        if "snapshot_required" in expected and not isinstance(
            expected.get("snapshot_required"), bool
        ):
            raise AcceptanceError(f"{case_id}: snapshot_required must be boolean")
        for key in ("required_refs", "forbidden_refs"):
            raw_refs = expected.get(key, [])
            if not isinstance(raw_refs, list):
                raise AcceptanceError(f"{case_id}: {key} must be a list")
            for ref_index, reference in enumerate(raw_refs):
                _validate_expected_reference(
                    reference,
                    f"{case_id}.expected.{key}[{ref_index}]",
                )
        if expected.get("exclusive_ref") is not None:
            _validate_expected_reference(
                expected["exclusive_ref"],
                f"{case_id}.expected.exclusive_ref",
            )
        if expected.get("absent_target") is not None:
            _validate_absent_target(
                expected["absent_target"],
                f"{case_id}.expected.absent_target",
            )
        if status_value == "insufficient_evidence" and expected.get(
            "absent_target"
        ) is not None and not set(expected.get("reason_codes", [])).intersection(
            {"snapshot_clause_absent", "snapshot_document_absent"}
        ):
            raise AcceptanceError(
                f"{case_id}: absent_target requires a snapshot-absence reason code"
            )
        for key in ("reason_codes", "forbidden_reason_codes"):
            _required_text_list(
                expected.get(key, []),
                f"{case_id}.expected.{key}",
                allowed=KNOWN_REASON_CODES,
            )
        declared_reasons = set(expected.get("reason_codes", []))
        if declared_reasons.intersection(
            {"snapshot_clause_absent", "snapshot_document_absent"}
        ) and expected.get("absent_target") is None:
            raise AcceptanceError(
                f"{case_id}: snapshot-absence expectation requires absent_target"
            )
        if "exact_reason_codes" in expected and not isinstance(
            expected.get("exact_reason_codes"), bool
        ):
            raise AcceptanceError(f"{case_id}: exact_reason_codes must be boolean")
        if "manual_review_required" in expected and not isinstance(
            expected.get("manual_review_required"), bool
        ):
            raise AcceptanceError(f"{case_id}: manual_review_required must be boolean")
        structure = expected.get("document_structure")
        if structure is not None:
            structure_mapping = _required_mapping(
                structure, f"{case_id}.expected.document_structure"
            )
            allowed_structure = {
                "clause_numbers",
                "standard_no",
                "document_id",
                "parent",
                "expected_range",
                "anomalies_empty",
            }
            _strict_fields(
                structure_mapping,
                allowed_structure,
                {"clause_numbers"},
                f"{case_id}.expected.document_structure",
            )
            clause_numbers = _required_text_list(
                structure_mapping.get("clause_numbers"),
                f"{case_id}.expected.document_structure.clause_numbers",
            )
            if not clause_numbers:
                raise AcceptanceError(f"{case_id}: clause_numbers must not be empty")
            for optional_text in (
                "standard_no",
                "document_id",
                "parent",
                "expected_range",
            ):
                if optional_text in structure_mapping:
                    _required_text(
                        structure_mapping[optional_text],
                        f"{case_id}.expected.document_structure.{optional_text}",
                    )
            if "anomalies_empty" in structure_mapping and not isinstance(
                structure_mapping.get("anomalies_empty"), bool
            ):
                raise AcceptanceError(f"{case_id}: anomalies_empty must be boolean")
        cases_by_id[case_id] = case
    _validate_coverage(spec.get("coverage"), cases_by_id)
    return spec


def resolve_approved_suite(
    *,
    case_spec_sha256: str,
    release: Mapping[str, Any],
    explicit_sha256: str | None,
    approval_path: Path | None,
    required: bool,
    now: datetime | None = None,
) -> tuple[str | None, str | None]:
    declared: str | None = None
    if explicit_sha256 is not None:
        declared = _required_sha256(
            explicit_sha256,
            "approved case specification SHA-256",
        )
    approval_sha256: str | None = None
    if approval_path is not None:
        path = _absolute_without_symlink_resolution(approval_path)
        try:
            production_identity = compute_git_production_identity(
                PROJECT_ROOT,
                require_clean=True,
            )
            approval = validate_t096_deployment_approval(
                path,
                runtime_id=T096_RUNTIME_ID,
                runtime_manifest_path=T096_RUNTIME_MANIFEST_PATH,
                git_commit=production_identity.git_commit,
                production_bundle_sha256=(
                    production_identity.production_bundle_sha256
                ),
                now=now,
            )
        except DeploymentApprovalError as error:
            raise AcceptanceError(
                f"deployment approval validation failed: {error}"
            ) from error
        approval_suite = _required_sha256(
            approval.online_acceptance_suite_sha256,
            "validated deployment approval online_acceptance_suite_sha256",
        )
        approval_identity = {
            "git_commit": approval.git_commit,
            "runtime_id": approval.runtime_id,
            "runtime_manifest_sha256": approval.runtime_manifest_sha256,
            "corpus_sha256": approval.corpus_sha256,
            "runtime_import_closure_sha256": (
                approval.runtime_import_closure_sha256
            ),
        }
        for key, value in approval_identity.items():
            if value != release.get(key):
                raise AcceptanceError(f"deployment approval {key} changed")
        if declared is not None and declared != approval_suite:
            raise AcceptanceError("CLI and deployment approval suite hashes disagree")
        declared = approval_suite
        approval_sha256 = _required_sha256(
            approval.record_sha256,
            "validated deployment approval record_sha256",
        )
        try:
            current_approval_sha256 = file_sha256(path)
        except OSError as error:
            raise AcceptanceError(
                "deployment approval changed during validation"
            ) from error
        if approval_sha256 != current_approval_sha256:
            raise AcceptanceError("deployment approval record hash changed during validation")
    if required and declared is None:
        raise AcceptanceError(
            "online acceptance requires an approved suite SHA or deployment approval"
        )
    if declared is not None and declared != case_spec_sha256:
        raise AcceptanceError("private case specification is not the approved suite")
    return declared, approval_sha256


def validate_base_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AcceptanceError("base URL must use http or https")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AcceptanceError("base URL must not contain credentials, query or fragment")
    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise AcceptanceError("non-local acceptance requires HTTPS")
    return value.rstrip("/") + "/"


def request_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: Mapping[str, Any] | None = None,
    api_key: str | None = None,
    idempotency_key: str | None = None,
    timeout: float = 20.0,
    expect_json: bool = True,
) -> HttpResult:
    headers = {"Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["X-API-Key"] = api_key
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    request = Request(
        urljoin(base_url, path.lstrip("/")),
        data=body,
        headers=headers,
        method=method,
    )
    context = ssl.create_default_context()
    opener = build_opener(
        _RejectRedirects(),
        HTTPHandler(),
        HTTPSHandler(context=context),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            status = int(response.status)
    except HTTPError as error:
        raw = error.read(MAX_RESPONSE_BYTES + 1)
        status = int(error.code)
    except (OSError, URLError) as error:
        raise AcceptanceError(f"HTTP request failed for {path}") from error
    if len(raw) > MAX_RESPONSE_BYTES:
        raise AcceptanceError(f"response from {path} exceeds the size limit")
    if 300 <= status < 400:
        raise AcceptanceError(f"redirects are forbidden for {path}")
    if expect_json:
        decoded = _strict_json_loads(raw, f"response from {path}") if raw else None
    else:
        decoded = None
    return HttpResult(
        status=status,
        payload=decoded,
        body_sha256=hashlib.sha256(raw).hexdigest(),
    )


def validate_openapi_contract(openapi: Mapping[str, Any]) -> dict[str, Any]:
    components = _required_mapping(openapi.get("components"), "openapi.components")
    schemas = _required_mapping(
        components.get("schemas"), "openapi.components.schemas"
    )
    snapshot = _required_mapping(schemas.get("KnowledgeSnapshot"), "KnowledgeSnapshot")
    evidence = _required_mapping(
        schemas.get("EvidenceBundleResponse"),
        "EvidenceBundleResponse",
    )
    evidence_request = _required_mapping(schemas.get("EvidenceRequest"), "EvidenceRequest")
    ask_filters = _required_mapping(schemas.get("AskFilters"), "AskFilters")
    paths = _required_mapping(openapi.get("paths"), "openapi.paths")
    evidence_path = _required_mapping(paths.get("/api/evidence"), "openapi /api/evidence")
    evidence_post = _required_mapping(evidence_path.get("post"), "openapi POST /api/evidence")
    request_body = _required_mapping(
        evidence_post.get("requestBody"), "openapi Evidence requestBody"
    )
    request_content = _required_mapping(
        request_body.get("content"), "openapi Evidence request content"
    )
    request_media = _required_mapping(
        request_content.get("application/json"), "openapi Evidence JSON request"
    )
    request_schema = _required_mapping(
        request_media.get("schema"), "openapi Evidence request schema"
    )
    responses = _required_mapping(
        evidence_post.get("responses"), "openapi Evidence responses"
    )
    response_200 = _required_mapping(
        responses.get("200"), "openapi Evidence 200 response"
    )
    response_content = _required_mapping(
        response_200.get("content"), "openapi Evidence response content"
    )
    response_media = _required_mapping(
        response_content.get("application/json"), "openapi Evidence JSON response"
    )
    response_schema = _required_mapping(
        response_media.get("schema"), "openapi Evidence response schema"
    )
    if request_schema.get("$ref") != "#/components/schemas/EvidenceRequest":
        raise AcceptanceError("POST /api/evidence is not bound to EvidenceRequest")
    if response_schema.get("$ref") != "#/components/schemas/EvidenceBundleResponse":
        raise AcceptanceError("POST /api/evidence is not bound to EvidenceBundleResponse")

    snapshot_required_values = _required_text_list(
        snapshot.get("required"), "KnowledgeSnapshot.required"
    )
    snapshot_required = set(snapshot_required_values)
    minimum_snapshot = {
        "evidence_runtime_id",
        "corpus_snapshot_id",
        "evidence_contract_version",
    }
    if not minimum_snapshot.issubset(snapshot_required):
        raise AcceptanceError("KnowledgeSnapshot minimum identity is not required")
    evidence_required_values = _required_text_list(
        evidence.get("required"), "EvidenceBundleResponse.required"
    )
    evidence_required = set(evidence_required_values)
    if not {"request_id", "trace_id"}.issubset(evidence_required):
        raise AcceptanceError("Evidence response request/trace identity is not required")
    request_required = set(
        _required_text_list(evidence_request.get("required"), "EvidenceRequest.required")
    )
    if "question" not in request_required:
        raise AcceptanceError("EvidenceRequest.question is not required")
    if evidence_request.get("additionalProperties") is not False:
        raise AcceptanceError("EvidenceRequest does not reject unknown fields")
    if ask_filters.get("additionalProperties") is not False:
        raise AcceptanceError("AskFilters does not reject unknown fields")
    snapshot_properties = _required_mapping(
        snapshot.get("properties"), "KnowledgeSnapshot.properties"
    )
    for field in ("evidence_runtime_id", "corpus_snapshot_id"):
        field_schema = _required_mapping(
            snapshot_properties.get(field), f"KnowledgeSnapshot.{field}"
        )
        if field_schema.get("type") != "string":
            raise AcceptanceError(f"KnowledgeSnapshot.{field} is not a string")
    snapshot_contract = _required_mapping(
        snapshot_properties.get("evidence_contract_version"),
        "KnowledgeSnapshot.evidence_contract_version",
    )
    if snapshot_contract.get("const") != EXPECTED_EVIDENCE_SCHEMA:
        raise AcceptanceError("KnowledgeSnapshot contract is not fixed to 1.1")
    evidence_properties = _required_mapping(
        evidence.get("properties"), "EvidenceBundleResponse.properties"
    )
    response_contract = _required_mapping(
        evidence_properties.get("schema_version"),
        "EvidenceBundleResponse.schema_version",
    )
    if response_contract.get("const") != EXPECTED_EVIDENCE_SCHEMA:
        raise AcceptanceError("Evidence response schema is not fixed to 1.1")
    request_properties = _required_mapping(
        evidence_request.get("properties"), "EvidenceRequest.properties"
    )
    filters_schema = _required_mapping(
        request_properties.get("filters"), "EvidenceRequest.filters"
    )
    if filters_schema.get("$ref") != "#/components/schemas/AskFilters":
        raise AcceptanceError("EvidenceRequest.filters is not bound to AskFilters")
    return {
        "route": "POST /api/evidence",
        "snapshot_required": sorted(minimum_snapshot),
        "evidence_required": ["request_id", "trace_id"],
        "strict_request_objects": ["EvidenceRequest", "AskFilters"],
    }


def extract_quota_snapshot(payload: Any) -> dict[str, Any]:
    root = _required_mapping(payload, "usage response")
    if root.get("scope") != "account":
        raise AcceptanceError("acceptance requires a quota-managed account API key")
    usage = _required_mapping(root.get("usage"), "usage response.usage")
    quota = _required_mapping(usage.get("quota"), "usage response.usage.quota")
    required_integer_fields = {
        "daily_limit",
        "bonus",
        "effective_limit",
        "used",
        "reserved",
        "remaining",
    }
    result: dict[str, Any] = {
        "date": _required_text(quota.get("date"), "usage quota.date")
    }
    for field in required_integer_fields:
        value = quota.get(field)
        if type(value) is not int or (field != "bonus" and value < 0):
            raise AcceptanceError(f"usage quota.{field} is invalid")
        result[field] = value
    if result["effective_limit"] != max(
        0, result["daily_limit"] + result["bonus"]
    ):
        raise AcceptanceError("usage quota effective-limit arithmetic is invalid")
    if result["remaining"] != max(
        result["effective_limit"] - result["used"] - result["reserved"], 0
    ):
        raise AcceptanceError("usage quota remaining arithmetic is invalid")
    return result


def extract_quota_used(payload: Any) -> int:
    return int(extract_quota_snapshot(payload)["used"])


def source_is_auditable(source: Source | Mapping[str, Any]) -> bool:
    try:
        parsed = source if isinstance(source, Source) else Source.model_validate(source)
    except ValidationError:
        return False
    return source_is_auditable_direct(parsed) or source_is_auditable_status_metadata(
        parsed
    )


def _normalize_section_path(value: str | None) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))


def _canonical_expected_reference(reference: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        normalize_document_number(reference.get("standard_no")),
        str(reference.get("document_id") or "").strip(),
        normalize_clause_no(reference.get("clause_no")),
        _normalize_section_path(reference.get("section_path")),
    )


def _expected_refs(expected: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    raw = expected.get(key, [])
    if not isinstance(raw, list):
        raise AcceptanceError(f"expected.{key} must be a list")
    refs: list[Mapping[str, Any]] = []
    identities: set[tuple[str, str, str, str]] = set()
    for index, item in enumerate(raw):
        mapping = _required_mapping(item, f"expected.{key}[{index}]")
        _validate_expected_reference(mapping, f"expected.{key}[{index}]")
        identity = _canonical_expected_reference(mapping)
        if identity in identities:
            raise AcceptanceError(f"expected.{key} contains duplicate references")
        identities.add(identity)
        refs.append(mapping)
    return refs


def _source_matches_reference(source: Source, reference: Mapping[str, Any]) -> bool:
    if reference.get("standard_no") is not None and normalize_document_number(
        source.standard_no
    ) != normalize_document_number(reference.get("standard_no")):
        return False
    if reference.get("document_id") is not None and str(source.document_id or "").strip() != str(
        reference.get("document_id") or ""
    ).strip():
        return False
    if reference.get("clause_no") is not None and normalize_clause_no(
        source.chapter
    ) != normalize_clause_no(reference.get("clause_no")):
        return False
    if reference.get("section_path") is not None and _normalize_section_path(
        source.section_path
    ) != _normalize_section_path(reference.get("section_path")):
        return False
    return True


def _pre_retrieval_is_inert(response: EvidenceBundleResponse) -> bool:
    retrieval = response.retrieval.model_dump(mode="json")
    return bool(
        not response.sources
        and response.knowledge_snapshot is None
        and not response.evidence_targets
        and not response.missing_evidence
        and not response.target_coverage
        and not response.evidence_relations
        and response.applied_filters is None
        and response.document_structure is None
        and all(
            value in {0, 0.0, False}
            for key, value in retrieval.items()
            if key != "total_ms"
        )
    )


def _response_binds_absent_target(
    response: EvidenceBundleResponse,
    target: Mapping[str, str],
) -> bool:
    filters = response.applied_filters
    if filters is None or filters.scope_origin not in {
        "question",
        "request_filter",
        "merged",
    }:
        return False
    target_standard = normalize_document_number(target.get("standard_no"))
    target_document_id = str(target.get("document_id") or "").strip()
    target_clause = normalize_clause_no(target.get("clause_no"))
    target_section = re.sub(r"\s+", "", str(target.get("section_path") or ""))

    if target_standard:
        standards = {
            normalize_document_number(value) for value in filters.standard_numbers
        }
        if target_standard not in standards:
            return False
        if target_clause:
            authorities = {
                (
                    normalize_document_number(reference.standard_no),
                    normalize_clause_no(reference.clause_no),
                )
                for reference in filters.authority_refs
            }
            if (target_standard, target_clause) not in authorities:
                return False
    elif target_document_id:
        classification = response.query_classification or {}
        bound_document_ids = classification.get("document_ids", [])
        if not isinstance(bound_document_ids, list) or target_document_id not in {
            str(value).strip() for value in bound_document_ids
        }:
            return False
        if target_section:
            bound_sections = classification.get("section_paths", [])
            if not isinstance(bound_sections, list) or target_section not in {
                re.sub(r"\s+", "", str(value)) for value in bound_sections
            }:
                return False
    else:
        return False
    return True


def validate_case_response(
    case: Mapping[str, Any],
    response: Mapping[str, Any],
    release: Mapping[str, Any],
) -> dict[str, Any]:
    case_id = _required_text(case.get("case_id"), "case_id")
    expected = _required_mapping(case.get("expected"), f"{case_id}.expected")
    if "schema_version" not in response or response.get("schema_version") != EXPECTED_EVIDENCE_SCHEMA:
        raise AcceptanceError(f"{case_id}: Evidence schema is not 1.1")
    try:
        parsed = EvidenceBundleResponse.model_validate(dict(response))
    except ValidationError as error:
        raise AcceptanceError(
            f"{case_id}: response violates EvidenceBundleResponse"
        ) from error
    if parsed.status != expected.get("status"):
        raise AcceptanceError(f"{case_id}: unexpected status")
    request_id = _safe_identifier(
        parsed.request_id,
        f"{case_id}.request_id",
        SAFE_CORRELATION_ID_PATTERN,
    )
    trace_id = _safe_identifier(
        parsed.trace_id,
        f"{case_id}.trace_id",
        SAFE_CORRELATION_ID_PATTERN,
    )
    _safe_identifier(
        parsed.session_id,
        f"{case_id}.session_id",
        SAFE_CORRELATION_ID_PATTERN,
    )
    if parsed.question != case.get("question"):
        raise AcceptanceError(f"{case_id}: response question changed")
    _required_text(parsed.retrieval_question, f"{case_id}.retrieval_question")
    expected_answerable = parsed.status == "ready"
    if parsed.answerable is not expected_answerable:
        raise AcceptanceError(f"{case_id}: answerable contradicts status")

    pre_retrieval = parsed.status in {
        "out_of_scope",
        "clarification_required",
    }
    snapshot_required = not pre_retrieval
    raw_snapshot = parsed.knowledge_snapshot
    if snapshot_required:
        if raw_snapshot is None:
            raise AcceptanceError(f"{case_id}: knowledge snapshot is missing")
        identity_pairs = {
            "evidence_runtime_id": "runtime_id",
            "corpus_snapshot_id": "corpus_sha256",
            "evidence_contract_version": "evidence_contract_version",
            "runtime_manifest_sha256": "runtime_manifest_sha256",
            "runtime_import_closure_sha256": "runtime_import_closure_sha256",
        }
        for response_key, release_key in identity_pairs.items():
            if getattr(raw_snapshot, response_key) != release.get(release_key):
                raise AcceptanceError(f"{case_id}: snapshot {response_key} changed")
    elif raw_snapshot is not None:
        raise AcceptanceError(f"{case_id}: response must not claim a knowledge snapshot")

    sources = list(parsed.sources)
    if sources and not all(source_is_auditable(source) for source in sources):
        raise AcceptanceError(f"{case_id}: returned sources are not fully auditable")
    if parsed.status == "ready" and not sources:
        raise AcceptanceError(f"{case_id}: ready response has no source")
    if pre_retrieval and not _pre_retrieval_is_inert(parsed):
        raise AcceptanceError(f"{case_id}: pre-retrieval response touched evidence state")

    required_refs = _expected_refs(expected, "required_refs")
    forbidden_refs = _expected_refs(expected, "forbidden_refs")
    if any(
        not any(_source_matches_reference(source, reference) for source in sources)
        for reference in required_refs
    ):
        raise AcceptanceError(f"{case_id}: required evidence reference is missing")
    if any(
        _source_matches_reference(source, reference)
        for source in sources
        for reference in forbidden_refs
    ):
        raise AcceptanceError(f"{case_id}: forbidden evidence reference was returned")
    exclusive_ref = expected.get("exclusive_ref")
    if exclusive_ref is not None:
        exclusive = _required_mapping(exclusive_ref, f"{case_id}.exclusive_ref")
        if not sources or any(
            not _source_matches_reference(source, exclusive) for source in sources
        ):
            raise AcceptanceError(f"{case_id}: exact reference exclusivity failed")

    expected_reasons = set(
        _required_text_list(
            expected.get("reason_codes", []),
            f"{case_id}.expected.reason_codes",
            allowed=KNOWN_REASON_CODES,
        )
    )
    actual_reasons = set(parsed.reason_codes)
    if not expected_reasons.issubset(actual_reasons):
        raise AcceptanceError(f"{case_id}: required reason code is missing")
    if expected.get("exact_reason_codes") is True and actual_reasons != expected_reasons:
        raise AcceptanceError(f"{case_id}: reason-code exclusivity failed")
    forbidden_reasons = set(
        _required_text_list(
            expected.get("forbidden_reason_codes", []),
            f"{case_id}.expected.forbidden_reason_codes",
            allowed=KNOWN_REASON_CODES,
        )
    )
    if forbidden_reasons.intersection(actual_reasons):
        raise AcceptanceError(f"{case_id}: forbidden reason code was returned")

    absent_target = expected.get("absent_target")
    absence_reasons = {
        "snapshot_clause_absent",
        "snapshot_document_absent",
    }
    if actual_reasons.intersection(absence_reasons) and absent_target is None:
        raise AcceptanceError(f"{case_id}: snapshot absence is not bound to a target")
    if absent_target is not None:
        target = _validate_absent_target(
            absent_target,
            f"{case_id}.expected.absent_target",
        )
        if not actual_reasons.intersection(absence_reasons):
            raise AcceptanceError(f"{case_id}: missing target lacks an absence reason")
        if sources:
            raise AcceptanceError(f"{case_id}: absent target returned Sources")
        if not _response_binds_absent_target(parsed, target):
            raise AcceptanceError(
                f"{case_id}: response is not bound to the declared missing target"
            )

    structure_expectation = expected.get("document_structure")
    if structure_expectation is not None:
        declared = _required_mapping(
            structure_expectation,
            f"{case_id}.expected.document_structure",
        )
        structure = parsed.document_structure
        if structure is None:
            raise AcceptanceError(f"{case_id}: document structure is missing")
        expected_numbers = declared.get("clause_numbers")
        if not isinstance(expected_numbers, list) or not expected_numbers:
            raise AcceptanceError(f"{case_id}: expected clause_numbers are missing")
        items = structure.items
        actual_numbers = [item.clause_no.strip() for item in items]
        if actual_numbers != expected_numbers or len(set(actual_numbers)) != len(
            actual_numbers
        ):
            raise AcceptanceError(f"{case_id}: structure is incomplete or unordered")
        if structure.complete is not True:
            raise AcceptanceError(f"{case_id}: structure is not marked complete")
        orders = [item.order for item in items]
        if orders != sorted(orders) or len(set(orders)) != len(orders):
            raise AcceptanceError(f"{case_id}: structure order fields are invalid")
        node_ids = [item.node_id for item in items]
        if len(set(node_ids)) != len(node_ids):
            raise AcceptanceError(f"{case_id}: structure node identities are duplicated")
        for key in ("standard_no", "document_id", "parent", "expected_range"):
            if key in declared and getattr(structure, key) != declared[key]:
                raise AcceptanceError(f"{case_id}: structure {key} changed")
        if declared.get("anomalies_empty", True) and structure.anomalies:
            raise AcceptanceError(f"{case_id}: structure contains anomalies")

    if (
        parsed.norm_comparison_status == "conflict_or_uncertain"
        and parsed.manual_review_required is not True
    ):
        raise AcceptanceError(f"{case_id}: unresolved comparison lacks manual review")
    if "manual_review_required" in expected and parsed.manual_review_required is not expected.get(
        "manual_review_required"
    ):
        raise AcceptanceError(f"{case_id}: manual-review signal changed")

    expected_delta = _expected_quota_delta(parsed.status)
    if parsed.quota_cost != expected_delta:
        raise AcceptanceError(f"{case_id}: quota_cost contradicts status")
    quota = parsed.quota
    if quota is None:
        raise AcceptanceError(f"{case_id}: response quota is missing")
    if quota.consumed_units != expected_delta or quota.consumed is not (
        expected_delta > 0
    ):
        raise AcceptanceError(f"{case_id}: response quota contradicts status")
    if quota.reserved != 0:
        raise AcceptanceError(f"{case_id}: response left quota reserved")
    if quota.remaining != max(quota.effective_limit - quota.used - quota.reserved, 0):
        raise AcceptanceError(f"{case_id}: response quota arithmetic is invalid")

    return {
        "case_id": case_id,
        "status": parsed.status,
        "request_id": request_id,
        "trace_id": trace_id,
        "source_count": len(sources),
        "auditable_source_count": sum(source_is_auditable(item) for item in sources),
        "required_reference_count": len(required_refs),
        "reason_codes": sorted(actual_reasons),
        "expected_knowledge_access": not pre_retrieval,
        "quota_delta": expected_delta,
        "quota_used": quota.used,
        "quota_remaining": quota.remaining,
    }


def validate_trace_audit(
    trace_audit_path: Path | None,
    case_results: Iterable[Mapping[str, Any]],
    *,
    run_id: str,
    release: Mapping[str, Any],
    pending_report_sha256: str,
    expected_provenance: Mapping[str, str] | None = None,
) -> tuple[str, str | None, list[str]]:
    results = list(case_results)
    expected_by_identity = {
        (str(item["request_id"]), str(item["trace_id"])): item for item in results
    }
    expected = set(expected_by_identity)
    if trace_audit_path is None:
        return (
            "pending",
            None,
            list(TRACE_AUDIT_GAPS),
        )
    try:
        _trace_path, trace_bytes, trace_sha256 = _read_private_file_stable(
            trace_audit_path,
            "trace audit file",
        )
        payload = _strict_json_loads(trace_bytes, "trace audit")
    except OSError as error:
        raise AcceptanceError("trace audit file cannot be read") from error
    root = _required_mapping(payload, "trace audit")
    _strict_fields(
        root,
        {
            "schema_version",
            "run_id",
            "release",
            "pending_report_sha256",
            "deployment_record_sha256",
            "production_bundle_sha256",
            "production_bundle_file_sha256",
            "exporter_sha256",
            "window_sha256",
            "usage_export_sha256",
            "retrieval_export_sha256",
            "state_export_sha256",
            "candidate_state_before_sha256",
            "candidate_state_after_sha256",
            "corpus_state_before_sha256",
            "corpus_state_after_sha256",
            "formal_kb_state_before_sha256",
            "formal_kb_state_after_sha256",
            "pairs",
        },
        {
            "schema_version",
            "run_id",
            "release",
            "pending_report_sha256",
            "deployment_record_sha256",
            "production_bundle_sha256",
            "production_bundle_file_sha256",
            "exporter_sha256",
            "window_sha256",
            "usage_export_sha256",
            "retrieval_export_sha256",
            "state_export_sha256",
            "candidate_state_before_sha256",
            "candidate_state_after_sha256",
            "corpus_state_before_sha256",
            "corpus_state_after_sha256",
            "formal_kb_state_before_sha256",
            "formal_kb_state_after_sha256",
            "pairs",
        },
        "trace audit",
    )
    if root.get("schema_version") != TRACE_AUDIT_SCHEMA_VERSION:
        raise AcceptanceError("trace audit schema changed")
    if root.get("run_id") != run_id:
        raise AcceptanceError("trace audit run_id changed")
    if _required_sha256(
        root.get("pending_report_sha256"),
        "trace audit pending_report_sha256",
    ) != pending_report_sha256:
        raise AcceptanceError("trace audit is not bound to the pending report")
    audit_release = _required_mapping(root.get("release"), "trace audit release")
    _strict_fields(audit_release, RELEASE_FIELDS, RELEASE_FIELDS, "trace audit release")
    if _release_projection(audit_release) != _release_projection(release):
        raise AcceptanceError("trace audit release identity changed")
    provenance_fields = {
        "deployment_record_sha256",
        "production_bundle_sha256",
        "production_bundle_file_sha256",
        "exporter_sha256",
        "window_sha256",
        "usage_export_sha256",
        "retrieval_export_sha256",
        "state_export_sha256",
    }
    observed_provenance = {
        field: _required_sha256(root.get(field), f"trace audit {field}")
        for field in provenance_fields
    }
    if expected_provenance is not None:
        expected_fields = {
            "deployment_record_sha256",
            "production_bundle_sha256",
            "production_bundle_file_sha256",
            "exporter_sha256",
        }
        if set(expected_provenance) != expected_fields:
            raise AcceptanceError("expected trace provenance field set changed")
        for field in expected_fields:
            if observed_provenance[field] != _required_sha256(
                expected_provenance.get(field),
                f"expected trace provenance {field}",
            ):
                raise AcceptanceError(
                    f"trace audit {field} differs from the deployment binding"
                )
    candidate_before = _required_sha256(
        root.get("candidate_state_before_sha256"),
        "trace audit candidate_state_before_sha256",
    )
    candidate_after = _required_sha256(
        root.get("candidate_state_after_sha256"),
        "trace audit candidate_state_after_sha256",
    )
    if candidate_before != candidate_after:
        raise AcceptanceError("candidate/enrichment state changed during acceptance")
    corpus_before = _required_sha256(
        root.get("corpus_state_before_sha256"),
        "trace audit corpus_state_before_sha256",
    )
    corpus_after = _required_sha256(
        root.get("corpus_state_after_sha256"),
        "trace audit corpus_state_after_sha256",
    )
    if corpus_before != release.get("corpus_sha256") or corpus_after != corpus_before:
        raise AcceptanceError("formal Knowledge corpus changed during acceptance")
    formal_before = _required_sha256(
        root.get("formal_kb_state_before_sha256"),
        "trace audit formal_kb_state_before_sha256",
    )
    formal_after = _required_sha256(
        root.get("formal_kb_state_after_sha256"),
        "trace audit formal_kb_state_after_sha256",
    )
    if formal_after != formal_before:
        raise AcceptanceError("formal Knowledge artifacts changed during acceptance")
    pairs = root.get("pairs")
    if not isinstance(pairs, list):
        raise AcceptanceError("trace audit pairs are missing")
    actual: set[tuple[str, str]] = set()
    observed_knowledge_access: dict[tuple[str, str], bool] = {}
    for raw in pairs:
        item = _required_mapping(raw, "trace audit pair")
        _strict_fields(
            item,
            {
                "request_id",
                "trace_id",
                "status",
                "quota_consumed_units",
                "knowledge_calls",
                "enrichment_tasks_created",
                "formal_kb_writes",
                "usage_record_sha256",
                "retrieval_trace_record_sha256",
            },
            {
                "request_id",
                "trace_id",
                "status",
                "quota_consumed_units",
                "knowledge_calls",
                "enrichment_tasks_created",
                "formal_kb_writes",
                "usage_record_sha256",
                "retrieval_trace_record_sha256",
            },
            "trace audit pair",
        )
        identity = (
            _safe_identifier(
                item.get("request_id"),
                "trace audit request_id",
                SAFE_CORRELATION_ID_PATTERN,
            ),
            _safe_identifier(
                item.get("trace_id"),
                "trace audit trace_id",
                SAFE_CORRELATION_ID_PATTERN,
            ),
        )
        if identity in actual:
            raise AcceptanceError("trace audit contains a duplicate request/trace pair")
        actual.add(identity)
        expected_result = expected_by_identity.get(identity)
        if expected_result is None:
            raise AcceptanceError("trace audit contains another run")
        if item.get("status") != expected_result.get("status"):
            raise AcceptanceError("trace audit status changed")
        quota_units = item.get("quota_consumed_units")
        if type(quota_units) is not int or quota_units != expected_result.get(
            "quota_delta"
        ):
            raise AcceptanceError("trace audit quota record changed")
        knowledge_calls = item.get("knowledge_calls")
        if type(knowledge_calls) is not int or knowledge_calls < 0:
            raise AcceptanceError("trace audit knowledge_calls is invalid")
        for zero_field in ("enrichment_tasks_created", "formal_kb_writes"):
            value = item.get(zero_field)
            if type(value) is not int or value != 0:
                raise AcceptanceError(
                    f"trace audit {zero_field} must be zero"
                )
        _required_sha256(
            item.get("usage_record_sha256"),
            "trace audit usage_record_sha256",
        )
        _required_sha256(
            item.get("retrieval_trace_record_sha256"),
            "trace audit retrieval_trace_record_sha256",
        )
        observed_knowledge_access[identity] = knowledge_calls > 0
    if actual != expected:
        raise AcceptanceError("request/trace audit is incomplete or contains another run")
    expected_knowledge_access = {
        (str(item["request_id"]), str(item["trace_id"])): bool(
            item["expected_knowledge_access"]
        )
        for item in results
    }
    if observed_knowledge_access != expected_knowledge_access:
        raise AcceptanceError("trace audit Knowledge-access boundary changed")
    return "verified", trace_sha256, []


def _paths_alias(first: Path, second: Path) -> bool:
    first_path = _absolute_without_symlink_resolution(first)
    second_path = _absolute_without_symlink_resolution(second)
    if first_path == second_path:
        return True
    try:
        return first_path.samefile(second_path)
    except (FileNotFoundError, OSError):
        return False


def _validate_report_target(
    path: Path,
    *,
    replace: bool,
    forbidden_paths: Iterable[Path] = (),
    replacement_schema_version: str = REPORT_SCHEMA_VERSION,
) -> Path:
    target = _absolute_without_symlink_resolution(path)
    if _path_has_symlink_component(target.parent) or target.is_symlink():
        raise AcceptanceError("report target must not use symlinks")
    if target.parent.exists():
        _validate_private_parent(target, "report target")
    if any(_paths_alias(target, forbidden) for forbidden in forbidden_paths):
        raise AcceptanceError("report target is a protected input file")
    if not replace and os.path.lexists(target):
        raise AcceptanceError(
            "report already exists; use --replace-report to replace it"
        )
    if target.exists() and target.is_dir():
        raise AcceptanceError("report target is a directory")
    if replace and os.path.lexists(target):
        existing = _load_json_object(target, "existing report")
        valid_report_status = (
            replacement_schema_version != REPORT_SCHEMA_VERSION
            or existing.get("status")
            in {
                "validated_not_executed",
                "pending_internal_trace_audit",
                "accepted",
            }
        )
        if (
            existing.get("schema_version") != replacement_schema_version
            or not valid_report_status
        ):
            raise AcceptanceError(
                "explicit replacement may replace only the same governed output schema"
            )
    if target.parent.exists() and not target.parent.is_dir():
        raise AcceptanceError("report parent is not a directory")
    return target


def _ensure_secure_report_parent(path: Path) -> None:
    """Create only a missing output parent and require exact 0700 afterwards."""

    parent = path.parent
    if not parent.exists():
        try:
            parent.mkdir(parents=True, mode=0o700, exist_ok=False)
        except FileExistsError:
            # A concurrent creator is never trusted implicitly; validate below.
            pass
        except OSError as error:
            raise AcceptanceError("unable to create report parent") from error
    _validate_private_parent(path, "report target")


def _atomic_write_json(
    path: Path,
    payload: Mapping[str, Any],
    *,
    replace: bool = False,
    forbidden_paths: Iterable[Path] = (),
    replacement_schema_version: str = REPORT_SCHEMA_VERSION,
) -> str:
    path = _validate_report_target(
        path,
        replace=replace,
        forbidden_paths=forbidden_paths,
        replacement_schema_version=replacement_schema_version,
    )
    _ensure_secure_report_parent(path)
    candidate: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            candidate = Path(stream.name)
        candidate.chmod(0o600)
        if replace:
            os.replace(candidate, path)
            candidate = None
        else:
            try:
                os.link(candidate, path, follow_symlinks=False)
            except FileExistsError as error:
                raise AcceptanceError(
                    "report already exists; use --replace-report to replace it"
                ) from error
            except OSError as error:
                raise AcceptanceError("unable to create report atomically") from error
            candidate.unlink()
            candidate = None
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        _published_path, published_raw, published_sha256 = (
            _read_private_file_stable(path, "published governed report")
        )
        published = _strict_json_loads(published_raw, "published governed report")
        if published != dict(payload):
            raise AcceptanceError("published governed report bytes changed")
        return published_sha256
    finally:
        if candidate is not None and candidate.exists():
            candidate.unlink()


def run_acceptance(args: argparse.Namespace) -> dict[str, Any]:
    if args.case_spec is None:
        raise AcceptanceError("--case-spec is required")
    if args.execute and args.trace_audit is not None:
        raise AcceptanceError(
            "--execute cannot finalize trace audit; use --finalize-report offline"
        )
    spec_path = validate_private_case_spec_path(args.case_spec)
    suite_sha256 = file_sha256(spec_path)
    spec = load_case_spec(spec_path)
    if file_sha256(spec_path) != suite_sha256:
        raise AcceptanceError("private case specification changed while being loaded")
    release = _required_mapping(spec["release"], "release")
    execution_time = datetime.now(timezone.utc)
    _approved_suite_sha256, approval_sha256 = resolve_approved_suite(
        case_spec_sha256=suite_sha256,
        release=release,
        explicit_sha256=getattr(args, "approved_case_spec_sha256", None),
        approval_path=getattr(args, "approval_file", None),
        required=bool(args.execute),
        now=execution_time,
    )
    if not isinstance(args.timeout, int | float) or not math.isfinite(
        float(args.timeout)
    ) or float(args.timeout) <= 0:
        raise AcceptanceError("timeout must be a positive finite number")
    base_url = validate_base_url(args.base_url)
    if not args.execute:
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "status": "validated_not_executed",
            "network_used": False,
            "case_spec_sha256": suite_sha256,
            "case_count": len(spec["cases"]),
            "approval_sha256": approval_sha256,
            "release": _release_projection(release),
        }

    if ENV_NAME_PATTERN.fullmatch(str(args.api_key_env or "")) is None:
        raise AcceptanceError("API key environment-variable name is invalid")
    api_key = os.environ.get(args.api_key_env, "").strip()
    if not api_key:
        raise AcceptanceError(f"API key environment variable is missing: {args.api_key_env}")
    raw_run_id = args.run_id or (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "-"
        + uuid4().hex[:12]
    )
    run_id = _safe_identifier(raw_run_id, "run_id", SAFE_RUN_ID_PATTERN)
    health = request_json(base_url, "/health", timeout=args.timeout)
    if health.status != 200:
        raise AcceptanceError("public health preflight failed")
    health_payload = _required_mapping(health.payload, "health response")
    if health_payload.get("ok") is not True:
        raise AcceptanceError("public health response is not healthy")
    openapi_result = request_json(base_url, "/openapi.json", timeout=args.timeout)
    if openapi_result.status != 200:
        raise AcceptanceError("OpenAPI preflight failed")
    openapi_checks = validate_openapi_contract(
        _required_mapping(openapi_result.payload, "OpenAPI")
    )
    private_route = request_json(
        base_url,
        "/knowledge/health",
        timeout=args.timeout,
        expect_json=False,
    )
    if private_route.status != 404:
        raise AcceptanceError("private Knowledge route is exposed")

    usage_before_probes = request_json(
        base_url,
        "/api/usage",
        api_key=api_key,
        timeout=args.timeout,
    )
    if usage_before_probes.status != 200:
        raise AcceptanceError("usage preflight failed")
    probe_quota = extract_quota_snapshot(usage_before_probes.payload)
    if probe_quota["reserved"] != 0:
        raise AcceptanceError("acceptance account has reserved quota before the run")
    probe_question = "合成发布合同字段校验"
    probes = (
        {"question": probe_question, "unknown_top_level": True},
        {"question": probe_question, "filters": {"unknown_nested": True}},
    )
    probe_hashes = []
    for index, payload in enumerate(probes, start=1):
        result = request_json(
            base_url,
            "/api/evidence",
            method="POST",
            payload=payload,
            api_key=api_key,
            idempotency_key=acceptance_idempotency_key(
                run_id, f"schema-probe:{index}"
            ),
            timeout=args.timeout,
        )
        if result.status != 422:
            raise AcceptanceError("unknown request field was not rejected with 422")
        probe_hashes.append(result.body_sha256)
    usage_after_probes = request_json(
        base_url,
        "/api/usage",
        api_key=api_key,
        timeout=args.timeout,
    )
    if usage_after_probes.status != 200:
        raise AcceptanceError("post-probe usage failed")
    suite_quota_before = extract_quota_snapshot(usage_after_probes.payload)
    if suite_quota_before != probe_quota:
        raise AcceptanceError("schema validation probes consumed quota")
    suite_used_before = int(suite_quota_before["used"])
    expected_total_quota_delta = sum(
        _expected_quota_delta(
            str(_required_mapping(case["expected"], "expected")["status"])
        )
        for case in spec["cases"]
    )
    if suite_quota_before["remaining"] < expected_total_quota_delta:
        raise AcceptanceError(
            "acceptance account has insufficient quota for the complete suite"
        )

    case_results: list[dict[str, Any]] = []
    observed_request_ids: set[str] = set()
    observed_trace_ids: set[str] = set()
    observed_total_quota_delta = 0
    for raw_case in spec["cases"]:
        case = _required_mapping(raw_case, "case")
        case_id = str(case["case_id"])
        request_payload: dict[str, Any] = {"question": case["question"]}
        if "filters" in case:
            request_payload["filters"] = case["filters"]
        response_result = request_json(
            base_url,
            "/api/evidence",
            method="POST",
            payload=request_payload,
            api_key=api_key,
            idempotency_key=acceptance_idempotency_key(run_id, f"case:{case_id}"),
            timeout=args.timeout,
        )
        if response_result.status != 200:
            raise AcceptanceError(f"{case_id}: HTTP {response_result.status}")
        response = _required_mapping(response_result.payload, f"{case_id}.response")
        checks = validate_case_response(case, response, release)
        if checks["request_id"] in observed_request_ids:
            raise AcceptanceError(f"{case_id}: duplicate request_id")
        if checks["trace_id"] in observed_trace_ids:
            raise AcceptanceError(f"{case_id}: duplicate trace_id")
        observed_request_ids.add(str(checks["request_id"]))
        observed_trace_ids.add(str(checks["trace_id"]))
        expected_delta = _expected_quota_delta(str(checks["status"]))
        observed_total_quota_delta += expected_delta
        if checks["quota_used"] != suite_used_before + observed_total_quota_delta:
            raise AcceptanceError(f"{case_id}: response quota sequence changed")
        checks.update(
            {
                "request_payload_sha256": canonical_sha256(request_payload),
                "response_body_sha256": response_result.body_sha256,
            }
        )
        case_results.append(checks)

    usage_after_suite = request_json(
        base_url,
        "/api/usage",
        api_key=api_key,
        timeout=args.timeout,
    )
    if usage_after_suite.status != 200:
        raise AcceptanceError("post-suite usage failed")
    suite_quota_after = extract_quota_snapshot(usage_after_suite.payload)
    if suite_quota_after["date"] != suite_quota_before["date"]:
        raise AcceptanceError("acceptance suite crossed a quota-day boundary")
    if suite_quota_after["reserved"] != 0:
        raise AcceptanceError("acceptance suite left quota reserved")
    suite_used_after = int(suite_quota_after["used"])
    if observed_total_quota_delta != expected_total_quota_delta:
        raise AcceptanceError("observed suite quota contract changed")
    if suite_used_after - suite_used_before != expected_total_quota_delta:
        raise AcceptanceError("aggregate suite quota delta changed")

    trace_status = "pending"
    trace_sha256 = None
    trace_gaps = list(TRACE_AUDIT_GAPS)
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "status": "pending_internal_trace_audit",
        "accepted": False,
        "network_used": True,
        "executed_at": execution_time.isoformat(),
        "run_id": run_id,
        "base_url_sha256": hashlib.sha256(base_url.encode("utf-8")).hexdigest(),
        "case_spec_sha256": suite_sha256,
        "case_count": len(case_results),
        "approval_sha256": approval_sha256,
        "release": _release_projection(release),
        "openapi": {
            "sha256": openapi_result.body_sha256,
            "checks": openapi_checks,
        },
        "schema_probe_response_sha256": probe_hashes,
        "private_knowledge_route_status": private_route.status,
        "trace_audit_status": trace_status,
        "trace_audit_sha256": trace_sha256,
        "trace_audit_gaps": trace_gaps,
        "quota_delta": expected_total_quota_delta,
        "cases": case_results,
    }


def _load_json_object_with_digest(
    path: Path,
    label: str,
) -> tuple[dict[str, Any], str]:
    _path, raw_bytes, digest = _read_private_file_stable(path, label)
    payload = _strict_json_loads(raw_bytes, label)
    return dict(_required_mapping(payload, label)), digest


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    payload, _digest = _load_json_object_with_digest(path, label)
    return payload


def validate_pending_report(
    pending_path: Path,
    *,
    spec: Mapping[str, Any],
    case_spec_sha256: str,
    approval_sha256: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    pending = _load_json_object(pending_path, "pending online-acceptance report")
    _strict_fields(
        pending,
        PENDING_REPORT_FIELDS,
        PENDING_REPORT_FIELDS,
        "pending online-acceptance report",
    )
    if pending.get("schema_version") != REPORT_SCHEMA_VERSION:
        raise AcceptanceError("pending report schema changed")
    if (
        pending.get("status") != "pending_internal_trace_audit"
        or pending.get("accepted") is not False
        or pending.get("network_used") is not True
    ):
        raise AcceptanceError("input is not an executed pending report")
    _required_aware_datetime(
        pending.get("executed_at"),
        "pending report executed_at",
    )
    run_id = _safe_identifier(
        pending.get("run_id"), "pending report run_id", SAFE_RUN_ID_PATTERN
    )
    del run_id
    _required_sha256(pending.get("base_url_sha256"), "pending report base_url_sha256")
    if pending.get("case_spec_sha256") != case_spec_sha256:
        raise AcceptanceError("pending report case-suite identity changed")
    if pending.get("approval_sha256") != approval_sha256:
        raise AcceptanceError("pending report deployment approval identity changed")
    release = _required_mapping(pending.get("release"), "pending report release")
    _strict_fields(release, RELEASE_FIELDS, RELEASE_FIELDS, "pending report release")
    if _release_projection(release) != _release_projection(
        _required_mapping(spec.get("release"), "spec release")
    ):
        raise AcceptanceError("pending report release identity changed")
    openapi = _required_mapping(pending.get("openapi"), "pending report OpenAPI")
    _strict_fields(openapi, {"sha256", "checks"}, {"sha256", "checks"}, "pending report OpenAPI")
    _required_sha256(openapi.get("sha256"), "pending report OpenAPI SHA-256")
    expected_openapi_checks = {
        "route": "POST /api/evidence",
        "snapshot_required": sorted(
            {
                "evidence_runtime_id",
                "corpus_snapshot_id",
                "evidence_contract_version",
            }
        ),
        "evidence_required": ["request_id", "trace_id"],
        "strict_request_objects": ["EvidenceRequest", "AskFilters"],
    }
    if openapi.get("checks") != expected_openapi_checks:
        raise AcceptanceError("pending report OpenAPI checks changed")
    probe_hashes = pending.get("schema_probe_response_sha256")
    if not isinstance(probe_hashes, list) or len(probe_hashes) != 2:
        raise AcceptanceError("pending report schema probes are incomplete")
    for index, digest in enumerate(probe_hashes):
        _required_sha256(digest, f"pending report schema probe {index}")
    if pending.get("private_knowledge_route_status") != 404:
        raise AcceptanceError("pending report private-route result changed")
    if (
        pending.get("trace_audit_status") != "pending"
        or pending.get("trace_audit_sha256") is not None
        or pending.get("trace_audit_gaps") != TRACE_AUDIT_GAPS
    ):
        raise AcceptanceError("pending report trace state changed")

    raw_cases = pending.get("cases")
    if not isinstance(raw_cases, list):
        raise AcceptanceError("pending report cases are missing")
    spec_cases = spec.get("cases")
    if not isinstance(spec_cases, list) or len(raw_cases) != len(spec_cases):
        raise AcceptanceError("pending report case count changed")
    if pending.get("case_count") != len(spec_cases):
        raise AcceptanceError("pending report declared case count changed")
    validated: list[dict[str, Any]] = []
    request_ids: set[str] = set()
    trace_ids: set[str] = set()
    cumulative_quota = 0
    quota_baseline: int | None = None
    for index, (raw_result, raw_case) in enumerate(zip(raw_cases, spec_cases, strict=True)):
        result = dict(_required_mapping(raw_result, f"pending cases[{index}]"))
        case = _required_mapping(raw_case, f"spec cases[{index}]")
        _strict_fields(
            result,
            PENDING_CASE_FIELDS,
            PENDING_CASE_FIELDS,
            f"pending cases[{index}]",
        )
        case_id = _required_text(case.get("case_id"), f"spec cases[{index}].case_id")
        if result.get("case_id") != case_id:
            raise AcceptanceError("pending report case order or identity changed")
        expected = _required_mapping(case.get("expected"), f"{case_id}.expected")
        status_value = str(expected.get("status"))
        if result.get("status") != status_value:
            raise AcceptanceError(f"{case_id}: pending status changed")
        request_id = _safe_identifier(
            result.get("request_id"), f"{case_id}.request_id", SAFE_CORRELATION_ID_PATTERN
        )
        trace_id = _safe_identifier(
            result.get("trace_id"), f"{case_id}.trace_id", SAFE_CORRELATION_ID_PATTERN
        )
        if request_id in request_ids or trace_id in trace_ids:
            raise AcceptanceError("pending report contains duplicate request/trace identity")
        request_ids.add(request_id)
        trace_ids.add(trace_id)
        for count_field in (
            "source_count",
            "auditable_source_count",
            "required_reference_count",
            "quota_delta",
            "quota_used",
            "quota_remaining",
        ):
            value = result.get(count_field)
            if type(value) is not int or value < 0:
                raise AcceptanceError(f"{case_id}: pending {count_field} is invalid")
        if result["auditable_source_count"] != result["source_count"]:
            raise AcceptanceError(f"{case_id}: pending Source audit count changed")
        if status_value == "ready" and result["source_count"] == 0:
            raise AcceptanceError(f"{case_id}: pending ready source count changed")
        if status_value in {"out_of_scope", "clarification_required"} and result[
            "source_count"
        ] != 0:
            raise AcceptanceError(f"{case_id}: pending pre-retrieval sources changed")
        required_refs = _expected_refs(expected, "required_refs")
        if result["required_reference_count"] != len(required_refs):
            raise AcceptanceError(f"{case_id}: pending reference count changed")
        reasons = _required_text_list(
            result.get("reason_codes"),
            f"{case_id}.pending.reason_codes",
            allowed=KNOWN_REASON_CODES,
        )
        required_reasons = set(expected.get("reason_codes", []))
        if not required_reasons.issubset(reasons):
            raise AcceptanceError(f"{case_id}: pending reason codes changed")
        if expected.get("exact_reason_codes") is True and set(reasons) != required_reasons:
            raise AcceptanceError(f"{case_id}: pending exact reason codes changed")
        if result.get("expected_knowledge_access") is not (
            status_value not in {"out_of_scope", "clarification_required"}
        ):
            raise AcceptanceError(f"{case_id}: pending Knowledge-access expectation changed")
        expected_delta = _expected_quota_delta(status_value)
        if result["quota_delta"] != expected_delta:
            raise AcceptanceError(f"{case_id}: pending quota delta changed")
        cumulative_quota += expected_delta
        candidate_baseline = result["quota_used"] - cumulative_quota
        if candidate_baseline < 0:
            raise AcceptanceError(f"{case_id}: pending quota sequence is invalid")
        if quota_baseline is None:
            quota_baseline = candidate_baseline
        elif candidate_baseline != quota_baseline:
            raise AcceptanceError(f"{case_id}: pending quota sequence changed")
        request_payload: dict[str, Any] = {"question": case["question"]}
        if "filters" in case:
            request_payload["filters"] = case["filters"]
        if result.get("request_payload_sha256") != canonical_sha256(request_payload):
            raise AcceptanceError(f"{case_id}: pending request hash changed")
        _required_sha256(
            result.get("response_body_sha256"),
            f"{case_id}.pending.response_body_sha256",
        )
        validated.append(result)
    if pending.get("quota_delta") != cumulative_quota:
        raise AcceptanceError("pending report aggregate quota changed")
    return pending, validated


def build_trace_audit_template(pending_path: Path) -> dict[str, Any]:
    """Build a non-secret, deliberately non-acceptable internal export template."""

    pending, pending_sha256 = _load_json_object_with_digest(
        pending_path,
        "pending online-acceptance report",
    )
    _strict_fields(
        pending,
        PENDING_REPORT_FIELDS,
        PENDING_REPORT_FIELDS,
        "pending online-acceptance report",
    )
    if (
        pending.get("schema_version") != REPORT_SCHEMA_VERSION
        or pending.get("status") != "pending_internal_trace_audit"
        or pending.get("network_used") is not True
        or pending.get("accepted") is not False
    ):
        raise AcceptanceError("trace template requires an executed pending report")
    run_id = _safe_identifier(
        pending.get("run_id"),
        "pending report run_id",
        SAFE_RUN_ID_PATTERN,
    )
    release = _required_mapping(pending.get("release"), "pending report release")
    _strict_fields(release, RELEASE_FIELDS, RELEASE_FIELDS, "pending report release")
    projected_release = _release_projection(release)
    if pending.get("case_count") != len(pending.get("cases") or []):
        raise AcceptanceError("pending report case count changed")

    pairs: list[dict[str, Any]] = []
    identities: set[tuple[str, str]] = set()
    raw_cases = pending.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise AcceptanceError("pending report cases are missing")
    for index, raw_case in enumerate(raw_cases):
        case = _required_mapping(raw_case, f"pending cases[{index}]")
        _strict_fields(
            case,
            PENDING_CASE_FIELDS,
            PENDING_CASE_FIELDS,
            f"pending cases[{index}]",
        )
        request_id = _safe_identifier(
            case.get("request_id"),
            f"pending cases[{index}].request_id",
            SAFE_CORRELATION_ID_PATTERN,
        )
        trace_id = _safe_identifier(
            case.get("trace_id"),
            f"pending cases[{index}].trace_id",
            SAFE_CORRELATION_ID_PATTERN,
        )
        identity = (request_id, trace_id)
        if identity in identities:
            raise AcceptanceError("pending report contains duplicate request/trace identity")
        identities.add(identity)
        status_value = _required_text(
            case.get("status"),
            f"pending cases[{index}].status",
        )
        pairs.append(
            {
                "request_id": request_id,
                "trace_id": trace_id,
                "status": status_value,
                "quota_consumed_units": -1,
                "knowledge_calls": -1,
                "enrichment_tasks_created": -1,
                "formal_kb_writes": -1,
                "usage_record_sha256": "REPLACE_FROM_USAGE_EXPORT",
                "retrieval_trace_record_sha256": "REPLACE_FROM_RETRIEVAL_EXPORT",
            }
        )

    return {
        "schema_version": TRACE_AUDIT_TEMPLATE_SCHEMA_VERSION,
        "instructions": [
            "Run a production-side read-only exporter for the bound run_id; do not infer or manually claim log values.",
            "Fill every REPLACE_* and -1 value from usage/retrieval/state audit exports.",
            "Write audit_payload alone as the trace-audit JSON; the validator intentionally rejects this unfilled template.",
        ],
        "pending_report_sha256": pending_sha256,
        "audit_payload": {
            "schema_version": TRACE_AUDIT_SCHEMA_VERSION,
            "run_id": run_id,
            "release": projected_release,
            "pending_report_sha256": pending_sha256,
            "deployment_record_sha256": "REPLACE_FROM_DEPLOYMENT_RECORD",
            "production_bundle_sha256": "REPLACE_FROM_DEPLOYMENT_RECORD",
            "production_bundle_file_sha256": "REPLACE_FROM_DEPLOYMENT_RECORD",
            "exporter_sha256": "REPLACE_FROM_DEPLOYMENT_BUNDLE",
            "window_sha256": "REPLACE_FROM_WINDOW_EXTERNAL_SHA",
            "usage_export_sha256": "REPLACE_FROM_USAGE_EXPORT",
            "retrieval_export_sha256": "REPLACE_FROM_RETRIEVAL_EXPORT",
            "state_export_sha256": "REPLACE_FROM_STATE_EXPORT",
            "candidate_state_before_sha256": "REPLACE_FROM_STATE_EXPORT",
            "candidate_state_after_sha256": "REPLACE_FROM_STATE_EXPORT",
            "corpus_state_before_sha256": "REPLACE_FROM_STATE_EXPORT",
            "corpus_state_after_sha256": "REPLACE_FROM_STATE_EXPORT",
            "formal_kb_state_before_sha256": "REPLACE_FROM_STATE_EXPORT",
            "formal_kb_state_after_sha256": "REPLACE_FROM_STATE_EXPORT",
            "pairs": pairs,
        },
    }


def finalize_acceptance(args: argparse.Namespace) -> dict[str, Any]:
    if args.case_spec is None or args.finalize_report is None:
        raise AcceptanceError("offline finalization requires case spec and pending report")
    if args.trace_audit is None:
        raise AcceptanceError("offline finalization requires --trace-audit")
    if args.report is None:
        raise AcceptanceError("offline finalization requires --report")
    pending_path = _absolute_without_symlink_resolution(args.finalize_report)
    report_path = _absolute_without_symlink_resolution(args.report)
    if _paths_alias(pending_path, report_path):
        raise AcceptanceError("accepted report must not overwrite the pending report")
    spec_path = validate_private_case_spec_path(args.case_spec)
    suite_sha256 = file_sha256(spec_path)
    spec = load_case_spec(spec_path)
    if file_sha256(spec_path) != suite_sha256:
        raise AcceptanceError("private case specification changed while being loaded")
    release = _required_mapping(spec.get("release"), "release")
    pending_preview, pending_input_sha256 = _load_json_object_with_digest(
        pending_path,
        "pending online-acceptance report",
    )
    execution_time = _required_aware_datetime(
        pending_preview.get("executed_at"),
        "pending report executed_at",
    )
    _approved_suite_sha256, approval_sha256 = resolve_approved_suite(
        case_spec_sha256=suite_sha256,
        release=release,
        explicit_sha256=getattr(args, "approved_case_spec_sha256", None),
        approval_path=getattr(args, "approval_file", None),
        required=True,
        now=execution_time,
    )
    pending, case_results = validate_pending_report(
        pending_path,
        spec=spec,
        case_spec_sha256=suite_sha256,
        approval_sha256=approval_sha256,
    )
    if (
        _required_aware_datetime(
            pending.get("executed_at"),
            "pending report executed_at",
        )
        != execution_time
        or _read_private_file_stable(
            pending_path,
            "pending online-acceptance report",
        )[2]
        != pending_input_sha256
    ):
        raise AcceptanceError("pending report changed during offline finalization")
    pending_sha256 = pending_input_sha256
    trace_status, trace_sha256, trace_gaps = validate_trace_audit(
        _absolute_without_symlink_resolution(args.trace_audit),
        case_results,
        run_id=str(pending["run_id"]),
        release=release,
        pending_report_sha256=pending_sha256,
    )
    if trace_status != "verified" or trace_sha256 is None or trace_gaps:
        raise AcceptanceError("offline trace audit is incomplete")
    if (
        _read_private_file_stable(
            pending_path,
            "pending online-acceptance report",
        )[2]
        != pending_sha256
    ):
        raise AcceptanceError("pending report changed during trace finalization")
    finalized = dict(pending)
    finalized.update(
        {
            "status": "accepted",
            "accepted": True,
            "finalized_at": datetime.now(timezone.utc).isoformat(),
            "finalization_network_used": False,
            "pending_report_sha256": pending_sha256,
            "trace_audit_status": trace_status,
            "trace_audit_sha256": trace_sha256,
            "trace_audit_gaps": [],
        }
    )
    return finalized


def _load_bound_deployment_record(
    record_path: Path,
    *,
    expected_sha256: str,
) -> tuple[dict[str, Any], str, dict[str, str]]:
    record, record_sha256 = _load_json_object_with_digest(
        record_path,
        "pending production deployment record",
    )
    if record_sha256 != _required_sha256(
        expected_sha256,
        "expected deployment record SHA-256",
    ):
        raise AcceptanceError("deployment record external anchor changed")
    _strict_fields(
        record,
        DEPLOYMENT_RECORD_FIELDS,
        DEPLOYMENT_RECORD_FIELDS,
        "pending production deployment record",
    )
    if record.get("schema_version") != DEPLOYMENT_RECORD_SCHEMA_VERSION:
        raise AcceptanceError("deployment record schema changed")
    deployment_id = _safe_identifier(
        record.get("deployment_id"),
        "deployment record deployment_id",
        re.compile(r"^[0-9]{8}T[0-9]{6}Z$"),
    )
    if record_path.name != f"{deployment_id}.json":
        raise AcceptanceError("deployment record filename changed")
    if (
        record.get("status") != "cutover_complete_pending_online_acceptance"
        or record.get("backup_id") != deployment_id
    ):
        raise AcceptanceError("deployment record is not the original pending cutover")
    _required_aware_datetime(record.get("created_at"), "deployment record created_at")
    for field in (
        "production_bundle_sha256",
        "runtime_manifest_sha256",
        "runtime_import_closure_sha256",
        "corpus_sha256",
        "runtime_dependency_sha256",
        "backup_manifest_sha256",
        "pre_cutover_runtime_manifest_sha256",
        "deployment_approval_sha256",
    ):
        _required_sha256(record.get(field), f"deployment record {field}")
    if not GIT_COMMIT_PATTERN.fullmatch(str(record.get("git_commit") or "")):
        raise AcceptanceError("deployment record git_commit changed")
    for field in ("runtime_id", "pre_cutover_runtime_id"):
        _required_text(record.get(field), f"deployment record {field}")

    online = _required_mapping(
        record.get("online_acceptance"),
        "deployment record online_acceptance",
    )
    _strict_fields(
        online,
        {"status", "runner", "completed_at", "approved_case_spec_sha256"},
        {"status", "runner", "completed_at", "approved_case_spec_sha256"},
        "deployment record online_acceptance",
    )
    if (
        online.get("status") != "pending"
        or online.get("runner") != "separately_authorized_private_fixture"
        or online.get("completed_at") is not None
    ):
        raise AcceptanceError("deployment record online-acceptance state changed")
    _required_sha256(
        online.get("approved_case_spec_sha256"),
        "deployment record approved_case_spec_sha256",
    )
    _required_mapping(record.get("database_policy"), "deployment database_policy")

    bundle_meta = _required_mapping(
        record.get("production_bundle_manifest"),
        "deployment production_bundle_manifest",
    )
    _strict_fields(
        bundle_meta,
        {"path", "sha256", "extra_file_policy"},
        {"path", "sha256", "extra_file_policy"},
        "deployment production_bundle_manifest",
    )
    expected_relative = f"data/deployments/{deployment_id}.production_bundle.json"
    if (
        bundle_meta.get("path") != expected_relative
        or bundle_meta.get("extra_file_policy")
        != "fail_closed_owner_review_no_recursive_delete"
    ):
        raise AcceptanceError("deployment production-bundle locator changed")
    bundle_path = record_path.parent / f"{deployment_id}.production_bundle.json"
    bundle, bundle_file_sha256 = _load_json_object_with_digest(
        bundle_path,
        "approved production bundle manifest",
    )
    if bundle_file_sha256 != _required_sha256(
        bundle_meta.get("sha256"),
        "deployment production bundle file SHA-256",
    ):
        raise AcceptanceError("deployment production bundle file changed")
    _strict_fields(
        bundle,
        {"schema_version", "files"},
        {"schema_version", "files"},
        "approved production bundle manifest",
    )
    if bundle.get("schema_version") != PRODUCTION_BUNDLE_SCHEMA_VERSION:
        raise AcceptanceError("approved production bundle schema changed")
    files = bundle.get("files")
    if not isinstance(files, list) or not files:
        raise AcceptanceError("approved production bundle file list is missing")
    observed_paths: list[str] = []
    approved_files: dict[str, tuple[str, str]] = {}
    for index, raw_item in enumerate(files):
        item = _required_mapping(raw_item, f"production bundle files[{index}]")
        _strict_fields(
            item,
            {"path", "sha256", "git_mode"},
            {"path", "sha256", "git_mode"},
            f"production bundle files[{index}]",
        )
        path = _required_text(item.get("path"), f"production bundle files[{index}].path")
        relative = Path(path)
        if relative.is_absolute() or relative.as_posix() != path or ".." in relative.parts:
            raise AcceptanceError("approved production bundle contains an unsafe path")
        _required_sha256(item.get("sha256"), f"production bundle files[{index}].sha256")
        if item.get("git_mode") not in {"100644", "100755"}:
            raise AcceptanceError("approved production bundle Git mode changed")
        observed_paths.append(path)
        approved_files[path] = (str(item["sha256"]), str(item["git_mode"]))
    if observed_paths != sorted(set(observed_paths)):
        raise AcceptanceError("approved production bundle paths are not canonical")
    if canonical_sha256(bundle) != record.get("production_bundle_sha256"):
        raise AcceptanceError("approved production bundle identity changed")

    runner_relative = "scripts/validate_t096_online_acceptance.py"
    runner_identity = approved_files.get(runner_relative)
    if runner_identity is None:
        raise AcceptanceError("approved production bundle omits acceptance runner")
    runner_sha256, runner_git_mode = runner_identity
    _runner_raw, observed_runner_sha256 = _read_release_source_stable(
        PROJECT_ROOT / runner_relative,
        "online-acceptance runner",
        expected_mode=0o755 if runner_git_mode == "100755" else 0o644,
    )
    if observed_runner_sha256 != runner_sha256:
        raise AcceptanceError("online-acceptance runner differs from release bundle")

    exporter_identity = approved_files.get(PRODUCTION_AUDIT_EXPORTER_RELATIVE)
    if exporter_identity is None:
        raise AcceptanceError("approved production bundle omits audit exporter")
    exporter_sha256, exporter_git_mode = exporter_identity
    _exporter_raw, observed_exporter_sha256 = _read_release_source_stable(
        PROJECT_ROOT / PRODUCTION_AUDIT_EXPORTER_RELATIVE,
        "production audit exporter",
        expected_mode=0o755 if exporter_git_mode == "100755" else 0o644,
    )
    if observed_exporter_sha256 != exporter_sha256:
        raise AcceptanceError("production audit exporter differs from release bundle")

    backup = (
        record_path.parent.parent
        / "backups"
        / f"v4-cutover-{deployment_id}"
    )
    backup_manifest_path = backup / "backup_manifest.json"
    backup_manifest, backup_manifest_sha256 = _load_json_object_with_digest(
        backup_manifest_path,
        "bound rollback backup manifest",
    )
    if (
        backup_manifest_sha256 != record.get("backup_manifest_sha256")
        or backup_manifest.get("schema_version") != "geowiki.v4-cutover-backup.v2"
        or backup_manifest.get("backup_id") != deployment_id
    ):
        raise AcceptanceError("bound rollback backup identity changed")
    _digest_path, digest_bytes, _digest_file_sha256 = _read_private_file_stable(
        backup / "backup_manifest.sha256",
        "bound rollback backup manifest digest",
    )
    try:
        digest_tokens = digest_bytes.decode("ascii").split()
    except UnicodeDecodeError as error:
        raise AcceptanceError("rollback backup digest is not ASCII") from error
    if digest_tokens != [backup_manifest_sha256, "backup_manifest.json"]:
        raise AcceptanceError("rollback backup external Manifest anchor changed")

    if _read_private_file_stable(
        record_path,
        "pending production deployment record",
    )[2] != record_sha256:
        raise AcceptanceError("deployment record changed during validation")
    return record, record_sha256, {
        "deployment_record_sha256": record_sha256,
        "production_bundle_sha256": str(record["production_bundle_sha256"]),
        "production_bundle_file_sha256": bundle_file_sha256,
        "exporter_sha256": exporter_sha256,
    }


def promote_online_acceptance(args: argparse.Namespace) -> dict[str, Any]:
    required_paths = {
        "private case specification": args.case_spec,
        "pending report": args.pending_report,
        "accepted report": args.accepted_report,
        "trace audit": args.trace_audit,
        "deployment approval": args.approval_file,
        "promotion record": args.promotion_record,
    }
    missing = [label for label, path in required_paths.items() if path is None]
    if missing:
        raise AcceptanceError(
            "offline promotion is missing: " + ", ".join(sorted(missing))
        )
    if not args.expected_deployment_record_sha256:
        raise AcceptanceError("offline promotion requires deployment-record SHA-256")
    if not args.expected_accepted_report_sha256:
        raise AcceptanceError("offline promotion requires accepted-report SHA-256")

    record_path = _absolute_without_symlink_resolution(args.promote_deployment_record)
    record, record_sha256, trace_provenance = _load_bound_deployment_record(
        record_path,
        expected_sha256=args.expected_deployment_record_sha256,
    )
    deployment_id = str(record["deployment_id"])
    promotion_path = _absolute_without_symlink_resolution(args.promotion_record)
    expected_promotion_path = record_path.parent / f"{deployment_id}.accepted.json"
    if promotion_path != expected_promotion_path:
        raise AcceptanceError("promotion record must use the bound deployment filename")

    spec_path = validate_private_case_spec_path(args.case_spec)
    _spec_path, _spec_bytes, suite_sha256 = _read_private_file_stable(
        spec_path,
        "private case specification",
    )
    spec = load_case_spec(spec_path)
    if _read_private_file_stable(
        spec_path,
        "private case specification",
    )[2] != suite_sha256:
        raise AcceptanceError("private case specification changed during promotion")
    online = _required_mapping(record["online_acceptance"], "online acceptance")
    if suite_sha256 != online.get("approved_case_spec_sha256"):
        raise AcceptanceError("deployment record approved a different private suite")
    release = _required_mapping(spec.get("release"), "spec release")
    expected_release = {
        "git_commit": record["git_commit"],
        "runtime_id": record["runtime_id"],
        "runtime_manifest_sha256": record["runtime_manifest_sha256"],
        "corpus_sha256": record["corpus_sha256"],
        "runtime_import_closure_sha256": record[
            "runtime_import_closure_sha256"
        ],
        "evidence_contract_version": EXPECTED_EVIDENCE_SCHEMA,
    }
    if _release_projection(release) != expected_release:
        raise AcceptanceError("private suite and deployment record identities differ")

    pending_path = _absolute_without_symlink_resolution(args.pending_report)
    pending_preview, pending_sha256 = _load_json_object_with_digest(
        pending_path,
        "pending online-acceptance report",
    )
    execution_time = _required_aware_datetime(
        pending_preview.get("executed_at"),
        "pending report executed_at",
    )
    try:
        approval = validate_t096_deployment_approval(
            _absolute_without_symlink_resolution(args.approval_file),
            runtime_id=str(record["runtime_id"]),
            runtime_manifest_path=T096_RUNTIME_MANIFEST_PATH,
            git_commit=str(record["git_commit"]),
            production_bundle_sha256=str(record["production_bundle_sha256"]),
            now=execution_time,
        )
    except DeploymentApprovalError as error:
        raise AcceptanceError(
            f"deployment approval validation failed: {error}"
        ) from error
    if (
        approval.record_sha256 != record.get("deployment_approval_sha256")
        or approval.online_acceptance_suite_sha256 != suite_sha256
    ):
        raise AcceptanceError("deployment approval and deployment record differ")

    pending, case_results = validate_pending_report(
        pending_path,
        spec=spec,
        case_spec_sha256=suite_sha256,
        approval_sha256=approval.record_sha256,
    )
    trace_path = _absolute_without_symlink_resolution(args.trace_audit)
    trace_status, trace_sha256, trace_gaps = validate_trace_audit(
        trace_path,
        case_results,
        run_id=str(pending["run_id"]),
        release=release,
        pending_report_sha256=pending_sha256,
        expected_provenance=trace_provenance,
    )
    if trace_status != "verified" or trace_sha256 is None or trace_gaps:
        raise AcceptanceError("promotion trace audit is incomplete")

    accepted_path = _absolute_without_symlink_resolution(args.accepted_report)
    accepted, accepted_sha256 = _load_json_object_with_digest(
        accepted_path,
        "accepted online-acceptance report",
    )
    if accepted_sha256 != _required_sha256(
        args.expected_accepted_report_sha256,
        "expected accepted report SHA-256",
    ):
        raise AcceptanceError("accepted report external anchor changed")
    _strict_fields(
        accepted,
        ACCEPTED_REPORT_FIELDS,
        ACCEPTED_REPORT_FIELDS,
        "accepted online-acceptance report",
    )
    finalized_at = _required_aware_datetime(
        accepted.get("finalized_at"),
        "accepted report finalized_at",
    )
    if finalized_at < execution_time:
        raise AcceptanceError("accepted report predates its executed run")
    expected_accepted = dict(pending)
    expected_accepted.update(
        {
            "status": "accepted",
            "accepted": True,
            "finalized_at": accepted.get("finalized_at"),
            "finalization_network_used": False,
            "pending_report_sha256": pending_sha256,
            "trace_audit_status": "verified",
            "trace_audit_sha256": trace_sha256,
            "trace_audit_gaps": [],
        }
    )
    if accepted != expected_accepted:
        raise AcceptanceError("accepted report is not the bound offline finalization")

    request_trace_pairs = [
        {
            "request_id": str(item["request_id"]),
            "trace_id": str(item["trace_id"]),
        }
        for item in case_results
    ]
    promotion = {
        "schema_version": PROMOTION_SCHEMA_VERSION,
        "status": "accepted",
        "deployment_id": deployment_id,
        "backup_id": record["backup_id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "deployment_record_sha256": record_sha256,
        "git_commit": record["git_commit"],
        "production_bundle_sha256": record["production_bundle_sha256"],
        "backup_manifest_sha256": record["backup_manifest_sha256"],
        "deployment_approval_sha256": record["deployment_approval_sha256"],
        "online_acceptance_suite_sha256": suite_sha256,
        "pending_report_sha256": pending_sha256,
        "accepted_report_sha256": accepted_sha256,
        "trace_audit_sha256": trace_sha256,
        "run_id": pending["run_id"],
        "request_trace_pair_count": len(request_trace_pairs),
        "request_trace_pairs_sha256": canonical_sha256(request_trace_pairs),
        "release": expected_release,
    }
    if _read_private_file_stable(
        record_path,
        "pending production deployment record",
    )[2] != record_sha256:
        raise AcceptanceError("deployment record changed before promotion write")
    if _read_private_file_stable(
        accepted_path,
        "accepted online-acceptance report",
    )[2] != accepted_sha256:
        raise AcceptanceError("accepted report changed before promotion write")
    return promotion


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url")
    parser.add_argument("--case-spec", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--replace-report",
        action="store_true",
        help="explicitly replace an existing governed output of the same schema",
    )
    parser.add_argument(
        "--trace-audit-template",
        type=Path,
        help="write the offline internal trace-export template here",
    )
    parser.add_argument("--trace-audit", type=Path)
    parser.add_argument("--approval-file", type=Path)
    parser.add_argument("--pending-report", type=Path)
    parser.add_argument("--accepted-report", type=Path)
    parser.add_argument("--promotion-record", type=Path)
    parser.add_argument("--expected-deployment-record-sha256")
    parser.add_argument("--expected-accepted-report-sha256")
    parser.add_argument(
        "--approved-case-spec-sha256",
        help=(
            "approved private-suite SHA-256; optional when the deployment approval "
            "contains the same online_acceptance_suite_sha256"
        ),
    )
    parser.add_argument("--api-key-env", default=DEFAULT_API_KEY_ENV)
    parser.add_argument("--run-id")
    parser.add_argument("--timeout", type=float, default=20.0)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--execute",
        action="store_true",
        help="perform the network suite and produce only a pending report",
    )
    mode.add_argument(
        "--finalize-report",
        type=Path,
        help="offline-finalize this executed pending report using --trace-audit",
    )
    mode.add_argument(
        "--prepare-trace-audit",
        type=Path,
        help="offline-build a non-secret trace-export template from this pending report",
    )
    mode.add_argument(
        "--promote-deployment-record",
        type=Path,
        help=(
            "offline-create one immutable accepted sidecar for this pending "
            "production deployment record"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.promote_deployment_record is not None:
            if any(
                value is not None
                for value in (
                    args.base_url,
                    args.report,
                    args.finalize_report,
                    args.prepare_trace_audit,
                    args.trace_audit_template,
                    args.approved_case_spec_sha256,
                    args.run_id,
                )
            ) or args.replace_report:
                raise AcceptanceError(
                    "offline promotion accepts only its bound private inputs, "
                    "external hashes and immutable promotion output"
                )
            promotion = promote_online_acceptance(args)
            protected = [
                args.promote_deployment_record,
                args.case_spec,
                args.pending_report,
                args.accepted_report,
                args.trace_audit,
                args.approval_file,
            ]
            assert args.promotion_record is not None
            promotion_record_sha256 = _atomic_write_json(
                args.promotion_record,
                promotion,
                replace=False,
                forbidden_paths=[path for path in protected if path is not None],
                replacement_schema_version=PROMOTION_SCHEMA_VERSION,
            )
            print("production_online_acceptance_status=accepted")
            print(f"deployment_id={promotion['deployment_id']}")
            print(
                "deployment_record_sha256="
                + str(promotion["deployment_record_sha256"])
            )
            print(
                "accepted_report_sha256="
                + str(promotion["accepted_report_sha256"])
            )
            print("promotion_record_sha256=" + promotion_record_sha256)
            return 0
        if any(
            value is not None
            for value in (
                args.pending_report,
                args.accepted_report,
                args.promotion_record,
                args.expected_deployment_record_sha256,
                args.expected_accepted_report_sha256,
            )
        ):
            raise AcceptanceError(
                "promotion-only arguments require --promote-deployment-record"
            )
        if args.prepare_trace_audit is not None:
            if args.trace_audit_template is None:
                raise AcceptanceError(
                    "--prepare-trace-audit requires --trace-audit-template"
                )
            if any(
                value is not None
                for value in (
                    args.base_url,
                    args.case_spec,
                    args.report,
                    args.trace_audit,
                    args.approval_file,
                    args.approved_case_spec_sha256,
                    args.run_id,
                )
            ):
                raise AcceptanceError(
                    "trace-template preparation accepts only its pending input and output"
                )
            template_target = _validate_report_target(
                args.trace_audit_template,
                replace=bool(args.replace_report),
                forbidden_paths=[args.prepare_trace_audit],
                replacement_schema_version=TRACE_AUDIT_TEMPLATE_SCHEMA_VERSION,
            )
            template = build_trace_audit_template(
                _absolute_without_symlink_resolution(args.prepare_trace_audit)
            )
            _atomic_write_json(
                template_target,
                template,
                replace=bool(args.replace_report),
                forbidden_paths=[args.prepare_trace_audit],
                replacement_schema_version=TRACE_AUDIT_TEMPLATE_SCHEMA_VERSION,
            )
            print("trace_audit_template_status=prepared_not_verified")
            print(f"pending_report_sha256={template['pending_report_sha256']}")
            return 0
        if args.trace_audit_template is not None:
            raise AcceptanceError(
                "--trace-audit-template requires --prepare-trace-audit"
            )
        if args.replace_report and args.report is None:
            raise AcceptanceError("--replace-report requires an output target")
        protected = [
            value
            for value in (
                args.case_spec,
                args.approval_file,
                args.finalize_report,
                args.trace_audit,
            )
            if value is not None
        ]
        if args.report is not None:
            _validate_report_target(
                args.report,
                replace=bool(args.replace_report),
                forbidden_paths=protected,
            )
        if args.finalize_report is not None:
            if args.base_url:
                raise AcceptanceError("offline finalization must not receive --base-url")
            report = finalize_acceptance(args)
        else:
            if not args.base_url:
                raise AcceptanceError("--base-url is required outside offline finalization")
            if args.trace_audit is not None:
                raise AcceptanceError("--trace-audit is only valid with --finalize-report")
            report = run_acceptance(args)
        if args.report:
            _atomic_write_json(
                args.report,
                report,
                replace=bool(args.replace_report),
                forbidden_paths=protected,
            )
        print(f"online_acceptance_status={report['status']}")
        print(f"case_spec_sha256={report['case_spec_sha256']}")
        print(f"case_count={report['case_count']}")
        if report.get("network_used"):
            print(f"trace_audit_status={report['trace_audit_status']}")
        return 0 if report.get("status") in {"validated_not_executed", "accepted"} else 3
    except AcceptanceError as error:
        print(f"online_acceptance_error={error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
