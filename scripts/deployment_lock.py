#!/usr/bin/env python3
from __future__ import annotations

"""Root-owned, fail-closed cutover lock and one-time authorization ledger."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from typing import Any


LOCK_SCHEMA = "geowiki.deployment-lock.v1"
USE_SCHEMA = "geowiki.deployment-authorization-use.v1"
PURPOSES = {"deploy", "rollback"}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DEPLOYMENT_ID = re.compile(r"(?:[0-9]{8}T[0-9]{6}Z|rollback-[0-9]{8}T[0-9]{6}Z)")
_TOKEN = re.compile(r"[0-9a-f]{64}")


class DeploymentLockError(RuntimeError):
    pass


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


def _reject_duplicate_object_pairs(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DeploymentLockError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _absolute_without_symlink_resolution(path: Path) -> Path:
    if not path.is_absolute():
        raise DeploymentLockError("application root must be absolute")
    return Path(os.path.abspath(os.fspath(path)))


def _assert_no_symlink_components(path: Path, *, require_exists: bool) -> Path:
    absolute = _absolute_without_symlink_resolution(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            if require_exists:
                raise DeploymentLockError(f"path component is missing: {current}")
            continue
        if stat.S_ISLNK(metadata.st_mode):
            raise DeploymentLockError(f"path component is a symlink: {current}")
    return absolute


def _validate_identifier(
    deployment_id: str,
    authorization_sha256: str,
    purpose: str,
) -> None:
    if _DEPLOYMENT_ID.fullmatch(deployment_id) is None:
        raise DeploymentLockError("deployment id is invalid")
    if _DIGEST.fullmatch(authorization_sha256) is None:
        raise DeploymentLockError("authorization SHA-256 is invalid")
    if purpose not in PURPOSES:
        raise DeploymentLockError("deployment lock purpose is invalid")
    if purpose == "deploy" and deployment_id.startswith("rollback-"):
        raise DeploymentLockError("deploy lock identity is invalid")
    if purpose == "rollback" and not deployment_id.startswith("rollback-"):
        raise DeploymentLockError("rollback lock identity is invalid")


def control_paths(app: Path) -> tuple[Path, Path, Path]:
    app = _assert_no_symlink_components(app, require_exists=True)
    if not app.is_dir():
        raise DeploymentLockError("application root is not a directory")
    control = app.parent / ".geowiki-deployment-control"
    return control, control / "cutover.lock", control / "authorization-uses"


def _secure_control_directory(path: Path, *, create: bool) -> None:
    _assert_no_symlink_components(path.parent, require_exists=True)
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        if not create:
            raise DeploymentLockError(f"deployment control directory is missing: {path}")
        try:
            os.mkdir(path, 0o700)
        except FileExistsError as error:
            raise DeploymentLockError(
                f"deployment control directory raced during creation: {path}"
            ) from error
        metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise DeploymentLockError(
            f"deployment control directory must be a real 0700 directory: {path}"
        )
    if metadata.st_uid != os.geteuid():
        raise DeploymentLockError(
            f"deployment control directory owner changed: {path}"
        )


def _write_exclusive_json(path: Path, payload: dict[str, Any]) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        encoded = (
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
        offset = 0
        while offset < len(encoded):
            offset += os.write(descriptor, encoded[offset:])
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_nlink != 1
            or metadata.st_uid != os.geteuid()
        ):
            raise DeploymentLockError(f"deployment control file mode changed: {path}")
    finally:
        os.close(descriptor)


def _read_lock(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise DeploymentLockError("deployment lock directory is a symlink")
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise DeploymentLockError("deployment lock directory mode changed")
    if metadata.st_uid != os.geteuid():
        raise DeploymentLockError("deployment lock owner changed")
    entries = list(path.iterdir())
    if [entry.name for entry in entries] != ["lock.json"]:
        raise DeploymentLockError("deployment lock directory contents changed")
    record_path = entries[0]
    if record_path.is_symlink():
        raise DeploymentLockError("deployment lock record is a symlink")
    record_metadata = record_path.lstat()
    if (
        not stat.S_ISREG(record_metadata.st_mode)
        or stat.S_IMODE(record_metadata.st_mode) != 0o600
        or record_metadata.st_uid != os.geteuid()
        or record_metadata.st_nlink != 1
    ):
        raise DeploymentLockError("deployment lock record identity changed")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(record_path, flags)
        try:
            before = os.fstat(descriptor)
            blocks: list[bytes] = []
            while True:
                block = os.read(descriptor, 64 * 1024)
                if not block:
                    break
                blocks.append(block)
            after = os.fstat(descriptor)
            named = record_path.stat(follow_symlinks=False)
        finally:
            os.close(descriptor)
        if (
            _stat_identity(before) != _stat_identity(record_metadata)
            or _stat_identity(after) != _stat_identity(record_metadata)
            or _stat_identity(named) != _stat_identity(record_metadata)
        ):
            raise DeploymentLockError("deployment lock record changed while reading")
        record = json.loads(
            b"".join(blocks).decode("utf-8"),
            object_pairs_hook=_reject_duplicate_object_pairs,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DeploymentLockError("deployment lock record is invalid") from error
    expected = {
        "schema_version",
        "deployment_id",
        "authorization_sha256",
        "purpose",
        "token_sha256",
        "acquired_at",
    }
    if not isinstance(record, dict) or set(record) != expected:
        raise DeploymentLockError("deployment lock record fields changed")
    if record.get("schema_version") != LOCK_SCHEMA:
        raise DeploymentLockError("deployment lock schema changed")
    _validate_identifier(
        str(record.get("deployment_id") or ""),
        str(record.get("authorization_sha256") or ""),
        str(record.get("purpose") or ""),
    )
    if _DIGEST.fullmatch(str(record.get("token_sha256") or "")) is None:
        raise DeploymentLockError("deployment lock token identity changed")
    return record


def acquire(
    app: Path,
    *,
    deployment_id: str,
    authorization_sha256: str,
    purpose: str,
) -> str:
    _validate_identifier(deployment_id, authorization_sha256, purpose)
    control, lock, uses = control_paths(app)
    _secure_control_directory(control, create=True)
    _secure_control_directory(uses, create=True)
    try:
        os.mkdir(lock, 0o700)
    except FileExistsError as error:
        raise DeploymentLockError(
            "another cutover lock exists; stale locks require manual audit"
        ) from error
    token = secrets.token_hex(32)
    now = datetime.now(timezone.utc).isoformat()
    lock_record = {
        "schema_version": LOCK_SCHEMA,
        "deployment_id": deployment_id,
        "authorization_sha256": authorization_sha256,
        "purpose": purpose,
        "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "acquired_at": now,
    }
    try:
        _write_exclusive_json(lock / "lock.json", lock_record)
        marker = uses / f"{authorization_sha256}.json"
        _write_exclusive_json(
            marker,
            {
                "schema_version": USE_SCHEMA,
                "deployment_id": deployment_id,
                "authorization_sha256": authorization_sha256,
                "purpose": purpose,
                "consumed_at": now,
            },
        )
    except FileExistsError as error:
        # This lock was created by this invocation and no cutover began.  The
        # permanent marker remains authoritative; stale locks are never cleared.
        try:
            (lock / "lock.json").unlink(missing_ok=True)
            lock.rmdir()
        except OSError:
            pass
        raise DeploymentLockError(
            "deployment authorization was already consumed; obtain a new approval"
        ) from error
    return token


def assert_held(
    app: Path,
    *,
    deployment_id: str,
    authorization_sha256: str,
    purpose: str,
    token: str,
) -> dict[str, Any]:
    _validate_identifier(deployment_id, authorization_sha256, purpose)
    if _TOKEN.fullmatch(token) is None:
        raise DeploymentLockError("deployment lock token is invalid")
    control, lock, uses = control_paths(app)
    _secure_control_directory(control, create=False)
    _secure_control_directory(uses, create=False)
    record = _read_lock(lock)
    expected = {
        "deployment_id": deployment_id,
        "authorization_sha256": authorization_sha256,
        "purpose": purpose,
        "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
    }
    if any(record.get(key) != value for key, value in expected.items()):
        raise DeploymentLockError("deployment lock ownership changed")
    return record


def release(
    app: Path,
    *,
    deployment_id: str,
    authorization_sha256: str,
    purpose: str,
    token: str,
) -> None:
    assert_held(
        app,
        deployment_id=deployment_id,
        authorization_sha256=authorization_sha256,
        purpose=purpose,
        token=token,
    )
    _, lock, _ = control_paths(app)
    (lock / "lock.json").unlink()
    lock.rmdir()


def main(argv: list[str]) -> int:
    if os.geteuid() != 0:
        raise DeploymentLockError("deployment lock operations require remote root")
    if len(argv) not in {6, 7}:
        raise DeploymentLockError(
            "usage: deployment_lock.py acquire|assert-held|release "
            "APP DEPLOYMENT_ID AUTHORIZATION_SHA256 PURPOSE [TOKEN]"
        )
    mode, raw_app, deployment_id, authorization_sha256, purpose = argv[1:6]
    app = Path(raw_app)
    if mode == "acquire" and len(argv) == 6:
        token = acquire(
            app,
            deployment_id=deployment_id,
            authorization_sha256=authorization_sha256,
            purpose=purpose,
        )
        print(f"deployment_lock_token={token}")
        return 0
    if mode in {"assert-held", "release"} and len(argv) == 7:
        token = argv[6]
        if mode == "assert-held":
            assert_held(
                app,
                deployment_id=deployment_id,
                authorization_sha256=authorization_sha256,
                purpose=purpose,
                token=token,
            )
            print("deployment_lock_status=held")
        else:
            release(
                app,
                deployment_id=deployment_id,
                authorization_sha256=authorization_sha256,
                purpose=purpose,
                token=token,
            )
            print("deployment_lock_status=released")
        return 0
    raise DeploymentLockError("deployment lock command arguments changed")


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (DeploymentLockError, OSError, ValueError) as error:
        print(f"deployment lock error: {error}", file=sys.stderr)
        raise SystemExit(1)
