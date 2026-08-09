#!/usr/bin/env python3
from __future__ import annotations

"""Read-only verification of one immutable GeoWiki deployment/rollback binding."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any


RECORD_SCHEMA = "geowiki.production-cutover-record.v1"
BUNDLE_SCHEMA = "geowiki.git-production-bundle.v2"
BACKUP_SCHEMA = "geowiki.v4-cutover-backup.v2"
OUTPUT_SCHEMA = "geowiki.rollback-release-binding.v1"
BACKUP_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z")
SHA256 = re.compile(r"[0-9a-f]{64}")
GIT_COMMIT = re.compile(r"[0-9a-f]{40}")
REQUIRED_OPERATIONAL_FILES = (
    "scripts/deploy_v4_cloud.sh",
    "scripts/deployment_lock.py",
    "scripts/v4_cutover_backup.py",
    "scripts/verify_deployment_record.py",
    "scripts/verify_production_bundle.py",
)


class DeploymentRecordError(RuntimeError):
    pass


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _strict_json(raw: bytes, label: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise DeploymentRecordError(f"{label} contains duplicate JSON keys")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DeploymentRecordError(f"{label} is invalid JSON") from error


def _identity(metadata: os.stat_result) -> tuple[int, ...]:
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


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _no_symlinks(path: Path, label: str) -> Path:
    absolute = _absolute(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError as error:
            raise DeploymentRecordError(f"{label} is missing") from error
        if stat.S_ISLNK(metadata.st_mode):
            raise DeploymentRecordError(f"{label} uses a symlink")
    return absolute


def _secure_directory(path: Path, label: str) -> Path:
    absolute = _no_symlinks(path, label)
    metadata = absolute.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o700
        or metadata.st_uid != os.geteuid()
    ):
        raise DeploymentRecordError(f"{label} must be owner-controlled 0700")
    return absolute


def _stable_private_file(path: Path, label: str) -> tuple[bytes, str]:
    absolute = _no_symlinks(path, label)
    _secure_directory(absolute.parent, f"{label} parent")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(absolute, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
        ):
            raise DeploymentRecordError(f"{label} must be owner-controlled 0600")
        blocks: list[bytes] = []
        while True:
            block = os.read(descriptor, 1024 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = absolute.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if _identity(before) != _identity(after) or _identity(before) != _identity(named):
        raise DeploymentRecordError(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise DeploymentRecordError(f"{label} size changed while it was read")
    return payload, hashlib.sha256(payload).hexdigest()


def _required_sha(value: object, label: str) -> str:
    if not isinstance(value, str) or SHA256.fullmatch(value) is None:
        raise DeploymentRecordError(f"{label} is not a SHA-256")
    return value


def inspect_rollback_binding(
    app: Path,
    deployment_id: str,
    *,
    expected_record_sha256: str,
) -> dict[str, Any]:
    if BACKUP_ID.fullmatch(deployment_id) is None:
        raise DeploymentRecordError("deployment ID must use YYYYMMDDTHHMMSSZ")
    app = _no_symlinks(app, "application root")
    if not app.is_dir():
        raise DeploymentRecordError("application root is not a directory")
    records = _secure_directory(app / "data/deployments", "deployment records")
    record_path = records / f"{deployment_id}.json"
    record_raw, record_sha256 = _stable_private_file(
        record_path,
        "deployment record",
    )
    if (
        SHA256.fullmatch(expected_record_sha256) is None
        or record_sha256 != expected_record_sha256
    ):
        raise DeploymentRecordError(
            "deployment record differs from the independent external anchor"
        )
    record = _strict_json(record_raw, "deployment record")
    if not isinstance(record, dict) or record.get("schema_version") != RECORD_SCHEMA:
        raise DeploymentRecordError("deployment record schema changed")
    if (
        record.get("deployment_id") != deployment_id
        or record.get("backup_id") != deployment_id
        or record.get("status") != "cutover_complete_pending_online_acceptance"
    ):
        raise DeploymentRecordError("deployment record is not the requested pending cutover")
    git_commit = record.get("git_commit")
    if not isinstance(git_commit, str) or GIT_COMMIT.fullmatch(git_commit) is None:
        raise DeploymentRecordError("deployment record Git commit changed")
    bundle_sha256 = _required_sha(
        record.get("production_bundle_sha256"),
        "deployment production bundle",
    )
    approval_sha256 = _required_sha(
        record.get("deployment_approval_sha256"),
        "deployment approval",
    )
    backup_manifest_sha256 = _required_sha(
        record.get("backup_manifest_sha256"),
        "deployment backup Manifest",
    )

    bundle_meta = record.get("production_bundle_manifest")
    if not isinstance(bundle_meta, dict) or set(bundle_meta) != {
        "path",
        "sha256",
        "extra_file_policy",
    }:
        raise DeploymentRecordError("deployment bundle locator changed")
    expected_bundle_path = f"data/deployments/{deployment_id}.production_bundle.json"
    if bundle_meta.get("path") != expected_bundle_path:
        raise DeploymentRecordError("deployment bundle path changed")
    bundle_raw, bundle_file_sha256 = _stable_private_file(
        records / f"{deployment_id}.production_bundle.json",
        "deployment production bundle",
    )
    if bundle_file_sha256 != _required_sha(
        bundle_meta.get("sha256"),
        "deployment production bundle file",
    ):
        raise DeploymentRecordError("deployment production bundle file changed")
    bundle = _strict_json(bundle_raw, "deployment production bundle")
    if (
        not isinstance(bundle, dict)
        or set(bundle) != {"schema_version", "files"}
        or bundle.get("schema_version") != BUNDLE_SCHEMA
        or not isinstance(bundle.get("files"), list)
    ):
        raise DeploymentRecordError("deployment production bundle schema changed")
    entries: dict[str, str] = {}
    ordered: list[str] = []
    for raw_item in bundle["files"]:
        if not isinstance(raw_item, dict) or set(raw_item) != {
            "path",
            "sha256",
            "git_mode",
        }:
            raise DeploymentRecordError("deployment production bundle entry changed")
        path = raw_item.get("path")
        digest = raw_item.get("sha256")
        mode = raw_item.get("git_mode")
        if (
            not isinstance(path, str)
            or Path(path).is_absolute()
            or Path(path).as_posix() != path
            or ".." in Path(path).parts
            or path in entries
            or not isinstance(digest, str)
            or SHA256.fullmatch(digest) is None
            or mode not in {"100644", "100755"}
        ):
            raise DeploymentRecordError("deployment production bundle entry is invalid")
        entries[path] = digest
        ordered.append(path)
    if ordered != sorted(ordered) or canonical_sha256(bundle) != bundle_sha256:
        raise DeploymentRecordError("deployment production bundle identity changed")
    missing = [path for path in REQUIRED_OPERATIONAL_FILES if path not in entries]
    if missing:
        raise DeploymentRecordError("deployment bundle omits rollback operational files")

    backup = _secure_directory(
        app / f"data/backups/v4-cutover-{deployment_id}",
        "rollback package",
    )
    manifest_raw, observed_manifest_sha256 = _stable_private_file(
        backup / "backup_manifest.json",
        "rollback package Manifest",
    )
    manifest = _strict_json(manifest_raw, "rollback package Manifest")
    if (
        observed_manifest_sha256 != backup_manifest_sha256
        or not isinstance(manifest, dict)
        or manifest.get("schema_version") != BACKUP_SCHEMA
        or manifest.get("backup_id") != deployment_id
    ):
        raise DeploymentRecordError("rollback package Manifest identity changed")
    digest_raw, _digest_sha256 = _stable_private_file(
        backup / "backup_manifest.sha256",
        "rollback package Manifest digest",
    )
    try:
        tokens = digest_raw.decode("ascii").split()
    except UnicodeDecodeError as error:
        raise DeploymentRecordError("rollback Manifest digest is not ASCII") from error
    if tokens != [backup_manifest_sha256, "backup_manifest.json"]:
        raise DeploymentRecordError("rollback Manifest external anchor changed")

    if _stable_private_file(record_path, "deployment record")[1] != record_sha256:
        raise DeploymentRecordError("deployment record changed during inspection")
    return {
        "schema_version": OUTPUT_SCHEMA,
        "deployment_id": deployment_id,
        "release_record_sha256": record_sha256,
        "git_commit": git_commit,
        "production_bundle_sha256": bundle_sha256,
        "production_bundle_file_sha256": bundle_file_sha256,
        "deployment_approval_sha256": approval_sha256,
        "backup_manifest_sha256": backup_manifest_sha256,
        "operational_file_sha256": {
            path: entries[path] for path in REQUIRED_OPERATIONAL_FILES
        },
    }


def main(argv: list[str]) -> int:
    if (
        len(argv) != 6
        or argv[1] != "inspect-rollback"
        or argv[4] != "--expected-record-sha256"
    ):
        raise DeploymentRecordError(
            "usage: verify_deployment_record.py inspect-rollback APP DEPLOYMENT_ID "
            "--expected-record-sha256 SHA256"
        )
    result = inspect_rollback_binding(
        Path(argv[2]),
        argv[3],
        expected_record_sha256=argv[5],
    )
    sys.stdout.buffer.write(canonical_bytes(result) + b"\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (DeploymentRecordError, OSError, ValueError) as error:
        print(f"deployment record error: {error}", file=sys.stderr)
        raise SystemExit(1)
