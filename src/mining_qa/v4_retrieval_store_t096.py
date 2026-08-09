from __future__ import annotations

"""Immutable T096 runtime for the post-T095 negative-boundary repairs."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .technical_sufficiency_decision_t092 import ALGORITHM_SNAPSHOT_ID
from .v4_retrieval_store_clean import (
    PROJECT_ROOT,
    RUNTIME_MANIFEST_SCHEMA_VERSION,
    resolve_artifact,
    sha256_file,
)
from .v4_retrieval_store_t095 import T095V4KnowledgeStore
from .v4_runtime_t096_contract import validate_t096_runtime_import_closure


RUNTIME_ID = "v4-hybrid-fixed20-structure-t096-v1"
DEFAULT_RUNTIME_MANIFEST = (
    PROJECT_ROOT
    / "data"
    / "knowledge_base_v4"
    / "runtime_private"
    / "hybrid_fixed20_t096_v1"
    / "runtime_manifest.json"
)
REQUIRED_RUNTIME_SOURCE_PATHS = (
    "src/mining_qa/v4_retrieval_store_t096.py",
    "src/mining_qa/v4_runtime_t096_contract.py",
    "src/mining_qa/v4_retrieval_store_t095.py",
    "src/mining_qa/v4_retrieval_store_t094.py",
    "src/mining_qa/v4_retrieval_store_clean.py",
    "src/mining_qa/v4_fixed20_core.py",
    "src/mining_qa/v4_retrieval_primitives.py",
    "src/mining_qa/evidence_contract.py",
    "src/mining_qa/private_reference_registry.py",
    "src/mining_qa/document_structure.py",
    "src/mining_qa/structure_parsing.py",
)


class T096V4KnowledgeStore(T095V4KnowledgeStore):
    """T095 governed assets under a fresh, code-bound runtime identity."""

    runtime_id = RUNTIME_ID
    runtime_label = "T096"

    def __init__(
        self,
        manifest_path: Path = DEFAULT_RUNTIME_MANIFEST,
        *,
        query_embedder: Any | None = None,
        legacy_admin_store: Any | None = None,
        validate_hashes: bool = True,
    ) -> None:
        super().__init__(
            manifest_path,
            query_embedder=query_embedder,
            legacy_admin_store=legacy_admin_store,
            validate_hashes=validate_hashes,
        )

    def _validate_manifest(self, *, validate_hashes: bool) -> None:
        if (
            self.manifest.get("schema_version") != RUNTIME_MANIFEST_SCHEMA_VERSION
            or self.manifest.get("status") != "local_shadow_ready"
            or self.manifest.get("runtime_id") != self.runtime_id
            or self.manifest.get("algorithm_snapshot_id") != ALGORITHM_SNAPSHOT_ID
        ):
            raise RuntimeError("T096 runtime manifest identity changed")
        authorization = self.manifest.get("authorization") or {}
        if (
            authorization.get("cloud_activation_authorized")
            or authorization.get("deployment_authorized")
            or authorization.get("service_restart_authorized")
            or authorization.get("knowledge_graph_build_authorized")
            or authorization.get("cloud_sync_required")
            or not authorization.get("production_runtime_unchanged")
        ):
            raise RuntimeError("T096 runtime authorization boundary changed")
        artifacts = self.manifest.get("artifacts") or {}
        required_artifacts = {
            "corpus",
            "retrieval_units",
            "fts",
            "document_manifest",
            "document_vectors",
            "row_mapping",
            "concept_families",
            "document_structure",
            "structure_manifest",
            "private_reference_registry",
        }
        if not required_artifacts.issubset(artifacts):
            raise RuntimeError("T096 runtime artifact set is incomplete")
        if not validate_hashes:
            return
        for name, item in artifacts.items():
            if sha256_file(resolve_artifact(item)) != item.get("sha256"):
                raise RuntimeError(f"T096 runtime artifact changed: {name}")
        closure = (self.manifest.get("runtime_sources") or {}).get(
            "python_import_closure"
        )
        if not isinstance(closure, Mapping):
            raise RuntimeError("T096 Python import closure is missing")
        validate_t096_runtime_import_closure(closure)
        closure_paths = set((closure.get("files") or {}).keys())
        missing = sorted(set(REQUIRED_RUNTIME_SOURCE_PATHS) - closure_paths)
        if missing:
            raise RuntimeError(f"T096 runtime source is incomplete: {missing}")


__all__ = ("DEFAULT_RUNTIME_MANIFEST", "RUNTIME_ID", "T096V4KnowledgeStore")
