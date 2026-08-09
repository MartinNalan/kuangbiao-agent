#!/usr/bin/env python3
"""Build and verify a private, hash-pinned acceptance-test bundle.

The specification and the resulting bundle are intentionally kept outside
public Git.  Only files explicitly listed by the specification are copied.
Large knowledge/runtime assets are verified and recorded as dependencies, but
are never copied into the bundle.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Any, Iterable, Mapping
from uuid import uuid4


SPEC_SCHEMA = "geowiki.private-acceptance-spec.v1"
BUNDLE_SCHEMA = "geowiki.private-acceptance-bundle.v1"
DIRECTORY_MODE = 0o700
FILE_MODE = 0o600
SHA256_RE = re.compile(r"[0-9a-f]{64}")


class BundleError(RuntimeError):
    """Raised when a private acceptance bundle fails closed."""


class _DuplicateJsonKey(ValueError):
    pass


def _strict_json_loads(value: bytes) -> object:
    def reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        output: dict[str, object] = {}
        for key, item in pairs:
            if key in output:
                raise _DuplicateJsonKey(key)
            output[key] = item
        return output

    return json.loads(value.decode("utf-8"), object_pairs_hook=reject_duplicates)


def _stable_json(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _file_identity(path: Path) -> tuple[str, int]:
    """Hash one stable regular file without following its final symlink."""

    digest = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise BundleError("file identity could not be opened safely") from error
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise BundleError("file identity target is not a regular file")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    stable_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in stable_fields):
        raise BundleError("file identity changed while it was being read")
    try:
        current = path.lstat()
    except OSError as error:
        raise BundleError("file identity disappeared after it was read") from error
    if (
        not stat.S_ISREG(current.st_mode)
        or current.st_dev != after.st_dev
        or current.st_ino != after.st_ino
    ):
        raise BundleError("file identity path changed while it was being read")
    return digest.hexdigest(), after.st_size


def _sha256_file(path: Path) -> str:
    return _file_identity(path)[0]


def _require_sha256(value: object, *, label: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise BundleError(f"{label} must pin a lowercase SHA-256")
    return value


def _assert_safe_absolute_path(path: Path, *, label: str) -> None:
    """Reject lexical traversal and every existing symbolic-link component."""

    if not path.is_absolute() or ".." in path.parts:
        raise BundleError(f"{label} must be an absolute path without traversal")
    cursor = Path(path.anchor)
    if cursor.is_symlink():
        raise BundleError(f"{label} uses a symbolic-link filesystem root")
    path_parts = path.parts[1:]
    for index, part in enumerate(path_parts):
        cursor = cursor / part
        try:
            mode = cursor.lstat().st_mode
        except FileNotFoundError:
            return
        if stat.S_ISLNK(mode):
            raise BundleError(f"{label} traverses a symbolic link")
        if index < len(path_parts) - 1 and not stat.S_ISDIR(mode):
            raise BundleError(f"{label} has a non-directory parent")


def _ensure_private_directory(path: Path, *, label: str) -> None:
    """Create missing directories privately without chmodding existing parents."""

    _assert_safe_absolute_path(path, label=label)
    cursor = Path(path.anchor)
    for part in path.parts[1:]:
        cursor = cursor / part
        try:
            mode = cursor.lstat().st_mode
        except FileNotFoundError:
            os.mkdir(cursor, DIRECTORY_MODE)
            os.chmod(cursor, DIRECTORY_MODE)
            continue
        if stat.S_ISLNK(mode):
            raise BundleError(f"{label} traverses a symbolic link")
        if not stat.S_ISDIR(mode):
            raise BundleError(f"{label} has a non-directory parent")


def _atomic_write(path: Path, content: bytes) -> None:
    _assert_safe_absolute_path(path, label="atomic output")
    _ensure_private_directory(path.parent, label="atomic output parent")
    if path.exists() or path.is_symlink():
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise BundleError("atomic output target is not a safe regular file")
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}-{uuid4().hex}")
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        FILE_MODE,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, FILE_MODE)
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _private_mkdir(path: Path) -> None:
    _ensure_private_directory(path, label="private directory")
    os.chmod(path, DIRECTORY_MODE)


def _chmod_private_tree(root: Path) -> None:
    for current, directories, files in os.walk(root):
        current_path = Path(current)
        os.chmod(current_path, DIRECTORY_MODE)
        for directory in directories:
            child = current_path / directory
            if child.is_symlink():
                raise BundleError("bundle output contains a symbolic-link directory")
            os.chmod(child, DIRECTORY_MODE)
        for filename in files:
            child = current_path / filename
            if child.is_symlink():
                raise BundleError("bundle output contains a symbolic-link file")
            os.chmod(child, FILE_MODE)


def _relative_text(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BundleError(f"{label} must be a non-empty relative path")
    text = value.strip()
    if "\\" in text:
        raise BundleError(f"{label} contains a disallowed path separator")
    pure = PurePosixPath(text)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise BundleError(f"{label} must stay inside the repository")
    return pure.as_posix()


def _assert_no_symlink(path: Path, *, anchor: Path, label: str) -> None:
    try:
        relative = path.relative_to(anchor)
    except ValueError as error:
        raise BundleError(f"{label} escapes its approved root") from error
    cursor = anchor
    if cursor.is_symlink():
        raise BundleError(f"{label} uses a symbolic-link root")
    for part in relative.parts:
        cursor = cursor / part
        try:
            mode = cursor.lstat().st_mode
        except FileNotFoundError as error:
            raise BundleError(f"{label} does not exist") from error
        if stat.S_ISLNK(mode):
            raise BundleError(f"{label} traverses a symbolic link")


def _repo_file(repo_root: Path, value: object, *, label: str) -> tuple[str, Path]:
    relative = _relative_text(value, label=label)
    candidate = repo_root.joinpath(*PurePosixPath(relative).parts)
    _assert_no_symlink(candidate, anchor=repo_root, label=label)
    if not candidate.is_file():
        raise BundleError(f"{label} is not a regular file")
    return relative, candidate


def _repo_directory(
    repo_root: Path,
    value: object,
    *,
    label: str,
) -> tuple[str, Path]:
    relative = _relative_text(value, label=label)
    candidate = repo_root.joinpath(*PurePosixPath(relative).parts)
    _assert_no_symlink(candidate, anchor=repo_root, label=label)
    if not candidate.is_dir():
        raise BundleError(f"{label} is not a directory")
    return relative, candidate


def _external_file(
    value: object,
    *,
    allowed_roots: tuple[Path, ...],
    label: str,
) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise BundleError(f"{label} must be an absolute path")
    candidate = Path(value.strip())
    if not candidate.is_absolute():
        raise BundleError(f"{label} must be an absolute path")
    approved_root = next(
        (root for root in allowed_roots if candidate == root or root in candidate.parents),
        None,
    )
    if approved_root is None:
        raise BundleError(f"{label} is outside every approved external root")
    _assert_no_symlink(candidate, anchor=approved_root, label=label)
    if not candidate.is_file():
        raise BundleError(f"{label} is not a regular file")
    return candidate


def _git(repo_root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *arguments],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _validate_git_boundary(repo_root: Path, spec_path: Path, base_commit: str) -> None:
    try:
        relative = spec_path.relative_to(repo_root).as_posix()
    except ValueError as error:
        raise BundleError("private specification must be inside the repository") from error
    ignored = _git(repo_root, "check-ignore", "--quiet", "--", relative)
    if ignored.returncode != 0:
        raise BundleError("private specification is not covered by Git ignore rules")
    commit = _git(repo_root, "cat-file", "-e", f"{base_commit}^{{commit}}")
    if commit.returncode != 0:
        raise BundleError("base_git_commit is not available in the repository")


def _load_spec(repo_root: Path, spec_path: Path) -> tuple[dict[str, Any], str]:
    try:
        spec_value = (
            spec_path.relative_to(repo_root).as_posix()
            if spec_path.is_absolute()
            else spec_path.as_posix()
        )
    except ValueError as error:
        raise BundleError("private specification must be inside the repository") from error
    spec_relative, validated_path = _repo_file(
        repo_root,
        spec_value,
        label="spec",
    )
    del spec_relative
    try:
        raw_bytes = validated_path.read_bytes()
        payload = _strict_json_loads(raw_bytes)
    except (OSError, UnicodeError, json.JSONDecodeError, _DuplicateJsonKey) as error:
        raise BundleError("private specification is not valid UTF-8 JSON") from error
    if not isinstance(payload, dict) or payload.get("schema_version") != SPEC_SCHEMA:
        raise BundleError("private specification has an unsupported schema")
    base_commit = payload.get("base_git_commit")
    if not isinstance(base_commit, str) or len(base_commit) != 40:
        raise BundleError("base_git_commit must be a full commit SHA")
    _validate_git_boundary(repo_root, validated_path, base_commit)
    if _file_identity(validated_path) != (_sha256_bytes(raw_bytes), len(raw_bytes)):
        raise BundleError("private specification changed while it was being loaded")
    return payload, _sha256_bytes(raw_bytes)


def _validate_expected(
    *,
    path: Path,
    item: Mapping[str, Any],
    label: str,
) -> tuple[str, int]:
    actual_hash, actual_size = _file_identity(path)
    expected_hash = item.get("sha256") or item.get("expected_sha256")
    expected_hash = _require_sha256(expected_hash, label=f"{label} SHA-256")
    if expected_hash != actual_hash:
        raise BundleError(f"{label} SHA-256 does not match the private specification")
    expected_size = item.get("size")
    if expected_size is not None and (
        not isinstance(expected_size, int)
        or isinstance(expected_size, bool)
        or expected_size < 0
    ):
        raise BundleError(f"{label} has an invalid size")
    if expected_size is not None and expected_size != actual_size:
        raise BundleError(f"{label} size does not match the private specification")
    return actual_hash, actual_size


def _explicit_files(repo_root: Path, spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_files = spec.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise BundleError("private specification must list explicit files")
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_files):
        if not isinstance(raw, Mapping):
            raise BundleError(f"files[{index}] must be an object")
        relative, path = _repo_file(
            repo_root,
            raw.get("path"),
            label=f"files[{index}]",
        )
        if relative in seen:
            raise BundleError(f"files[{index}] duplicates another explicit file")
        seen.add(relative)
        category = raw.get("category")
        if not isinstance(category, str) or not category.strip():
            raise BundleError(f"files[{index}] category is required")
        sha256, size = _validate_expected(path=path, item=raw, label=f"files[{index}]")
        output.append(
            {
                "path": relative,
                "sha256": sha256,
                "size": size,
                "category": category.strip(),
            }
        )
    return sorted(output, key=lambda item: item["path"])


def _allowed_external_roots(spec: Mapping[str, Any]) -> tuple[Path, ...]:
    raw_roots = spec.get("allowed_external_roots") or []
    if not isinstance(raw_roots, list):
        raise BundleError("allowed_external_roots must be an array")
    roots: list[Path] = []
    for index, raw in enumerate(raw_roots):
        if not isinstance(raw, str) or not Path(raw).is_absolute():
            raise BundleError(f"allowed_external_roots[{index}] must be absolute")
        root = Path(raw)
        if (
            not root.is_dir()
            or root.is_symlink()
            or root.resolve(strict=True) != root
        ):
            raise BundleError(f"allowed_external_roots[{index}] is unavailable")
        roots.append(root)
    return tuple(roots)


def _normalize_dependency_path(
    repo_root: Path,
    raw_path: object,
    *,
    allowed_external_roots: tuple[Path, ...],
    label: str,
) -> tuple[str, str, Path]:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise BundleError(f"{label} path is required")
    candidate = Path(raw_path.strip())
    if candidate.is_absolute():
        try:
            relative = candidate.relative_to(repo_root).as_posix()
        except ValueError:
            external = _external_file(
                raw_path,
                allowed_roots=allowed_external_roots,
                label=label,
            )
            return "external", external.as_posix(), external
        relative, local = _repo_file(repo_root, relative, label=label)
        return "repository", relative, local
    relative, local = _repo_file(repo_root, raw_path, label=label)
    return "repository", relative, local


def _merge_dependency(
    inventory: dict[tuple[str, str], dict[str, Any]],
    *,
    scope: str,
    path_text: str,
    path: Path,
    expected_sha256: str,
    expected_size: int | None,
    category: str,
    declared_by: str,
) -> None:
    expected_sha256 = _require_sha256(expected_sha256, label="dependency SHA-256")
    actual_sha256, actual_size = _file_identity(path)
    if expected_sha256 != actual_sha256:
        raise BundleError("dependency SHA-256 does not match its declaring manifest")
    if expected_size is not None and expected_size != actual_size:
        raise BundleError("dependency size does not match its declaring manifest")
    key = (scope, path_text)
    current = inventory.get(key)
    if current is None:
        inventory[key] = {
            "scope": scope,
            "path": path_text,
            "sha256": actual_sha256,
            "size": actual_size,
            "category": category,
            "categories": [category],
            "declared_by": [declared_by],
        }
        return
    if current["sha256"] != actual_sha256 or current["size"] != actual_size:
        raise BundleError("the same dependency path has conflicting identities")
    if category not in current["categories"]:
        current["categories"].append(category)
        current["categories"].sort()
    if declared_by not in current["declared_by"]:
        current["declared_by"].append(declared_by)
        current["declared_by"].sort()


def _dependency_manifests(
    repo_root: Path,
    spec: Mapping[str, Any],
    *,
    inventory: dict[tuple[str, str], dict[str, Any]],
    allowed_external_roots: tuple[Path, ...],
) -> list[dict[str, Any]]:
    raw_manifests = spec.get("dependency_manifests") or []
    if not isinstance(raw_manifests, list):
        raise BundleError("dependency_manifests must be an array")
    summaries: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_manifests):
        if not isinstance(raw, Mapping):
            raise BundleError(f"dependency_manifests[{index}] must be an object")
        relative, path = _repo_file(
            repo_root,
            raw.get("path"),
            label=f"dependency_manifests[{index}]",
        )
        manifest_sha, manifest_size = _validate_expected(
            path=path,
            item=raw,
            label=f"dependency_manifests[{index}]",
        )
        kind = raw.get("kind")
        if kind not in {"runtime_manifest", "source_manifest"}:
            raise BundleError(f"dependency_manifests[{index}] kind is unsupported")
        try:
            payload = _strict_json_loads(path.read_bytes())
        except (OSError, UnicodeError, json.JSONDecodeError, _DuplicateJsonKey) as error:
            raise BundleError(f"dependency_manifests[{index}] is invalid") from error
        if not isinstance(payload, Mapping):
            raise BundleError(f"dependency_manifests[{index}] must contain an object")
        declared_by = str(raw["id"]).strip()
        _merge_dependency(
            inventory,
            scope="repository",
            path_text=relative,
            path=path,
            expected_sha256=manifest_sha,
            expected_size=manifest_size,
            category=str(raw.get("category") or kind),
            declared_by=declared_by,
        )
        if kind == "runtime_manifest":
            artifacts = payload.get("artifacts")
            if not isinstance(artifacts, Mapping):
                raise BundleError(f"dependency_manifests[{index}] has no artifacts")
            invalid_names = [
                name for name, value in artifacts.items() if not isinstance(value, Mapping)
            ]
            if invalid_names:
                raise BundleError(
                    f"dependency_manifests[{index}] contains a malformed artifact"
                )
            rows: Iterable[tuple[str, Mapping[str, Any]]] = (
                (str(name), value) for name, value in artifacts.items()
            )
        else:
            artifacts = payload.get("artifacts")
            if not isinstance(artifacts, list):
                raise BundleError(f"dependency_manifests[{index}] has no artifacts")
            if any(not isinstance(value, Mapping) for value in artifacts):
                raise BundleError(
                    f"dependency_manifests[{index}] contains a malformed artifact"
                )
            rows = (
                (f"{str(value.get('role') or 'artifact')}:{ordinal}", value)
                for ordinal, value in enumerate(artifacts)
            )
        if not artifacts:
            raise BundleError(f"dependency_manifests[{index}] has no artifacts")
        artifact_count = 0
        seen_artifact_names: set[str] = set()
        for artifact_name, artifact in rows:
            if not artifact_name.strip() or artifact_name in seen_artifact_names:
                raise BundleError(
                    f"dependency_manifests[{index}] has a duplicate artifact identity"
                )
            seen_artifact_names.add(artifact_name)
            expected_sha = _require_sha256(
                artifact.get("sha256"),
                label=f"dependency_manifests[{index}] artifact SHA-256",
            )
            scope, path_text, artifact_path = _normalize_dependency_path(
                repo_root,
                artifact.get("path"),
                allowed_external_roots=allowed_external_roots,
                label=f"dependency_manifests[{index}].artifact",
            )
            expected_bytes = artifact.get("bytes")
            if expected_bytes is not None and (
                not isinstance(expected_bytes, int)
                or isinstance(expected_bytes, bool)
                or expected_bytes < 0
            ):
                raise BundleError(f"dependency_manifests[{index}] has an invalid size")
            _merge_dependency(
                inventory,
                scope=scope,
                path_text=path_text,
                path=artifact_path,
                expected_sha256=expected_sha,
                expected_size=expected_bytes,
                category=f"{kind}_asset",
                declared_by=f"{declared_by}:{artifact_name}",
            )
            artifact_count += 1
        summaries.append(
            {
                "id": declared_by,
                "kind": kind,
                "path": relative,
                "sha256": manifest_sha,
                "size": manifest_size,
                "artifact_count": artifact_count,
            }
        )
    return sorted(summaries, key=lambda item: item["id"])


def _tree_sha(rows: Iterable[Mapping[str, Any]]) -> str:
    content = "".join(
        f"{row['sha256']}  {row['relative_path']}\n"
        for row in sorted(rows, key=lambda item: str(item["relative_path"]))
    ).encode("utf-8")
    return _sha256_bytes(content)


def _directory_dependencies(
    repo_root: Path,
    spec: Mapping[str, Any],
    *,
    inventory: dict[tuple[str, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    raw_directories = spec.get("dependency_directories") or []
    if not isinstance(raw_directories, list):
        raise BundleError("dependency_directories must be an array")
    summaries: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_directories):
        if not isinstance(raw, Mapping):
            raise BundleError(f"dependency_directories[{index}] must be an object")
        relative_root, directory = _repo_directory(
            repo_root,
            raw.get("path"),
            label=f"dependency_directories[{index}]",
        )
        category = str(raw.get("category") or "private_dependency")
        declared_by = str(raw["id"]).strip()
        rows: list[dict[str, Any]] = []
        for path in sorted(directory.rglob("*"), key=lambda value: value.as_posix()):
            if path.is_symlink():
                raise BundleError(f"dependency_directories[{index}] contains a symlink")
            if path.is_dir():
                continue
            if not path.is_file():
                raise BundleError(f"dependency_directories[{index}] has a special file")
            child_relative = path.relative_to(directory).as_posix()
            repo_relative = path.relative_to(repo_root).as_posix()
            sha256, size = _file_identity(path)
            rows.append(
                {
                    "relative_path": child_relative,
                    "sha256": sha256,
                    "size": size,
                }
            )
            _merge_dependency(
                inventory,
                scope="repository",
                path_text=repo_relative,
                path=path,
                expected_sha256=sha256,
                expected_size=size,
                category=category,
                declared_by=declared_by,
            )
        tree_sha = _tree_sha(rows)
        expected_tree_sha = _require_sha256(
            raw.get("tree_sha256"),
            label=f"dependency_directories[{index}] tree SHA-256",
        )
        if expected_tree_sha != tree_sha:
            raise BundleError(f"dependency_directories[{index}] tree hash changed")
        summaries.append(
            {
                "id": declared_by,
                "path": relative_root,
                "file_count": len(rows),
                "tree_sha256": tree_sha,
            }
        )
    return sorted(summaries, key=lambda item: item["id"])


def _direct_dependencies(
    repo_root: Path,
    spec: Mapping[str, Any],
    *,
    inventory: dict[tuple[str, str], dict[str, Any]],
) -> None:
    raw_dependencies = spec.get("dependencies") or []
    if not isinstance(raw_dependencies, list):
        raise BundleError("dependencies must be an array")
    for index, raw in enumerate(raw_dependencies):
        if not isinstance(raw, Mapping):
            raise BundleError(f"dependencies[{index}] must be an object")
        relative, path = _repo_file(
            repo_root,
            raw.get("path"),
            label=f"dependencies[{index}]",
        )
        expected_sha = _require_sha256(
            raw.get("sha256"),
            label=f"dependencies[{index}] SHA-256",
        )
        expected_size = raw.get("size")
        if expected_size is not None and (
            not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 0
        ):
            raise BundleError(f"dependencies[{index}] has an invalid size")
        _merge_dependency(
            inventory,
            scope="repository",
            path_text=relative,
            path=path,
            expected_sha256=expected_sha,
            expected_size=expected_size,
            category=str(raw.get("category") or "private_dependency"),
            declared_by=str(raw["id"]).strip(),
        )


def _dependency_inventory(
    repo_root: Path,
    spec: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    declaration_ids: set[str] = set()
    for section in ("dependency_manifests", "dependency_directories", "dependencies"):
        raw_rows = spec.get(section) or []
        if not isinstance(raw_rows, list):
            raise BundleError(f"{section} must be an array")
        for index, raw in enumerate(raw_rows):
            if not isinstance(raw, Mapping):
                raise BundleError(f"{section}[{index}] must be an object")
            raw_id = raw.get("id")
            declaration_id = raw_id.strip() if isinstance(raw_id, str) else ""
            if not declaration_id or declaration_id in declaration_ids:
                raise BundleError(f"{section}[{index}] has an invalid or duplicate id")
            declaration_ids.add(declaration_id)
    inventory: dict[tuple[str, str], dict[str, Any]] = {}
    external_roots = _allowed_external_roots(spec)
    manifest_summaries = _dependency_manifests(
        repo_root,
        spec,
        inventory=inventory,
        allowed_external_roots=external_roots,
    )
    directory_summaries = _directory_dependencies(
        repo_root,
        spec,
        inventory=inventory,
    )
    _direct_dependencies(repo_root, spec, inventory=inventory)
    rows = sorted(inventory.values(), key=lambda item: (item["scope"], item["path"]))
    return rows, manifest_summaries, directory_summaries


def _runtime_identity(
    spec: Mapping[str, Any],
    dependencies: list[dict[str, Any]],
) -> dict[str, Any]:
    identity = spec.get("runtime_identity")
    if not isinstance(identity, Mapping):
        raise BundleError("runtime_identity is required")
    required = {
        "runtime_id",
        "runtime_manifest_sha256",
        "corpus_sha256",
        "runtime_import_closure_sha256",
    }
    if any(not str(identity.get(key) or "").strip() for key in required):
        raise BundleError("runtime_identity is incomplete")
    manifest_sha = _require_sha256(
        identity["runtime_manifest_sha256"],
        label="runtime manifest SHA-256",
    )
    corpus_sha = _require_sha256(
        identity["corpus_sha256"],
        label="runtime corpus SHA-256",
    )
    _require_sha256(
        identity["runtime_import_closure_sha256"],
        label="runtime import-closure SHA-256",
    )
    dependency_hashes = {row["sha256"] for row in dependencies}
    if manifest_sha not in dependency_hashes or corpus_sha not in dependency_hashes:
        raise BundleError("runtime identity is not backed by dependency inventory")
    return dict(identity)


def _governance(spec: Mapping[str, Any]) -> dict[str, Any]:
    owner = spec.get("owner")
    custodian = spec.get("custodian")
    retention = spec.get("retention")
    if not isinstance(owner, str) or not owner.strip():
        raise BundleError("owner is required")
    if not isinstance(custodian, str) or not custodian.strip():
        raise BundleError("custodian is required")
    if not isinstance(retention, Mapping) or not retention:
        raise BundleError("retention policy is required")
    return {
        "owner": owner.strip(),
        "custodian": custodian.strip(),
        "retention": dict(retention),
    }


def _commands(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    commands = spec.get("commands")
    if not isinstance(commands, list) or not commands:
        raise BundleError("fixed commands are required")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(commands):
        if not isinstance(item, Mapping):
            raise BundleError(f"commands[{index}] must be an object")
        command_id = item.get("id")
        command = item.get("command")
        normalized_id = command_id.strip() if isinstance(command_id, str) else ""
        if not normalized_id or normalized_id in seen:
            raise BundleError(f"commands[{index}] has an invalid id")
        if not isinstance(command, str) or not command.strip():
            raise BundleError(f"commands[{index}] command is required")
        expected_tests = item.get("expected_tests")
        expected_runs = item.get("expected_runs")
        expected_count = expected_tests if expected_tests is not None else expected_runs
        if (
            not isinstance(expected_count, int)
            or isinstance(expected_count, bool)
            or expected_count <= 0
        ):
            raise BundleError(f"commands[{index}] must pin a positive expected count")
        seen.add(normalized_id)
        normalized_item = dict(item)
        normalized_item["id"] = normalized_id
        normalized_item["command"] = command.strip()
        normalized.append(normalized_item)
    return normalized


def _bundle_manifest(
    *,
    spec: Mapping[str, Any],
    spec_sha256: str,
    explicit_files: list[dict[str, Any]],
    dependencies: list[dict[str, Any]],
    dependency_manifests: list[dict[str, Any]],
    dependency_directories: list[dict[str, Any]],
) -> dict[str, Any]:
    base_commit = str(spec["base_git_commit"])
    bundle_id = spec.get("bundle_id")
    if not isinstance(bundle_id, str) or not bundle_id.strip():
        raise BundleError("bundle_id is required")
    core = {
        "schema_version": BUNDLE_SCHEMA,
        "bundle_id": bundle_id.strip(),
        "spec_sha256": spec_sha256,
        "base_git_commit": base_commit,
        "runtime_identity": _runtime_identity(spec, dependencies),
        "commands": _commands(spec),
        "governance": _governance(spec),
        "files": explicit_files,
        "dependencies": dependencies,
        "dependency_manifests": dependency_manifests,
        "dependency_directories": dependency_directories,
        "approved_external_roots": list(spec.get("allowed_external_roots") or []),
        "dependency_risks": list(spec.get("dependency_risks") or []),
        "permissions": {"directories": "0700", "files": "0600"},
    }
    core["bundle_sha256"] = _sha256_bytes(_stable_json(core))
    return core


def _install_directory(staging: Path, output: Path, *, replace: bool) -> None:
    _ensure_private_directory(output.parent, label="bundle output parent")
    if not output.exists():
        os.replace(staging, output)
        _fsync_directory(output.parent)
        return
    del replace
    raise BundleError(
        "private acceptance bundles are immutable; choose a new revision directory"
    )


def _validate_output_boundary(repo_root: Path, output: Path) -> None:
    """Require in-repository private output to remain covered by Git ignore."""

    _assert_safe_absolute_path(output, label="output bundle")
    try:
        relative = output.relative_to(repo_root).as_posix()
    except ValueError:
        return
    if relative == ".git" or relative.startswith(".git/"):
        raise BundleError("output bundle cannot be placed inside Git metadata")
    ignored = _git(repo_root, "check-ignore", "--quiet", "--", relative)
    if ignored.returncode != 0:
        raise BundleError("in-repository output is not covered by Git ignore rules")


def _validate_output_overlap(
    *,
    output: Path,
    spec_path: Path,
    explicit_files: list[dict[str, Any]],
    dependencies: list[dict[str, Any]],
    dependency_manifests: list[dict[str, Any]],
    dependency_directories: list[dict[str, Any]],
    repo_root: Path,
) -> None:
    """Never replace, or build inside, an input/dependency tree."""

    repository_files = [spec_path]
    repository_files.extend(repo_root / row["path"] for row in explicit_files)
    repository_files.extend(
        repo_root / row["path"]
        for row in dependencies
        if row.get("scope") == "repository"
    )
    repository_files.extend(repo_root / row["path"] for row in dependency_manifests)
    for protected in repository_files:
        if output == protected or output in protected.parents:
            raise BundleError("bundle output would replace a required input")
    for row in dependency_directories:
        protected_directory = repo_root / row["path"]
        if (
            output == protected_directory
            or output in protected_directory.parents
            or protected_directory in output.parents
        ):
            raise BundleError("bundle output overlaps a dependency directory")


def build_bundle(
    *,
    repo_root: Path,
    spec_path: Path,
    output: Path,
    replace: bool = False,
) -> dict[str, Any]:
    if repo_root.is_symlink():
        raise BundleError("repository root must not be a symbolic link")
    repo_root = repo_root.resolve(strict=True)
    spec_path = spec_path if spec_path.is_absolute() else repo_root / spec_path
    spec, spec_sha256 = _load_spec(repo_root, spec_path)
    explicit_files = _explicit_files(repo_root, spec)
    dependencies, manifest_summaries, directory_summaries = _dependency_inventory(
        repo_root,
        spec,
    )
    manifest = _bundle_manifest(
        spec=spec,
        spec_sha256=spec_sha256,
        explicit_files=explicit_files,
        dependencies=dependencies,
        dependency_manifests=manifest_summaries,
        dependency_directories=directory_summaries,
    )
    output = output if output.is_absolute() else repo_root / output
    _validate_output_boundary(repo_root, output)
    _validate_output_overlap(
        output=output,
        spec_path=spec_path,
        explicit_files=explicit_files,
        dependencies=dependencies,
        dependency_manifests=manifest_summaries,
        dependency_directories=directory_summaries,
        repo_root=repo_root,
    )
    output_parent = output.parent
    _ensure_private_directory(output_parent, label="bundle output parent")
    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{output.name}.staging-",
            dir=output_parent,
        )
    )
    try:
        os.chmod(staging, DIRECTORY_MODE)
        payload_root = staging / "payload"
        _private_mkdir(payload_root)
        for item in explicit_files:
            source = repo_root.joinpath(*PurePosixPath(item["path"]).parts)
            destination = payload_root.joinpath(*PurePosixPath(item["path"]).parts)
            _private_mkdir(destination.parent)
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                source_descriptor = os.open(source, flags)
            except OSError as error:
                raise BundleError("payload source could not be opened safely") from error
            with os.fdopen(source_descriptor, "rb") as input_stream, destination.open(
                "xb"
            ) as output_stream:
                source_before = os.fstat(input_stream.fileno())
                if not stat.S_ISREG(source_before.st_mode):
                    raise BundleError("payload source is not a regular file")
                shutil.copyfileobj(input_stream, output_stream, length=1024 * 1024)
                output_stream.flush()
                os.fsync(output_stream.fileno())
                source_after = os.fstat(input_stream.fileno())
            if any(
                getattr(source_before, field) != getattr(source_after, field)
                for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            ):
                raise BundleError("payload source changed while it was copied")
            os.chmod(destination, FILE_MODE)
            if _sha256_file(destination) != item["sha256"]:
                raise BundleError("copied payload failed its SHA-256 check")
        _atomic_write(staging / "manifest.json", _stable_json(manifest))
        _chmod_private_tree(staging)
        verify_bundle(
            bundle=staging,
            source_root=repo_root,
            verify_dependencies=False,
            expected_bundle_sha256=manifest["bundle_sha256"],
        )
        _install_directory(staging, output, replace=replace)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {
        "status": "built",
        "bundle_sha256": manifest["bundle_sha256"],
        "file_count": len(explicit_files),
        "dependency_count": len(dependencies),
    }


def _check_private_modes(bundle: Path) -> None:
    for current, directories, files in os.walk(bundle):
        current_path = Path(current)
        if current_path.is_symlink():
            raise BundleError("bundle contains a symbolic-link directory")
        if stat.S_IMODE(current_path.stat().st_mode) != DIRECTORY_MODE:
            raise BundleError("bundle directory permission is not 0700")
        for directory in directories:
            child = current_path / directory
            mode = child.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise BundleError("bundle contains a symbolic-link directory")
            if not stat.S_ISDIR(mode):
                raise BundleError("bundle contains a special directory entry")
        for filename in files:
            child = current_path / filename
            mode = child.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise BundleError("bundle contains a symbolic-link file")
            if not stat.S_ISREG(mode):
                raise BundleError("bundle contains a special file entry")
            if stat.S_IMODE(child.stat().st_mode) != FILE_MODE:
                raise BundleError("bundle file permission is not 0600")


def _verify_dependency_rows(
    rows: object,
    *,
    source_root: Path,
    approved_external_roots: object,
) -> None:
    if not isinstance(rows, list):
        raise BundleError("bundle dependency inventory is invalid")
    if not isinstance(approved_external_roots, list):
        raise BundleError("bundle external-root inventory is invalid")
    external_roots: list[Path] = []
    for index, value in enumerate(approved_external_roots):
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise BundleError(f"approved_external_roots[{index}] is invalid")
        root = Path(value)
        if not root.is_dir() or root.is_symlink() or root.resolve(strict=True) != root:
            raise BundleError(f"approved_external_roots[{index}] is unavailable")
        external_roots.append(root)
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise BundleError(f"dependencies[{index}] is invalid")
        scope = row.get("scope")
        if scope == "repository":
            _, path = _repo_file(
                source_root,
                row.get("path"),
                label=f"dependencies[{index}]",
            )
        elif scope == "external":
            path = _external_file(
                row.get("path"),
                allowed_roots=tuple(external_roots),
                label=f"dependencies[{index}]",
            )
        else:
            raise BundleError(f"dependencies[{index}] has an invalid scope")
        actual_sha256, actual_size = _file_identity(path)
        if actual_sha256 != row.get("sha256") or actual_size != row.get("size"):
            raise BundleError(f"dependencies[{index}] identity changed")


def verify_bundle(
    *,
    bundle: Path,
    source_root: Path,
    verify_dependencies: bool,
    expected_bundle_sha256: str,
) -> dict[str, Any]:
    expected_bundle_sha256 = _require_sha256(
        expected_bundle_sha256,
        label="expected bundle SHA-256",
    )
    bundle = bundle if bundle.is_absolute() else Path.cwd() / bundle
    source_root = source_root if source_root.is_absolute() else Path.cwd() / source_root
    _assert_safe_absolute_path(bundle, label="bundle")
    _assert_safe_absolute_path(source_root, label="source root")
    if bundle.is_symlink():
        raise BundleError("bundle must not be a symbolic link")
    if source_root.is_symlink():
        raise BundleError("source root must not be a symbolic link")
    bundle = bundle.resolve(strict=True)
    source_root = source_root.resolve(strict=True)
    if bundle.is_symlink() or not bundle.is_dir():
        raise BundleError("bundle must be a regular directory")
    _check_private_modes(bundle)
    manifest_path = bundle / "manifest.json"
    payload_root = bundle / "payload"
    if not manifest_path.is_file() or not payload_root.is_dir():
        raise BundleError("bundle layout is incomplete")
    try:
        manifest = _strict_json_loads(manifest_path.read_bytes())
    except (OSError, UnicodeError, json.JSONDecodeError, _DuplicateJsonKey) as error:
        raise BundleError("bundle manifest is invalid") from error
    if not isinstance(manifest, dict) or manifest.get("schema_version") != BUNDLE_SCHEMA:
        raise BundleError("bundle manifest has an unsupported schema")
    recorded_sha = manifest.get("bundle_sha256")
    if recorded_sha != expected_bundle_sha256:
        raise BundleError("bundle identity does not match the external SHA-256 anchor")
    core = dict(manifest)
    core.pop("bundle_sha256", None)
    if recorded_sha != _sha256_bytes(_stable_json(core)):
        raise BundleError("bundle manifest SHA-256 is invalid")
    raw_files = manifest.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise BundleError("bundle manifest has no file inventory")
    expected_paths: set[str] = set()
    for index, item in enumerate(raw_files):
        if not isinstance(item, Mapping):
            raise BundleError(f"files[{index}] is invalid")
        relative = _relative_text(item.get("path"), label=f"files[{index}]")
        if relative in expected_paths:
            raise BundleError(f"files[{index}] is duplicated")
        expected_paths.add(relative)
        path = payload_root.joinpath(*PurePosixPath(relative).parts)
        _assert_no_symlink(path, anchor=payload_root, label=f"files[{index}]")
        if not path.is_file():
            raise BundleError(f"files[{index}] payload is missing")
        actual_sha256, actual_size = _file_identity(path)
        if actual_sha256 != item.get("sha256") or actual_size != item.get("size"):
            raise BundleError(f"files[{index}] payload identity changed")
    actual_paths = {
        path.relative_to(payload_root).as_posix()
        for path in payload_root.rglob("*")
        if path.is_file()
    }
    if actual_paths != expected_paths:
        raise BundleError("bundle payload contains missing or undeclared files")
    expected_directories: set[str] = set()
    for relative in expected_paths:
        parent = PurePosixPath(relative).parent
        while parent.as_posix() != ".":
            expected_directories.add(parent.as_posix())
            parent = parent.parent
    actual_directories = {
        path.relative_to(payload_root).as_posix()
        for path in payload_root.rglob("*")
        if path.is_dir()
    }
    if actual_directories != expected_directories:
        raise BundleError("bundle payload contains undeclared directories")
    if set(path.name for path in bundle.iterdir()) != {"manifest.json", "payload"}:
        raise BundleError("bundle root contains undeclared entries")
    if verify_dependencies:
        _verify_dependency_rows(
            manifest.get("dependencies"),
            source_root=source_root,
            approved_external_roots=manifest.get("approved_external_roots"),
        )
    return {
        "status": "verified",
        "bundle_sha256": recorded_sha,
        "file_count": len(raw_files),
        "dependency_count": len(manifest.get("dependencies") or []),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    build = subparsers.add_parser("build", help="Build one private bundle.")
    build.add_argument("--spec", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--source-root", type=Path, default=Path.cwd())
    build.add_argument(
        "--replace",
        action="store_true",
        help="retained for compatibility; immutable bundles still reject replacement",
    )
    verify = subparsers.add_parser("verify", help="Verify one private bundle.")
    verify.add_argument("--bundle", type=Path, required=True)
    verify.add_argument("--source-root", type=Path, default=Path.cwd())
    verify.add_argument("--verify-dependencies", action="store_true")
    verify.add_argument(
        "--expected-bundle-sha256",
        required=True,
        help="external release-record anchor; never copy this value from the bundle itself",
    )
    return parser


def main() -> int:
    arguments = _parser().parse_args()
    try:
        if arguments.action == "build":
            result = build_bundle(
                repo_root=arguments.source_root,
                spec_path=arguments.spec,
                output=arguments.output,
                replace=arguments.replace,
            )
        else:
            result = verify_bundle(
                bundle=arguments.bundle,
                source_root=arguments.source_root,
                verify_dependencies=arguments.verify_dependencies,
                expected_bundle_sha256=arguments.expected_bundle_sha256,
            )
    except BundleError as error:
        print(json.dumps({"status": "failed", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
