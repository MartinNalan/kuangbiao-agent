#!/usr/bin/env python3
"""Build the immutable T096 code-bound runtime from accepted T095 assets.

The evidence-boundary repairs do not change corpus text, retrieval units, FTS
rows or Embedding inputs.  This builder therefore reuses those immutable
artifacts byte-for-byte, creates a new snapshot-bound private reference
registry, and binds the complete current Python import closure to a fresh
runtime identity.  It never edits T094 or T095 assets in place.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mining_qa.private_reference_registry import (  # noqa: E402
    REGISTRY_SCHEMA_VERSION,
    load_private_reference_registry,
)
from mining_qa.v4_retrieval_store_clean import (  # noqa: E402
    RUNTIME_MANIFEST_SCHEMA_VERSION,
    resolve_artifact,
)
from mining_qa.v4_retrieval_store_t096 import (  # noqa: E402
    RUNTIME_ID,
    T096V4KnowledgeStore,
)
from mining_qa.v4_runtime_t096_contract import (  # noqa: E402
    collect_t096_runtime_import_closure,
)


TASK_ID = "T096"
V4 = ROOT / "data" / "knowledge_base_v4"
SOURCE_MANIFEST = (
    V4
    / "runtime_private"
    / "hybrid_fixed20_t095_v1"
    / "runtime_manifest.json"
)
RUNTIME_ROOT = V4 / "runtime_private" / "hybrid_fixed20_t096_v1"
RUNTIME_MANIFEST = RUNTIME_ROOT / "runtime_manifest.json"
PRIVATE_REFERENCE_REGISTRY = RUNTIME_ROOT / "private_reference_registry.json"
REPORT = V4 / "reports" / "t096_local_runtime_build.json"
EXPECTED_SOURCE_RUNTIME = "v4-hybrid-fixed20-structure-t095-v1"
ACTIVE_PRODUCTION_RUNTIME = "v4-hybrid-fixed20-p1fix-t094-v1"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def relative(path: Path) -> str:
    return path.resolve().relative_to(ROOT).as_posix()


def write_atomic(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def stable_created_at() -> str:
    if RUNTIME_MANIFEST.is_file():
        try:
            existing = json.loads(RUNTIME_MANIFEST.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            existing = None
        if (
            isinstance(existing, Mapping)
            and existing.get("schema_version") == RUNTIME_MANIFEST_SCHEMA_VERSION
            and existing.get("runtime_id") == RUNTIME_ID
            and isinstance(existing.get("created_at"), str)
            and existing["created_at"].strip()
        ):
            return existing["created_at"].strip()
    return utc_now()


def source_manifest() -> dict[str, Any]:
    payload = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    if payload.get("runtime_id") != EXPECTED_SOURCE_RUNTIME:
        raise RuntimeError("unexpected T096 source runtime")
    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise RuntimeError("T096 source runtime artifacts are missing")
    for name, artifact in artifacts.items():
        if not isinstance(artifact, Mapping):
            raise RuntimeError(f"T096 source artifact is invalid: {name}")
        path = resolve_artifact(artifact)
        if not path.is_file() or sha256_file(path) != artifact.get("sha256"):
            raise RuntimeError(f"T096 source artifact changed: {name}")
    return payload


def build_private_registry(source: Mapping[str, Any]) -> dict[str, Any]:
    old_registry = load_private_reference_registry(SOURCE_MANIFEST)
    artifacts = source["artifacts"]
    snapshot = {
        "evidence_runtime_id": RUNTIME_ID,
        "asset_snapshot_id": str(source.get("asset_snapshot_id") or ""),
        "corpus_snapshot_id": str(artifacts["corpus"]["sha256"]),
        "retrieval_units_sha256": str(artifacts["retrieval_units"]["sha256"]),
    }
    if not all(snapshot.values()):
        raise RuntimeError("T096 private registry snapshot is incomplete")
    aliases = []
    for alias in sorted(old_registry.aliases):
        references = old_registry.aliases[alias]
        aliases.append(
            {
                "alias": alias,
                "references": [
                    {
                        "document_id": reference.document_id,
                        "clause_no": reference.clause_no,
                        "section_path": reference.section_path,
                    }
                    for reference in references
                ],
            }
        )
    payload = {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "knowledge_snapshot": snapshot,
        "aliases": aliases,
    }
    write_atomic(PRIVATE_REFERENCE_REGISTRY, stable_json(payload))
    return {
        "path": relative(PRIVATE_REFERENCE_REGISTRY),
        "sha256": sha256_file(PRIVATE_REFERENCE_REGISTRY),
        "schema_version": REGISTRY_SCHEMA_VERSION,
    }


def build_manifest(
    source: Mapping[str, Any],
    registry_artifact: Mapping[str, Any],
) -> dict[str, Any]:
    artifacts = deepcopy(dict(source["artifacts"]))
    artifacts["private_reference_registry"] = dict(registry_artifact)
    closure = collect_t096_runtime_import_closure(ROOT)
    return {
        "schema_version": RUNTIME_MANIFEST_SCHEMA_VERSION,
        "status": "local_shadow_ready",
        "created_at": stable_created_at(),
        "runtime_id": RUNTIME_ID,
        "asset_snapshot_id": source["asset_snapshot_id"],
        "algorithm_snapshot_id": source["algorithm_snapshot_id"],
        "artifacts": artifacts,
        "structure_contract": deepcopy(source["structure_contract"]),
        "runtime_sources": {
            "selection": "repository_static_python_import_closure",
            "gold_or_report_used_for_selection": False,
            "python_import_closure": closure,
        },
        "retrieval": deepcopy(source["retrieval"]),
        "database_checks": deepcopy(source["database_checks"]),
        "refresh": {
            "task": TASK_ID,
            "source_runtime_id": EXPECTED_SOURCE_RUNTIME,
            "source_runtime_manifest_sha256": sha256_file(SOURCE_MANIFEST),
            "evidence_boundary_changed": True,
            "retrieval_algorithm_changed": False,
            "corpus_rebuilt": False,
            "retrieval_units_rebuilt": False,
            "fts_rebuilt": False,
            "document_vectors_rebuilt": False,
            "all_knowledge_assets_reused_byte_for_byte": True,
        },
        "authorization": {
            "local_runtime_build_authorized": True,
            "local_candidate_validation_authorized": True,
            "local_shadow_activation_authorized": False,
            "production_runtime_unchanged": True,
            "active_production_runtime_id": ACTIVE_PRODUCTION_RUNTIME,
            "cloud_activation_authorized": False,
            "deployment_authorized": False,
            "service_restart_authorized": False,
            "knowledge_graph_build_authorized": False,
            "cloud_sync_required": False,
        },
    }


class OfflineEmbedder:
    def embed_query(self, _: str) -> Any:
        raise RuntimeError("offline validation does not embed queries")

    def close(self) -> None:
        return None


def validate_candidate(path: Path) -> dict[str, Any]:
    registry = load_private_reference_registry(path)
    store = T096V4KnowledgeStore(
        path,
        query_embedder=OfflineEmbedder(),
        validate_hashes=True,
    )
    try:
        health = store.health()
    finally:
        store.close()
    expected = {
        "document_count": 156,
        "retrieval_leaf_count": 23_256,
        "vector_count": 23_256,
        "runtime_id": RUNTIME_ID,
    }
    for key, value in expected.items():
        if health.get(key) != value:
            raise RuntimeError(f"T096 runtime health changed: {key}")
    return {
        "health": health,
        "private_reference_registry_sha256": registry.registry_sha256,
        "private_reference_alias_count": len(registry.aliases),
        "private_reference_count": sum(len(value) for value in registry.aliases.values()),
    }


def build() -> dict[str, Any]:
    source = source_manifest()
    registry_artifact = build_private_registry(source)
    manifest = build_manifest(source, registry_artifact)
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    candidate = RUNTIME_ROOT / f".runtime_manifest.candidate-{os.getpid()}.json"
    try:
        write_atomic(candidate, stable_json(manifest))
        validation = validate_candidate(candidate)
        candidate_hash = sha256_file(candidate)
        os.replace(candidate, RUNTIME_MANIFEST)
    finally:
        if candidate.exists():
            candidate.unlink()
    report = {
        "schema_version": "geowiki.t096-local-runtime-build.v1",
        "task": TASK_ID,
        "status": "local_candidate_ready",
        "validated_at": utc_now(),
        "runtime_id": RUNTIME_ID,
        "runtime_manifest_sha256": candidate_hash,
        "asset_snapshot_id": manifest["asset_snapshot_id"],
        "corpus_sha256": manifest["artifacts"]["corpus"]["sha256"],
        "retrieval_units_sha256": manifest["artifacts"]["retrieval_units"]["sha256"],
        "fts_sha256": manifest["artifacts"]["fts"]["sha256"],
        "vector_sha256": manifest["artifacts"]["document_vectors"]["sha256"],
        "row_mapping_sha256": manifest["artifacts"]["row_mapping"]["sha256"],
        "structure_sha256": manifest["artifacts"]["document_structure"]["sha256"],
        "private_reference_registry_sha256": registry_artifact["sha256"],
        "python_import_closure": manifest["runtime_sources"]["python_import_closure"],
        "validation": validation,
        "assets_reused_byte_for_byte": True,
        "production_runtime_unchanged": True,
        "cloud_sync_required": False,
        "deployment_authorized": False,
    }
    write_atomic(REPORT, stable_json(report))
    return report


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument(
        "--manifest-only",
        action="store_true",
        help="compatibility flag; T096 always reuses immutable knowledge assets",
    )
    return result


def main() -> int:
    parser().parse_args()
    print(stable_json(build()), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
