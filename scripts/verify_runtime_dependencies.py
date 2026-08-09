#!/usr/bin/env python3
from __future__ import annotations

"""Build and verify a fail-closed identity for a deployed Python environment.

The public command starts a deliberately isolated probe with the *specified*
virtual-environment interpreter.  The probe does not import application or
third-party code and does not initialise ``site``.  It validates the pinned
requirements, inventories every installed distribution and hashes the actual
files in ``site-packages`` plus distribution-owned scripts.

Only normalized package/file facts are emitted.  Absolute paths, environment
variables, host names, credentials and package metadata prose are excluded.
"""

import argparse
import base64
import csv
from email.parser import BytesParser
from email.policy import compat32
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import posixpath
import re
import stat
import subprocess
import sys
import sysconfig
from typing import Any
import unicodedata


IDENTITY_SCHEMA = "geowiki.runtime-dependency-identity.v1"
ENVELOPE_SCHEMA = "geowiki.runtime-dependency-envelope.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REQUIREMENT = re.compile(
    r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"=="
    r"(?P<version>[A-Za-z0-9](?:[A-Za-z0-9.!+_-]*[A-Za-z0-9])?)"
)
_PEP3147_PYC = re.compile(
    r"[A-Za-z0-9_.-]+\.(?:cpython|pypy)-[0-9]{2,3}"
    r"(?:\.opt-[12])?\.pyc"
)
_DIST_INFO_SUFFIX = ".dist-info"
_MAX_REQUIREMENTS_BYTES = 1024 * 1024
_MAX_METADATA_BYTES = 4 * 1024 * 1024
_MAX_RECORD_BYTES = 32 * 1024 * 1024
_MAX_PROBE_OUTPUT_BYTES = 128 * 1024 * 1024


class RuntimeDependencyError(RuntimeError):
    """The runtime dependency environment is unsafe or does not match."""


def canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def canonical_project_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _has_control(value: str) -> bool:
    return any(unicodedata.category(character).startswith("C") for character in value)


