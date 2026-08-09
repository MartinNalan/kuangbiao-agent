from __future__ import annotations

"""Validate an external, release-and-runtime-bound T096 deployment approval.

Runtime manifests describe immutable code and knowledge assets.  Operational
approval is deliberately separate: changing an accepted Manifest in place to
set mutable booleans would destroy the identity that the approval is meant to
authorize.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import Any, Mapping
import unicodedata


T096_DEPLOYMENT_APPROVAL_SCHEMA = "geowiki.t096-deployment-approval.v2"
T096_DEPLOYMENT_TARGET = "geowiki-cloud-production"
T096_DEPLOYMENT_ACTIONS = (
    "deployment_authorized",
    "cloud_activation_authorized",
    "service_restart_authorized",
)
PRODUCTION_BUNDLE_SCHEMA = "geowiki.git-production-bundle.v2"
PRODUCTION_TRACKED_SCOPE = (
    "src",
    "scripts",
    "deploy",
    "web",
    "schemas",
    "requirements.txt",
    "pyproject.toml",
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GIT_COMMIT = re.compile(r"[0-9a-f]{40}")


class DeploymentApprovalError(ValueError):
    """The external deployment approval is absent, stale or out of scope."""


@dataclass(frozen=True)
class DeploymentApproval:
    approval_id: str
    approved_by: str
    approved_at: str
    expires_at: str
    runtime_id: str
    git_commit: str
    production_bundle_sha256: str
    runtime_manifest_sha256: str
    runtime_import_closure_sha256: str
    corpus_sha256: str
    runtime_dependency_sha256: str
    online_acceptance_suite_sha256: str
    record_sha256: str


@dataclass(frozen=True)
class ProductionBundleIdentity:
    git_commit: str
    production_bundle_sha256: str
    file_count: int
    files: tuple[tuple[str, str], ...]
    git_modes: tuple[tuple[str, str], ...]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _reject_duplicate_object_pairs(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DeploymentApprovalError(
                f"JSON object contains a duplicate key: {key}"
            )
        result[key] = value
    return result


def _absolute_without_symlink_resolution(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _assert_no_symlink_components(path: Path, *, label: str) -> Path:
    """Return an absolute path after rejecting every existing symlink component."""

    absolute = _absolute_without_symlink_resolution(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode):
            raise DeploymentApprovalError(
                f"{label} path must not contain symlinks: {current}"
            )
    return absolute


def _stable_regular_bytes(
    path: Path,
    *,
    label: str,
    exact_mode: int | None = None,
) -> tuple[Path, bytes, os.stat_result]:
    absolute = _assert_no_symlink_components(path, label=label)
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(absolute, flags)
    except OSError as error:
        raise DeploymentApprovalError(f"{label} is missing or unsafe") from error
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise DeploymentApprovalError(f"{label} must be a regular file")
        if before.st_nlink != 1:
            raise DeploymentApprovalError(f"{label} must not be hard-linked")
        if before.st_uid != os.geteuid():
            raise DeploymentApprovalError(f"{label} owner changed")
        if exact_mode is not None and stat.S_IMODE(before.st_mode) != exact_mode:
            raise DeploymentApprovalError(
                f"{label} permissions must be {exact_mode:04o}"
            )
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            payload = stream.read()
        after = os.fstat(descriptor)
        stable_fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if any(getattr(before, key) != getattr(after, key) for key in stable_fields):
            raise DeploymentApprovalError(f"{label} changed while it was read")
        return absolute, payload, after
    finally:
        os.close(descriptor)


def _required_text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DeploymentApprovalError(f"deployment approval {key} is required")
    value = value.strip()
    if len(value) > 512 or any(
        unicodedata.category(character).startswith("C") for character in value
    ):
        raise DeploymentApprovalError(
            f"deployment approval {key} contains unsafe characters or is too long"
        )
    return value


def _required_digest(payload: Mapping[str, Any], key: str) -> str:
    value = _required_text(payload, key).lower()
    if _SHA256.fullmatch(value) is None:
        raise DeploymentApprovalError(
            f"deployment approval {key} must be a lowercase SHA-256"
        )
    return value


def production_bundle_document(
    entries: Mapping[str, str],
    git_modes: Mapping[str, str],
) -> dict[str, object]:
    """Return the canonical path, Git mode and byte-SHA transfer document."""

    normalized: list[dict[str, str]] = []
    if set(entries) != set(git_modes):
        raise DeploymentApprovalError("production bundle path/mode sets differ")
    for raw_path, raw_digest in sorted(entries.items()):
        path = str(raw_path)
        digest = str(raw_digest).lower()
        relative = Path(path)
        if (
            not path
            or relative.is_absolute()
            or relative.as_posix() != path
            or ".." in relative.parts
            or any(
                unicodedata.category(character).startswith("C")
                for character in path
            )
        ):
            raise DeploymentApprovalError(f"invalid production bundle path: {path}")
        if not (
            relative.parts[0] in PRODUCTION_TRACKED_SCOPE[:5]
            or path in PRODUCTION_TRACKED_SCOPE[5:]
        ):
            raise DeploymentApprovalError(
                f"production bundle path is out of scope: {path}"
            )
        if _SHA256.fullmatch(digest) is None:
            raise DeploymentApprovalError(
                f"invalid production bundle SHA-256: {path}"
            )
        git_mode = str(git_modes[raw_path])
        if git_mode not in {"100644", "100755"}:
            raise DeploymentApprovalError(
                f"invalid production bundle Git mode: {path}"
            )
        normalized.append(
            {"path": path, "sha256": digest, "git_mode": git_mode}
        )
    if not normalized:
        raise DeploymentApprovalError("production bundle is empty")
    return {
        "schema_version": PRODUCTION_BUNDLE_SCHEMA,
        "files": normalized,
    }


def canonical_production_bundle_sha256(
    entries: Mapping[str, str],
    git_modes: Mapping[str, str],
) -> str:
    """Hash the sorted Git path + mode + byte-SHA transfer contract."""

    body = production_bundle_document(entries, git_modes)
    encoded = json.dumps(
        body,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_git_production_identity(
    project_root: Path,
    *,
    require_clean: bool,
) -> ProductionBundleIdentity:
    """Return the exact Git commit and tracked production-byte bundle identity."""

    root = _assert_no_symlink_components(
        project_root,
        label="Git production project root",
    )
    if not root.is_dir():
        raise DeploymentApprovalError("Git production project root is missing")
    if require_clean:
        for arguments in (
            ("git", "diff", "--quiet", "--", *PRODUCTION_TRACKED_SCOPE),
            (
                "git",
                "diff",
                "--cached",
                "--quiet",
                "--",
                *PRODUCTION_TRACKED_SCOPE,
            ),
        ):
            result = subprocess.run(arguments, cwd=root, check=False)
            if result.returncode != 0:
                raise DeploymentApprovalError(
                    "deployment requires a clean Git-tracked production scope"
                )

    try:
        commit = subprocess.run(
            ("git", "rev-parse", "--verify", "HEAD"),
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip().lower()
        tracked_raw = subprocess.run(
            (
                "git",
                "ls-files",
                "--stage",
                "-z",
                "--",
                *PRODUCTION_TRACKED_SCOPE,
            ),
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise DeploymentApprovalError(
            "unable to resolve the Git production identity"
        ) from error
    if _GIT_COMMIT.fullmatch(commit) is None:
        raise DeploymentApprovalError("Git commit identity is invalid")

    entries: dict[str, str] = {}
    git_modes: dict[str, str] = {}
    for record in tracked_raw.split(b"\0"):
        if not record:
            continue
        try:
            metadata, encoded_path = record.split(b"\t", 1)
            git_mode, git_object_id, stage = metadata.split(b" ", 2)
            relative = encoded_path.decode("utf-8")
        except (UnicodeDecodeError, ValueError) as error:
            raise DeploymentApprovalError(
                "production bundle contains invalid Git index metadata"
            ) from error
        if stage != b"0":
            raise DeploymentApprovalError(
                f"production bundle contains an unmerged Git path: {relative}"
            )
        path = (root / relative).resolve(strict=False)
        try:
            path.relative_to(root)
        except ValueError as error:
            raise DeploymentApprovalError(
                f"production bundle path escapes project: {relative}"
            ) from error
        source = root / relative
        if git_mode == b"120000" or source.is_symlink():
            raise DeploymentApprovalError(
                f"production bundle must not contain symlinks: {relative}"
            )
        if git_mode not in {b"100644", b"100755"}:
            raise DeploymentApprovalError(
                f"tracked production path type changed: {relative}"
            )
        _, payload, metadata = _stable_regular_bytes(
            source,
            label=f"production file {relative}",
        )
        actual_mode = stat.S_IMODE(metadata.st_mode)
        if actual_mode & 0o022:
            raise DeploymentApprovalError(
                f"production file grants group/other write access: {relative}"
            )
        expected_mode = 0o755 if git_mode == b"100755" else 0o644
        if require_clean and actual_mode != expected_mode:
            raise DeploymentApprovalError(
                f"production file mode differs from approved Git mode: {relative}"
            )
        if require_clean:
            git_blob = b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload
            if hashlib.sha1(git_blob).hexdigest().encode("ascii") != git_object_id:
                raise DeploymentApprovalError(
                    "deployment production bytes differ from the Git commit: "
                    + relative
                )
        entries[relative] = hashlib.sha256(payload).hexdigest()
        git_modes[relative] = git_mode.decode("ascii")

    return ProductionBundleIdentity(
        git_commit=commit,
        production_bundle_sha256=canonical_production_bundle_sha256(
            entries,
            git_modes,
        ),
        file_count=len(entries),
        files=tuple(sorted(entries.items())),
        git_modes=tuple(sorted(git_modes.items())),
    )


def _timestamp(value: str, key: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise DeploymentApprovalError(
            f"deployment approval {key} must be ISO-8601"
        ) from error
    if parsed.tzinfo is None:
        raise DeploymentApprovalError(
            f"deployment approval {key} must include a timezone"
        )
    return parsed.astimezone(timezone.utc)


def validate_t096_deployment_approval(
    approval_path: Path,
    *,
    runtime_id: str,
    runtime_manifest_path: Path,
    git_commit: str,
    production_bundle_sha256: str,
    runtime_dependency_sha256: str | None = None,
    approval_record_sha256: str | None = None,
    now: datetime | None = None,
    minimum_remaining: timedelta | None = None,
) -> DeploymentApproval:
    """Return a validated approval or raise before credentials/network use."""

    _, approval_bytes, _ = _stable_regular_bytes(
        approval_path,
        label="T096 deployment approval",
        exact_mode=0o600,
    )
    _, manifest_bytes, _ = _stable_regular_bytes(
        runtime_manifest_path,
        label="T096 runtime Manifest",
    )
    record_sha256 = hashlib.sha256(approval_bytes).hexdigest()
    if approval_record_sha256 is not None:
        expected_record_sha256 = str(approval_record_sha256).lower()
        if (
            _SHA256.fullmatch(expected_record_sha256) is None
            or expected_record_sha256 != record_sha256
        ):
            raise DeploymentApprovalError(
                "T096 deployment approval record identity changed"
            )
    try:
        payload = json.loads(
            approval_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_object_pairs,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DeploymentApprovalError("T096 deployment approval is not valid JSON") from error
    if not isinstance(payload, Mapping):
        raise DeploymentApprovalError("T096 deployment approval must be an object")
    expected_fields = {
        "schema_version",
        "approval_id",
        "approved_by",
        "approved_at",
        "expires_at",
        "runtime_profile",
        "target_environment",
        "runtime_id",
        "git_commit",
        "production_bundle_sha256",
        "runtime_manifest_sha256",
        "runtime_import_closure_sha256",
        "corpus_sha256",
        "runtime_dependency_sha256",
        "online_acceptance_suite_sha256",
        "actions",
    }
    if set(payload) != expected_fields:
        raise DeploymentApprovalError("T096 deployment approval fields changed")
    if payload.get("schema_version") != T096_DEPLOYMENT_APPROVAL_SCHEMA:
        raise DeploymentApprovalError("T096 deployment approval schema changed")
    if payload.get("runtime_profile") != "t096":
        raise DeploymentApprovalError("T096 deployment approval profile changed")
    if payload.get("target_environment") != T096_DEPLOYMENT_TARGET:
        raise DeploymentApprovalError("T096 deployment target changed")
    if payload.get("runtime_id") != runtime_id:
        raise DeploymentApprovalError("T096 deployment runtime_id changed")

    declared_git_commit = _required_text(payload, "git_commit").lower()
    if _GIT_COMMIT.fullmatch(declared_git_commit) is None:
        raise DeploymentApprovalError(
            "T096 deployment approval git_commit must be a full commit SHA"
        )
    if declared_git_commit != git_commit.lower():
        raise DeploymentApprovalError("T096 deployment Git commit changed")
    declared_bundle_sha256 = _required_digest(
        payload,
        "production_bundle_sha256",
    )
    if declared_bundle_sha256 != production_bundle_sha256.lower():
        raise DeploymentApprovalError("T096 production bundle changed")

    expected_manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    declared_manifest_sha256 = _required_digest(
        payload,
        "runtime_manifest_sha256",
    )
    if declared_manifest_sha256 != expected_manifest_sha256:
        raise DeploymentApprovalError("T096 deployment Manifest hash changed")

    try:
        manifest = json.loads(
            manifest_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_object_pairs,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DeploymentApprovalError("T096 runtime Manifest is not valid JSON") from error
    if not isinstance(manifest, Mapping) or manifest.get("runtime_id") != runtime_id:
        raise DeploymentApprovalError("T096 runtime Manifest identity changed")
    runtime_sources = manifest.get("runtime_sources")
    if not isinstance(runtime_sources, Mapping):
        raise DeploymentApprovalError("T096 runtime sources are invalid")
    closure = runtime_sources.get("python_import_closure")
    if not isinstance(closure, Mapping):
        raise DeploymentApprovalError("T096 runtime import closure is missing")
    closure_sha256 = str(closure.get("closure_sha256") or "").lower()
    if _SHA256.fullmatch(closure_sha256) is None:
        raise DeploymentApprovalError("T096 runtime import closure identity is invalid")
    if (
        _required_digest(payload, "runtime_import_closure_sha256")
        != closure_sha256
    ):
        raise DeploymentApprovalError("T096 runtime import closure changed")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise DeploymentApprovalError("T096 runtime artifacts are invalid")
    corpus = artifacts.get("corpus")
    if not isinstance(corpus, Mapping):
        raise DeploymentApprovalError("T096 runtime corpus identity is missing")
    corpus_sha256 = str(corpus.get("sha256") or "").lower()
    if _SHA256.fullmatch(corpus_sha256) is None:
        raise DeploymentApprovalError("T096 runtime corpus identity is invalid")
    if _required_digest(payload, "corpus_sha256") != corpus_sha256:
        raise DeploymentApprovalError("T096 runtime corpus changed")
    declared_runtime_dependency_sha256 = _required_digest(
        payload,
        "runtime_dependency_sha256",
    )
    if runtime_dependency_sha256 is not None:
        expected_runtime_dependency_sha256 = str(runtime_dependency_sha256).lower()
        if (
            _SHA256.fullmatch(expected_runtime_dependency_sha256) is None
            or declared_runtime_dependency_sha256
            != expected_runtime_dependency_sha256
        ):
            raise DeploymentApprovalError(
                "T096 runtime dependency identity changed"
            )
    online_acceptance_suite_sha256 = _required_digest(
        payload,
        "online_acceptance_suite_sha256",
    )

    actions = payload.get("actions")
    if not isinstance(actions, Mapping):
        raise DeploymentApprovalError("T096 deployment approval actions are missing")
    if set(actions) != set(T096_DEPLOYMENT_ACTIONS):
        raise DeploymentApprovalError("T096 deployment approval action fields changed")
    missing_actions = [
        action for action in T096_DEPLOYMENT_ACTIONS if actions.get(action) is not True
    ]
    if missing_actions:
        raise DeploymentApprovalError(
            "T096 deployment approval does not authorize: "
            + ", ".join(missing_actions)
        )

    approval_id = _required_text(payload, "approval_id")
    approved_by = _required_text(payload, "approved_by")
    for key, value in (("approval_id", approval_id), ("approved_by", approved_by)):
        if len(value) > 128:
            raise DeploymentApprovalError(
                f"deployment approval {key} contains unsafe characters or is too long"
            )
    approved_at = _required_text(payload, "approved_at")
    expires_at = _required_text(payload, "expires_at")
    approved_time = _timestamp(approved_at, "approved_at")
    expiry_time = _timestamp(expires_at, "expires_at")
    current_time_raw = now or datetime.now(timezone.utc)
    if current_time_raw.tzinfo is None:
        raise DeploymentApprovalError("deployment approval validation time is naive")
    current_time = current_time_raw.astimezone(timezone.utc)
    if expiry_time <= approved_time:
        raise DeploymentApprovalError("T096 deployment approval expiry is invalid")
    if expiry_time - approved_time > timedelta(hours=24):
        raise DeploymentApprovalError(
            "T096 deployment approval validity must not exceed 24 hours"
        )
    if approved_time > current_time:
        raise DeploymentApprovalError("T096 deployment approval is not active yet")
    if expiry_time <= current_time:
        raise DeploymentApprovalError("T096 deployment approval has expired")
    required_remaining = minimum_remaining or timedelta(0)
    if required_remaining < timedelta(0):
        raise DeploymentApprovalError(
            "deployment approval minimum remaining window is invalid"
        )
    if expiry_time - current_time < required_remaining:
        raise DeploymentApprovalError(
            "T096 deployment approval remaining window is too short"
        )

    return DeploymentApproval(
        approval_id=approval_id,
        approved_by=approved_by,
        approved_at=approved_at,
        expires_at=expires_at,
        runtime_id=runtime_id,
        git_commit=declared_git_commit,
        production_bundle_sha256=declared_bundle_sha256,
        runtime_manifest_sha256=expected_manifest_sha256,
        runtime_import_closure_sha256=closure_sha256,
        corpus_sha256=corpus_sha256,
        runtime_dependency_sha256=declared_runtime_dependency_sha256,
        online_acceptance_suite_sha256=online_acceptance_suite_sha256,
        record_sha256=record_sha256,
    )


__all__ = (
    "DeploymentApproval",
    "DeploymentApprovalError",
    "PRODUCTION_BUNDLE_SCHEMA",
    "PRODUCTION_TRACKED_SCOPE",
    "ProductionBundleIdentity",
    "T096_DEPLOYMENT_ACTIONS",
    "T096_DEPLOYMENT_APPROVAL_SCHEMA",
    "T096_DEPLOYMENT_TARGET",
    "canonical_production_bundle_sha256",
    "compute_git_production_identity",
    "production_bundle_document",
    "validate_t096_deployment_approval",
)
