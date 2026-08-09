#!/usr/bin/env python3
from __future__ import annotations

"""Verify the approved Git production byte bundle on a deployment target.

This helper is streamed from the locally approved checkout.  It intentionally
uses only the Python standard library and never reads cloud credentials.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import unicodedata


PRODUCTION_BUNDLE_SCHEMA = "geowiki.git-production-bundle.v2"
DIRECTORY_SCOPE = ("src", "scripts", "deploy", "web", "schemas")
FILE_SCOPE = ("requirements.txt", "pyproject.toml")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PEP3147_PYC = re.compile(
    r"[^/]+\.cpython-[0-9]{2,3}(?:\.opt-[12])?\.pyc"
)


class ProductionBundleError(RuntimeError):
    pass


def canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _safe_relative(raw: str) -> Path:
    relative = Path(raw)
    if (
        not raw
        or relative.is_absolute()
        or relative.as_posix() != raw
        or ".." in relative.parts
        or any(
            unicodedata.category(character).startswith("C") for character in raw
        )
    ):
        raise ProductionBundleError(f"unsafe production bundle path: {raw}")
    if not (
        relative.parts[0] in DIRECTORY_SCOPE
        or raw in FILE_SCOPE
    ):
        raise ProductionBundleError(f"production bundle path is out of scope: {raw}")
    if relative.parts[0] in FILE_SCOPE and len(relative.parts) != 1:
        raise ProductionBundleError(f"production bundle file scope changed: {raw}")
    return relative


def _reject_duplicate_object_pairs(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ProductionBundleError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def decode_bundle(
    encoded: str,
    expected_sha256: str,
) -> dict[str, tuple[str, str]]:
    if _SHA256.fullmatch(expected_sha256) is None:
        raise ProductionBundleError("expected production bundle SHA-256 is invalid")
    try:
        raw = base64.b64decode(encoded.encode("ascii"), validate=True)
        body = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_object_pairs,
        )
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProductionBundleError("production bundle document is invalid") from error
    if not isinstance(body, dict) or set(body) != {"schema_version", "files"}:
        raise ProductionBundleError("production bundle document fields changed")
    if body.get("schema_version") != PRODUCTION_BUNDLE_SCHEMA:
        raise ProductionBundleError("production bundle schema changed")
    files = body.get("files")
    if not isinstance(files, list) or not files:
        raise ProductionBundleError("production bundle file list is empty")

    entries: dict[str, tuple[str, str]] = {}
    ordered_paths: list[str] = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {
            "path",
            "sha256",
            "git_mode",
        }:
            raise ProductionBundleError("production bundle entry fields changed")
        path = item.get("path")
        digest = item.get("sha256")
        git_mode = item.get("git_mode")
        if not all(isinstance(value, str) for value in (path, digest, git_mode)):
            raise ProductionBundleError("production bundle entry types changed")
        assert isinstance(path, str)
        assert isinstance(digest, str)
        assert isinstance(git_mode, str)
        _safe_relative(path)
        if _SHA256.fullmatch(digest) is None:
            raise ProductionBundleError(f"invalid production file SHA-256: {path}")
        if git_mode not in {"100644", "100755"}:
            raise ProductionBundleError(f"invalid production Git mode: {path}")
        if path in entries:
            raise ProductionBundleError(f"duplicate production bundle path: {path}")
        entries[path] = (digest, git_mode)
        ordered_paths.append(path)
    if ordered_paths != sorted(ordered_paths):
        raise ProductionBundleError("production bundle paths are not canonical")
    canonical = {
        "schema_version": PRODUCTION_BUNDLE_SCHEMA,
        "files": [
            {
                "path": path,
                "sha256": entries[path][0],
                "git_mode": entries[path][1],
            }
            for path in sorted(entries)
        ],
    }
    if canonical_sha256(canonical) != expected_sha256:
        raise ProductionBundleError("production bundle identity changed")
    return entries


def _absolute_without_symlink_resolution(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _assert_no_symlink_components(path: Path, *, label: str) -> Path:
    absolute = _absolute_without_symlink_resolution(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode):
            raise ProductionBundleError(
                f"{label} path contains a symlink: {current}"
            )
    return absolute


def _is_legal_generated_pyc(relative: Path) -> bool:
    return (
        len(relative.parts) >= 2
        and relative.parent.name == "__pycache__"
        and relative.parts.count("__pycache__") == 1
        and _PEP3147_PYC.fullmatch(relative.name) is not None
    )


def _stable_regular_file(path: Path, *, label: str) -> tuple[bytes, os.stat_result]:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise ProductionBundleError(f"{label} is not a safe regular file") from error
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ProductionBundleError(f"{label} is not a regular file")
        if before.st_nlink != 1:
            raise ProductionBundleError(f"{label} must not be hard-linked")
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            payload = stream.read()
        after = os.fstat(descriptor)
        fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if any(getattr(before, key) != getattr(after, key) for key in fields):
            raise ProductionBundleError(f"{label} changed while it was read")
        return payload, after
    finally:
        os.close(descriptor)


def discover_remote_files(
    app: Path,
    expected_paths: set[str],
    *,
    allow_generated_bytecode: bool,
    require_executor_owned: bool,
) -> set[str]:
    app = _assert_no_symlink_components(app, label="remote application root")
    if not app.is_dir():
        raise ProductionBundleError("remote application root is missing")
    expected_directories: set[str] = set(DIRECTORY_SCOPE)
    for raw in expected_paths:
        relative = Path(raw)
        for parent in relative.parents:
            if parent == Path("."):
                break
            expected_directories.add(parent.as_posix())
    observed: set[str] = set()
    for root_name in DIRECTORY_SCOPE:
        root = app / root_name
        try:
            metadata = root.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(metadata.st_mode):
            raise ProductionBundleError(
                f"production scope root is not a directory: {root_name}"
            )
        if require_executor_owned and (
            metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) != 0o755
        ):
            raise ProductionBundleError(
                f"production scope root ownership/mode mismatch: {root_name}"
            )
        for directory, directory_names, file_names in os.walk(
            root,
            topdown=True,
            followlinks=False,
        ):
            directory_path = Path(directory)
            directory_relative = directory_path.relative_to(app)
            directory_metadata = directory_path.lstat()
            if require_executor_owned and (
                directory_metadata.st_uid != os.geteuid()
                or stat.S_IMODE(directory_metadata.st_mode) != 0o755
            ):
                raise ProductionBundleError(
                    "production directory ownership/mode mismatch: "
                    + directory_relative.as_posix()
                )
            if (
                directory_relative.as_posix() not in expected_directories
                and not (
                    allow_generated_bytecode
                    and directory_relative.name == "__pycache__"
                )
            ):
                raise ProductionBundleError(
                    "production scope contains an unapproved directory: "
                    + directory_relative.as_posix()
                )
            kept_directories: list[str] = []
            for name in directory_names:
                path = directory_path / name
                relative = path.relative_to(app)
                child_metadata = path.lstat()
                if not stat.S_ISDIR(child_metadata.st_mode):
                    raise ProductionBundleError(
                        "production scope contains a non-directory or symlink: "
                        + relative.as_posix()
                    )
                if name == "__pycache__" and not allow_generated_bytecode:
                    raise ProductionBundleError(
                        "production bytecode cache remains after sealing: "
                        + relative.as_posix()
                    )
                if require_executor_owned and (
                    child_metadata.st_uid != os.geteuid()
                    or stat.S_IMODE(child_metadata.st_mode) != 0o755
                ):
                    raise ProductionBundleError(
                        "production directory ownership/mode mismatch: "
                        + relative.as_posix()
                    )
                if "__pycache__" in directory_relative.parts:
                    raise ProductionBundleError(
                        "production __pycache__ contains a nested directory: "
                        + relative.as_posix()
                    )
                kept_directories.append(name)
            directory_names[:] = kept_directories
            for name in file_names:
                path = directory_path / name
                relative = path.relative_to(app)
                if "__pycache__" in relative.parts:
                    if not allow_generated_bytecode:
                        raise ProductionBundleError(
                            "production bytecode remains after sealing: "
                            + relative.as_posix()
                        )
                    if not _is_legal_generated_pyc(relative):
                        raise ProductionBundleError(
                            "production __pycache__ contains an unapproved entry: "
                            + relative.as_posix()
                        )
                    _stable_regular_file(
                        path,
                        label=f"generated bytecode {relative.as_posix()}",
                    )
                    continue
                try:
                    _stable_regular_file(
                        path,
                        label=f"production file {relative.as_posix()}",
                    )
                except ProductionBundleError as error:
                    raise ProductionBundleError(
                        f"production scope contains a non-regular file: {relative.as_posix()}"
                    ) from error
                observed.add(relative.as_posix())
    for name in FILE_SCOPE:
        path = app / name
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        try:
            _stable_regular_file(path, label=f"production file {name}")
        except ProductionBundleError as error:
            raise ProductionBundleError(
                f"production scope contains a non-regular file: {name}"
            ) from error
        observed.add(name)
    return observed


def verify_remote_bundle(
    app: Path,
    *,
    encoded_bundle: str,
    expected_sha256: str,
    require_complete: bool,
) -> None:
    app = _assert_no_symlink_components(app, label="remote application root")
    entries = decode_bundle(encoded_bundle, expected_sha256)
    expected_paths = set(entries)
    observed_paths = discover_remote_files(
        app,
        expected_paths,
        allow_generated_bytecode=not require_complete,
        require_executor_owned=require_complete,
    )
    extras = sorted(observed_paths - expected_paths)
    if extras:
        preview = ", ".join(extras[:20])
        raise ProductionBundleError(
            "unapproved remote production files require owner-reviewed cleanup: "
            + preview
        )
    if not require_complete:
        return
    missing = sorted(expected_paths - observed_paths)
    if missing:
        raise ProductionBundleError(
            "remote production bundle files are missing: " + ", ".join(missing[:20])
        )
    for relative, (expected, git_mode) in entries.items():
        path = app / relative
        payload, metadata = _stable_regular_file(
            path,
            label=f"approved production file {relative}",
        )
        expected_mode = 0o755 if git_mode == "100755" else 0o644
        actual_mode = stat.S_IMODE(metadata.st_mode)
        if metadata.st_uid != os.geteuid():
            raise ProductionBundleError(
                f"remote production file owner mismatch: {relative}"
            )
        if actual_mode & 0o022 or actual_mode != expected_mode:
            raise ProductionBundleError(
                f"remote production file mode mismatch: {relative}"
            )
        if hashlib.sha256(payload).hexdigest() != expected:
            raise ProductionBundleError(
                f"remote production file hash mismatch: {relative}"
            )


def _validate_venv_symlink(path: Path, venv: Path) -> None:
    try:
        target_raw = os.readlink(path)
        target = Path(target_raw)
        if target.is_absolute():
            if path.parent != venv / "bin" or not path.name.startswith("python"):
                raise ProductionBundleError(
                    f"virtual environment has an unsafe external symlink: {path}"
                )
        else:
            lexical = _absolute_without_symlink_resolution(path.parent / target)
            try:
                lexical.relative_to(venv)
            except ValueError as error:
                raise ProductionBundleError(
                    f"virtual environment symlink escapes its root: {path}"
                ) from error
        resolved = path.resolve(strict=True)
        metadata = resolved.stat()
    except (OSError, RuntimeError) as error:
        raise ProductionBundleError(
            f"virtual environment symlink is broken or cyclic: {path}"
        ) from error
    if not (stat.S_ISREG(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode)):
        raise ProductionBundleError(
            f"virtual environment symlink target is unsafe: {path}"
        )
    if stat.S_IMODE(metadata.st_mode) & 0o022:
        raise ProductionBundleError(
            f"virtual environment symlink target is writable: {path}"
        )


def inspect_or_seal_virtualenv(app: Path, *, seal: bool) -> None:
    venv = _assert_no_symlink_components(
        app / ".venv",
        label="virtual environment root",
    )
    try:
        metadata = venv.lstat()
    except FileNotFoundError as error:
        raise ProductionBundleError("virtual environment is missing") from error
    if not stat.S_ISDIR(metadata.st_mode):
        raise ProductionBundleError("virtual environment root is not a directory")
    for directory, directory_names, file_names in os.walk(
        venv,
        topdown=True,
        followlinks=False,
    ):
        directory_path = Path(directory)
        directory_metadata = directory_path.lstat()
        if not stat.S_ISDIR(directory_metadata.st_mode):
            raise ProductionBundleError(
                f"virtual environment contains a non-directory: {directory_path}"
            )
        if stat.S_IMODE(directory_metadata.st_mode) != 0o755:
            raise ProductionBundleError(
                f"virtual environment directory mode is not sealable: {directory_path}"
            )
        if seal:
            os.chown(directory_path, 0, 0)
            os.chmod(directory_path, 0o755)
        kept_directories: list[str] = []
        for name in directory_names:
            path = directory_path / name
            child = path.lstat()
            if stat.S_ISLNK(child.st_mode):
                _validate_venv_symlink(path, venv)
                if seal:
                    os.chown(path, 0, 0, follow_symlinks=False)
                continue
            if not stat.S_ISDIR(child.st_mode):
                raise ProductionBundleError(
                    f"virtual environment contains a special node: {path}"
                )
            if stat.S_IMODE(child.st_mode) != 0o755:
                raise ProductionBundleError(
                    f"virtual environment directory mode is not sealable: {path}"
                )
            kept_directories.append(name)
        directory_names[:] = kept_directories
        for name in file_names:
            path = directory_path / name
            child = path.lstat()
            if stat.S_ISLNK(child.st_mode):
                _validate_venv_symlink(path, venv)
                if seal:
                    os.chown(path, 0, 0, follow_symlinks=False)
                continue
            if not stat.S_ISREG(child.st_mode):
                raise ProductionBundleError(
                    f"virtual environment contains a special node: {path}"
                )
            if child.st_nlink != 1:
                raise ProductionBundleError(
                    f"virtual environment contains a hard-linked file: {path}"
                )
            expected_mode = 0o755 if stat.S_IMODE(child.st_mode) & 0o111 else 0o644
            if stat.S_IMODE(child.st_mode) != expected_mode:
                raise ProductionBundleError(
                    f"virtual environment file mode is not sealable: {path}"
                )
            if seal:
                os.chown(path, 0, 0)
                os.chmod(path, expected_mode)


def seal_remote_runtime(
    app: Path,
    *,
    encoded_bundle: str,
    expected_sha256: str,
) -> None:
    if os.geteuid() != 0:
        raise ProductionBundleError("production sealing requires root")
    app = _assert_no_symlink_components(app, label="remote application root")
    entries = decode_bundle(encoded_bundle, expected_sha256)
    observed = discover_remote_files(
        app,
        set(entries),
        allow_generated_bytecode=True,
        require_executor_owned=False,
    )
    missing = sorted(set(entries) - observed)
    extras = sorted(observed - set(entries))
    if missing or extras:
        raise ProductionBundleError("production scope differs before sealing")
    for root_name in DIRECTORY_SCOPE:
        root = app / root_name
        if not root.is_dir() or root.is_symlink():
            raise ProductionBundleError(
                f"production scope root is missing or unsafe: {root_name}"
            )
        for directory, directory_names, _file_names in os.walk(
            root,
            topdown=True,
            followlinks=False,
        ):
            directory_path = Path(directory)
            for name in list(directory_names):
                if name != "__pycache__":
                    continue
                cache = directory_path / name
                if cache.is_symlink() or not cache.is_dir():
                    raise ProductionBundleError(
                        f"production bytecode cache is unsafe: {cache}"
                    )
                shutil.rmtree(cache)
                directory_names.remove(name)
    discover_remote_files(
        app,
        set(entries),
        allow_generated_bytecode=False,
        require_executor_owned=False,
    )
    for root_name in DIRECTORY_SCOPE:
        root = app / root_name
        for directory, _directory_names, _file_names in os.walk(
            root,
            topdown=True,
            followlinks=False,
        ):
            directory_path = Path(directory)
            os.chown(directory_path, 0, 0)
            os.chmod(directory_path, 0o755)
    for relative, (_digest, git_mode) in entries.items():
        path = app / relative
        os.chown(path, 0, 0)
        os.chmod(path, 0o755 if git_mode == "100755" else 0o644)
    inspect_or_seal_virtualenv(app, seal=True)
    verify_remote_bundle(
        app,
        encoded_bundle=encoded_bundle,
        expected_sha256=expected_sha256,
        require_complete=True,
    )


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[1] not in {"precheck", "preseal", "seal", "full"}:
        raise ProductionBundleError(
            "usage: verify_production_bundle.py "
            "precheck|preseal|seal|full APP SHA256 BASE64"
        )
    mode, app, expected_sha256, encoded_bundle = argv[1:]
    if mode == "seal":
        seal_remote_runtime(
            Path(app),
            encoded_bundle=encoded_bundle,
            expected_sha256=expected_sha256,
        )
    else:
        verify_remote_bundle(
            Path(app),
            encoded_bundle=encoded_bundle,
            expected_sha256=expected_sha256,
            require_complete=mode == "full",
        )
        if mode == "preseal":
            inspect_or_seal_virtualenv(Path(app), seal=False)
    print(
        "remote_production_bundle_extra_file_gate=passed"
        if mode == "precheck"
        else (
            "remote_runtime_preseal=passed"
            if mode == "preseal"
            else (
                "remote_runtime_seal=passed"
                if mode == "seal"
                else "remote_production_bundle_bytes=verified"
            )
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (OSError, ProductionBundleError) as error:
        print(f"production bundle error: {error}", file=sys.stderr)
        raise SystemExit(1)
