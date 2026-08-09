from __future__ import annotations

"""Fail-closed repository-source contract for the T096 runtime."""

from pathlib import Path
from typing import Any, Mapping

from .runtime_import_closure import (
    ImportClosureError,
    collect_repository_import_closure,
    validate_repository_import_closure,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
T096_RUNTIME_ENTRYPOINT_MODULES = (
    "sitecustomize",
    "mining_qa.knowledge_service",
    "mining_qa.api",
    "mining_qa.agent",
    "mining_qa.v4_retrieval_store_t096",
    "mining_qa.v4_retrieval_store_t095",
    "mining_qa.v4_fixed20_core",
    "mining_qa.v4_retrieval_primitives",
    "mining_qa.document_structure",
    "mining_qa.structure_parsing",
)
T096_RUNTIME_SOURCE_ROOTS = ("src", "scripts")
T096_DYNAMIC_IMPORT_DECLARATIONS: Mapping[str, tuple[str, ...]] = {}
T096_FORBIDDEN_HISTORICAL_RUNTIME_PATHS = {
    "src/mining_qa/v4_retrieval_store_t090.py",
    "src/mining_qa/v4_retrieval_store_t092.py",
}


def assert_t096_runtime_source_boundary(closure: Mapping[str, Any]) -> None:
    raw_files = closure.get("files")
    if not isinstance(raw_files, Mapping):
        raise ImportClosureError("T096 production closure files are missing")
    if closure.get("file_count") != len(raw_files):
        raise ImportClosureError("T096 production closure file_count mismatch")
    files = set(raw_files)
    scripts = sorted(path for path in files if path.startswith("scripts/"))
    historical = sorted(files & T096_FORBIDDEN_HISTORICAL_RUNTIME_PATHS)
    if scripts or historical:
        raise ImportClosureError(
            "T096 production closure reached experimental sources"
            f"; scripts={scripts}; stores={historical}"
        )


def collect_t096_runtime_import_closure(
    repository_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    closure = collect_repository_import_closure(
        repository_root=repository_root,
        entrypoint_modules=T096_RUNTIME_ENTRYPOINT_MODULES,
        source_roots=T096_RUNTIME_SOURCE_ROOTS,
        dynamic_import_declarations=T096_DYNAMIC_IMPORT_DECLARATIONS,
    )
    assert_t096_runtime_source_boundary(closure)
    return closure


def validate_t096_runtime_import_closure(
    expected: Mapping[str, Any],
    repository_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    closure = validate_repository_import_closure(
        expected,
        repository_root=repository_root,
        entrypoint_modules=T096_RUNTIME_ENTRYPOINT_MODULES,
        source_roots=T096_RUNTIME_SOURCE_ROOTS,
        dynamic_import_declarations=T096_DYNAMIC_IMPORT_DECLARATIONS,
    )
    assert_t096_runtime_source_boundary(closure)
    return closure


__all__ = (
    "T096_RUNTIME_ENTRYPOINT_MODULES",
    "assert_t096_runtime_source_boundary",
    "collect_t096_runtime_import_closure",
    "validate_t096_runtime_import_closure",
)
