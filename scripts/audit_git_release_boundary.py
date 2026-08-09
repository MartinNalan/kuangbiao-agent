#!/usr/bin/env python3
"""Inventory a Git release boundary without inspecting private file content.

Classification rules live in a Git-ignored private specification.  The tool
uses Git status/ls-files for state discovery and file metadata only for size
and SHA-256.  Ignored directories are recorded as directory entries and are
never recursively opened.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from typing import Any, Mapping
from uuid import uuid4


SPEC_SCHEMA = "geowiki.git-release-boundary-spec.v1"
INVENTORY_SCHEMA = "geowiki.git-release-boundary-inventory.v1"
DIRECTORY_MODE = 0o700
FILE_MODE = 0o600
SHA256_RE = re.compile(r"[0-9a-f]{64}")


class BoundaryError(RuntimeError):
    """Raised when release-boundary discovery cannot remain deterministic."""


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
    digest = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise BoundaryError("file identity could not be opened safely") from error
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise BoundaryError("file identity target is not a regular file")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    stable_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in stable_fields):
        raise BoundaryError("file identity changed while it was being read")
    try:
        current = path.lstat()
    except OSError as error:
        raise BoundaryError("file identity disappeared after it was read") from error
    if (
        not stat.S_ISREG(current.st_mode)
        or current.st_dev != after.st_dev
        or current.st_ino != after.st_ino
    ):
        raise BoundaryError("file identity path changed while it was being read")
    return digest.hexdigest(), after.st_size


def _sha256_file(path: Path) -> str:
    return _file_identity(path)[0]


def _require_sha256(value: object, *, label: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise BoundaryError(f"{label} must be a lowercase SHA-256")
    return value


def _assert_safe_absolute_path(path: Path, *, label: str) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise BoundaryError(f"{label} must be an absolute path without traversal")
    cursor = Path(path.anchor)
    if cursor.is_symlink():
        raise BoundaryError(f"{label} uses a symbolic-link filesystem root")
    path_parts = path.parts[1:]
    for index, part in enumerate(path_parts):
        cursor = cursor / part
        try:
            mode = cursor.lstat().st_mode
        except FileNotFoundError:
            return
        if stat.S_ISLNK(mode):
            raise BoundaryError(f"{label} traverses a symbolic link")
        if index < len(path_parts) - 1 and not stat.S_ISDIR(mode):
            raise BoundaryError(f"{label} has a non-directory parent")


def _ensure_private_directory(path: Path, *, label: str) -> None:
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
            raise BoundaryError(f"{label} traverses a symbolic link")
        if not stat.S_ISDIR(mode):
            raise BoundaryError(f"{label} has a non-directory parent")


def _git_bytes(repo_root: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo_root), *arguments],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        raise BoundaryError("Git boundary discovery command failed")
    return result.stdout


def _git_text(repo_root: Path, *arguments: str) -> str:
    return _git_bytes(repo_root, *arguments).decode("utf-8", errors="strict")


def _nul_paths(payload: bytes) -> list[str]:
    return [
        value.decode("utf-8", errors="strict")
        for value in payload.split(b"\0")
        if value
    ]


def _relative_path(value: object, *, label: str, directory: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BoundaryError(f"{label} must be a non-empty relative path")
    text = value.strip().replace("\\", "/")
    trailing = text.endswith("/")
    pure = PurePosixPath(text.rstrip("/"))
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise BoundaryError(f"{label} escapes the repository")
    normalized = pure.as_posix()
    if directory or trailing:
        normalized += "/"
    return normalized


def _assert_no_symlink(path: Path, *, anchor: Path, label: str) -> None:
    try:
        relative = path.relative_to(anchor)
    except ValueError as error:
        raise BoundaryError(f"{label} escapes its approved root") from error
    cursor = anchor
    for part in relative.parts:
        cursor = cursor / part
        try:
            mode = cursor.lstat().st_mode
        except FileNotFoundError as error:
            raise BoundaryError(f"{label} does not exist") from error
        if stat.S_ISLNK(mode):
            raise BoundaryError(f"{label} traverses a symbolic link")


def _atomic_write(path: Path, content: bytes) -> None:
    _assert_safe_absolute_path(path, label="atomic output")
    _ensure_private_directory(path.parent, label="atomic output parent")
    if path.exists() or path.is_symlink():
        raise BoundaryError("atomic inventory output must be a new file")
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
        try:
            os.link(temporary, path, follow_symlinks=False)
        except FileExistsError as error:
            raise BoundaryError(
                "release-boundary inventory appeared concurrently; use a new revision"
            ) from error
        temporary.unlink()
        try:
            directory_descriptor = os.open(path.parent, os.O_RDONLY)
        except OSError:
            directory_descriptor = None
        if directory_descriptor is not None:
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    finally:
        if temporary.exists():
            temporary.unlink()


def _load_json(path: Path, *, label: str) -> tuple[dict[str, Any], str]:
    if path.is_symlink() or not path.is_file():
        raise BoundaryError(f"{label} must be a regular file")
    try:
        raw_bytes = path.read_bytes()
        payload = _strict_json_loads(raw_bytes)
    except (OSError, UnicodeError, json.JSONDecodeError, _DuplicateJsonKey) as error:
        raise BoundaryError(f"{label} is not valid UTF-8 JSON") from error
    if not isinstance(payload, dict):
        raise BoundaryError(f"{label} must contain one object")
    if _file_identity(path) != (_sha256_bytes(raw_bytes), len(raw_bytes)):
        raise BoundaryError(f"{label} changed while it was being loaded")
    return payload, _sha256_bytes(raw_bytes)


def _validate_inventory_output_target(path: Path, *, inventory_id: object) -> None:
    """Create one immutable inventory revision without overwriting any file."""

    if path.suffix.lower() != ".json":
        raise BoundaryError("inventory output must use a .json filename")
    if not path.exists() and not path.is_symlink():
        return
    del inventory_id
    raise BoundaryError("release-boundary inventories are immutable; use a new revision")


def _validated_ignore_roots(
    repo_root: Path,
    spec: Mapping[str, Any],
) -> tuple[str, ...]:
    raw_entries = spec.get("ignored_policy")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise BoundaryError("ignored_policy must list explicit private roots")
    roots: set[str] = set()
    for index, raw in enumerate(raw_entries):
        if not isinstance(raw, Mapping):
            raise BoundaryError(f"ignored_policy[{index}] must be an object")
        root = _relative_path(
            raw.get("ignored_root") or raw.get("path"),
            label=f"ignored_policy[{index}].ignored_root",
            directory=str(raw.get("ignored_root") or raw.get("path")).endswith("/"),
        )
        if root in roots:
            continue
        discovered = _nul_paths(
            _git_bytes(
                repo_root,
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
                "--directory",
                "-z",
                "--",
                root,
            )
        )
        normalized_discovered = {value.rstrip("/") for value in discovered}
        if root.rstrip("/") not in normalized_discovered:
            raise BoundaryError(f"ignored_policy[{index}] root is not Git-ignored")
        root_path = repo_root.joinpath(*PurePosixPath(root.rstrip("/")).parts)
        _assert_no_symlink(root_path, anchor=repo_root, label=f"ignored_policy[{index}]")
        resolved_root = root_path.resolve(strict=True)
        if resolved_root.relative_to(repo_root).as_posix() != root.rstrip("/"):
            raise BoundaryError(f"ignored_policy[{index}] root is not canonical")
        roots.add(root)
    return tuple(sorted(roots))


def _path_under_root(path: str, root: str) -> bool:
    normalized_path = path.rstrip("/")
    normalized_root = root.rstrip("/")
    return normalized_path == normalized_root or normalized_path.startswith(
        normalized_root + "/"
    )


def _validate_private_location(
    repo_root: Path,
    path: Path,
    *,
    ignore_roots: tuple[str, ...],
    label: str,
) -> str:
    _assert_safe_absolute_path(path, label=label)
    resolved = path.resolve(strict=False)
    try:
        relative = resolved.relative_to(repo_root).as_posix()
    except ValueError as error:
        raise BoundaryError(f"{label} must be inside the repository") from error
    if not any(_path_under_root(relative, root) for root in ignore_roots):
        raise BoundaryError(f"{label} is outside declared Git-ignored roots")
    return relative


def _categories(spec: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    raw = spec.get("categories")
    if not isinstance(raw, Mapping) or not raw:
        raise BoundaryError("categories must be a non-empty object")
    output: dict[str, dict[str, str]] = {}
    for category, config in raw.items():
        if not isinstance(category, str) or not isinstance(config, Mapping):
            raise BoundaryError("category definitions are invalid")
        policy = config.get("preservation_policy")
        disposition = config.get("release_disposition")
        if not isinstance(policy, str) or not policy.strip():
            raise BoundaryError("every category requires preservation_policy")
        if not isinstance(disposition, str) or not disposition.strip():
            raise BoundaryError("every category requires release_disposition")
        output[category] = {
            "preservation_policy": policy.strip(),
            "release_disposition": disposition.strip(),
        }
    return output


def _rules(
    spec: Mapping[str, Any],
    categories: Mapping[str, Mapping[str, str]],
) -> list[dict[str, str]]:
    raw_rules = spec.get("rules")
    if not isinstance(raw_rules, list):
        raise BoundaryError("rules must be an array")
    output: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_rules):
        if not isinstance(raw, Mapping):
            raise BoundaryError(f"rules[{index}] must be an object")
        rule_id = raw.get("id")
        match = raw.get("match")
        pattern = raw.get("pattern")
        category = raw.get("category")
        normalized_id = rule_id.strip() if isinstance(rule_id, str) else ""
        if not normalized_id or normalized_id in seen:
            raise BoundaryError(f"rules[{index}] has an invalid id")
        if match not in {"exact", "prefix", "glob"}:
            raise BoundaryError(f"rules[{index}] has an invalid match type")
        if not isinstance(pattern, str) or not pattern.strip():
            raise BoundaryError(f"rules[{index}] has no pattern")
        if category not in categories:
            raise BoundaryError(f"rules[{index}] refers to an unknown category")
        normalized_pattern = pattern.strip().replace("\\", "/")
        pattern_parts = PurePosixPath(normalized_pattern.rstrip("/")).parts
        if (
            PurePosixPath(normalized_pattern).is_absolute()
            or any(part in {"", ".", ".."} for part in pattern_parts)
        ):
            raise BoundaryError(f"rules[{index}] pattern escapes the repository")
        seen.add(normalized_id)
        output.append(
            {
                "id": normalized_id,
                "match": str(match),
                "pattern": normalized_pattern,
                "category": str(category),
            }
        )
    return output


def _matches(path: str, rule: Mapping[str, str]) -> bool:
    candidate = path.rstrip("/")
    pattern = rule["pattern"].rstrip("/")
    if rule["match"] == "exact":
        return candidate == pattern
    if rule["match"] == "prefix":
        return candidate == pattern or candidate.startswith(pattern + "/")
    return PurePosixPath(candidate).match(pattern)


def _rule_specificity(rule: Mapping[str, str]) -> tuple[int, int]:
    literal_length = len(re.sub(r"[?*\[\]]", "", rule["pattern"]))
    match_rank = {"glob": 0, "prefix": 1, "exact": 2}[rule["match"]]
    return literal_length, match_rank


def _classify(
    path: str,
    *,
    rules: list[dict[str, str]],
    categories: Mapping[str, Mapping[str, str]],
    default_category: str,
) -> tuple[str, str, str, str]:
    matching = [rule for rule in rules if _matches(path, rule)]
    matched: dict[str, str] | None = None
    if matching:
        best_score = max(_rule_specificity(rule) for rule in matching)
        best = [rule for rule in matching if _rule_specificity(rule) == best_score]
        if len({rule["category"] for rule in best}) > 1:
            raise BoundaryError("equally specific rules classify one path differently")
        matched = min(best, key=lambda rule: rule["id"])
    category = matched["category"] if matched else default_category
    if category not in categories:
        raise BoundaryError("default_category is unknown")
    config = categories[category]
    return (
        category,
        config["preservation_policy"],
        config["release_disposition"],
        matched["id"] if matched else "default",
    )


def _entry_metadata(repo_root: Path, path_text: str) -> dict[str, Any]:
    relative = _relative_path(
        path_text,
        label="discovered Git path",
        directory=path_text.endswith("/"),
    ).rstrip("/")
    path = repo_root.joinpath(*PurePosixPath(relative).parts)
    if not path.exists() and not path.is_symlink():
        return {"entry_type": "missing", "size": None, "sha256": None}
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return {
            "entry_type": "symlink",
            "size": path.lstat().st_size,
            "sha256": None,
        }
    if stat.S_ISDIR(mode):
        return {
            "entry_type": "directory",
            "size": path.stat().st_size,
            "sha256": None,
        }
    if stat.S_ISREG(mode):
        sha256, size = _file_identity(path)
        return {
            "entry_type": "file",
            "size": size,
            "sha256": sha256,
        }
    return {
        "entry_type": "special",
        "size": path.lstat().st_size,
        "sha256": None,
    }


def _index_entry_metadata(
    repo_root: Path,
    *,
    path: str,
    index_status: str,
) -> dict[str, Any]:
    empty = {
        "index_entry_type": None,
        "index_size": None,
        "index_sha256": None,
        "index_git_blob_id": None,
    }
    if index_status == " ":
        return empty
    if index_status == "D":
        return {**empty, "index_entry_type": "missing"}
    records = _nul_paths(
        _git_bytes(repo_root, "ls-files", "--stage", "-z", "--", path)
    )
    matching: list[tuple[str, str, str]] = []
    for record in records:
        try:
            metadata, recorded_path = record.split("\t", 1)
            mode, object_id, stage = metadata.split(" ", 2)
        except ValueError as error:
            raise BoundaryError("Git index returned an unsupported record") from error
        if recorded_path == path and stage == "0":
            matching.append((mode, object_id, recorded_path))
    if len(matching) != 1:
        raise BoundaryError("staged path has no unique stage-zero index entry")
    mode, object_id, _ = matching[0]
    entry_type = {
        "100644": "file",
        "100755": "file",
        "120000": "symlink",
        "160000": "gitlink",
    }.get(mode, "special")
    blob = _git_bytes(repo_root, "cat-file", "blob", object_id)
    return {
        "index_entry_type": entry_type,
        "index_size": len(blob),
        "index_sha256": _sha256_bytes(blob),
        "index_git_blob_id": object_id,
    }


def _tracked_changes(repo_root: Path) -> list[dict[str, Any]]:
    tracked = set(_nul_paths(_git_bytes(repo_root, "ls-files", "-z")))
    tokens = _nul_paths(
        _git_bytes(
            repo_root,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=no",
        )
    )
    output: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if len(token) < 4 or token[2] != " ":
            raise BoundaryError("Git status returned an unsupported record")
        xy = token[:2]
        if "U" in xy:
            raise BoundaryError("unmerged Git index entries are unsupported")
        path = token[3:]
        original_path: str | None = None
        if "R" in xy or "C" in xy:
            index += 1
            if index >= len(tokens):
                raise BoundaryError("Git rename record is incomplete")
            original_path = tokens[index]
        if path not in tracked and xy[0] not in {"D", "R"}:
            raise BoundaryError("Git status path is not present in ls-files")
        output.append(
            {
                "path": path,
                "git_state": "tracked_modified",
                "index_status": xy[0],
                "worktree_status": xy[1],
                "original_path": original_path,
                **_index_entry_metadata(
                    repo_root,
                    path=path,
                    index_status=xy[0],
                ),
            }
        )
        index += 1
    return output


def _untracked(repo_root: Path) -> list[dict[str, Any]]:
    paths = _nul_paths(
        _git_bytes(
            repo_root,
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
        )
    )
    return [{"path": path, "git_state": "untracked"} for path in paths]


def _ignored_policy_entries(
    repo_root: Path,
    spec: Mapping[str, Any],
    *,
    categories: Mapping[str, Mapping[str, str]],
    validated_roots: tuple[str, ...],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for index, raw in enumerate(spec.get("ignored_policy") or []):
        if not isinstance(raw, Mapping):
            raise BoundaryError(f"ignored_policy[{index}] is invalid")
        kind = raw.get("entry_type")
        path = _relative_path(
            raw.get("path"),
            label=f"ignored_policy[{index}].path",
            directory=kind == "directory",
        )
        root = _relative_path(
            raw.get("ignored_root") or raw.get("path"),
            label=f"ignored_policy[{index}].ignored_root",
            directory=str(raw.get("ignored_root") or raw.get("path")).endswith("/"),
        )
        if root not in validated_roots or not _path_under_root(path, root):
            raise BoundaryError(f"ignored_policy[{index}] is outside its ignored root")
        category = raw.get("category")
        if category not in categories:
            raise BoundaryError(f"ignored_policy[{index}] category is unknown")
        metadata = _entry_metadata(repo_root, path)
        if metadata["entry_type"] == "missing":
            raise BoundaryError(f"ignored_policy[{index}] path is unavailable")
        if kind and metadata["entry_type"] != kind:
            raise BoundaryError(f"ignored_policy[{index}] entry type changed")
        config = categories[str(category)]
        output.append(
            {
                "path": path,
                "git_state": "ignored_policy",
                "category": category,
                "preservation_policy": config["preservation_policy"],
                "release_disposition": config["release_disposition"],
                "classification_rule": f"ignored_policy[{index}]",
                **metadata,
            }
        )
    return output


def _inventory(
    *,
    repo_root: Path,
    spec: Mapping[str, Any],
    spec_sha256: str,
    validated_roots: tuple[str, ...],
) -> dict[str, Any]:
    categories = _categories(spec)
    rules = _rules(spec, categories)
    default_category = spec.get("default_category")
    if default_category not in categories:
        raise BoundaryError("default_category is unknown")
    rows: list[dict[str, Any]] = []
    for discovered in [*_tracked_changes(repo_root), *_untracked(repo_root)]:
        path = str(discovered["path"])
        category, policy, disposition, rule = _classify(
            path,
            rules=rules,
            categories=categories,
            default_category=str(default_category),
        )
        original_path = discovered.get("original_path")
        original_classification: dict[str, str | None] = {
            "original_category": None,
            "original_release_disposition": None,
            "original_classification_rule": None,
        }
        if isinstance(original_path, str):
            (
                original_category,
                _original_policy,
                original_disposition,
                original_rule,
            ) = _classify(
                original_path,
                rules=rules,
                categories=categories,
                default_category=str(default_category),
            )
            original_classification = {
                "original_category": original_category,
                "original_release_disposition": original_disposition,
                "original_classification_rule": original_rule,
            }
        rows.append(
            {
                **discovered,
                "category": category,
                "preservation_policy": policy,
                "release_disposition": disposition,
                "classification_rule": rule,
                **original_classification,
                **_entry_metadata(repo_root, path),
            }
        )
    rows.extend(
        _ignored_policy_entries(
            repo_root,
            spec,
            categories=categories,
            validated_roots=validated_roots,
        )
    )
    rows.sort(key=lambda row: (row["path"], row["git_state"]))
    unsafe_release_entries = [
        row
        for row in rows
        if row["release_disposition"] == "include_current_t096_release"
        and row["entry_type"] not in {"file", "missing"}
    ]
    if unsafe_release_entries:
        raise BoundaryError("a release candidate is not a regular file")
    unsafe_release_index_entries = [
        row
        for row in rows
        if row["release_disposition"] == "include_current_t096_release"
        and row.get("index_entry_type") not in {None, "file", "missing"}
    ]
    if unsafe_release_index_entries:
        raise BoundaryError("a staged release candidate is not a regular file")
    excluded_staged_entries = [
        row
        for row in rows
        if row.get("index_status") not in {None, " "}
        and row["release_disposition"] != "include_current_t096_release"
    ]
    if excluded_staged_entries:
        raise BoundaryError("the Git index contains a path excluded from this release")
    excluded_rename_sources = [
        row
        for row in rows
        if row.get("original_release_disposition") is not None
        and row["original_release_disposition"] != "include_current_t096_release"
    ]
    if excluded_rename_sources:
        raise BoundaryError("a staged rename or copy originates outside this release")
    state_counts = Counter(str(row["git_state"]) for row in rows)
    category_counts = Counter(str(row["category"]) for row in rows)
    dispositions = Counter(str(row["release_disposition"]) for row in rows)
    selective_paths = sorted(
        {
            str(row["path"]).rstrip("/")
            for row in rows
            if row["release_disposition"] == "include_current_t096_release"
            and (
                row["entry_type"] == "file"
                or (
                    row["entry_type"] == "missing"
                    and row["git_state"] == "tracked_modified"
                )
            )
        }
    )
    core: dict[str, Any] = {
        "schema_version": INVENTORY_SCHEMA,
        "inventory_id": spec.get("inventory_id"),
        "spec_sha256": spec_sha256,
        "current_commit": _git_text(repo_root, "rev-parse", "HEAD").strip(),
        "entries": rows,
        "selective_staging_paths": selective_paths,
        "summary": {
            "entry_count": len(rows),
            "by_git_state": dict(sorted(state_counts.items())),
            "by_category": dict(sorted(category_counts.items())),
            "by_release_disposition": dict(sorted(dispositions.items())),
            "selective_staging_path_count": len(selective_paths),
        },
        "tracked_production_cleanliness_rule": {
            "principle": (
                "Use git diff for tracked production scope; ordinary git status "
                "also reports allowed untracked private assets."
            ),
            "unstaged_command": (
                "git diff --quiet -- src scripts deploy web schemas "
                "requirements.txt pyproject.toml"
            ),
            "staged_command": (
                "git diff --cached --quiet -- src scripts deploy web schemas "
                "requirements.txt pyproject.toml"
            ),
        },
    }
    if not isinstance(core["inventory_id"], str) or not core["inventory_id"]:
        raise BoundaryError("inventory_id is required")
    core["inventory_sha256"] = _sha256_bytes(_stable_json(core))
    return core


def audit_boundary(
    *,
    repo_root: Path,
    spec_path: Path,
    output: Path,
) -> dict[str, Any]:
    if repo_root.is_symlink():
        raise BoundaryError("repository root must not be a symbolic link")
    repo_root = repo_root.resolve(strict=True)
    spec_path = spec_path if spec_path.is_absolute() else repo_root / spec_path
    _assert_safe_absolute_path(spec_path, label="private specification")
    try:
        spec_path.relative_to(repo_root)
    except ValueError as error:
        raise BoundaryError("private specification must be inside the repository") from error
    _assert_no_symlink(spec_path, anchor=repo_root, label="spec")
    spec, spec_sha256 = _load_json(spec_path, label="spec")
    if spec.get("schema_version") != SPEC_SCHEMA:
        raise BoundaryError("private specification has an unsupported schema")
    validated_roots = _validated_ignore_roots(repo_root, spec)
    spec_relative = _validate_private_location(
        repo_root,
        spec_path,
        ignore_roots=validated_roots,
        label="spec",
    )
    ignored_spec = _git_bytes(repo_root, "check-ignore", "--quiet", "--", spec_relative)
    del ignored_spec
    output = output if output.is_absolute() else repo_root / output
    _assert_safe_absolute_path(output, label="inventory output")
    if output.resolve(strict=False) == spec_path.resolve(strict=True):
        raise BoundaryError("inventory output must not overwrite its specification")
    try:
        output.relative_to(repo_root)
    except ValueError:
        pass
    else:
        output_relative = _validate_private_location(
            repo_root,
            output,
            ignore_roots=validated_roots,
            label="output",
        )
        _git_bytes(repo_root, "check-ignore", "--quiet", "--", output_relative)
    _validate_inventory_output_target(
        output,
        inventory_id=spec.get("inventory_id"),
    )
    inventory = _inventory(
        repo_root=repo_root,
        spec=spec,
        spec_sha256=spec_sha256,
        validated_roots=validated_roots,
    )
    _atomic_write(output, _stable_json(inventory))
    return {
        "status": "audited",
        "inventory_sha256": inventory["inventory_sha256"],
        "entry_count": inventory["summary"]["entry_count"],
        "selective_staging_path_count": inventory["summary"][
            "selective_staging_path_count"
        ],
    }


def verify_inventory(path: Path, *, expected_inventory_sha256: str) -> dict[str, Any]:
    expected_inventory_sha256 = _require_sha256(
        expected_inventory_sha256,
        label="expected inventory SHA-256",
    )
    path = path if path.is_absolute() else Path.cwd() / path
    _assert_safe_absolute_path(path, label="inventory")
    if path.is_symlink():
        raise BoundaryError("inventory must not be a symbolic link")
    payload, _ = _load_json(path, label="inventory")
    if payload.get("schema_version") != INVENTORY_SCHEMA:
        raise BoundaryError("inventory has an unsupported schema")
    recorded = payload.get("inventory_sha256")
    if recorded != expected_inventory_sha256:
        raise BoundaryError("inventory identity does not match the external SHA-256 anchor")
    core = dict(payload)
    core.pop("inventory_sha256", None)
    if recorded != _sha256_bytes(_stable_json(core)):
        raise BoundaryError("inventory SHA-256 is invalid")
    if stat.S_IMODE(path.stat().st_mode) != FILE_MODE:
        raise BoundaryError("inventory permission is not 0600")
    return {
        "status": "verified",
        "inventory_sha256": recorded,
        "entry_count": len(payload.get("entries") or []),
        "selective_staging_path_count": len(
            payload.get("selective_staging_paths") or []
        ),
    }


def mirror_inventory(
    *,
    source: Path,
    output: Path,
    expected_inventory_sha256: str,
) -> dict[str, Any]:
    source = source if source.is_absolute() else Path.cwd() / source
    output = output if output.is_absolute() else Path.cwd() / output
    _assert_safe_absolute_path(source, label="inventory mirror source")
    _assert_safe_absolute_path(output, label="inventory mirror output")
    verified = verify_inventory(
        source,
        expected_inventory_sha256=expected_inventory_sha256,
    )
    source_payload, _ = _load_json(source, label="inventory mirror source")
    _validate_inventory_output_target(
        output,
        inventory_id=source_payload.get("inventory_id"),
    )
    raw_bytes = source.read_bytes()
    if _file_identity(source) != (_sha256_bytes(raw_bytes), len(raw_bytes)):
        raise BoundaryError("inventory mirror source changed while it was copied")
    _atomic_write(output, raw_bytes)
    mirrored = verify_inventory(
        output,
        expected_inventory_sha256=expected_inventory_sha256,
    )
    if mirrored["inventory_sha256"] != verified["inventory_sha256"]:
        raise BoundaryError("mirrored inventory identity changed")
    return {
        "status": "mirrored",
        "inventory_sha256": verified["inventory_sha256"],
        "entry_count": verified["entry_count"],
        "selective_staging_path_count": verified["selective_staging_path_count"],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    audit = subparsers.add_parser("audit")
    audit.add_argument("--source-root", type=Path, default=Path.cwd())
    audit.add_argument("--spec", type=Path, required=True)
    audit.add_argument("--output", type=Path, required=True)
    verify = subparsers.add_parser("verify")
    verify.add_argument("--inventory", type=Path, required=True)
    verify.add_argument(
        "--expected-inventory-sha256",
        required=True,
        help="external release-record anchor; never copy this value from the inventory",
    )
    mirror = subparsers.add_parser("mirror")
    mirror.add_argument("--source", type=Path, required=True)
    mirror.add_argument("--output", type=Path, required=True)
    mirror.add_argument(
        "--expected-inventory-sha256",
        required=True,
        help="external release-record anchor for both source and mirror",
    )
    return parser


def main() -> int:
    arguments = _parser().parse_args()
    try:
        if arguments.action == "audit":
            result = audit_boundary(
                repo_root=arguments.source_root,
                spec_path=arguments.spec,
                output=arguments.output,
            )
        elif arguments.action == "verify":
            result = verify_inventory(
                arguments.inventory,
                expected_inventory_sha256=arguments.expected_inventory_sha256,
            )
        else:
            result = mirror_inventory(
                source=arguments.source,
                output=arguments.output,
                expected_inventory_sha256=arguments.expected_inventory_sha256,
            )
    except BoundaryError as error:
        print(json.dumps({"status": "failed", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
