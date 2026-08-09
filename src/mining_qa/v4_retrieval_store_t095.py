from __future__ import annotations

"""T095 governed runtime with deterministic single-document structure lookup."""

from collections import Counter, defaultdict
from collections.abc import Mapping
import json
from pathlib import Path
import re
from time import perf_counter
from typing import Any

from .mnr_policy_allowlist import normalize_document_number
from .query_understanding import QueryPlan, query_plan_from_payload
from .technical_sufficiency_decision_t092 import ALGORITHM_SNAPSHOT_ID
from .v4_retrieval_store_clean import (
    PROJECT_ROOT,
    RUNTIME_MANIFEST_SCHEMA_VERSION,
    resolve_artifact,
    sha256_file,
)
from .v4_retrieval_store_t094 import T094V4KnowledgeStore
from .v4_runtime_t095_contract import validate_t095_runtime_import_closure


RUNTIME_ID = "v4-hybrid-fixed20-structure-t095-v1"
DEFAULT_RUNTIME_MANIFEST = (
    PROJECT_ROOT
    / "data"
    / "knowledge_base_v4"
    / "runtime_private"
    / "hybrid_fixed20_t095_v1"
    / "runtime_manifest.json"
)
REQUIRED_RUNTIME_SOURCE_PATHS = (
    "src/mining_qa/v4_retrieval_store_t095.py",
    "src/mining_qa/v4_retrieval_store_t094.py",
    "src/mining_qa/v4_retrieval_store_clean.py",
    "src/mining_qa/v4_fixed20_core.py",
    "src/mining_qa/v4_retrieval_primitives.py",
    "src/mining_qa/document_structure.py",
    "src/mining_qa/structure_parsing.py",
)
_APPENDIX_QUERY = re.compile(r"附录\s*([A-ZＡ-Ｚ])", re.IGNORECASE)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