def _duplicate_safe_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeDependencyError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _json_loads(raw: bytes | str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=_duplicate_safe_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeDependencyError("runtime dependency JSON is invalid") from error


def _absolute_lexical(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _relative_to(path: Path, root: Path, *, label: str) -> Path:
    path = _absolute_lexical(path)
    root = _absolute_lexical(root)
    try:
        relative = path.relative_to(root)
    except ValueError as error:
        raise RuntimeDependencyError(f"{label} escapes its approved root") from error
    if relative == Path("."):
        raise RuntimeDependencyError(f"{label} must be below its approved root")
    return relative


def _assert_no_symlink_chain(path: Path, *, expect_directory: bool) -> None:
    path = _absolute_lexical(path)
    if not path.is_absolute():  # pragma: no cover - guarded by _absolute_lexical
        raise RuntimeDependencyError("security root must be absolute")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            status = current.lstat()
        except FileNotFoundError as error:
            raise RuntimeDependencyError("security root path is missing") from error
        if stat.S_ISLNK(status.st_mode):
            raise RuntimeDependencyError("security root or ancestor is a symlink")
    status = path.lstat()
    if expect_directory and not stat.S_ISDIR(status.st_mode):
        raise RuntimeDependencyError("security root is not a directory")
    if not expect_directory and not stat.S_ISREG(status.st_mode):
        raise RuntimeDependencyError("approved file is not a regular file")


def _safe_relative(raw: str) -> PurePosixPath:
    relative = PurePosixPath(raw)
    if (
        not raw
        or raw.startswith("/")
        or "\\" in raw
        or relative.as_posix() != raw
        or any(part in {"", ".", ".."} for part in relative.parts)
        or _has_control(raw)
    ):
        raise RuntimeDependencyError("unsafe virtual-environment relative path")
    return relative


def _stat_signature(status: os.stat_result) -> tuple[int, ...]:
    return (
        status.st_dev,
        status.st_ino,
        status.st_mode,
        status.st_size,
        status.st_mtime_ns,
        status.st_ctime_ns,
    )


class AnchoredTree:
    """Descriptor-anchored, no-symlink reads beneath one immutable root."""

    def __init__(self, root: Path):
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            raise RuntimeDependencyError(
                "secure dependency inventory requires POSIX O_NOFOLLOW"
            )
        self.root = _absolute_lexical(root)
        _assert_no_symlink_chain(self.root, expect_directory=True)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
        self._fd = os.open(self.root, flags)
        status = os.fstat(self._fd)
        if not stat.S_ISDIR(status.st_mode):  # pragma: no cover - os.open flags guard
            os.close(self._fd)
            raise RuntimeDependencyError("security root is not a directory")
        self._root_signature = _stat_signature(status)

    def close(self) -> None:
        if self._fd >= 0:
            status = os.fstat(self._fd)
            os.close(self._fd)
            self._fd = -1
            if _stat_signature(status) != self._root_signature:
                raise RuntimeDependencyError("security root changed during inventory")

    def __enter__(self) -> "AnchoredTree":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _directory_fd(self, relative: PurePosixPath) -> int:
        descriptor = os.dup(self._fd)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
        try:
            for part in relative.parts:
                child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
                    raise RuntimeDependencyError(
                        "dependency path component is not a directory"
                    )
            return descriptor
        except Exception:
            os.close(descriptor)
            raise

    def directory_exists(self, raw: str) -> bool:
        relative = _safe_relative(raw)
        try:
            descriptor = self._directory_fd(relative)
        except FileNotFoundError:
            return False
        else:
            os.close(descriptor)
            return True

    def read_file(
        self,
        raw: str,
        *,
        maximum_bytes: int | None = None,
        retain_bytes: bool = False,
    ) -> tuple[dict[str, object], bytes | None]:
        relative = _safe_relative(raw)
        parent = PurePosixPath(*relative.parts[:-1])
        descriptor = self._directory_fd(parent)
        file_descriptor = -1
        try:
            flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
            file_descriptor = os.open(relative.name, flags, dir_fd=descriptor)
            before = os.fstat(file_descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise RuntimeDependencyError(
                    "dependency inventory contains a non-regular file"
                )
            if before.st_nlink != 1:
                raise RuntimeDependencyError(
                    "dependency inventory contains a hard-linked file"
                )
            if maximum_bytes is not None and before.st_size > maximum_bytes:
                raise RuntimeDependencyError("dependency metadata file is too large")
            digest = hashlib.sha256()
            retained = bytearray() if retain_bytes else None
            observed = 0
            while True:
                block = os.read(file_descriptor, 1024 * 1024)
                if not block:
                    break
                observed += len(block)
                digest.update(block)
                if retained is not None:
                    retained.extend(block)
            after = os.fstat(file_descriptor)
            if (
                _stat_signature(before) != _stat_signature(after)
                or observed != before.st_size
            ):
                raise RuntimeDependencyError(
                    "dependency file changed while it was being hashed"
                )
            result: dict[str, object] = {
                "path": raw,
                "sha256": digest.hexdigest(),
                "size": observed,
                "mode": f"{stat.S_IMODE(before.st_mode):04o}",
            }
            return result, bytes(retained) if retained is not None else None
        except OSError as error:
            if error.errno in {getattr(os, "ELOOP", 40)}:
                raise RuntimeDependencyError(
                    "dependency inventory contains a symlink"
                ) from error
            raise
        finally:
            if file_descriptor >= 0:
                os.close(file_descriptor)
            os.close(descriptor)

    def walk_files(self, raw: str) -> tuple[list[str], list[str]]:
        relative = _safe_relative(raw)
        root_descriptor = self._directory_fd(relative)
        files: list[str] = []
        directories: list[str] = []

        def walk(descriptor: int, current: PurePosixPath) -> None:
            before = os.fstat(descriptor)
            try:
                names = sorted(os.listdir(descriptor))
            except OSError as error:
                raise RuntimeDependencyError(
                    "cannot enumerate dependency directory"
                ) from error
            for name in names:
                if (
                    not name
                    or name in {".", ".."}
                    or "/" in name
                    or "\\" in name
                    or _has_control(name)
                ):
                    raise RuntimeDependencyError(
                        "dependency tree contains an unsafe file name"
                    )
                status = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                child = current / name
                child_raw = child.as_posix()
                if stat.S_ISLNK(status.st_mode):
                    raise RuntimeDependencyError(
                        "dependency inventory contains a symlink"
                    )
                if stat.S_ISDIR(status.st_mode):
                    directories.append(child_raw)
                    flags = (
                        os.O_RDONLY
                        | os.O_DIRECTORY
                        | os.O_CLOEXEC
                        | os.O_NOFOLLOW
                    )
                    child_descriptor = os.open(name, flags, dir_fd=descriptor)
                    try:
                        opened = os.fstat(child_descriptor)
                        if opened.st_ino != status.st_ino or opened.st_dev != status.st_dev:
                            raise RuntimeDependencyError(
                                "dependency directory changed during inventory"
                            )
                        walk(child_descriptor, child)
                    finally:
                        os.close(child_descriptor)
                elif stat.S_ISREG(status.st_mode):
                    # Generated bytecode is not an installed dependency asset.  Only
                    # a canonical PEP 3147 cache filename gets this exception.
                    if not _is_generated_pyc(child):
                        files.append(child_raw)
                else:
                    raise RuntimeDependencyError(
                        "dependency inventory contains a special filesystem node"
                    )
            after = os.fstat(descriptor)
            if _stat_signature(before) != _stat_signature(after):
                raise RuntimeDependencyError(
                    "dependency directory changed during inventory"
                )

        try:
            walk(root_descriptor, relative)
        finally:
            os.close(root_descriptor)
        return sorted(files), sorted(directories)


def _is_generated_pyc(relative: PurePosixPath) -> bool:
    return (
        len(relative.parts) >= 2
        and relative.parts[-2] == "__pycache__"
        and _PEP3147_PYC.fullmatch(relative.name) is not None
    )


def _parse_requirements(raw: bytes) -> tuple[list[dict[str, str]], str]:
    if len(raw) > _MAX_REQUIREMENTS_BYTES:
        raise RuntimeDependencyError("requirements.txt is too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise RuntimeDependencyError("requirements.txt must be UTF-8") from error
    if text.startswith("\ufeff"):
        raise RuntimeDependencyError("requirements.txt must not contain a BOM")

    pins: list[dict[str, str]] = []
    seen: set[str] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if len(stripped) > 4096 or _has_control(stripped):
            raise RuntimeDependencyError(
                f"unsafe requirements.txt line {line_number}"
            )
        match = _REQUIREMENT.fullmatch(stripped)
        if match is None:
            raise RuntimeDependencyError(
                "requirements.txt permits only exact name==version pins; "
                f"invalid line {line_number}"
            )
        name = match.group("name")
        version = match.group("version")
        canonical_name = canonical_project_name(name)
        if canonical_name in seen:
            raise RuntimeDependencyError(
                f"duplicate normalized requirement: {canonical_name}"
            )
        seen.add(canonical_name)
        pins.append(
            {
                "name": canonical_name,
                "version": version,
            }
        )
    if not pins:
        raise RuntimeDependencyError("requirements.txt has no exact dependency pins")
    pins.sort(key=lambda item: item["name"])
    return pins, hashlib.sha256(raw).hexdigest()


def parse_requirements_file(
    project_root: Path,
    requirements_path: Path,
) -> tuple[list[dict[str, str]], str]:
    project_root = _absolute_lexical(project_root)
    requirements_path = _absolute_lexical(requirements_path)
    relative = _relative_to(
        requirements_path,
        project_root,
        label="requirements.txt",
    )
    if relative.as_posix() != "requirements.txt":
        raise RuntimeDependencyError(
            "dependency identity must use the project-root requirements.txt"
        )
    with AnchoredTree(project_root) as tree:
        descriptor, raw = tree.read_file(
            relative.as_posix(),
            maximum_bytes=_MAX_REQUIREMENTS_BYTES,
            retain_bytes=True,
        )
    if raw is None:  # pragma: no cover - retain_bytes guarantees bytes
        raise RuntimeDependencyError("requirements.txt could not be read")
    pins, digest = _parse_requirements(raw)
    if descriptor["sha256"] != digest:
        raise RuntimeDependencyError("requirements.txt changed during parsing")
    return pins, digest


def _parse_pyvenv(raw: bytes) -> dict[str, object]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise RuntimeDependencyError("pyvenv.cfg must be UTF-8") from error
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        if "=" not in line:
            raise RuntimeDependencyError("pyvenv.cfg contains an invalid line")
        key, value = line.split("=", 1)
        normalized = key.strip().lower()
        if normalized in values:
            raise RuntimeDependencyError("pyvenv.cfg contains a duplicate field")
        values[normalized] = value.strip()
    if values.get("include-system-site-packages", "").lower() != "false":
        raise RuntimeDependencyError(
            "virtual environment must disable system site-packages"
        )
    configured_version = values.get("version")
    if not configured_version or _has_control(configured_version):
        raise RuntimeDependencyError("pyvenv.cfg version is missing")
    running_version = platform.python_version()
    if configured_version != running_version:
        raise RuntimeDependencyError(
            "virtual-environment Python version does not match pyvenv.cfg"
        )
    # Deliberately omit home/executable/command because they can contain host paths.
    return {
        "include_system_site_packages": False,
        "version": configured_version,
    }


def _site_packages_relative(venv_root: Path) -> str:
    major, minor = sys.version_info[:2]
    if os.name == "posix":
        return f"lib/python{major}.{minor}/site-packages"
    if os.name == "nt":  # pragma: no cover - production is POSIX
        return "Lib/site-packages"
    raise RuntimeDependencyError("unsupported virtual-environment platform")


def _record_target(site_root: str, raw: str) -> str:
    if (
        not raw
        or raw.startswith("/")
        or "\\" in raw
        or _has_control(raw)
        or posixpath.normpath(raw) != raw
    ):
        raise RuntimeDependencyError("distribution RECORD contains an unsafe path")
    combined = posixpath.normpath(posixpath.join(site_root, raw))
    if combined in {"", ".", ".."} or combined.startswith("../"):
        raise RuntimeDependencyError("distribution RECORD path escapes the venv")
    _safe_relative(combined)
    return combined


def _is_record_generated_pyc(target: str, *, site_root: str) -> bool:
    relative = PurePosixPath(target)
    try:
        within_site_packages = relative.relative_to(PurePosixPath(site_root))
    except ValueError:
        return False
    return (
        within_site_packages.parts.count("__pycache__") == 1
        and _is_generated_pyc(within_site_packages)
    )


def _decode_record_hash(value: str) -> str:
    if not value.startswith("sha256="):
        raise RuntimeDependencyError("distribution RECORD uses a non-SHA256 hash")
    encoded = value[len("sha256=") :]
    if not encoded or re.fullmatch(r"[A-Za-z0-9_-]+", encoded) is None:
        raise RuntimeDependencyError("distribution RECORD SHA256 is invalid")
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (ValueError, base64.binascii.Error) as error:
        raise RuntimeDependencyError("distribution RECORD SHA256 is invalid") from error
    if len(raw) != hashlib.sha256().digest_size:
        raise RuntimeDependencyError("distribution RECORD SHA256 is invalid")
    if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != encoded:
        raise RuntimeDependencyError("distribution RECORD SHA256 is non-canonical")
    return raw.hex()


def _metadata_headers(raw: bytes) -> tuple[str, str]:
    try:
        message = BytesParser(policy=compat32).parsebytes(raw, headersonly=True)
    except (TypeError, ValueError) as error:
        raise RuntimeDependencyError("distribution METADATA is invalid") from error
    names = message.get_all("Name", [])
    versions = message.get_all("Version", [])
    if len(names) != 1 or len(versions) != 1:
        raise RuntimeDependencyError(
            "distribution METADATA must contain one Name and one Version"
        )
    name = str(names[0]).strip()
    version = str(versions[0]).strip()
    if (
        _REQUIREMENT.fullmatch(f"{name}=={version}") is None
        or _has_control(name)
        or _has_control(version)
    ):
        raise RuntimeDependencyError("distribution Name or Version is unsafe")
    return name, version


def _direct_url_is_forbidden(raw: bytes) -> None:
    body = _json_loads(raw)
    if not isinstance(body, dict):
        raise RuntimeDependencyError("direct_url.json must be an object")
    directory = body.get("dir_info")
    if isinstance(directory, dict) and directory.get("editable") is True:
        raise RuntimeDependencyError("editable dependencies are forbidden")
    if "vcs_info" in body or str(body.get("url", "")).lower().startswith(
        ("git+", "hg+", "svn+", "bzr+")
    ):
        raise RuntimeDependencyError("VCS dependencies are forbidden")
    raise RuntimeDependencyError("direct-URL dependencies are forbidden")


def _read_record(
    raw: bytes,
    *,
    site_root: str,
) -> list[tuple[str, str, str]]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise RuntimeDependencyError("distribution RECORD must be UTF-8") from error
    rows: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        for row in reader:
            if len(row) != 3:
                raise RuntimeDependencyError(
                    "distribution RECORD row must contain three fields"
                )
            target = _record_target(site_root, row[0])
            declared_hash = row[1]
            declared_size = row[2]
            if declared_hash:
                _decode_record_hash(declared_hash)
            if declared_size and (
                not declared_size.isdecimal()
                or (len(declared_size) > 1 and declared_size.startswith("0"))
            ):
                raise RuntimeDependencyError(
                    "distribution RECORD size is invalid"
                )
            # PEP 3147 bytecode is excluded from the dependency tree and from
            # distribution ownership below.  Some wheel/install combinations
            # retain the wheel's exact pyc row and append a second generated
            # row with an empty hash and size.  Filter those rows before the
            # duplicate-path gate so this non-authoritative cache bookkeeping
            # cannot block an otherwise exact environment.  The raw RECORD
            # SHA-256 remains part of the identity, and every non-pyc path
            # continues to use strict duplicate rejection.
            if _is_record_generated_pyc(target, site_root=site_root):
                continue
            if target in seen:
                raise RuntimeDependencyError(
                    "distribution RECORD contains a duplicate path"
                )
            seen.add(target)
            rows.append((target, declared_hash, declared_size))
    except csv.Error as error:
        raise RuntimeDependencyError("distribution RECORD is invalid CSV") from error
    if not rows:
        raise RuntimeDependencyError("distribution RECORD is empty")
    return rows


def _platform_identity() -> dict[str, object]:
    libc_name, libc_version = platform.libc_ver()
    return {
        "python": {
            "implementation": sys.implementation.name,
            "version": platform.python_version(),
            "cache_tag": sys.implementation.cache_tag or "",
            "abi_flags": getattr(sys, "abiflags", ""),
            "byteorder": sys.byteorder,
            "soabi": str(sysconfig.get_config_var("SOABI") or ""),
        },
        "platform": {
            "os_name": os.name,
            "sys_platform": sys.platform,
            "system": platform.system().lower(),
            "machine": platform.machine().lower(),
            "sysconfig_platform": sysconfig.get_platform(),
            "libc": libc_name,
            "libc_version": libc_version,
        },
    }


def _collect_once(
    project_root: Path,
    venv_root: Path,
    requirements_path: Path,
) -> dict[str, object]:
    pins, requirements_digest = parse_requirements_file(
        project_root,
        requirements_path,
    )
    venv_relative = _relative_to(
        venv_root,
        project_root,
        label="virtual environment",
    )
    if venv_relative.as_posix() != ".venv":
        raise RuntimeDependencyError(
            "runtime dependency identity requires the project .venv"
        )

    site_root = _site_packages_relative(venv_root)
    with AnchoredTree(venv_root) as tree:
        _, pyvenv_raw = tree.read_file(
            "pyvenv.cfg",
            maximum_bytes=1024 * 1024,
            retain_bytes=True,
        )
        if pyvenv_raw is None:  # pragma: no cover - retain_bytes guarantees bytes
            raise RuntimeDependencyError("pyvenv.cfg could not be read")
        pyvenv = _parse_pyvenv(pyvenv_raw)
        if not tree.directory_exists(site_root):
            raise RuntimeDependencyError("virtual environment site-packages is missing")
        site_files, site_directories = tree.walk_files(site_root)

        site_prefix = site_root + "/"
        top_directories = {
            path[len(site_prefix) :].split("/", 1)[0]
            for path in site_directories
            if path.startswith(site_prefix)
        }
        top_files = {
            path[len(site_prefix) :]
            for path in site_files
            if path.startswith(site_prefix) and "/" not in path[len(site_prefix) :]
        }
        if any(
            name.endswith((".egg-info", ".egg-link"))
            for name in top_directories | top_files
        ):
            raise RuntimeDependencyError(
                "legacy/editable Python installations are forbidden"
            )

        dist_directories = sorted(
            name for name in top_directories if name.endswith(_DIST_INFO_SUFFIX)
        )
        if not dist_directories:
            raise RuntimeDependencyError("virtual environment has no distributions")

        all_file_descriptors: dict[str, dict[str, object]] = {}
        for path in site_files:
            descriptor, _ = tree.read_file(path)
            all_file_descriptors[path] = descriptor

        distributions: list[dict[str, object]] = []
        distribution_names: set[str] = set()
        ownership: dict[str, str] = {}
        for dist_directory in dist_directories:
            metadata_path = f"{site_root}/{dist_directory}/METADATA"
            record_path = f"{site_root}/{dist_directory}/RECORD"
            direct_url_path = f"{site_root}/{dist_directory}/direct_url.json"
            if metadata_path not in all_file_descriptors:
                raise RuntimeDependencyError("distribution METADATA is missing")
            if record_path not in all_file_descriptors:
                raise RuntimeDependencyError("distribution RECORD is missing")
            _, metadata_raw = tree.read_file(
                metadata_path,
                maximum_bytes=_MAX_METADATA_BYTES,
                retain_bytes=True,
            )
            _, record_raw = tree.read_file(
                record_path,
                maximum_bytes=_MAX_RECORD_BYTES,
                retain_bytes=True,
            )
            if metadata_raw is None or record_raw is None:  # pragma: no cover
                raise RuntimeDependencyError("distribution metadata could not be read")
            metadata_name, version = _metadata_headers(metadata_raw)
            canonical_name = canonical_project_name(metadata_name)
            if canonical_name in distribution_names:
                raise RuntimeDependencyError(
                    f"duplicate installed distribution: {canonical_name}"
                )
            distribution_names.add(canonical_name)

            if direct_url_path in all_file_descriptors:
                _, direct_url_raw = tree.read_file(
                    direct_url_path,
                    maximum_bytes=_MAX_METADATA_BYTES,
                    retain_bytes=True,
                )
                if direct_url_raw is None:  # pragma: no cover
                    raise RuntimeDependencyError("direct_url.json could not be read")
                _direct_url_is_forbidden(direct_url_raw)

            rows = _read_record(record_raw, site_root=site_root)
            recorded_paths: list[str] = []
            for target, declared_hash, declared_size in rows:
                if _is_record_generated_pyc(target, site_root=site_root):
                    continue
                if target == record_path:
                    if declared_hash or declared_size:
                        raise RuntimeDependencyError(
                            "distribution RECORD cannot self-declare a hash or size"
                        )
                elif not declared_hash or not declared_size:
                    raise RuntimeDependencyError(
                        "distribution RECORD file hash/size is not exact"
                    )
                descriptor = all_file_descriptors.get(target)
                if descriptor is None:
                    try:
                        descriptor, _ = tree.read_file(target)
                    except FileNotFoundError as error:
                        raise RuntimeDependencyError(
                            "distribution RECORD target is missing"
                        ) from error
                    all_file_descriptors[target] = descriptor
                if declared_hash and descriptor["sha256"] != _decode_record_hash(
                    declared_hash
                ):
                    raise RuntimeDependencyError(
                        "distribution file does not match its RECORD hash"
                    )
                if declared_size and descriptor["size"] != int(declared_size):
                    raise RuntimeDependencyError(
                        "distribution file does not match its RECORD size"
                    )
                previous_owner = ownership.get(target)
                if previous_owner is not None and previous_owner != canonical_name:
                    raise RuntimeDependencyError(
                        "multiple distributions claim the same installed file"
                    )
                ownership[target] = canonical_name
                recorded_paths.append(target)
            if metadata_path not in recorded_paths or record_path not in recorded_paths:
                raise RuntimeDependencyError(
                    "distribution RECORD does not bind METADATA and RECORD"
                )
            distributions.append(
                {
                    "name": canonical_name,
                    "metadata_name": metadata_name,
                    "version": version,
                    "record_sha256": str(
                        all_file_descriptors[record_path]["sha256"]
                    ),
                    "files": sorted(recorded_paths),
                }
            )

        unmanaged = sorted(set(site_files) - set(ownership))
        if unmanaged:
            raise RuntimeDependencyError(
                "site-packages contains files not owned by a distribution RECORD"
            )

        installed = {
            str(distribution["name"]): str(distribution["version"])
            for distribution in distributions
        }
        for pin in pins:
            name = pin["name"]
            required_version = pin["version"]
            installed_version = installed.get(name)
            if installed_version is None:
                raise RuntimeDependencyError(f"required distribution is missing: {name}")
            if installed_version != required_version:
                raise RuntimeDependencyError(
                    f"installed distribution version mismatch: {name}"
                )

        files = [all_file_descriptors[path] for path in sorted(all_file_descriptors)]
        distributions.sort(key=lambda item: str(item["name"]))

    platform_facts = _platform_identity()
    return {
        "schema_version": IDENTITY_SCHEMA,
        "python": platform_facts["python"],
        "platform": platform_facts["platform"],
        "virtual_environment": pyvenv,
        "requirements": {
            "sha256": requirements_digest,
            "pins": pins,
        },
        "distributions": distributions,
        "files": files,
        "counts": {
            "requirements": len(pins),
            "distributions": len(distributions),
            "files": len(files),
        },
    }


def _probe_identity(
    project_root: Path,
    venv_root: Path,
    requirements_path: Path,
    invoked_python: Path,
) -> dict[str, object]:
    if "site" in sys.modules:
        raise RuntimeDependencyError("dependency probe must run with Python -S")
    project_root = _absolute_lexical(project_root)
    venv_root = _absolute_lexical(venv_root)
    requirements_path = _absolute_lexical(requirements_path)
    invoked_python = _absolute_lexical(invoked_python)
    if _absolute_lexical(Path(sys.executable)) != invoked_python:
        raise RuntimeDependencyError("probe ran under an unexpected Python interpreter")
    _relative_to(venv_root, project_root, label="virtual environment")
    _relative_to(requirements_path, project_root, label="requirements.txt")

    first = _collect_once(project_root, venv_root, requirements_path)
    second = _collect_once(project_root, venv_root, requirements_path)
    if canonical_json_bytes(first) != canonical_json_bytes(second):
        raise RuntimeDependencyError(
            "runtime dependency environment changed during inventory"
        )
    return first


def _interpreter_signature(python_executable: Path, venv_root: Path) -> tuple[object, ...]:
    python_executable = _absolute_lexical(python_executable)
    venv_root = _absolute_lexical(venv_root)
    relative = _relative_to(
        python_executable,
        venv_root,
        label="Python interpreter",
    )
    if relative.as_posix() != "bin/python":
        raise RuntimeDependencyError(
            "specified interpreter must be the virtual environment bin/python"
        )
    _assert_no_symlink_chain(venv_root, expect_directory=True)
    _assert_no_symlink_chain(venv_root / "bin", expect_directory=True)
    try:
        link_status = python_executable.lstat()
        resolved = python_executable.resolve(strict=True)
        target_status = resolved.stat()
    except FileNotFoundError as error:
        raise RuntimeDependencyError("specified Python interpreter is missing") from error
    if not (stat.S_ISREG(link_status.st_mode) or stat.S_ISLNK(link_status.st_mode)):
        raise RuntimeDependencyError("specified Python interpreter is unsafe")
    if not stat.S_ISREG(target_status.st_mode):
        raise RuntimeDependencyError("specified Python target is not a regular file")
    if stat.S_IMODE(target_status.st_mode) & 0o022:
        raise RuntimeDependencyError(
            "specified Python target is group/other writable"
        )
    if not os.access(python_executable, os.X_OK):
        raise RuntimeDependencyError("specified Python interpreter is not executable")
    # A venv's final python entry is normally a symlink to the system interpreter.
    # Bind both that entry and its fully resolved target across the subprocess call.
    return (
        _stat_signature(link_status),
        os.fspath(resolved),
        _stat_signature(target_status),
    )


def _validate_public_identity(identity: Any) -> dict[str, object]:
    if not isinstance(identity, dict):
        raise RuntimeDependencyError("runtime dependency identity is not an object")
    required = {
        "schema_version",
        "python",
        "platform",
        "virtual_environment",
        "requirements",
        "distributions",
        "files",
        "counts",
    }
    if set(identity) != required or identity.get("schema_version") != IDENTITY_SCHEMA:
        raise RuntimeDependencyError("runtime dependency identity schema changed")
    # The child is the only producer, but keep the trust boundary explicit.
    encoded = canonical_json_bytes(identity)
    if len(encoded) > _MAX_PROBE_OUTPUT_BYTES:
        raise RuntimeDependencyError("runtime dependency identity is too large")
    text = encoded.decode("utf-8")
    if any(marker in text for marker in ("/home/", "/opt/", "SECRET=", "TOKEN=")):
        raise RuntimeDependencyError("runtime dependency identity leaked a host path")
    return identity


def collect_runtime_dependency_identity(
    *,
    python_executable: Path,
    project_root: Path,
    venv_root: Path,
    requirements_path: Path,
) -> tuple[dict[str, object], str]:
    project_root = _absolute_lexical(project_root)
    venv_root = _absolute_lexical(venv_root)
    requirements_path = _absolute_lexical(requirements_path)
    python_executable = _absolute_lexical(python_executable)
    _assert_no_symlink_chain(project_root, expect_directory=True)
    _relative_to(venv_root, project_root, label="virtual environment")
    _relative_to(requirements_path, project_root, label="requirements.txt")

    before = _interpreter_signature(python_executable, venv_root)
    if (
        "site" not in sys.modules
        and _absolute_lexical(Path(sys.executable)) == python_executable
    ):
        # This path permits the approved helper bytes to be streamed over SSH
        # directly into ``.venv/bin/python -I -S -``.  It is useful before a
        # source cutover because it needs no remote helper file and performs no
        # writes.  Normal local invocations use the isolated subprocess below.
        identity = _probe_identity(
            project_root,
            venv_root,
            requirements_path,
            python_executable,
        )
        after = _interpreter_signature(python_executable, venv_root)
        if before != after:
            raise RuntimeDependencyError(
                "Python interpreter changed during dependency probe"
            )
        identity = _validate_public_identity(identity)
        return identity, canonical_sha256(identity)

    script_path = _absolute_lexical(Path(__file__))
    if script_path.is_symlink() or not script_path.is_file():
        raise RuntimeDependencyError("dependency verifier must be a regular file")
    command = [
        os.fspath(python_executable),
        "-I",
        "-S",
        os.fspath(script_path),
        "__probe",
        os.fspath(project_root),
        os.fspath(venv_root),
        os.fspath(requirements_path),
        os.fspath(python_executable),
    ]
    environment = {
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    try:
        completed = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
            timeout=300,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeDependencyError("runtime dependency probe timed out") from error
    after = _interpreter_signature(python_executable, venv_root)
    if before != after:
        raise RuntimeDependencyError("Python interpreter changed during dependency probe")
    if len(completed.stdout) > _MAX_PROBE_OUTPUT_BYTES:
        raise RuntimeDependencyError("runtime dependency probe output is too large")
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        if len(message) > 4096:
            message = message[-4096:]
        raise RuntimeDependencyError(
            "runtime dependency probe failed" + (f": {message}" if message else "")
        )
    envelope = _json_loads(completed.stdout)
    if not isinstance(envelope, dict) or set(envelope) != {
        "schema_version",
        "identity",
        "runtime_dependency_sha256",
    }:
        raise RuntimeDependencyError("runtime dependency probe envelope changed")
    if envelope.get("schema_version") != ENVELOPE_SCHEMA:
        raise RuntimeDependencyError("runtime dependency probe schema changed")
    identity = _validate_public_identity(envelope.get("identity"))
    digest = envelope.get("runtime_dependency_sha256")
    if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
        raise RuntimeDependencyError("runtime dependency digest is invalid")
    if canonical_sha256(identity) != digest:
        raise RuntimeDependencyError("runtime dependency digest does not match identity")
    return identity, digest


def verify_runtime_dependency_identity(
    *,
    python_executable: Path,
    project_root: Path,
    venv_root: Path,
    requirements_path: Path,
    expected_sha256: str,
) -> dict[str, object]:
    if _SHA256.fullmatch(expected_sha256) is None:
        raise RuntimeDependencyError("expected runtime dependency SHA-256 is invalid")
    identity, observed = collect_runtime_dependency_identity(
        python_executable=python_executable,
        project_root=project_root,
        venv_root=venv_root,
        requirements_path=requirements_path,
    )
    if observed != expected_sha256:
        raise RuntimeDependencyError("runtime dependency identity changed")
    return identity


def _public_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate or verify a normalized Python dependency identity.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("generate", "verify"):
        child = subparsers.add_parser(command)
        child.add_argument("--python", required=True, type=Path)
        child.add_argument("--project-root", required=True, type=Path)
        child.add_argument("--venv-root", required=True, type=Path)
        child.add_argument("--requirements", required=True, type=Path)
        if command == "generate":
            child.add_argument(
                "--digest-only",
                action="store_true",
                help="emit only the digest/status envelope, not the full identity",
            )
        if command == "verify":
            child.add_argument("--expected-sha256", required=True)
    return parser


def _run_probe(argv: list[str]) -> int:
    if len(argv) != 6:
        raise RuntimeDependencyError(
            "internal dependency probe argument contract changed"
        )
    _, _, project_root, venv_root, requirements, invoked_python = argv
    identity = _probe_identity(
        Path(project_root),
        Path(venv_root),
        Path(requirements),
        Path(invoked_python),
    )
    envelope = {
        "schema_version": ENVELOPE_SCHEMA,
        "identity": identity,
        "runtime_dependency_sha256": canonical_sha256(identity),
    }
    sys.stdout.buffer.write(canonical_json_bytes(envelope) + b"\n")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "__probe":
        return _run_probe(argv)
    arguments = _public_parser().parse_args(argv[1:])
    common = {
        "python_executable": arguments.python,
        "project_root": arguments.project_root,
        "venv_root": arguments.venv_root,
        "requirements_path": arguments.requirements,
    }
    if arguments.command == "generate":
        identity, digest = collect_runtime_dependency_identity(**common)
        if arguments.digest_only:
            result = {
                "schema_version": ENVELOPE_SCHEMA,
                "status": "generated",
                "runtime_dependency_sha256": digest,
            }
        else:
            result = {
                "schema_version": ENVELOPE_SCHEMA,
                "identity": identity,
                "runtime_dependency_sha256": digest,
            }
    else:
        verify_runtime_dependency_identity(
            **common,
            expected_sha256=arguments.expected_sha256,
        )
        result = {
            "schema_version": ENVELOPE_SCHEMA,
            "status": "verified",
            "runtime_dependency_sha256": arguments.expected_sha256,
        }
    sys.stdout.buffer.write(canonical_json_bytes(result) + b"\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (OSError, RuntimeDependencyError) as error:
        print(f"runtime dependency identity error: {error}", file=sys.stderr)
        raise SystemExit(1)
