#!/usr/bin/env python3
from __future__ import annotations

"""Produce a fail-closed, read-only T096 production acceptance audit.

``begin`` is run on the production host immediately before the separately
authorized online suite.  It anchors the append-only logs and every mutable or
formal knowledge state.  ``finish`` consumes that immutable window and the
client's pending report, reads only records appended inside the window, checks
the quota ledger, and emits de-identified usage/retrieval/state exports plus a
trace-audit v1 document accepted by ``validate_t096_online_acceptance.py``.

The exporter intentionally does not import application settings, read .env, or
contain networking code.  It never writes an application database, candidate
database, knowledge asset, or source log.  Its only writes are exclusive 0600
audit artifacts selected by the operator.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import sys
from typing import Any, Iterable, Mapping
from uuid import uuid4


WINDOW_SCHEMA = "geowiki.t096-production-audit-window.v1"
USAGE_EXPORT_SCHEMA = "geowiki.t096-production-usage-export.v1"
RETRIEVAL_EXPORT_SCHEMA = "geowiki.t096-production-retrieval-export.v1"
STATE_EXPORT_SCHEMA = "geowiki.t096-production-state-export.v1"
TRACE_AUDIT_SCHEMA = "geowiki.t096-request-trace-audit.v2"
PENDING_REPORT_SCHEMA = "geowiki.t096-online-acceptance-report.v1"
DEPLOYMENT_RECORD_SCHEMA = "geowiki.production-cutover-record.v1"
PRODUCTION_BUNDLE_SCHEMA = "geowiki.git-production-bundle.v2"
COMMAND_RESULT_SCHEMA = "geowiki.t096-production-audit-command-result.v1"
WINDOW_FIELDS = {
    "schema_version",
    "run_id",
    "created_at",
    "deployment",
    "log_prefixes",
    "states",
    "content_sha256",
}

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
EVIDENCE_CONTRACT_VERSION = "1.1"

USAGE_LOG_RELATIVE = Path("data/api_calls.jsonl")
RETRIEVAL_LOG_RELATIVE = Path("data/app/retrieval_traces.jsonl")
APPLICATION_DB_RELATIVE = Path("data/app/application.sqlite")
CANDIDATE_DB_RELATIVE = Path(
    "data/knowledge_base_v4/runtime_private/candidates.sqlite"
)
ENRICHMENT_LOG_RELATIVE = Path("data/knowledge_gap_tasks.jsonl")
RUNTIME_MANIFEST_RELATIVE = Path(
    "data/knowledge_base_v4/runtime_private/hybrid_fixed20_t096_v1/runtime_manifest.json"
)
EXPORTER_RELATIVE = Path("scripts/export_t096_production_audit.py")

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
DEPLOYMENT_ID_PATTERN = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$")
CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
MAX_JSON_FILE_BYTES = 16 * 1024 * 1024
MAX_LOG_BYTES = 256 * 1024 * 1024
MAX_LOG_LINE_BYTES = 8 * 1024 * 1024
MAX_FORMAL_ARTIFACT_BYTES = 8 * 1024 * 1024 * 1024

SCRIPT_PATH = Path(__file__).resolve()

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
ONLINE_ACCEPTANCE_FIELDS = {
    "status",
    "runner",
    "completed_at",
    "approved_case_spec_sha256",
}
PRODUCTION_BUNDLE_FIELDS = {"schema_version", "files"}
PRODUCTION_BUNDLE_ENTRY_FIELDS = {"path", "sha256", "git_mode"}


class AuditExportError(RuntimeError):
    """The production audit cannot be produced without weakening evidence."""


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _strict_json(raw: bytes, label: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise AuditExportError(f"{label} contains duplicate JSON keys")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicates)
    except UnicodeDecodeError as error:
        raise AuditExportError(f"{label} is not UTF-8") from error
    except json.JSONDecodeError as error:
        raise AuditExportError(f"{label} is not valid JSON") from error


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AuditExportError(f"{label} must be an object")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuditExportError(f"{label} is required")
    return value.strip()


def _sha256(value: Any, label: str) -> str:
    digest = _text(value, label).lower()
    if SHA256_PATTERN.fullmatch(digest) is None:
        raise AuditExportError(f"{label} must be a SHA-256 digest")
    return digest


def _identifier(value: Any, label: str, pattern: re.Pattern[str]) -> str:
    normalized = _text(value, label)
    if pattern.fullmatch(normalized) is None:
        raise AuditExportError(f"{label} is not a safe identifier")
    return normalized


def _aware_datetime(value: Any, label: str) -> datetime:
    raw = _text(value, label)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as error:
        raise AuditExportError(f"{label} must be ISO-8601") from error
    if parsed.tzinfo is None:
        raise AuditExportError(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _assert_no_symlink_components(
    path: Path,
    *,
    label: str,
    allow_missing_leaf: bool = False,
) -> Path:
    absolute = _absolute(path)
    current = Path(absolute.anchor)
    for index, part in enumerate(absolute.parts[1:], start=1):
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            is_leaf = index == len(absolute.parts) - 1
            if allow_missing_leaf and is_leaf:
                return absolute
            raise AuditExportError(f"{label} is missing")
        if stat.S_ISLNK(metadata.st_mode):
            raise AuditExportError(f"{label} uses a symlink")
    return absolute


def _stat_identity(metadata: os.stat_result) -> tuple[int, ...]:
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


def _source_owner_uids() -> frozenset[int]:
    owners = {os.geteuid(), 0}
    try:
        owners.add(pwd.getpwnam("kuangbiao").pw_uid)
    except KeyError:
        pass
    return frozenset(owners)


def _validate_source_metadata(metadata: os.stat_result, label: str) -> None:
    if not stat.S_ISREG(metadata.st_mode):
        raise AuditExportError(f"{label} must be a regular file")
    if metadata.st_nlink != 1:
        raise AuditExportError(f"{label} must not be hard-linked")
    if metadata.st_uid not in _source_owner_uids():
        raise AuditExportError(f"{label} owner is not trusted")
    mode = stat.S_IMODE(metadata.st_mode)
    if mode not in {0o600, 0o640, 0o644}:
        raise AuditExportError(f"{label} permissions are not an approved read-only shape")


def _stable_source_bytes(
    path: Path,
    label: str,
    *,
    maximum_bytes: int,
    allow_missing: bool = False,
    retain_bytes: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    absolute = _absolute(path)
    try:
        absolute = _assert_no_symlink_components(absolute, label=label)
    except AuditExportError:
        if allow_missing and not os.path.lexists(absolute):
            parent = _assert_no_symlink_components(absolute.parent, label=f"{label} parent")
            if not parent.is_dir():
                raise AuditExportError(f"{label} parent is not a directory")
            return b"", {
                "path": None,
                "exists": False,
                "device": None,
                "inode": None,
                "size": 0,
                "sha256": hashlib.sha256(b"").hexdigest(),
                "ends_with_lf": True,
            }
        raise
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    try:
        descriptor = os.open(absolute, flags)
        before = os.fstat(descriptor)
        _validate_source_metadata(before, label)
        if before.st_size > maximum_bytes:
            raise AuditExportError(f"{label} exceeds its safe size limit")
        blocks: list[bytes] | None = [] if retain_bytes else None
        digest = hashlib.sha256()
        final_byte = b""
        remaining = before.st_size
        while remaining:
            block = os.read(descriptor, min(1024 * 1024, remaining))
            if not block:
                raise AuditExportError(f"{label} ended before its declared size")
            digest.update(block)
            final_byte = block[-1:]
            if blocks is not None:
                blocks.append(block)
            remaining -= len(block)
        if os.read(descriptor, 1):
            raise AuditExportError(f"{label} grew while being read")
        after = os.fstat(descriptor)
        named = absolute.stat(follow_symlinks=False)
    except AuditExportError:
        raise
    except OSError as error:
        raise AuditExportError(f"{label} cannot be read safely") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if _stat_identity(before) != _stat_identity(after) or _stat_identity(before) != _stat_identity(named):
        raise AuditExportError(f"{label} changed while being read")
    payload = b"".join(blocks) if blocks is not None else b""
    if blocks is not None and len(payload) != before.st_size:
        raise AuditExportError(f"{label} size changed while being read")
    return payload, {
        "path": None,
        "exists": True,
        "device": before.st_dev,
        "inode": before.st_ino,
        "size": before.st_size,
        "sha256": digest.hexdigest(),
        "ends_with_lf": before.st_size == 0 or final_byte == b"\n",
    }


def _validate_private_parent(path: Path, label: str) -> Path:
    parent = _assert_no_symlink_components(path.parent, label=f"{label} parent")
    metadata = parent.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o700
        or metadata.st_uid != os.geteuid()
    ):
        raise AuditExportError(f"{label} parent must be owner-controlled 0700")
    return parent


def _stable_private_bytes(
    path: Path,
    label: str,
    *,
    maximum_bytes: int = MAX_JSON_FILE_BYTES,
) -> tuple[bytes, str]:
    absolute = _assert_no_symlink_components(path, label=label)
    _validate_private_parent(absolute, label)
    metadata = absolute.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o600
        or metadata.st_uid != os.geteuid()
        or metadata.st_nlink != 1
    ):
        raise AuditExportError(f"{label} must be owner-controlled 0600")
    raw, observed = _stable_source_bytes(
        absolute,
        label,
        maximum_bytes=maximum_bytes,
    )
    return raw, str(observed["sha256"])


def _validate_output_target(path: Path, label: str) -> Path:
    absolute = _assert_no_symlink_components(
        path,
        label=label,
        allow_missing_leaf=True,
    )
    _validate_private_parent(absolute, label)
    if os.path.lexists(absolute):
        raise AuditExportError(f"{label} already exists")
    return absolute


def _json_file_bytes(payload: Mapping[str, Any]) -> bytes:
    return canonical_bytes(payload) + b"\n"


def _with_content_sha256(payload: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(payload)
    result["content_sha256"] = canonical_sha256(payload)
    return result


def _atomic_write_private_no_replace(path: Path, payload: Mapping[str, Any], label: str) -> str:
    target = _validate_output_target(path, label)
    raw = _json_file_bytes(payload)
    candidate = target.with_name(f".{target.name}.candidate-{uuid4().hex}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    linked = False
    old_umask = os.umask(0o077)
    try:
        descriptor = os.open(candidate, flags, 0o600)
        offset = 0
        while offset < len(raw):
            written = os.write(descriptor, raw[offset:])
            if written <= 0:
                raise AuditExportError(f"{label} write did not make progress")
            offset += written
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        os.link(candidate, target, follow_symlinks=False)
        linked = True
        candidate.unlink()
        directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except FileExistsError as error:
        raise AuditExportError(f"{label} was concurrently created") from error
    except AuditExportError:
        raise
    except OSError as error:
        raise AuditExportError(f"{label} cannot be published atomically") from error
    finally:
        os.umask(old_umask)
        if descriptor is not None:
            os.close(descriptor)
        if candidate.exists():
            candidate.unlink()
        if linked and not target.exists():
            raise AuditExportError(f"{label} disappeared after publication")
    observed_raw, observed_sha256 = _stable_private_bytes(target, label)
    if observed_raw != raw:
        raise AuditExportError(f"{label} changed after publication")
    return observed_sha256


def _safe_app_root(path: Path) -> Path:
    app = _assert_no_symlink_components(path, label="application root")
    if not app.is_dir():
        raise AuditExportError("application root is not a directory")
    return app


def _safe_relative_path(app: Path, raw: Any, label: str) -> tuple[str, Path]:
    text = _text(raw, label)
    relative = Path(text)
    if relative.is_absolute() or relative.as_posix() != text or ".." in relative.parts:
        raise AuditExportError(f"{label} is not a safe application-relative path")
    path = _assert_no_symlink_components(app / relative, label=label)
    try:
        path.relative_to(app)
    except ValueError as error:
        raise AuditExportError(f"{label} escapes the application root") from error
    return text, path


def _load_source_json(path: Path, label: str) -> tuple[dict[str, Any], str]:
    raw, metadata = _stable_source_bytes(
        path,
        label,
        maximum_bytes=MAX_JSON_FILE_BYTES,
    )
    payload = _strict_json(raw, label)
    return dict(_mapping(payload, label)), str(metadata["sha256"])


def _load_private_json(path: Path, label: str) -> tuple[dict[str, Any], str]:
    raw, digest = _stable_private_bytes(path, label)
    payload = _strict_json(raw, label)
    return dict(_mapping(payload, label)), digest


def _validate_release_identity(value: Mapping[str, Any], label: str) -> dict[str, str]:
    release = {
        "git_commit": _text(value.get("git_commit"), f"{label}.git_commit"),
        "runtime_id": _text(value.get("runtime_id"), f"{label}.runtime_id"),
        "runtime_manifest_sha256": _sha256(
            value.get("runtime_manifest_sha256"),
            f"{label}.runtime_manifest_sha256",
        ),
        "corpus_sha256": _sha256(value.get("corpus_sha256"), f"{label}.corpus_sha256"),
        "runtime_import_closure_sha256": _sha256(
            value.get("runtime_import_closure_sha256"),
            f"{label}.runtime_import_closure_sha256",
        ),
        "evidence_contract_version": _text(
            value.get("evidence_contract_version", EVIDENCE_CONTRACT_VERSION),
            f"{label}.evidence_contract_version",
        ),
    }
    if re.fullmatch(r"[0-9a-f]{40}", release["git_commit"]) is None:
        raise AuditExportError(f"{label}.git_commit must be a full Git SHA")
    if (
        release["runtime_id"] != T096_RUNTIME_ID
        or release["runtime_manifest_sha256"] != T096_RUNTIME_MANIFEST_SHA256
        or release["corpus_sha256"] != T096_CORPUS_SHA256
        or release["runtime_import_closure_sha256"]
        != T096_RUNTIME_IMPORT_CLOSURE_SHA256
        or release["evidence_contract_version"] != EVIDENCE_CONTRACT_VERSION
    ):
        raise AuditExportError(f"{label} is not the frozen T096 release")
    return release


def _validate_deployment_binding(
    app: Path,
    deployment_id: str,
    expected_record_sha256: str,
) -> dict[str, Any]:
    deployment_id = _identifier(
        deployment_id,
        "deployment_id",
        DEPLOYMENT_ID_PATTERN,
    )
    expected_digest = _sha256(
        expected_record_sha256,
        "expected deployment record SHA-256",
    )
    record_path = app / "data/deployments" / f"{deployment_id}.json"
    record, observed_digest = _load_private_json(record_path, "deployment record")
    if observed_digest != expected_digest:
        raise AuditExportError("deployment record differs from its external SHA anchor")
    if set(record) != DEPLOYMENT_RECORD_FIELDS:
        raise AuditExportError("deployment record field set changed")
    if (
        record.get("schema_version") != DEPLOYMENT_RECORD_SCHEMA
        or record.get("deployment_id") != deployment_id
        or record.get("backup_id") != deployment_id
        or record.get("status") != "cutover_complete_pending_online_acceptance"
    ):
        raise AuditExportError("deployment record is not the pending T096 cutover")
    _aware_datetime(record.get("created_at"), "deployment record created_at")
    for field in (
        "runtime_dependency_sha256",
        "backup_manifest_sha256",
        "pre_cutover_runtime_manifest_sha256",
        "deployment_approval_sha256",
    ):
        _sha256(record.get(field), f"deployment record {field}")
    _text(record.get("pre_cutover_runtime_id"), "deployment pre_cutover_runtime_id")
    _mapping(record.get("database_policy"), "deployment database_policy")
    online = _mapping(record.get("online_acceptance"), "deployment online_acceptance")
    if set(online) != ONLINE_ACCEPTANCE_FIELDS:
        raise AuditExportError("deployment online_acceptance field set changed")
    if (
        online.get("status") != "pending"
        or online.get("runner") != "separately_authorized_private_fixture"
        or online.get("completed_at") is not None
    ):
        raise AuditExportError("deployment record is not awaiting online acceptance")
    _sha256(
        online.get("approved_case_spec_sha256"),
        "deployment approved case-spec SHA-256",
    )
    if os.path.lexists(record_path.with_name(f"{deployment_id}.accepted.json")):
        raise AuditExportError("deployment already has an accepted sidecar")

    release = _validate_release_identity(record, "deployment release")
    bundle_sha256 = _sha256(
        record.get("production_bundle_sha256"),
        "deployment production_bundle_sha256",
    )
    bundle_meta = _mapping(
        record.get("production_bundle_manifest"),
        "deployment production_bundle_manifest",
    )
    expected_bundle_relative = f"data/deployments/{deployment_id}.production_bundle.json"
    if set(bundle_meta) != {"path", "sha256", "extra_file_policy"}:
        raise AuditExportError("deployment production bundle locator fields changed")
    if (
        bundle_meta.get("path") != expected_bundle_relative
        or bundle_meta.get("extra_file_policy")
        != "fail_closed_owner_review_no_recursive_delete"
    ):
        raise AuditExportError("deployment production bundle path changed")
    bundle_path = app / expected_bundle_relative
    bundle, bundle_file_sha256 = _load_private_json(
        bundle_path,
        "deployment production bundle",
    )
    if bundle_file_sha256 != _sha256(
        bundle_meta.get("sha256"),
        "deployment production bundle file SHA-256",
    ):
        raise AuditExportError("deployment production bundle file changed")
    if set(bundle) != PRODUCTION_BUNDLE_FIELDS:
        raise AuditExportError("deployment production bundle field set changed")
    if (
        bundle.get("schema_version") != PRODUCTION_BUNDLE_SCHEMA
        or canonical_sha256(bundle) != bundle_sha256
    ):
        raise AuditExportError("deployment production bundle identity changed")
    files = bundle.get("files")
    if not isinstance(files, list):
        raise AuditExportError("deployment production bundle files are missing")
    entries: dict[str, str] = {}
    ordered_paths: list[str] = []
    for raw_item in files:
        item = _mapping(raw_item, "deployment production bundle entry")
        if set(item) != PRODUCTION_BUNDLE_ENTRY_FIELDS:
            raise AuditExportError("deployment production bundle entry fields changed")
        path = _text(item.get("path"), "deployment production bundle entry path")
        relative = Path(path)
        if relative.is_absolute() or relative.as_posix() != path or ".." in relative.parts:
            raise AuditExportError("deployment production bundle contains an unsafe path")
        digest = _sha256(item.get("sha256"), "deployment production bundle entry SHA-256")
        if item.get("git_mode") not in {"100644", "100755"}:
            raise AuditExportError("deployment production bundle Git mode changed")
        if path in entries:
            raise AuditExportError("deployment production bundle contains duplicate paths")
        entries[path] = digest
        ordered_paths.append(path)
    if ordered_paths != sorted(ordered_paths):
        raise AuditExportError("deployment production bundle paths are not canonical")
    exporter_relative = EXPORTER_RELATIVE.as_posix()
    expected_exporter_sha256 = entries.get(exporter_relative)
    if expected_exporter_sha256 is None:
        raise AuditExportError("deployment production bundle omits the audit exporter")
    expected_exporter_path = _assert_no_symlink_components(
        app / EXPORTER_RELATIVE,
        label="deployed audit exporter",
    )
    if SCRIPT_PATH != expected_exporter_path:
        raise AuditExportError("audit exporter is not running from the deployed application")
    exporter_sha256 = file_sha256(SCRIPT_PATH)
    if exporter_sha256 != expected_exporter_sha256:
        raise AuditExportError("deployed audit exporter differs from the production bundle")

    manifest_path = app / RUNTIME_MANIFEST_RELATIVE
    manifest, manifest_sha256 = _load_source_json(manifest_path, "T096 Runtime Manifest")
    if manifest_sha256 != release["runtime_manifest_sha256"]:
        raise AuditExportError("T096 Runtime Manifest differs from the deployment record")
    if manifest.get("runtime_id") != T096_RUNTIME_ID:
        raise AuditExportError("T096 Runtime Manifest runtime_id changed")
    closure = _mapping(
        _mapping(manifest.get("runtime_sources"), "Runtime sources").get(
            "python_import_closure"
        ),
        "Runtime import closure",
    )
    if closure.get("closure_sha256") != release["runtime_import_closure_sha256"]:
        raise AuditExportError("T096 Runtime import closure changed")
    formal_runtime_state = _formal_runtime_state(
        app,
        manifest,
        manifest_sha256=manifest_sha256,
        expected_corpus_sha256=release["corpus_sha256"],
    )
    return {
        "deployment_id": deployment_id,
        "deployment_record_sha256": observed_digest,
        "production_bundle_sha256": bundle_sha256,
        "production_bundle_file_sha256": bundle_file_sha256,
        "exporter_sha256": exporter_sha256,
        "release": release,
        "corpus_relative_path": formal_runtime_state["corpus_path"],
        "formal_runtime_state": formal_runtime_state,
    }


def _formal_runtime_state(
    app: Path,
    manifest: Mapping[str, Any],
    *,
    manifest_sha256: str,
    expected_corpus_sha256: str,
) -> dict[str, Any]:
    """Verify every Manifest artifact and return a body-free aggregate identity."""

    artifacts = _mapping(manifest.get("artifacts"), "Runtime artifacts")
    if not artifacts or "corpus" not in artifacts:
        raise AuditExportError("Runtime Manifest artifacts are incomplete")
    observed_paths: set[str] = set()
    identities: list[dict[str, Any]] = []
    corpus_path: str | None = None
    for artifact_name in sorted(artifacts):
        item = _mapping(
            artifacts[artifact_name],
            f"Runtime artifact {artifact_name}",
        )
        relative, path = _safe_relative_path(
            app,
            item.get("path"),
            f"Runtime artifact {artifact_name} path",
        )
        if relative in observed_paths:
            raise AuditExportError("Runtime Manifest aliases two artifacts")
        observed_paths.add(relative)
        declared_sha256 = _sha256(
            item.get("sha256"),
            f"Runtime artifact {artifact_name} SHA-256",
        )
        _raw, metadata = _stable_source_bytes(
            path,
            f"Runtime artifact {artifact_name}",
            maximum_bytes=MAX_FORMAL_ARTIFACT_BYTES,
            retain_bytes=False,
        )
        if metadata["sha256"] != declared_sha256:
            raise AuditExportError(
                f"Runtime artifact {artifact_name} differs from the frozen Manifest"
            )
        identities.append(
            {
                "name": artifact_name,
                "path": relative,
                "sha256": declared_sha256,
                "size": metadata["size"],
            }
        )
        if artifact_name == "corpus":
            corpus_path = relative
            if declared_sha256 != expected_corpus_sha256:
                raise AuditExportError("formal T096 corpus identity changed")
    assert corpus_path is not None
    body = {
        "runtime_manifest_sha256": manifest_sha256,
        "artifacts": identities,
    }
    return {
        **body,
        "corpus_path": corpus_path,
        "identity_sha256": canonical_sha256(body),
    }


def _typed_sqlite_value(value: object) -> dict[str, object]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "real", "value": value.hex()}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, bytes):
        return {"type": "blob", "value_hex": value.hex()}
    raise AuditExportError(f"unsupported SQLite value type: {type(value).__name__}")


def _quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def sqlite_logical_identity(path: Path, label: str) -> dict[str, Any]:
    absolute = _assert_no_symlink_components(path, label=label)
    metadata_before = absolute.stat(follow_symlinks=False)
    _validate_source_metadata(metadata_before, label)
    try:
        connection = sqlite3.connect(
            f"file:{absolute}?mode=ro",
            uri=True,
            timeout=2.0,
        )
        try:
            connection.execute("pragma query_only = on")
            connection.execute("pragma foreign_keys = on")
            connection.execute("begin")
            integrity = str(connection.execute("pragma integrity_check").fetchone()[0])
            foreign_keys = [
                [_typed_sqlite_value(value) for value in row]
                for row in connection.execute("pragma foreign_key_check")
            ]
            schema_objects = [
                {
                    "type": str(row[0]),
                    "name": str(row[1]),
                    "table_name": str(row[2]),
                    "sql": row[3] if isinstance(row[3], str) else None,
                }
                for row in connection.execute(
                    "select type, name, tbl_name, sql from sqlite_schema "
                    "where name not like 'sqlite_%' "
                    "and type in ('table','index','trigger','view') "
                    "order by type, name"
                )
            ]
            table_names = [
                str(row[0])
                for row in connection.execute(
                    "select name from sqlite_schema "
                    "where type='table' and name not like 'sqlite_%' order by name"
                )
            ]
            tables: list[dict[str, Any]] = []
            for table_name in table_names:
                quoted = _quoted_identifier(table_name)
                columns = [
                    {
                        "cid": int(row[0]),
                        "name": str(row[1]),
                        "declared_type": str(row[2] or ""),
                        "not_null": bool(row[3]),
                        "default": row[4],
                        "primary_key_order": int(row[5]),
                        "hidden": int(row[6]),
                    }
                    for row in connection.execute(f"pragma table_xinfo({quoted})")
                ]
                rows = [
                    canonical_bytes([_typed_sqlite_value(value) for value in row])
                    for row in connection.execute(f"select * from {quoted}")
                ]
                rows.sort()
                row_digest = hashlib.sha256()
                row_digest.update(b"[")
                for index, encoded in enumerate(rows):
                    if index:
                        row_digest.update(b",")
                    row_digest.update(encoded)
                row_digest.update(b"]")
                tables.append(
                    {
                        "name": table_name,
                        "columns": columns,
                        "row_count": len(rows),
                        "rows_sha256": row_digest.hexdigest(),
                    }
                )
            connection.rollback()
        finally:
            connection.close()
    except sqlite3.DatabaseError as error:
        raise AuditExportError(f"{label} logical identity failed") from error
    metadata_after = absolute.stat(follow_symlinks=False)
    if (
        metadata_after.st_dev != metadata_before.st_dev
        or metadata_after.st_ino != metadata_before.st_ino
        or metadata_after.st_nlink != 1
    ):
        raise AuditExportError(f"{label} path identity changed")
    if integrity != "ok" or foreign_keys:
        raise AuditExportError(f"{label} integrity or foreign keys failed")
    body = {
        "schema_version": "geowiki.sqlite-logical-identity.v1",
        "integrity_check": integrity,
        "foreign_key_violations": foreign_keys,
        "schema_objects_sha256": canonical_sha256(schema_objects),
        "tables": tables,
    }
    return {
        **body,
        "identity_sha256": canonical_sha256(body),
    }


def _log_marker(app: Path, relative: Path, label: str) -> dict[str, Any]:
    raw, metadata = _stable_source_bytes(
        app / relative,
        label,
        maximum_bytes=MAX_LOG_BYTES,
        allow_missing=True,
        retain_bytes=False,
    )
    if metadata["exists"] and not metadata["ends_with_lf"]:
        raise AuditExportError(f"{label} ends with a partial JSONL record")
    marker = dict(metadata)
    marker["path"] = relative.as_posix()
    marker["prefix_sha256"] = marker.pop("sha256")
    return marker


def _enrichment_state(app: Path) -> dict[str, Any]:
    raw, metadata = _stable_source_bytes(
        app / ENRICHMENT_LOG_RELATIVE,
        "knowledge-gap task log",
        maximum_bytes=MAX_LOG_BYTES,
        allow_missing=True,
        retain_bytes=False,
    )
    if metadata["exists"] and not metadata["ends_with_lf"]:
        raise AuditExportError("knowledge-gap task log ends with a partial record")
    projection = {
        "exists": bool(metadata["exists"]),
        "size": int(metadata["size"]),
        "sha256": str(metadata["sha256"]),
    }
    return {
        "path": ENRICHMENT_LOG_RELATIVE.as_posix(),
        **projection,
        "state_sha256": canonical_sha256(projection),
    }


def _formal_corpus_state(app: Path, corpus_relative: str) -> dict[str, Any]:
    _, corpus_path = _safe_relative_path(app, corpus_relative, "formal corpus path")
    raw, metadata = _stable_source_bytes(
        corpus_path,
        "formal T096 corpus",
        maximum_bytes=4 * 1024 * 1024 * 1024,
        retain_bytes=False,
    )
    del raw
    if metadata["sha256"] != T096_CORPUS_SHA256:
        raise AuditExportError("formal T096 corpus differs from the frozen release")
    return {
        "path": corpus_relative,
        "sha256": metadata["sha256"],
    }


def _mutable_state_sha256(candidate: Mapping[str, Any], enrichment: Mapping[str, Any]) -> str:
    return canonical_sha256(
        {
            "candidate_db_logical_identity_sha256": candidate["identity_sha256"],
            "enrichment_log_state_sha256": enrichment["state_sha256"],
        }
    )


def begin_window(
    *,
    app: Path,
    deployment_id: str,
    run_id: str,
    expected_deployment_record_sha256: str,
    window_path: Path,
) -> tuple[dict[str, Any], str]:
    app = _safe_app_root(app)
    run_id = _identifier(run_id, "run_id", RUN_ID_PATTERN)
    target = _validate_output_target(window_path, "audit window")
    deployment = _validate_deployment_binding(
        app,
        deployment_id,
        expected_deployment_record_sha256,
    )
    usage_marker = _log_marker(app, USAGE_LOG_RELATIVE, "usage log")
    retrieval_marker = _log_marker(app, RETRIEVAL_LOG_RELATIVE, "retrieval trace log")
    candidate = sqlite_logical_identity(app / CANDIDATE_DB_RELATIVE, "candidate database")
    enrichment = _enrichment_state(app)
    formal_runtime = dict(
        _mapping(
            deployment.get("formal_runtime_state"),
            "deployment formal Runtime state",
        )
    )
    formal = {
        "path": deployment["corpus_relative_path"],
        "sha256": deployment["release"]["corpus_sha256"],
    }
    mutable_state_sha256 = _mutable_state_sha256(candidate, enrichment)
    body = {
        "schema_version": WINDOW_SCHEMA,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "deployment": deployment,
        "log_prefixes": {
            "usage": usage_marker,
            "retrieval": retrieval_marker,
        },
        "states": {
            "candidate_db": candidate,
            "enrichment_log": enrichment,
            "formal_kb": formal,
            "formal_runtime": formal_runtime,
            "mutable_knowledge_state_sha256": mutable_state_sha256,
        },
    }
    window = _with_content_sha256(body)
    digest = _atomic_write_private_no_replace(target, window, "audit window")
    return window, digest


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


def _load_pending_report(
    path: Path,
    expected_sha256: str,
    *,
    window: Mapping[str, Any],
) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    pending, observed_sha256 = _load_private_json(path, "pending acceptance report")
    if observed_sha256 != _sha256(expected_sha256, "expected pending report SHA-256"):
        raise AuditExportError("pending report differs from its external SHA anchor")
    if set(pending) != PENDING_REPORT_FIELDS:
        raise AuditExportError("pending report field set changed")
    if (
        pending.get("schema_version") != PENDING_REPORT_SCHEMA
        or pending.get("status") != "pending_internal_trace_audit"
        or pending.get("accepted") is not False
        or pending.get("network_used") is not True
        or pending.get("trace_audit_status") != "pending"
        or pending.get("trace_audit_sha256") is not None
        or pending.get("run_id") != window.get("run_id")
    ):
        raise AuditExportError("pending report is not the bound unfinalized run")
    executed_at = _aware_datetime(
        pending.get("executed_at"),
        "pending report executed_at",
    )
    window_opened = _aware_datetime(
        window.get("created_at"),
        "audit window created_at",
    )
    if executed_at < window_opened or executed_at > datetime.now(timezone.utc):
        raise AuditExportError("pending report completion is outside the audit window")
    release = _validate_release_identity(
        _mapping(pending.get("release"), "pending release"),
        "pending release",
    )
    deployment_release = _mapping(
        _mapping(window.get("deployment"), "window deployment").get("release"),
        "window deployment release",
    )
    if release != deployment_release:
        raise AuditExportError("pending report release differs from the audit window")
    raw_cases = pending.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise AuditExportError("pending report cases are missing")
    if pending.get("case_count") != len(raw_cases):
        raise AuditExportError("pending report case count changed")
    pairs: list[dict[str, Any]] = []
    request_ids: set[str] = set()
    trace_ids: set[str] = set()
    quota_total = 0
    for index, raw_case in enumerate(raw_cases):
        case = dict(_mapping(raw_case, f"pending cases[{index}]"))
        if set(case) != PENDING_CASE_FIELDS:
            raise AuditExportError("pending case field set changed")
        request_id = _identifier(
            case.get("request_id"),
            f"pending cases[{index}].request_id",
            CORRELATION_ID_PATTERN,
        )
        trace_id = _identifier(
            case.get("trace_id"),
            f"pending cases[{index}].trace_id",
            CORRELATION_ID_PATTERN,
        )
        if request_id in request_ids or trace_id in trace_ids:
            raise AuditExportError("pending report reuses a request_id or trace_id")
        request_ids.add(request_id)
        trace_ids.add(trace_id)
        status_value = _text(case.get("status"), f"pending cases[{index}].status")
        if status_value not in {
            "ready",
            "insufficient_evidence",
            "out_of_scope",
            "clarification_required",
        }:
            raise AuditExportError("pending case status is invalid")
        quota_delta = case.get("quota_delta")
        if type(quota_delta) is not int or quota_delta not in {0, 1}:
            raise AuditExportError("pending case quota_delta is invalid")
        expected_delta = 0 if status_value in {"out_of_scope", "clarification_required"} else 1
        if quota_delta != expected_delta:
            raise AuditExportError("pending case status and quota_delta conflict")
        expected_access = case.get("expected_knowledge_access")
        if type(expected_access) is not bool or expected_access is not (expected_delta == 1):
            raise AuditExportError("pending case Knowledge-access expectation changed")
        quota_total += quota_delta
        pairs.append(
            {
                "case_id": _text(case.get("case_id"), f"pending cases[{index}].case_id"),
                "request_id": request_id,
                "trace_id": trace_id,
                "status": status_value,
                "quota_delta": quota_delta,
                "expected_knowledge_access": expected_access,
            }
        )
    if pending.get("quota_delta") != quota_total:
        raise AuditExportError("pending aggregate quota_delta changed")
    return pending, observed_sha256, pairs


def _load_window(path: Path, expected_sha256: str) -> tuple[dict[str, Any], str]:
    window, observed_sha256 = _load_private_json(path, "audit window")
    if observed_sha256 != _sha256(expected_sha256, "expected audit window SHA-256"):
        raise AuditExportError("audit window differs from its external SHA anchor")
    if set(window) != WINDOW_FIELDS:
        raise AuditExportError("audit window field set changed")
    content_sha256 = window.pop("content_sha256", None)
    if content_sha256 != canonical_sha256(window):
        raise AuditExportError("audit window content digest changed")
    window["content_sha256"] = content_sha256
    if window.get("schema_version") != WINDOW_SCHEMA:
        raise AuditExportError("audit window identity changed")
    _identifier(window.get("run_id"), "audit window run_id", RUN_ID_PATTERN)
    _aware_datetime(window.get("created_at"), "audit window created_at")
    return window, observed_sha256


def _read_appended_log(
    app: Path,
    marker: Mapping[str, Any],
    label: str,
) -> tuple[bytes, int]:
    relative_text = _text(marker.get("path"), f"{label} marker path")
    relative = Path(relative_text)
    expected_relative = USAGE_LOG_RELATIVE if label == "usage log" else RETRIEVAL_LOG_RELATIVE
    if relative != expected_relative:
        raise AuditExportError(f"{label} marker path changed")
    raw, metadata = _stable_source_bytes(
        app / relative,
        label,
        maximum_bytes=MAX_LOG_BYTES,
    )
    if raw and not raw.endswith(b"\n"):
        raise AuditExportError(f"{label} ends with a partial JSONL record")
    before_size = marker.get("size")
    if type(before_size) is not int or before_size < 0 or before_size > len(raw):
        raise AuditExportError(f"{label} was truncated")
    if bool(marker.get("exists")):
        if (
            metadata.get("device") != marker.get("device")
            or metadata.get("inode") != marker.get("inode")
        ):
            raise AuditExportError(f"{label} was rotated or replaced")
    if hashlib.sha256(raw[:before_size]).hexdigest() != _sha256(
        marker.get("prefix_sha256"),
        f"{label} prefix SHA-256",
    ):
        raise AuditExportError(f"{label} prefix changed after the audit window opened")
    return raw[before_size:], before_size


def _parse_jsonl_suffix(raw: bytes, base_offset: int, label: str) -> list[dict[str, Any]]:
    if not raw:
        return []
    if not raw.endswith(b"\n"):
        raise AuditExportError(f"{label} suffix ends with a partial record")
    records: list[dict[str, Any]] = []
    offset = base_offset
    for index, line in enumerate(raw.splitlines(keepends=True)):
        if not line.endswith(b"\n"):
            raise AuditExportError(f"{label} contains a partial record")
        record_raw = line[:-1]
        if len(record_raw) > MAX_LOG_LINE_BYTES:
            raise AuditExportError(f"{label} record exceeds its safe size limit")
        payload = _strict_json(record_raw, f"{label} record {index}")
        record = dict(_mapping(payload, f"{label} record {index}"))
        record["__offset"] = offset
        record["__length"] = len(line)
        record["__record_sha256"] = hashlib.sha256(record_raw).hexdigest()
        records.append(record)
        offset += len(line)
    return records


def _select_pair_records(
    records: Iterable[Mapping[str, Any]],
    pairs: list[dict[str, Any]],
    label: str,
) -> dict[tuple[str, str], Mapping[str, Any]]:
    expected = {(item["request_id"], item["trace_id"]): item for item in pairs}
    expected_requests = {item[0] for item in expected}
    expected_traces = {item[1] for item in expected}
    selected: dict[tuple[str, str], Mapping[str, Any]] = {}
    for record in records:
        request_id = record.get("request_id")
        trace_id = record.get("trace_id")
        touches_run = request_id in expected_requests or trace_id in expected_traces
        if not touches_run:
            continue
        identity = (request_id, trace_id)
        if identity not in expected:
            raise AuditExportError(f"{label} contains a cross-bound request/trace identity")
        if identity in selected:
            raise AuditExportError(f"{label} contains duplicate records for one pair")
        selected[identity] = record
    if set(selected) != set(expected):
        raise AuditExportError(f"{label} is missing one or more pending request/trace pairs")
    return selected


def _record_time(
    record: Mapping[str, Any],
    label: str,
    window_opened: datetime,
    window_closed: datetime,
) -> str:
    value = _text(record.get("timestamp"), f"{label} timestamp")
    observed = _aware_datetime(value, f"{label} timestamp")
    if observed < window_opened or observed > window_closed:
        raise AuditExportError(f"{label} is outside the audit window")
    return value


def _application_ledger_projection(
    app: Path,
    pairs: list[dict[str, Any]],
) -> dict[str, dict[str, Any] | None]:
    path = _assert_no_symlink_components(app / APPLICATION_DB_RELATIVE, label="application database")
    _validate_source_metadata(path.stat(follow_symlinks=False), "application database")
    request_ids = [item["request_id"] for item in pairs]
    placeholders = ",".join("?" for _ in request_ids)
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("pragma query_only = on")
            connection.execute("begin")
            columns = {
                str(row[1]) for row in connection.execute("pragma table_info(qa_requests)")
            }
            required_columns = {
                "request_id",
                "status",
                "quota_consumed",
                "quota_units",
                "quota_consumed_units",
                "request_mode",
                "created_at",
                "finished_at",
            }
            if not required_columns <= columns:
                raise AuditExportError("application quota ledger schema changed")
            rows = connection.execute(
                "select request_id, status, quota_consumed, quota_units, "
                "quota_consumed_units, request_mode, created_at, finished_at "
                f"from qa_requests where request_id in ({placeholders})",
                request_ids,
            ).fetchall()
            connection.rollback()
        finally:
            connection.close()
    except sqlite3.DatabaseError as error:
        raise AuditExportError("application quota ledger read failed") from error
    result: dict[str, dict[str, Any] | None] = {request_id: None for request_id in request_ids}
    for row in rows:
        request_id = str(row["request_id"])
        if result.get(request_id) is not None:
            raise AuditExportError("application quota ledger contains duplicate request_id")
        result[request_id] = {
            "request_id": request_id,
            "status": str(row["status"]),
            "quota_consumed": int(row["quota_consumed"]),
            "quota_units": int(row["quota_units"]),
            "quota_consumed_units": int(row["quota_consumed_units"]),
            "request_mode": str(row["request_mode"]),
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
        }
    return result


def _usage_export_pairs(
    pairs: list[dict[str, Any]],
    records: Mapping[tuple[str, str], Mapping[str, Any]],
    ledger: Mapping[str, dict[str, Any] | None],
    window_opened: datetime,
    window_closed: datetime,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    charged_status = {
        "ready": "answered",
        "insufficient_evidence": "insufficient_evidence",
    }
    for pair in pairs:
        identity = (pair["request_id"], pair["trace_id"])
        record = records[identity]
        if record.get("endpoint") != "/api/evidence" or record.get("method") != "POST":
            raise AuditExportError("usage record endpoint changed")
        if record.get("status") != pair["status"]:
            raise AuditExportError("usage record status differs from the pending report")
        units = record.get("quota_consumed_units")
        if type(units) is not int or units != pair["quota_delta"]:
            raise AuditExportError("usage record quota differs from the pending report")
        consumed = record.get("quota_consumed")
        if type(consumed) is not bool or consumed is not (units > 0):
            raise AuditExportError("usage record quota boolean is inconsistent")
        ledger_row = ledger[pair["request_id"]]
        if pair["quota_delta"] == 0:
            if ledger_row is not None:
                raise AuditExportError("pre-retrieval case unexpectedly entered the quota ledger")
            ledger_state = {"present": False}
        else:
            if ledger_row is None:
                raise AuditExportError("charged case is missing from the quota ledger")
            expected_status = charged_status[pair["status"]]
            if (
                ledger_row["status"] != expected_status
                or ledger_row["quota_consumed"] != 1
                or ledger_row["quota_units"] != 1
                or ledger_row["quota_consumed_units"] != 1
                or ledger_row["request_mode"] != "basic"
                or not ledger_row["finished_at"]
            ):
                raise AuditExportError("application quota ledger contradicts the usage record")
            ledger_state = {
                "present": True,
                "record_sha256": canonical_sha256(ledger_row),
            }
        result.append(
            {
                "case_id": pair["case_id"],
                "request_id": pair["request_id"],
                "trace_id": pair["trace_id"],
                "status": pair["status"],
                "quota_consumed_units": units,
                "timestamp": _record_time(
                    record,
                    "usage record",
                    window_opened,
                    window_closed,
                ),
                "source_offset": record["__offset"],
                "source_length": record["__length"],
                "usage_record_sha256": record["__record_sha256"],
                "quota_ledger": ledger_state,
            }
        )
    return result


def _knowledge_call_counts(record: Mapping[str, Any]) -> dict[str, int]:
    rounds = record.get("knowledge_rounds", [])
    if rounds is None:
        rounds = []
    if not isinstance(rounds, list):
        raise AuditExportError("retrieval trace knowledge_rounds is invalid")
    errors = record.get("knowledge_errors", [])
    if errors is None:
        errors = []
    if not isinstance(errors, list):
        raise AuditExportError("retrieval trace knowledge_errors is invalid")
    failed_searches = 0
    for raw_error in errors:
        error = _mapping(raw_error, "retrieval trace knowledge error")
        if error.get("phase") in {"initial", "supplemental"}:
            failed_searches += 1
    catalog_calls = 0
    authority = record.get("authority_anchor")
    if authority is not None:
        authority_mapping = _mapping(authority, "retrieval trace authority_anchor")
        anchor = _mapping(
            authority_mapping.get("anchor"),
            "retrieval trace authority anchor contract",
        )
        if anchor.get("mode") == "strict_authority":
            standards = anchor.get("standard_numbers")
            if not isinstance(standards, list) or not standards:
                raise AuditExportError("strict authority trace has no standard numbers")
            if len(set(str(value) for value in standards)) != len(standards):
                raise AuditExportError("strict authority trace repeats a standard number")
            catalog_calls = len(standards)
    retrieval = record.get("retrieval")
    if retrieval is not None:
        retrieval_mapping = _mapping(retrieval, "retrieval trace retrieval stats")
        query_count = retrieval_mapping.get("query_count")
        if type(query_count) is not int or query_count != len(rounds):
            raise AuditExportError("retrieval query_count differs from successful Knowledge rounds")
    return {
        "catalog_calls": catalog_calls,
        "search_successes": len(rounds),
        "search_failures": failed_searches,
        "total": catalog_calls + len(rounds) + failed_searches,
    }


def _retrieval_export_pairs(
    pairs: list[dict[str, Any]],
    records: Mapping[tuple[str, str], Mapping[str, Any]],
    window_opened: datetime,
    window_closed: datetime,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for pair in pairs:
        identity = (pair["request_id"], pair["trace_id"])
        record = records[identity]
        if record.get("status") != pair["status"]:
            raise AuditExportError("retrieval trace status differs from the pending report")
        counts = _knowledge_call_counts(record)
        if (counts["total"] > 0) is not pair["expected_knowledge_access"]:
            raise AuditExportError("retrieval trace Knowledge-access boundary changed")
        result.append(
            {
                "case_id": pair["case_id"],
                "request_id": pair["request_id"],
                "trace_id": pair["trace_id"],
                "status": pair["status"],
                "timestamp": _record_time(
                    record,
                    "retrieval trace",
                    window_opened,
                    window_closed,
                ),
                "source_offset": record["__offset"],
                "source_length": record["__length"],
                "knowledge_calls": counts["total"],
                "knowledge_call_breakdown": counts,
                "retrieval_trace_record_sha256": record["__record_sha256"],
            }
        )
    return result


def _validate_finish_targets(paths: Iterable[Path], protected: Iterable[Path]) -> list[Path]:
    targets = [_validate_output_target(path, "audit export target") for path in paths]
    if len(set(targets)) != len(targets):
        raise AuditExportError("audit export targets must be distinct")
    protected_paths = {_absolute(path) for path in protected}
    if any(target in protected_paths for target in targets):
        raise AuditExportError("audit export target aliases a protected input")
    return targets


def finish_window(
    *,
    app: Path,
    window_path: Path,
    expected_window_sha256: str,
    pending_path: Path,
    expected_pending_sha256: str,
    usage_export_path: Path,
    retrieval_export_path: Path,
    state_export_path: Path,
    trace_audit_path: Path,
) -> dict[str, str]:
    app = _safe_app_root(app)
    targets = _validate_finish_targets(
        [
            usage_export_path,
            retrieval_export_path,
            state_export_path,
            trace_audit_path,
        ],
        [window_path, pending_path],
    )
    usage_target, retrieval_target, state_target, trace_target = targets
    window, window_sha256 = _load_window(window_path, expected_window_sha256)
    deployment_window = _mapping(window.get("deployment"), "window deployment")
    deployment_id = _identifier(
        deployment_window.get("deployment_id"),
        "window deployment_id",
        DEPLOYMENT_ID_PATTERN,
    )
    deployment = _validate_deployment_binding(
        app,
        deployment_id,
        _sha256(
            deployment_window.get("deployment_record_sha256"),
            "window deployment record SHA-256",
        ),
    )
    if deployment != deployment_window:
        raise AuditExportError("deployment binding changed after the audit window opened")
    if SCRIPT_PATH.stat().st_nlink != 1:
        raise AuditExportError("audit exporter must not be hard-linked")
    pending, pending_sha256, pairs = _load_pending_report(
        pending_path,
        expected_pending_sha256,
        window=window,
    )
    window_opened = _aware_datetime(window.get("created_at"), "audit window created_at")
    window_closed = _aware_datetime(
        pending.get("executed_at"),
        "pending report executed_at",
    )

    prefixes = _mapping(window.get("log_prefixes"), "window log_prefixes")
    usage_suffix, usage_base = _read_appended_log(
        app,
        _mapping(prefixes.get("usage"), "window usage prefix"),
        "usage log",
    )
    retrieval_suffix, retrieval_base = _read_appended_log(
        app,
        _mapping(prefixes.get("retrieval"), "window retrieval prefix"),
        "retrieval log",
    )
    usage_records = _select_pair_records(
        _parse_jsonl_suffix(usage_suffix, usage_base, "usage log"),
        pairs,
        "usage log",
    )
    retrieval_records = _select_pair_records(
        _parse_jsonl_suffix(retrieval_suffix, retrieval_base, "retrieval log"),
        pairs,
        "retrieval log",
    )
    ledger = _application_ledger_projection(app, pairs)
    usage_pairs = _usage_export_pairs(
        pairs,
        usage_records,
        ledger,
        window_opened,
        window_closed,
    )
    retrieval_pairs = _retrieval_export_pairs(
        pairs,
        retrieval_records,
        window_opened,
        window_closed,
    )

    states_before = _mapping(window.get("states"), "window states")
    candidate_after = sqlite_logical_identity(
        app / CANDIDATE_DB_RELATIVE,
        "candidate database",
    )
    enrichment_after = _enrichment_state(app)
    formal_after = {
        "path": deployment["corpus_relative_path"],
        "sha256": deployment["release"]["corpus_sha256"],
    }
    formal_runtime_after = dict(
        _mapping(
            deployment.get("formal_runtime_state"),
            "deployment formal Runtime state",
        )
    )
    mutable_after_sha256 = _mutable_state_sha256(candidate_after, enrichment_after)
    mutable_before_sha256 = _sha256(
        states_before.get("mutable_knowledge_state_sha256"),
        "window mutable knowledge state SHA-256",
    )
    if mutable_after_sha256 != mutable_before_sha256:
        raise AuditExportError("candidate or enrichment state changed during acceptance")
    formal_before = _mapping(states_before.get("formal_kb"), "window formal_kb")
    if (
        formal_before.get("sha256") != T096_CORPUS_SHA256
        or formal_after.get("sha256") != T096_CORPUS_SHA256
    ):
        raise AuditExportError("formal Knowledge corpus changed during acceptance")
    formal_runtime_before = _mapping(
        states_before.get("formal_runtime"),
        "window formal Runtime state",
    )
    formal_runtime_before_sha256 = _sha256(
        formal_runtime_before.get("identity_sha256"),
        "window formal Runtime state SHA-256",
    )
    formal_runtime_after_sha256 = _sha256(
        formal_runtime_after.get("identity_sha256"),
        "current formal Runtime state SHA-256",
    )
    if formal_runtime_after_sha256 != formal_runtime_before_sha256:
        raise AuditExportError("formal Runtime artifacts changed during acceptance")

    common = {
        "run_id": window["run_id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "window_sha256": window_sha256,
        "pending_report_sha256": pending_sha256,
        "deployment_record_sha256": deployment["deployment_record_sha256"],
        "production_bundle_sha256": deployment["production_bundle_sha256"],
        "production_bundle_file_sha256": deployment[
            "production_bundle_file_sha256"
        ],
        "exporter_sha256": deployment["exporter_sha256"],
    }
    usage_export = _with_content_sha256(
        {
            "schema_version": USAGE_EXPORT_SCHEMA,
            **common,
            "source": {
                "path": USAGE_LOG_RELATIVE.as_posix(),
                "prefix_size": usage_base,
                "selected_record_count": len(usage_pairs),
            },
            "pairs": usage_pairs,
        }
    )
    retrieval_export = _with_content_sha256(
        {
            "schema_version": RETRIEVAL_EXPORT_SCHEMA,
            **common,
            "source": {
                "path": RETRIEVAL_LOG_RELATIVE.as_posix(),
                "prefix_size": retrieval_base,
                "selected_record_count": len(retrieval_pairs),
            },
            "pairs": retrieval_pairs,
        }
    )
    usage_export_sha256 = hashlib.sha256(_json_file_bytes(usage_export)).hexdigest()
    retrieval_export_sha256 = hashlib.sha256(
        _json_file_bytes(retrieval_export)
    ).hexdigest()

    usage_by_identity = {
        (item["request_id"], item["trace_id"]): item for item in usage_pairs
    }
    retrieval_by_identity = {
        (item["request_id"], item["trace_id"]): item for item in retrieval_pairs
    }
    trace_pairs: list[dict[str, Any]] = []
    for pair in pairs:
        identity = (pair["request_id"], pair["trace_id"])
        usage_item = usage_by_identity[identity]
        retrieval_item = retrieval_by_identity[identity]
        trace_pairs.append(
            {
                "request_id": pair["request_id"],
                "trace_id": pair["trace_id"],
                "status": pair["status"],
                "quota_consumed_units": usage_item["quota_consumed_units"],
                "knowledge_calls": retrieval_item["knowledge_calls"],
                "enrichment_tasks_created": 0,
                "formal_kb_writes": 0,
                "usage_record_sha256": usage_item["usage_record_sha256"],
                "retrieval_trace_record_sha256": retrieval_item[
                    "retrieval_trace_record_sha256"
                ],
            }
        )
    state_export = _with_content_sha256(
        {
            "schema_version": STATE_EXPORT_SCHEMA,
            **common,
            "candidate_state_before_sha256": mutable_before_sha256,
            "candidate_state_after_sha256": mutable_after_sha256,
            "candidate_db_before": states_before.get("candidate_db"),
            "candidate_db_after": candidate_after,
            "enrichment_state_before": states_before.get("enrichment_log"),
            "enrichment_state_after": enrichment_after,
            "corpus_state_before": formal_before,
            "corpus_state_after": formal_after,
            "formal_kb_state_before": formal_runtime_before,
            "formal_kb_state_after": formal_runtime_after,
            "unchanged": {
                "candidate_and_enrichment": True,
                "corpus": True,
                "formal_kb": True,
            },
        }
    )
    state_export_sha256 = hashlib.sha256(_json_file_bytes(state_export)).hexdigest()
    trace_audit = {
        "schema_version": TRACE_AUDIT_SCHEMA,
        "run_id": window["run_id"],
        "release": dict(deployment["release"]),
        "pending_report_sha256": pending_sha256,
        "deployment_record_sha256": deployment["deployment_record_sha256"],
        "production_bundle_sha256": deployment["production_bundle_sha256"],
        "production_bundle_file_sha256": deployment[
            "production_bundle_file_sha256"
        ],
        "exporter_sha256": deployment["exporter_sha256"],
        "window_sha256": window_sha256,
        "usage_export_sha256": usage_export_sha256,
        "retrieval_export_sha256": retrieval_export_sha256,
        "state_export_sha256": state_export_sha256,
        "candidate_state_before_sha256": mutable_before_sha256,
        "candidate_state_after_sha256": mutable_after_sha256,
        "corpus_state_before_sha256": T096_CORPUS_SHA256,
        "corpus_state_after_sha256": T096_CORPUS_SHA256,
        "formal_kb_state_before_sha256": formal_runtime_before_sha256,
        "formal_kb_state_after_sha256": formal_runtime_after_sha256,
        "pairs": trace_pairs,
    }
    trace_audit_sha256 = hashlib.sha256(_json_file_bytes(trace_audit)).hexdigest()

    usage_observed = _atomic_write_private_no_replace(
        usage_target,
        usage_export,
        "usage export",
    )
    if usage_observed != usage_export_sha256:
        raise AuditExportError("usage export digest changed during publication")
    retrieval_observed = _atomic_write_private_no_replace(
        retrieval_target,
        retrieval_export,
        "retrieval export",
    )
    if retrieval_observed != retrieval_export_sha256:
        raise AuditExportError("retrieval export digest changed during publication")
    state_observed = _atomic_write_private_no_replace(
        state_target,
        state_export,
        "state export",
    )
    if state_observed != state_export_sha256:
        raise AuditExportError("state export digest changed during publication")
    trace_observed = _atomic_write_private_no_replace(
        trace_target,
        trace_audit,
        "trace audit",
    )
    if trace_observed != trace_audit_sha256:
        raise AuditExportError("trace audit digest changed during publication")
    return {
        "usage_export_sha256": usage_observed,
        "retrieval_export_sha256": retrieval_observed,
        "state_export_sha256": state_observed,
        "trace_audit_sha256": trace_observed,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    begin = subparsers.add_parser("begin", help="open a production audit window")
    begin.add_argument("app", type=Path)
    begin.add_argument("deployment_id")
    begin.add_argument("run_id")
    begin.add_argument("--expected-deployment-record-sha256", required=True)
    begin.add_argument("--window", type=Path, required=True)

    finish = subparsers.add_parser("finish", help="close a production audit window")
    finish.add_argument("app", type=Path)
    finish.add_argument("--window", type=Path, required=True)
    finish.add_argument("--expected-window-sha256", required=True)
    finish.add_argument("--pending-report", type=Path, required=True)
    finish.add_argument("--expected-pending-report-sha256", required=True)
    finish.add_argument("--usage-export", type=Path, required=True)
    finish.add_argument("--retrieval-export", type=Path, required=True)
    finish.add_argument("--state-export", type=Path, required=True)
    finish.add_argument("--trace-audit", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "begin":
        _window, digest = begin_window(
            app=args.app,
            deployment_id=args.deployment_id,
            run_id=args.run_id,
            expected_deployment_record_sha256=args.expected_deployment_record_sha256,
            window_path=args.window,
        )
        result = {
            "schema_version": COMMAND_RESULT_SCHEMA,
            "command": "begin",
            "run_id": args.run_id,
            "window_sha256": digest,
        }
    else:
        digests = finish_window(
            app=args.app,
            window_path=args.window,
            expected_window_sha256=args.expected_window_sha256,
            pending_path=args.pending_report,
            expected_pending_sha256=args.expected_pending_report_sha256,
            usage_export_path=args.usage_export,
            retrieval_export_path=args.retrieval_export,
            state_export_path=args.state_export,
            trace_audit_path=args.trace_audit,
        )
        result = {
            "schema_version": COMMAND_RESULT_SCHEMA,
            "command": "finish",
            **digests,
        }
    sys.stdout.buffer.write(canonical_bytes(result) + b"\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AuditExportError, OSError, ValueError) as error:
        print(f"audit export error: {error}", file=sys.stderr)
        raise SystemExit(1)
