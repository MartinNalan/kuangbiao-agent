from __future__ import annotations

"""Validate an external, runtime-hash-bound T096 deployment approval.

Runtime manifests describe immutable code and knowledge assets.  Operational
approval is deliberately separate: changing an accepted Manifest in place to
set mutable booleans would destroy the identity that the approval is meant to
authorize.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping


T096_DEPLOYMENT_APPROVAL_SCHEMA = "geowiki.t096-deployment-approval.v1"
T096_DEPLOYMENT_TARGET = "geowiki-cloud-production"
T096_DEPLOYMENT_ACTIONS = (
    "deployment_authorized",
    "cloud_activation_authorized",
    "service_restart_authorized",
)


class DeploymentApprovalError(ValueError):
    """The external deployment approval is absent, stale or out of scope."""


@dataclass(frozen=True)
class DeploymentApproval:
    approval_id: str
    approved_by: str
    approved_at: str
    expires_at: str
    runtime_id: str
    runtime_manifest_sha256: str
    record_sha256: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _required_text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DeploymentApprovalError(f"deployment approval {key} is required")
    return value.strip()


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
    now: datetime | None = None,
) -> DeploymentApproval:
    """Return a validated approval or raise before credentials/network use."""

    if not approval_path.is_file():
        raise DeploymentApprovalError("T096 deployment approval file is missing")
    if not runtime_manifest_path.is_file():
        raise DeploymentApprovalError("T096 runtime Manifest is missing")
    try:
        payload = json.loads(approval_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DeploymentApprovalError("T096 deployment approval is not valid JSON") from error
    if not isinstance(payload, Mapping):
        raise DeploymentApprovalError("T096 deployment approval must be an object")
    if payload.get("schema_version") != T096_DEPLOYMENT_APPROVAL_SCHEMA:
        raise DeploymentApprovalError("T096 deployment approval schema changed")
    if payload.get("runtime_profile") != "t096":
        raise DeploymentApprovalError("T096 deployment approval profile changed")
    if payload.get("target_environment") != T096_DEPLOYMENT_TARGET:
        raise DeploymentApprovalError("T096 deployment target changed")
    if payload.get("runtime_id") != runtime_id:
        raise DeploymentApprovalError("T096 deployment runtime_id changed")

    expected_manifest_sha256 = _sha256(runtime_manifest_path)
    declared_manifest_sha256 = _required_text(
        payload,
        "runtime_manifest_sha256",
    ).lower()
    if declared_manifest_sha256 != expected_manifest_sha256:
        raise DeploymentApprovalError("T096 deployment Manifest hash changed")

    actions = payload.get("actions")
    if not isinstance(actions, Mapping):
        raise DeploymentApprovalError("T096 deployment approval actions are missing")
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
    approved_at = _required_text(payload, "approved_at")
    expires_at = _required_text(payload, "expires_at")
    approved_time = _timestamp(approved_at, "approved_at")
    expiry_time = _timestamp(expires_at, "expires_at")
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if expiry_time <= approved_time:
        raise DeploymentApprovalError("T096 deployment approval expiry is invalid")
    if approved_time > current_time:
        raise DeploymentApprovalError("T096 deployment approval is not active yet")
    if expiry_time <= current_time:
        raise DeploymentApprovalError("T096 deployment approval has expired")

    return DeploymentApproval(
        approval_id=approval_id,
        approved_by=approved_by,
        approved_at=approved_at,
        expires_at=expires_at,
        runtime_id=runtime_id,
        runtime_manifest_sha256=expected_manifest_sha256,
        record_sha256=_sha256(approval_path),
    )


__all__ = (
    "DeploymentApproval",
    "DeploymentApprovalError",
    "T096_DEPLOYMENT_ACTIONS",
    "T096_DEPLOYMENT_APPROVAL_SCHEMA",
    "T096_DEPLOYMENT_TARGET",
    "validate_t096_deployment_approval",
)