class T095V4KnowledgeStore(T094V4KnowledgeStore):
    """T094 retrieval behavior plus an audited, untruncated outline route."""

    runtime_id = RUNTIME_ID
    runtime_label = "T095"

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
        artifacts = self.manifest["artifacts"]
        self.structure_path = resolve_artifact(artifacts["document_structure"])
        self.structure_nodes = _read_jsonl(self.structure_path)
        self.structure_contract = dict(self.manifest.get("structure_contract") or {})
        self._structure_by_parent: dict[tuple[str, str, str], list[dict[str, Any]]] = (
            defaultdict(list)
        )
        for node in self.structure_nodes:
            if node.get("node_role") != "heading":
                continue
            key = (
                str(node.get("document_id") or ""),
                str(node.get("standard_no") or ""),
                str(node.get("parent_clause_no") or ""),
            )
            self._structure_by_parent[key].append(node)
        for nodes in self._structure_by_parent.values():
            nodes.sort(key=lambda item: int(item.get("source_order") or 0))

        self._rows_by_source_unit: dict[str, list[str]] = defaultdict(list)
        for row in self.rows:
            # Outline headings may be ``context_only`` for ordinary normative
            # answer generation while remaining the governed direct evidence
            # for a document-structure query.  The specialised route validates
            # and quotes the heading node itself below; it does not promote the
            # surrounding retrieval text into normative citation evidence.
            if not row.get("search_eligible"):
                continue
            for source_unit_id in row.get("source_unit_ids") or []:
                self._rows_by_source_unit[str(source_unit_id)].append(
                    str(row["retrieval_unit_id"])
                )

    def _validate_manifest(self, *, validate_hashes: bool) -> None:
        if (
            self.manifest.get("schema_version") != RUNTIME_MANIFEST_SCHEMA_VERSION
            or self.manifest.get("status") != "local_shadow_ready"
            or self.manifest.get("runtime_id") != self.runtime_id
            or self.manifest.get("algorithm_snapshot_id") != ALGORITHM_SNAPSHOT_ID
        ):
            raise RuntimeError("T095 runtime manifest identity changed")
        authorization = self.manifest.get("authorization") or {}
        if (
            not authorization.get("v3_remains_default")
            or authorization.get("cloud_activation_authorized")
            or authorization.get("deployment_authorized")
            or authorization.get("service_restart_authorized")
            or authorization.get("knowledge_graph_build_authorized")
            or authorization.get("cloud_sync_required")
        ):
            raise RuntimeError("T095 runtime authorization boundary changed")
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
        }
        if not required_artifacts.issubset(artifacts):
            raise RuntimeError("T095 runtime artifact set is incomplete")
        if not validate_hashes:
            return
        for name, item in artifacts.items():
            if sha256_file(resolve_artifact(item)) != item.get("sha256"):
                raise RuntimeError(f"T095 runtime artifact changed: {name}")
        closure = (self.manifest.get("runtime_sources") or {}).get(
            "python_import_closure"
        )
        if not isinstance(closure, Mapping):
            raise RuntimeError("T095 Python import closure is missing")
        validate_t095_runtime_import_closure(closure)
        closure_paths = set((closure.get("files") or {}).keys())
        missing = sorted(set(REQUIRED_RUNTIME_SOURCE_PATHS) - closure_paths)
        if missing:
            raise RuntimeError(f"T095 runtime source is incomplete: {missing}")

    def _structure_request(
        self,
        payload: Mapping[str, Any],
        plan: QueryPlan | None = None,
    ) -> tuple[str, str] | None:
        query = str(payload.get("query") or "")
        compiled = plan or query_plan_from_payload(
            query,
            payload.get("retrieval_plan")
            if isinstance(payload.get("retrieval_plan"), dict)
            else None,
        )
        if (
            compiled.intent != "document_structure_lookup"
            and (
                compiled.classification is None
                or compiled.classification.primary_intent
                != "document_structure_lookup"
            )
        ):
            return None
        match = _APPENDIX_QUERY.search(query)
        if match is None:
            return "", ""
        letter = match.group(1).upper()
        filters = payload.get("filters")
        raw_numbers = (
            filters.get("standard_no")
            if isinstance(filters, Mapping)
            else None
        )
        if isinstance(raw_numbers, str):
            numbers = [raw_numbers]
        elif isinstance(raw_numbers, list):
            numbers = [str(value) for value in raw_numbers]
        else:
            numbers = [str(value) for value in compiled.standard_numbers]
        standard_no = numbers[0] if len(numbers) == 1 else ""
        return standard_no, f"附录{letter}"

    def _structure_result_row(self, node: Mapping[str, Any]) -> str | None:
        source_unit_id = str(node.get("source_unit_id") or "")
        candidates = self._rows_by_source_unit.get(source_unit_id, [])
        clause_no = str(node.get("clause_no") or "")
        exact = [
            unit_id
            for unit_id in candidates
            if str(self.row_by_id[unit_id].get("clause_no") or "") == clause_no
        ]
        return (exact or candidates or [None])[0]

    def _structure_search(
        self,
        payload: Mapping[str, Any],
        standard_no: str,
        parent: str,
    ) -> dict[str, Any]:
        started = perf_counter()
        query = str(payload.get("query") or "")
        contract_document_id = str(self.structure_contract.get("document_id") or "")
        contract_standard_no = str(self.structure_contract.get("standard_no") or "")
        document = self.documents.get(contract_document_id) or {}
        governed = bool(
            document.get("effective_status") == "current"
            and document.get("review_status") == "approved_for_service"
            and int(document.get("can_answer") or 0) == 1
        )
        expected_by_parent = self.structure_contract.get("expected_children") or {}
        expected = [str(value) for value in expected_by_parent.get(parent, [])]
        key = (contract_document_id, contract_standard_no, parent)
        nodes = list(self._structure_by_parent.get(key, []))
        anomalies: list[dict[str, Any]] = []
        if (
            not standard_no
            or normalize_document_number(standard_no)
            != normalize_document_number(contract_standard_no)
        ):
            anomalies.append(
                {
                    "anomaly_type": "structure_scope_unavailable",
                    "severity": "error",
                    "detail": "requested standard is not the governed structure asset",
                }
            )
            nodes = []
        if not parent or parent not in expected_by_parent:
            anomalies.append(
                {
                    "anomaly_type": "structure_parent_unavailable",
                    "severity": "error",
                    "detail": "requested parent is not present in the governed structure asset",
                }
            )
            nodes = []
        if not governed:
            anomalies.append(
                {
                    "anomaly_type": "governance_blocked",
                    "severity": "error",
                    "detail": "document is not approved for structure service",
                }
            )
            nodes = []

        observed = [str(node.get("clause_no") or "") for node in nodes]
        duplicates = sorted(value for value, count in Counter(observed).items() if count > 1)
        missing = [value for value in expected if value not in observed]
        unexpected = [value for value in observed if value not in expected]
        if duplicates:
            anomalies.append(
                {"anomaly_type": "duplicate_heading", "severity": "error", "items": duplicates}
            )
        if missing:
            anomalies.append(
                {"anomaly_type": "missing_expected_heading", "severity": "error", "items": missing}
            )
        if unexpected or (expected and observed != expected):
            anomalies.append(
                {
                    "anomaly_type": "unexpected_or_out_of_order_heading",
                    "severity": "error",
                    "items": unexpected,
                }
            )

        structure_items: list[dict[str, Any]] = []
        result_ids: list[str] = []
        result_pairs: list[tuple[str, Mapping[str, Any]]] = []
        for order, node in enumerate(nodes, 1):
            result_id = self._structure_result_row(node)
            if result_id is None:
                anomalies.append(
                    {
                        "anomaly_type": "structure_source_mapping_missing",
                        "severity": "error",
                        "node_id": node.get("node_id"),
                    }
                )
                continue
            result_ids.append(result_id)
            result_pairs.append((result_id, node))
            source_unit_id = str(node.get("source_unit_id") or "")
            structure_items.append(
                {
                    "node_id": str(node.get("node_id") or ""),
                    "unit_id": source_unit_id or None,
                    "content_unit_ids": [source_unit_id] if source_unit_id else [],
                    "clause_no": str(node.get("clause_no") or ""),
                    "title": str(node.get("title") or ""),
                    "parent_clause_no": str(node.get("parent_clause_no") or "") or None,
                    "level": int(node.get("level") or 1),
                    "order": order,
                    "page": int(node["page"]) if node.get("page") else None,
                    "node_role": "heading",
                }
            )
        duplicated_result_ids = sorted(
            value for value, count in Counter(result_ids).items() if count > 1
        )
        if duplicated_result_ids:
            anomalies.append(
                {
                    "anomaly_type": "structure_source_mapping_duplicate",
                    "severity": "error",
                    "items": duplicated_result_ids,
                }
            )
        complete = bool(expected) and observed == expected and not anomalies and len(result_ids) == len(nodes)
        structure_result = {
            "document_id": contract_document_id,
            "standard_no": contract_standard_no or None,
            "parent": parent,
            "expected_range": (
                f"{expected[0]}—{expected[-1]}" if expected else None
            ),
            "complete": complete,
            "items": structure_items,
            "anomalies": anomalies,
        }
        results: list[dict[str, Any]] = []
        for rank, (unit_id, node) in enumerate(result_pairs, 1):
            item = self._result_item(
                unit_id,
                rank,
                lexical_set=set(),
                dense_set=set(),
                reservation_set={unit_id},
                exact_set=set(),
                include_full_text=False,
            )
            # The structure snapshot has separately validated this exact
            # heading and pinned its raw-text hash.  Quote only that heading,
            # never the context-supplemented retrieval body.
            item["quote"] = str(node.get("raw_heading") or "")
            item["evidence_text"] = item["quote"]
            item["validation_status"] = "approved_for_service"
            item["hit_type"] = ["document_structure"]
            results.append(item)
        elapsed = (perf_counter() - started) * 1000.0
        reason_codes = [] if complete else [
            "governance_blocked"
            if any(item.get("anomaly_type") == "governance_blocked" for item in anomalies)
            else "structure_incomplete"
        ]
        return {
            "query": query,
            "results": results,
            "retrieval": {
                **self._retrieval_stats(
                    full_text_ids=[],
                    dense_ids=[],
                    candidate_count=len(results),
                    embedding_ms=0.0,
                    total_ms=elapsed,
                    vector_error=None,
                    scoped=True,
                    retrieval_round=1,
                ),
                "fixed20_used": 0,
                "structural_reservation_count": len(results),
                "document_structure_lookup": 1,
            },
            "coverage": {
                "has_clause_level_evidence": bool(results),
                "has_page_level_evidence": any(item.get("page") for item in structure_items),
                "needs_web_supplement": False,
                "reason_codes": reason_codes,
                "notes": [],
                "knowledge_snapshot": self._knowledge_snapshot(),
                "document_structure": structure_result,
                "query_plan": {
                    "intent": "document_structure_lookup",
                    "retrieval_allowed": True,
                    "scope": {
                        "applied": True,
                        "standard_no": standard_no,
                        "parent": parent,
                    },
                },
            },
        }

    def _run_uncached_search(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = self._structure_request(payload)
        if request is not None:
            return self._structure_search(payload, *request)
        return super()._run_uncached_search(payload)


__all__ = (
    "DEFAULT_RUNTIME_MANIFEST",
    "REQUIRED_RUNTIME_SOURCE_PATHS",
    "RUNTIME_ID",
    "T095V4KnowledgeStore",
)
