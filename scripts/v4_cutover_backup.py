#!/usr/bin/env python3
from __future__ import annotations

"""Create, verify and restore a self-contained GeoWiki v4 cutover package.

The script intentionally uses only the Python standard library so the local
deployment driver can stream it to the server before any new release file is
installed.  Application and candidate SQLite snapshots are retained for
disaster recovery but are never restored by the operational rollback path.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import posixpath
import pwd
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
from typing import Any
import urllib.request


BACKUP_SCHEMA = "geowiki.v4-cutover-backup.v2"
DATABASE_SNAPSHOT_SCHEMA = "geowiki.live-database-logical-snapshot.v1"
BACKUP_ID_PATTERN = re.compile(r"[0-9]{8}T[0-9]{6}Z")
CODE_PATHS = (
    "src",
    "scripts",
    "deploy",
    "web",
    "schemas",
    "requirements.txt",
    "pyproject.toml",
)
SYSTEMD_UNITS = ("kuangbiao-api.service", "kuangbiao-kb.service")
MAX_RUNTIME_ENV_BYTES = 1024 * 1024
RUNTIME_ENV_RESTORE_POLICY = (
    "root_owned_kuangbiao_group_readable_0640_atomic_replace"
)


class BackupError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def reject_duplicate_object_pairs(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BackupError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def absolute_without_symlink_resolution(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def assert_no_symlink_components(
    path: Path,
    *,
    label: str,
    require_exists: bool,
) -> Path:
    absolute = absolute_without_symlink_resolution(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            if require_exists:
                raise BackupError(f"{label} path is missing: {current}")
            continue
        if stat.S_ISLNK(metadata.st_mode):
            raise BackupError(f"{label} path contains a symlink: {current}")
    return absolute


def _stable_stat_identity(metadata: os.stat_result) -> tuple[int, ...]:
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


def stable_private_file_bytes(
    path: Path,
    *,
    label: str,
    expected_uid: int,
    expected_gid: int | None = None,
    expected_mode: int = 0o600,
    allowed_identities: frozenset[tuple[int, int, int]] | None = None,
    maximum_bytes: int = MAX_RUNTIME_ENV_BYTES,
) -> tuple[bytes, os.stat_result]:
    """Read an owner-bound 0600 regular file without following symlinks."""

    absolute = assert_no_symlink_components(
        path,
        label=label,
        require_exists=True,
    )
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(absolute, flags)
    except OSError as error:
        raise BackupError(f"{label} cannot be opened safely") from error
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise BackupError(f"{label} must be a regular file")
        observed_identity = (
            before.st_uid,
            before.st_gid,
            stat.S_IMODE(before.st_mode),
        )
        if allowed_identities is not None:
            if observed_identity not in allowed_identities:
                raise BackupError(f"{label} owner/group/mode is not approved")
        else:
            if stat.S_IMODE(before.st_mode) != expected_mode:
                raise BackupError(
                    f"{label} permissions must be exactly {expected_mode:04o}"
                )
            if before.st_uid != expected_uid:
                raise BackupError(f"{label} owner changed")
            if expected_gid is not None and before.st_gid != expected_gid:
                raise BackupError(f"{label} group changed")
        if before.st_nlink != 1:
            raise BackupError(f"{label} must have exactly one hard link")
        if before.st_size > maximum_bytes:
            raise BackupError(f"{label} is unexpectedly large")
        blocks: list[bytes] = []
        while True:
            block = os.read(descriptor, 64 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = absolute.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if (
        _stable_stat_identity(before) != _stable_stat_identity(after)
        or _stable_stat_identity(before) != _stable_stat_identity(named)
    ):
        raise BackupError(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise BackupError(f"{label} size changed while it was read")
    return payload, after


def write_private_file_exclusive(path: Path, payload: bytes, *, label: str) -> None:
    absolute = assert_no_symlink_components(
        path,
        label=label,
        require_exists=False,
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(absolute, flags, 0o600)
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)


def copy_verified_private_file_atomic(
    source: Path,
    destination: Path,
    *,
    expected_sha256: str,
    label: str,
) -> None:
    """Copy one backup file from verified bytes and atomically publish it.

    ``verify_backup()`` proves that the package is valid at one instant.  A
    rollback must additionally bind every byte at the instant it is consumed;
    otherwise a file replacement between verification and ``copy2()`` could
    restore unverified content.  Keep the source descriptor open, hash the
    exact bytes written to an exclusive temporary file, and only then replace
    the destination name.
    """

    if re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None:
        raise BackupError(f"{label} expected SHA-256 is invalid")
    source = assert_no_symlink_components(
        source,
        label=f"{label} source",
        require_exists=True,
    )
    destination = absolute_without_symlink_resolution(destination)
    parent = assert_no_symlink_components(
        destination.parent,
        label=f"{label} destination parent",
        require_exists=True,
    )
    if not parent.is_dir():
        raise BackupError(f"{label} destination parent is not a directory")
    try:
        destination_metadata = destination.lstat()
    except FileNotFoundError:
        destination_metadata = None
    if destination_metadata is not None and (
        not stat.S_ISREG(destination_metadata.st_mode)
        or stat.S_ISLNK(destination_metadata.st_mode)
        or destination_metadata.st_nlink != 1
    ):
        raise BackupError(f"{label} destination is not a safe regular file")

    source_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    source_flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        source_descriptor = os.open(source, source_flags)
    except OSError as error:
        raise BackupError(f"{label} source cannot be opened safely") from error

    temporary: Path | None = None
    destination_descriptor = -1
    try:
        source_before = os.fstat(source_descriptor)
        if (
            not stat.S_ISREG(source_before.st_mode)
            or source_before.st_nlink != 1
            or source_before.st_uid != os.geteuid()
            or stat.S_IMODE(source_before.st_mode) != 0o600
        ):
            raise BackupError(f"{label} source identity changed")
        for _ in range(8):
            candidate = destination.with_name(
                f".{destination.name}.rollback.{secrets.token_hex(8)}.tmp"
            )
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                destination_descriptor = os.open(candidate, flags, 0o600)
            except FileExistsError:
                continue
            temporary = candidate
            break
        if temporary is None or destination_descriptor < 0:
            raise BackupError(f"cannot reserve {label} temporary file")

        digest = hashlib.sha256()
        copied = 0
        while True:
            block = os.read(source_descriptor, 1024 * 1024)
            if not block:
                break
            digest.update(block)
            copied += len(block)
            offset = 0
            while offset < len(block):
                written = os.write(destination_descriptor, block[offset:])
                if written <= 0:
                    raise BackupError(f"{label} temporary write failed")
                offset += written
        os.fchmod(destination_descriptor, 0o600)
        os.fsync(destination_descriptor)
        source_after = os.fstat(source_descriptor)
        source_named = source.stat(follow_symlinks=False)
        if (
            _stable_stat_identity(source_before)
            != _stable_stat_identity(source_after)
            or _stable_stat_identity(source_before)
            != _stable_stat_identity(source_named)
            or copied != source_before.st_size
        ):
            raise BackupError(f"{label} source changed while it was copied")
        if digest.hexdigest() != expected_sha256:
            raise BackupError(f"{label} source hash changed before restore")

        os.close(destination_descriptor)
        destination_descriptor = -1
        os.replace(temporary, destination)
        temporary = None
        parent_descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_descriptor)
        finally:
            os.close(parent_descriptor)
    finally:
        os.close(source_descriptor)
        if destination_descriptor >= 0:
            os.close(destination_descriptor)
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    final = destination.lstat()
    if (
        not stat.S_ISREG(final.st_mode)
        or final.st_nlink != 1
        or final.st_uid != os.geteuid()
        or stat.S_IMODE(final.st_mode) != 0o600
        or sha256(destination) != expected_sha256
    ):
        raise BackupError(f"{label} destination verification failed")


def expected_owner_identity(owner: str) -> tuple[int, int]:
    if not owner or re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", owner) is None:
        raise BackupError("runtime environment owner name is invalid")
    try:
        entry = pwd.getpwnam(owner)
        return entry.pw_uid, entry.pw_gid
    except KeyError as error:
        raise BackupError("runtime environment owner does not exist") from error


def validated_app_root(app: Path) -> Path:
    absolute = assert_no_symlink_components(
        app,
        label="application root",
        require_exists=True,
    )
    if not absolute.is_dir():
        raise BackupError("application root is not a directory")
    return absolute


def _secure_backup_directory(path: Path, *, label: str) -> None:
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o700
        or metadata.st_uid != os.geteuid()
    ):
        raise BackupError(f"{label} must be an owner-controlled 0700 directory")


def secure_backups_root(app: Path, *, create: bool) -> Path:
    app = validated_app_root(app)
    data = app / "data"
    try:
        data_metadata = data.lstat()
    except FileNotFoundError:
        if not create:
            raise BackupError("application data directory is missing")
        os.mkdir(data, 0o700)
        data_metadata = data.lstat()
    if not stat.S_ISDIR(data_metadata.st_mode):
        raise BackupError("application data path is not a real directory")
    backups = data / "backups"
    try:
        backups.lstat()
    except FileNotFoundError:
        if not create:
            raise BackupError("backup root is missing")
        os.mkdir(backups, 0o700)
    _secure_backup_directory(backups, label="backup root")
    return backups


def validate_backup_id(backup_id: str) -> None:
    if BACKUP_ID_PATTERN.fullmatch(backup_id) is None:
        raise BackupError("BACKUP_ID must use UTC form YYYYMMDDTHHMMSSZ")


def backup_path(app: Path, backup_id: str) -> Path:
    validate_backup_id(backup_id)
    return app / "data" / "backups" / f"v4-cutover-{backup_id}"


def relative_file(app: Path, raw: str) -> tuple[str, Path]:
    app = validated_app_root(app)
    relative = Path(raw)
    if (
        not raw
        or relative.is_absolute()
        or relative.as_posix() != raw
        or ".." in relative.parts
    ):
        raise BackupError(f"unsafe runtime asset path: {raw}")
    raw_path = app / relative
    path = assert_no_symlink_components(
        raw_path,
        label="runtime asset",
        require_exists=True,
    )
    try:
        path.relative_to(app)
    except ValueError as error:
        raise BackupError(f"runtime asset escapes application: {raw}") from error
    if not path.is_file():
        raise BackupError(f"runtime asset is missing: {raw}")
    return relative.as_posix(), path


def env_values(payload: bytes) -> dict[str, str]:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise BackupError("runtime environment must be UTF-8") from error
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def sqlite_integrity(path: Path) -> None:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            result = connection.execute("pragma integrity_check").fetchone()[0]
        finally:
            connection.close()
    except sqlite3.DatabaseError as error:
        raise BackupError(f"SQLite integrity failed: {path}") from error
    if result != "ok":
        raise BackupError(f"SQLite integrity failed: {path}")


def sqlite_backup(source: Path, destination: Path) -> None:
    source_connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    destination_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(destination_connection)
        result = destination_connection.execute("pragma integrity_check").fetchone()[0]
    finally:
        destination_connection.close()
        source_connection.close()
    if result != "ok":
        raise BackupError(f"SQLite backup integrity failed: {source}")


def sqlite_table_counts(path: Path) -> dict[str, int]:
    sqlite_integrity(path)
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [
            str(row[0])
            for row in connection.execute(
                "select name from sqlite_master "
                "where type='table' and name not like 'sqlite_%' order by name"
            )
        ]
        return {
            table: int(
                connection.execute(
                    f'SELECT count(*) FROM "{table.replace(chr(34), chr(34) * 2)}"'
                ).fetchone()[0]
            )
            for table in tables
        }
    finally:
        connection.close()


def _quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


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
    raise BackupError(f"unsupported SQLite value type: {type(value).__name__}")


def sqlite_logical_identity(path: Path) -> dict[str, Any]:
    """Return a deterministic schema-and-row identity independent of file pages."""

    path = assert_no_symlink_components(
        path,
        label="live SQLite database",
        require_exists=True,
    )
    if not path.is_file():
        raise BackupError(f"live SQLite database is missing: {path}")
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            connection.execute("begin")
            integrity = str(
                connection.execute("pragma integrity_check").fetchone()[0]
            )
            foreign_key_rows = [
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
            for table in table_names:
                quoted = _quoted_identifier(table)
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
                encoded_rows = [
                    json.dumps(
                        [_typed_sqlite_value(value) for value in row],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    for row in connection.execute(f"select * from {quoted}")
                ]
                encoded_rows.sort()
                tables.append(
                    {
                        "name": table,
                        "columns": columns,
                        "row_count": len(encoded_rows),
                        "rows_sha256": hashlib.sha256(
                            ("[" + ",".join(encoded_rows) + "]").encode("utf-8")
                        ).hexdigest(),
                    }
                )
            connection.rollback()
        finally:
            connection.close()
    except sqlite3.DatabaseError as error:
        raise BackupError(f"SQLite logical identity failed: {path}") from error
    if integrity != "ok":
        raise BackupError(f"SQLite integrity failed: {path}")
    if foreign_key_rows:
        raise BackupError(f"SQLite foreign-key violations found: {path}")
    body: dict[str, Any] = {
        "schema_version": "geowiki.sqlite-logical-identity.v1",
        "integrity_check": integrity,
        "foreign_key_violations": foreign_key_rows,
        "schema_objects": schema_objects,
        "tables": tables,
    }
    body["identity_sha256"] = canonical_sha256(body)
    return body


def live_database_snapshot(app: Path) -> dict[str, Any]:
    app = validated_app_root(app)
    databases = {
        "application": sqlite_logical_identity(
            app / "data/app/application.sqlite"
        ),
        "candidates": sqlite_logical_identity(
            app / "data/knowledge_base_v4/runtime_private/candidates.sqlite"
        ),
    }
    return {
        "schema_version": DATABASE_SNAPSHOT_SCHEMA,
        "databases": databases,
        "logical_identity_sha256": canonical_sha256(databases),
    }


def _safe_snapshot_path(app: Path, raw: str, *, require_exists: bool) -> Path:
    app = validated_app_root(app)
    relative = Path(raw)
    if (
        not raw
        or relative.is_absolute()
        or relative.as_posix() != raw
        or ".." in relative.parts
        or relative.parts[:2] != ("data", "deployments")
        or relative.suffix != ".json"
    ):
        raise BackupError("logical database snapshot path is unsafe")
    path = app / relative
    if require_exists:
        return assert_no_symlink_components(
            path,
            label="logical database snapshot",
            require_exists=True,
        )
    parent = path.parent
    assert_no_symlink_components(
        parent.parent,
        label="deployment records parent",
        require_exists=True,
    )
    try:
        parent_metadata = parent.lstat()
    except FileNotFoundError:
        os.mkdir(parent, 0o700)
        parent_metadata = parent.lstat()
    if (
        not stat.S_ISDIR(parent_metadata.st_mode)
        or stat.S_IMODE(parent_metadata.st_mode) != 0o700
    ):
        raise BackupError("deployment records directory must be a real 0700 directory")
    return path


def write_live_database_snapshot(app: Path, raw_output: str) -> dict[str, Any]:
    output = _safe_snapshot_path(app, raw_output, require_exists=False)
    if output.exists() or output.is_symlink():
        raise BackupError("logical database snapshot already exists")
    snapshot = live_database_snapshot(app)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(output, flags, 0o600)
    try:
        payload = (
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True) + "\n"
        ).encode("utf-8")
        os.write(descriptor, payload)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return snapshot


def load_database_snapshot(app: Path, raw_path: str) -> tuple[Path, dict[str, Any]]:
    path = _safe_snapshot_path(app, raw_path, require_exists=True)
    metadata = path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o600
    ):
        raise BackupError("logical database snapshot must be a real 0600 file")
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_object_pairs,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BackupError("logical database snapshot is invalid") from error
    if not isinstance(payload, dict) or set(payload) != {
        "schema_version",
        "databases",
        "logical_identity_sha256",
    }:
        raise BackupError("logical database snapshot fields changed")
    if payload.get("schema_version") != DATABASE_SNAPSHOT_SCHEMA:
        raise BackupError("logical database snapshot schema changed")
    databases = payload.get("databases")
    if (
        not isinstance(databases, dict)
        or set(databases) != {"application", "candidates"}
        or payload.get("logical_identity_sha256") != canonical_sha256(databases)
    ):
        raise BackupError("logical database snapshot identity changed")
    return path, payload


def compare_database_snapshots(
    app: Path,
    first_raw: str,
    second_raw: str,
) -> tuple[str, str]:
    first_path, first = load_database_snapshot(app, first_raw)
    second_path, second = load_database_snapshot(app, second_raw)
    if first["databases"] != second["databases"]:
        raise BackupError("live database logical contents changed during cutover")
    return sha256(first_path), sha256(second_path)


def tree_size(path: Path) -> int:
    if path.is_symlink() or path.is_file():
        return path.lstat().st_size
    total = path.lstat().st_size
    for child in path.iterdir():
        total += tree_size(child)
    return total


def safe_archive(
    path: Path,
    *,
    required_root: str | None = None,
    allowed_roots: tuple[str, ...] | None = None,
) -> None:
    with tarfile.open(path, "r:gz") as stream:
        members = stream.getmembers()
        if not members:
            raise BackupError(f"backup archive is empty: {path.name}")
        names: list[str] = []
        seen: set[str] = set()
        symlinks: set[str] = set()
        for member in members:
            member_path = Path(member.name)
            if (
                not member.name
                or member_path.is_absolute()
                or ".." in member_path.parts
                or member_path.as_posix() != member.name
            ):
                raise BackupError(f"unsafe archive member: {member.name}")
            if member.name in seen:
                raise BackupError(f"duplicate archive member: {member.name}")
            seen.add(member.name)
            if not (member.isdir() or member.isreg() or member.issym()):
                raise BackupError(f"unsupported archive member type: {member.name}")
            if required_root and not (
                member.name == required_root
                or member.name.startswith(required_root + "/")
            ):
                raise BackupError(
                    f"backup archive member is outside {required_root}: {member.name}"
                )
            if allowed_roots and member_path.parts[0] not in allowed_roots:
                raise BackupError(f"backup archive member is out of scope: {member.name}")
            if member.issym():
                target = Path(member.linkname)
                if not required_root:
                    raise BackupError(f"unsafe archive symlink: {member.name}")
                if target.is_absolute():
                    raise BackupError(f"unsafe archive symlink: {member.name}")
                resolved_link = posixpath.normpath(
                    posixpath.join(
                        member_path.parent.as_posix(),
                        member.linkname,
                    )
                )
                if resolved_link == ".." or resolved_link.startswith("../"):
                    raise BackupError(f"unsafe archive symlink: {member.name}")
                if required_root and not (
                    resolved_link == required_root
                    or resolved_link.startswith(required_root + "/")
                ):
                    raise BackupError(f"unsafe archive symlink: {member.name}")
                symlinks.add(member.name)
            names.append(member.name)
        for symlink in symlinks:
            prefix = symlink + "/"
            if any(name.startswith(prefix) for name in names):
                raise BackupError(
                    f"archive member descends through symlink: {symlink}"
                )
        if required_root and not any(
            name == required_root or name.startswith(required_root + "/")
            for name in names
        ):
            raise BackupError(f"backup archive is missing {required_root}")


def validate_live_runtime(
    app: Path,
    *,
    manifest_relative: str,
    expected_runtime_id: str,
    expected_manifest_sha256: str,
    expected_closure_sha256: str,
    expected_corpus_sha256: str,
    expected_env_uid: int | None = None,
    expected_env_gid: int | None = None,
) -> tuple[dict[str, Any], dict[str, str], str, bytes, os.stat_result]:
    runtime_env = app / ".env"
    env_uid = os.geteuid() if expected_env_uid is None else expected_env_uid
    allowed_env_identities = None
    if expected_env_gid is not None:
        allowed_env_identities = frozenset(
            {
                (env_uid, expected_env_gid, 0o600),
                (0, expected_env_gid, 0o640),
            }
        )
    runtime_env_bytes, runtime_env_metadata = stable_private_file_bytes(
        runtime_env,
        label="pre-cutover runtime environment",
        expected_uid=env_uid,
        expected_gid=expected_env_gid,
        allowed_identities=allowed_env_identities,
    )
    values = env_values(runtime_env_bytes)
    if values.get("KNOWLEDGE_RUNTIME_VERSION", "").lower() != "v4":
        raise BackupError("pre-cutover runtime version is not v4")
    configured = Path(values.get("V4_RUNTIME_MANIFEST", ""))
    if not configured.is_absolute():
        configured = app / configured
    manifest_relative, expected_manifest = relative_file(app, manifest_relative)
    if configured.resolve() != expected_manifest:
        raise BackupError("pre-cutover .env selects an unexpected Runtime Manifest")
    if sha256(expected_manifest) != expected_manifest_sha256:
        raise BackupError("pre-cutover Runtime Manifest hash changed")
    manifest = json.loads(expected_manifest.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise BackupError("pre-cutover Runtime Manifest is invalid")
    if manifest.get("runtime_id") != expected_runtime_id:
        raise BackupError("pre-cutover Runtime identity changed")

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict) or not artifacts:
        raise BackupError("pre-cutover Runtime assets are missing")
    runtime_assets: dict[str, str] = {
        manifest_relative: expected_manifest_sha256,
    }
    for item in artifacts.values():
        if not isinstance(item, dict):
            raise BackupError("pre-cutover Runtime asset entry is invalid")
        relative, path = relative_file(app, str(item.get("path") or ""))
        expected = str(item.get("sha256") or "").lower()
        if re.fullmatch(r"[0-9a-f]{64}", expected) is None:
            raise BackupError(f"pre-cutover Runtime asset identity is invalid: {relative}")
        if sha256(path) != expected:
            raise BackupError(f"pre-cutover Runtime asset changed: {relative}")
        runtime_assets[relative] = expected

    runtime_sources = manifest.get("runtime_sources")
    if not isinstance(runtime_sources, dict):
        raise BackupError("pre-cutover Runtime sources are invalid")
    closure = runtime_sources.get("python_import_closure")
    if not isinstance(closure, dict) or not isinstance(closure.get("files"), dict):
        raise BackupError("pre-cutover Runtime import closure is missing")
    closure_files = closure["files"]
    if closure.get("file_count") != len(closure_files):
        raise BackupError("pre-cutover Runtime import closure count changed")
    for relative, expected in closure_files.items():
        _, path = relative_file(app, str(relative))
        if (
            not isinstance(expected, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected) is None
            or sha256(path) != expected
        ):
            raise BackupError(f"pre-cutover source closure changed: {relative}")
    if closure.get("bundle_sha256") != canonical_sha256(closure_files):
        raise BackupError("pre-cutover Runtime import bundle changed")
    closure_body = dict(closure)
    declared_closure_sha256 = str(closure_body.pop("closure_sha256", ""))
    if declared_closure_sha256 != canonical_sha256(closure_body):
        raise BackupError("pre-cutover Runtime import closure identity changed")
    if declared_closure_sha256 != expected_closure_sha256:
        raise BackupError("pre-cutover frozen Runtime import closure changed")
    corpus = artifacts.get("corpus")
    if not isinstance(corpus, dict) or corpus.get("sha256") != expected_corpus_sha256:
        raise BackupError("pre-cutover frozen corpus identity changed")

    with urllib.request.urlopen(
        "http://127.0.0.1:18081/knowledge/health", timeout=5
    ) as response:
        health = json.load(response)
    if health.get("status") != "ok" or health.get("runtime_id") != expected_runtime_id:
        raise BackupError("live pre-cutover Knowledge Runtime identity changed")
    return (
        manifest,
        runtime_assets,
        declared_closure_sha256,
        runtime_env_bytes,
        runtime_env_metadata,
    )


def create_backup(
    app: Path,
    backup_id: str,
    manifest_relative: str,
    expected_runtime_id: str,
    expected_manifest_sha256: str,
    expected_closure_sha256: str,
    expected_corpus_sha256: str,
    expected_env_uid: int | None = None,
    expected_env_gid: int | None = None,
) -> dict[str, Any]:
    validate_backup_id(backup_id)
    app = validated_app_root(app)
    backups_root = secure_backups_root(app, create=True)
    backup = backups_root / f"v4-cutover-{backup_id}"
    try:
        backup.lstat()
    except FileNotFoundError:
        pass
    else:
        raise BackupError("pre-cutover BACKUP_ID already exists")
    env_uid = os.geteuid() if expected_env_uid is None else expected_env_uid
    (
        manifest,
        runtime_assets,
        closure_sha256,
        runtime_env_bytes,
        runtime_env_metadata,
    ) = validate_live_runtime(
        app,
        manifest_relative=manifest_relative,
        expected_runtime_id=expected_runtime_id,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_closure_sha256=expected_closure_sha256,
        expected_corpus_sha256=expected_corpus_sha256,
        expected_env_uid=env_uid,
        expected_env_gid=expected_env_gid,
    )

    code_paths = [name for name in CODE_PATHS if (app / name).exists()]
    if "src" not in code_paths or "requirements.txt" not in code_paths:
        raise BackupError("pre-cutover application code is incomplete")
    virtualenv = app / ".venv"
    if not virtualenv.is_dir() or not (virtualenv / "bin/python").is_file():
        raise BackupError("pre-cutover virtual environment is incomplete")
    for unit in SYSTEMD_UNITS:
        if not (Path("/etc/systemd/system") / unit).is_file():
            raise BackupError(f"pre-cutover systemd unit is missing: {unit}")

    size_paths = [app / ".env", virtualenv]
    size_paths.extend(app / name for name in code_paths)
    size_paths.extend(relative_file(app, path)[1] for path in runtime_assets)
    for path in (
        app / "data/app/application.sqlite",
        app / "data/knowledge_base_v4/runtime_private/candidates.sqlite",
    ):
        if path.is_file():
            size_paths.append(path)
    estimated = sum(tree_size(path) for path in size_paths)
    reserve = max(512 * 1024 * 1024, estimated // 5)
    free = shutil.disk_usage(backups_root).free
    if free < estimated + reserve:
        raise BackupError(
            f"insufficient backup space: required={estimated + reserve}, free={free}"
        )

    old_umask = os.umask(0o077)
    try:
        os.mkdir(backup, 0o700)
        _secure_backup_directory(backup, label="cutover backup")
        write_private_file_exclusive(
            backup / "runtime.env",
            runtime_env_bytes,
            label="backup runtime environment",
        )
        for unit in SYSTEMD_UNITS:
            shutil.copy2(Path("/etc/systemd/system") / unit, backup / unit)
        nginx = Path("/etc/nginx/sites-available/kuangbiao.conf")
        if nginx.is_file():
            shutil.copy2(nginx, backup / "nginx-kuangbiao.conf")

        with tarfile.open(backup / "application-code.tar.gz", "w:gz") as stream:
            stream.dereference = True
            for name in code_paths:
                stream.add(app / name, arcname=name, recursive=True)
        with tarfile.open(backup / "virtualenv.tar.gz", "w:gz") as stream:
            stream.dereference = True
            stream.add(virtualenv, arcname=".venv", recursive=True)

        dependency_state = {
            "python_version": subprocess.run(
                [str(virtualenv / "bin/python"), "--version"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip(),
            "pip_freeze": subprocess.run(
                [str(virtualenv / "bin/pip"), "freeze", "--all"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.splitlines(),
        }
        (backup / "dependency_state.json").write_text(
            json.dumps(dependency_state, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        app_db = app / "data/app/application.sqlite"
        if not app_db.is_file():
            raise BackupError("pre-cutover application database is missing")
        sqlite_integrity(app_db)
        sqlite_backup(app_db, backup / "application.sqlite")
        connection = sqlite3.connect(f"file:{backup / 'application.sqlite'}?mode=ro", uri=True)
        try:
            users = int(connection.execute("select count(*) from users").fetchone()[0])
        finally:
            connection.close()
        candidate_db = app / "data/knowledge_base_v4/runtime_private/candidates.sqlite"
        if not candidate_db.is_file():
            raise BackupError("pre-cutover candidate database is missing")
        candidate_table_counts = sqlite_table_counts(candidate_db)
        sqlite_backup(candidate_db, backup / "candidates.sqlite")
        (backup / "pre_cutover_counts.json").write_text(
            json.dumps(
                {
                    "users": users,
                    "candidate_tables": candidate_table_counts,
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        (backup / "deeptutor-was-active").write_text("true\n", encoding="utf-8")

        for relative, expected in runtime_assets.items():
            _, source = relative_file(app, relative)
            destination = backup / "runtime-assets" / relative
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(source, destination)
            if sha256(destination) != expected:
                raise BackupError(f"copied Runtime asset changed: {relative}")
            if destination.suffix == ".sqlite":
                sqlite_integrity(destination)

        files: dict[str, str] = {}
        for path in sorted(backup.rglob("*")):
            if path.is_file() and path.name not in {
                "backup_manifest.json",
                "backup_manifest.sha256",
            }:
                files[path.relative_to(backup).as_posix()] = sha256(path)
        record = {
            "schema_version": BACKUP_SCHEMA,
            "backup_id": backup_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_runtime_id": expected_runtime_id,
            "source_runtime_manifest_path": manifest_relative,
            "source_runtime_manifest_sha256": expected_manifest_sha256,
            "source_runtime_import_closure_sha256": closure_sha256,
            "source_corpus_sha256": manifest["artifacts"]["corpus"]["sha256"],
            "source_runtime_env_sha256": hashlib.sha256(runtime_env_bytes).hexdigest(),
            "source_runtime_env_uid": runtime_env_metadata.st_uid,
            "source_runtime_env_gid": runtime_env_metadata.st_gid,
            "source_runtime_env_mode": (
                f"{stat.S_IMODE(runtime_env_metadata.st_mode):04o}"
            ),
            "runtime_env_restore_policy": RUNTIME_ENV_RESTORE_POLICY,
            "runtime_assets": [
                {"path": path, "sha256": digest}
                for path, digest in sorted(runtime_assets.items())
            ],
            "files": files,
            "application_database_policy": "snapshot_retained_not_restored_automatically",
            "candidate_database_policy": "snapshot_retained_not_restored_automatically",
            "disk_space": {
                "estimated_source_bytes": estimated,
                "required_with_reserve_bytes": estimated + reserve,
                "free_before_backup_bytes": free,
            },
        }
        manifest_path = backup / "backup_manifest.json"
        temporary = backup / ".backup_manifest.tmp"
        temporary.write_text(
            json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(manifest_path)
        (backup / "backup_manifest.sha256").write_text(
            sha256(manifest_path) + "  backup_manifest.json\n",
            encoding="utf-8",
        )
    except Exception:
        # A partial directory must never be mistaken for a rollback point.
        if backup.exists() and not (backup / "backup_manifest.json").is_file():
            (backup / "INCOMPLETE").write_text("backup creation failed\n", encoding="utf-8")
        raise
    finally:
        os.umask(old_umask)

    for directory in [backup, *(path for path in backup.rglob("*") if path.is_dir())]:
        os.chmod(directory, 0o700)
    for path in backup.rglob("*"):
        if path.is_file():
            os.chmod(path, 0o600)
    verify_backup(app, backup_id)
    return record


def load_record(app: Path, backup_id: str) -> tuple[Path, dict[str, Any]]:
    validate_backup_id(backup_id)
    app = validated_app_root(app)
    backups_root = secure_backups_root(app, create=False)
    backup = assert_no_symlink_components(
        backups_root / f"v4-cutover-{backup_id}",
        label="cutover backup",
        require_exists=True,
    )
    _secure_backup_directory(backup, label="cutover backup")
    manifest_path = backup / "backup_manifest.json"
    digest_path = backup / "backup_manifest.sha256"
    if not manifest_path.is_file() or not digest_path.is_file():
        raise BackupError("rollback point is incomplete")
    if manifest_path.is_symlink() or digest_path.is_symlink():
        raise BackupError("rollback point metadata must not be a symlink")
    manifest_raw, _manifest_metadata = stable_private_file_bytes(
        manifest_path,
        label="rollback package Manifest",
        expected_uid=os.geteuid(),
    )
    digest_raw, _digest_metadata = stable_private_file_bytes(
        digest_path,
        label="rollback package Manifest digest",
        expected_uid=os.geteuid(),
    )
    try:
        digest_tokens = digest_raw.decode("ascii").split()
    except UnicodeDecodeError as error:
        raise BackupError("rollback Manifest digest record is invalid") from error
    if (
        len(digest_tokens) != 2
        or re.fullmatch(r"[0-9a-f]{64}", digest_tokens[0]) is None
        or digest_tokens[1] != "backup_manifest.json"
    ):
        raise BackupError("rollback Manifest digest record is invalid")
    declared = digest_tokens[0]
    if declared != hashlib.sha256(manifest_raw).hexdigest():
        raise BackupError("rollback Manifest hash changed")
    record = json.loads(
        manifest_raw.decode("utf-8"),
        object_pairs_hook=reject_duplicate_object_pairs,
    )
    if not isinstance(record, dict):
        raise BackupError("rollback backup Manifest must be an object")
    if record.get("schema_version") != BACKUP_SCHEMA:
        raise BackupError("rollback backup schema changed")
    if record.get("backup_id") != backup_id:
        raise BackupError("rollback backup identity changed")
    return backup, record


def verify_backup(app: Path, backup_id: str) -> dict[str, Any]:
    app = validated_app_root(app)
    backup, record = load_record(app, backup_id)
    source_env_sha256 = record.get("source_runtime_env_sha256")
    source_env_uid = record.get("source_runtime_env_uid")
    source_env_gid = record.get("source_runtime_env_gid")
    source_env_mode = record.get("source_runtime_env_mode")
    if (
        not isinstance(source_env_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", source_env_sha256) is None
        or type(source_env_uid) is not int
        or source_env_uid < 0
        or type(source_env_gid) is not int
        or source_env_gid < 0
        or source_env_mode not in {"0600", "0640"}
        or (source_env_mode == "0640" and source_env_uid != 0)
        or record.get("runtime_env_restore_policy")
        != RUNTIME_ENV_RESTORE_POLICY
    ):
        raise BackupError("rollback runtime environment contract changed")
    files = record.get("files")
    if not isinstance(files, dict) or not files:
        raise BackupError("rollback file Manifest is missing")
    observed_files: set[str] = set()
    for path in backup.rglob("*"):
        if path.is_symlink():
            raise BackupError("rollback point contains a filesystem symlink")
        metadata = path.lstat()
        if stat.S_ISDIR(metadata.st_mode):
            if (
                stat.S_IMODE(metadata.st_mode) != 0o700
                or metadata.st_uid != os.geteuid()
            ):
                raise BackupError(
                    "rollback point contains an unsafe directory identity"
                )
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise BackupError("rollback point contains a special filesystem node")
        if (
            stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_uid != os.geteuid()
            or metadata.st_nlink != 1
        ):
            raise BackupError("rollback point contains an unsafe file identity")
        observed_files.add(path.relative_to(backup).as_posix())
    expected_files = set(str(relative) for relative in files) | {
        "backup_manifest.json",
        "backup_manifest.sha256",
    }
    if observed_files != expected_files:
        raise BackupError("rollback point file set differs from its Manifest")
    for relative, expected in files.items():
        relative_path = Path(str(relative))
        if (
            relative_path.is_absolute()
            or relative_path.as_posix() != str(relative)
            or ".." in relative_path.parts
        ):
            raise BackupError("rollback Manifest contains an unsafe file path")
        raw_path = backup / relative_path
        path = assert_no_symlink_components(
            raw_path,
            label="rollback file",
            require_exists=True,
        )
        try:
            path.relative_to(backup)
        except ValueError as error:
            raise BackupError("rollback file escapes backup") from error
        if (
            raw_path.is_symlink()
            or re.fullmatch(r"[0-9a-f]{64}", str(expected)) is None
            or not path.is_file()
            or sha256(path) != expected
        ):
            raise BackupError(f"rollback file hash mismatch: {relative}")
    safe_archive(backup / "application-code.tar.gz", allowed_roots=CODE_PATHS)
    safe_archive(backup / "virtualenv.tar.gz", required_root=".venv")
    runtime_env = backup / "runtime.env"
    runtime_env_bytes, _runtime_env_metadata = stable_private_file_bytes(
        runtime_env,
        label="rollback runtime environment",
        expected_uid=os.geteuid(),
    )
    if source_env_sha256 != hashlib.sha256(runtime_env_bytes).hexdigest():
        raise BackupError("rollback runtime environment identity changed")

    runtime_assets = record.get("runtime_assets")
    if not isinstance(runtime_assets, list) or not runtime_assets:
        raise BackupError("rollback Runtime assets are missing")
    seen_runtime_assets: set[str] = set()
    for item in runtime_assets:
        if not isinstance(item, dict):
            raise BackupError("rollback Runtime asset entry is invalid")
        relative = str(item.get("path") or "")
        if relative in seen_runtime_assets:
            raise BackupError(f"duplicate rollback Runtime asset: {relative}")
        seen_runtime_assets.add(relative)
        expected = str(item.get("sha256") or "")
        raw_source = backup / "runtime-assets" / relative
        source = assert_no_symlink_components(
            raw_source,
            label="rollback Runtime asset",
            require_exists=True,
        )
        destination = absolute_without_symlink_resolution(app / relative)
        try:
            source.relative_to(backup / "runtime-assets")
            destination.relative_to(app)
        except ValueError as error:
            raise BackupError("rollback Runtime asset escapes root") from error
        if (
            raw_source.is_symlink()
            or re.fullmatch(r"[0-9a-f]{64}", expected) is None
            or not source.is_file()
            or sha256(source) != expected
        ):
            raise BackupError(f"rollback Runtime asset hash mismatch: {relative}")
        if source.suffix == ".sqlite":
            sqlite_integrity(source)
    for name in ("application.sqlite", "candidates.sqlite"):
        path = backup / name
        if path.is_file():
            sqlite_integrity(path)
    return record


def restore_runtime_assets(app: Path, backup_id: str) -> dict[str, Any]:
    app = validated_app_root(app)
    record = verify_backup(app, backup_id)
    backup = backup_path(app, backup_id)
    for item in record["runtime_assets"]:
        relative = Path(str(item["path"]))
        source = assert_no_symlink_components(
            backup / "runtime-assets" / relative,
            label="rollback Runtime asset source",
            require_exists=True,
        )
        destination = absolute_without_symlink_resolution(app / relative)
        source.relative_to(backup / "runtime-assets")
        destination.relative_to(app)
        assert_no_symlink_components(
            destination.parent,
            label="rollback Runtime asset destination",
            require_exists=True,
        )
        copy_verified_private_file_atomic(
            source,
            destination,
            expected_sha256=str(item["sha256"]),
            label=f"rollback Runtime asset {relative.as_posix()}",
        )
        if destination.suffix == ".sqlite":
            sqlite_integrity(destination)
    return record


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        raise BackupError(
            "usage: v4_cutover_backup.py "
            "create|verify|restore-assets|runtime-id APP BACKUP_ID ...; "
            "snapshot-databases APP OUTPUT; compare-databases APP FIRST SECOND"
        )
    mode = argv[1]
    app = Path(argv[2])
    if mode == "snapshot-databases":
        if len(argv) != 4:
            raise BackupError("snapshot-databases requires APP and OUTPUT")
        snapshot = write_live_database_snapshot(app, argv[3])
        print(
            "logical_database_identity_sha256="
            + str(snapshot["logical_identity_sha256"])
        )
        print(f"logical_database_snapshot_sha256={sha256(app / argv[3])}")
        return 0
    if mode == "compare-databases":
        if len(argv) != 5:
            raise BackupError("compare-databases requires APP, FIRST and SECOND")
        first_sha256, second_sha256 = compare_database_snapshots(
            app,
            argv[3],
            argv[4],
        )
        print("logical_database_content_guard=passed")
        print(f"logical_database_stopped_snapshot_sha256={first_sha256}")
        print(f"logical_database_pre_public_snapshot_sha256={second_sha256}")
        return 0
    backup_id = argv[3]
    if mode == "create":
        if len(argv) != 10:
            raise BackupError(
                "create requires MANIFEST_REL RUNTIME_ID MANIFEST_SHA256 "
                "CLOSURE_SHA256 CORPUS_SHA256 EXPECTED_ENV_OWNER"
            )
        expected_env_uid, expected_env_gid = expected_owner_identity(argv[9])
        record = create_backup(
            app,
            backup_id,
            argv[4],
            argv[5],
            argv[6],
            argv[7],
            argv[8],
            expected_env_uid=expected_env_uid,
            expected_env_gid=expected_env_gid,
        )
        print("pre_cutover_runtime_identity=verified")
        print("backup_package_self_contained=verified")
        print("backup_status=complete")
        print(f"backup_id={backup_id}")
        print(f"backup_manifest_sha256={sha256(backup_path(app, backup_id) / 'backup_manifest.json')}")
        print(f"source_runtime_id={record['source_runtime_id']}")
        return 0
    if len(argv) != 4:
        raise BackupError(f"{mode} accepts only APP and BACKUP_ID")
    if mode == "verify":
        verify_backup(app, backup_id)
        print("rollback_package_pre_stop_validation=passed")
        return 0
    if mode == "restore-assets":
        record = restore_runtime_assets(app, backup_id)
        print(f"restored_runtime_id={record['source_runtime_id']}")
        return 0
    if mode == "runtime-id":
        _, record = load_record(app, backup_id)
        print(record["source_runtime_id"])
        return 0
    raise BackupError(f"unsupported backup mode: {mode}")


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (BackupError, OSError, ValueError, json.JSONDecodeError, tarfile.TarError) as error:
        print(f"cutover backup error: {error}", file=sys.stderr)
        raise SystemExit(1)
