from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from typing import Any, Iterable, Mapping
import unicodedata

from .mnr_policy_allowlist import normalize_document_number
from .retrieval_planner import EvidenceReference, QueryVariant
from .schemas import (
    EvidenceReferenceModel,
    EvidenceRelation,
    EvidenceRelationSide,
    EvidenceTargetCoverage,
    Source,
)


DIRECT_TEXT_ACCESS = {"html_text", "pdf_text", "ocr_text"}
DIRECT_VALIDATION_STATUSES = {
    "approved",
    "approved_for_service",
    "pass",
    "validated",
}
DIRECT_EFFECTIVE_STATUSES = {"current", "effective", "现行", "有效"}
AUDITABLE_METADATA_STATUSES = {
    *DIRECT_EFFECTIVE_STATUSES,
    "repealed",
    "expired",
    "superseded",
    "废止",
    "失效",
    "governance_conflict",
}
DETERMINATE_METADATA_STATUSES = {
    *DIRECT_EFFECTIVE_STATUSES,
    "repealed",
    "expired",
    "superseded",
    "废止",
    "失效",
}


def normalize_clause_no(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).strip().upper()
    normalized = normalized.translate(str.maketrans({"．": ".", "。": "."}))
    normalized = re.sub(r"\s*\.\s*", ".", normalized)
    normalized = re.sub(r"\s+", "", normalized)
    normalized = normalized.removeprefix("第")
    normalized = re.sub(r"(?:条|款|项|章|节)$", "", normalized)
    return normalized.strip(".")


def source_is_auditable_direct(source: Source) -> bool:
    """Enforce the public ready-source audit invariant.

    ``unit_id`` is retained as the schema-1.0 retrieval locator.  Schema 1.1
    additionally requires at least one true content-unit locator so downstream
    audits do not silently mistake a retrieval leaf for source provenance.
    """

    return bool(
        source.document_id
        and (source.retrieval_unit_id or source.unit_id or source.chunk_id)
        and source.content_unit_ids
        and (source.chapter or source.section_path)
        and (source.quote or "").strip()
        and source.text_access in DIRECT_TEXT_ACCESS
        and str(source.validation_status or "").strip().lower()
        in DIRECT_VALIDATION_STATUSES
        and str(source.effective_status or "").strip().lower()
        in DIRECT_EFFECTIVE_STATUSES
    )


def source_is_auditable_status_metadata(source: Source) -> bool:
    """Accept one document-level assertion from an approved official catalog.

    A catalog status row is not standard-body text and therefore has no
    retrieval/content-unit locator.  Its immutable identity is the governed
    document id plus a normalized document number or exact title; its audit
    trail is the named official status source, approved validation state,
    explicit status, checked-at timestamp and saved evidence text.  It must
    never be treated as clause evidence.
    """

    return bool(
        source.document_id
        and (normalize_document_number(source.standard_no) or source.title.strip())
        and (source.chapter or source.section_path)
        and str(source.status_evidence or "").strip()
        and source.source_type == "official_metadata"
        and source.text_access == "metadata_only"
        and str(source.validation_status or "").strip().lower()
        in DIRECT_VALIDATION_STATUSES
        and str(source.effective_status or "").strip().lower()
        in AUDITABLE_METADATA_STATUSES
        and str(source.status_source or "").strip()
        and _valid_status_checked_at(source.status_checked_at)
    )


def _valid_status_checked_at(value: str | None) -> bool:
    normalized = str(value or "").strip()
    if not normalized:
        return False
    try:
        datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def source_has_determinate_status_metadata(source: Source) -> bool:
    """Return true only when metadata can prove one non-conflicting status."""

    return bool(
        source_is_auditable_status_metadata(source)
        and str(source.effective_status or "").strip().lower()
        in DETERMINATE_METADATA_STATUSES
    )


def source_matches_reference(source: Source, reference: EvidenceReference) -> bool:
    if reference.document_id and source.document_id != reference.document_id:
        return False
    if reference.standard_no:
        if normalize_document_number(source.standard_no) != normalize_document_number(
            reference.standard_no
        ):
            return False
    if reference.clause_no:
        if normalize_clause_no(source.chapter) != normalize_clause_no(reference.clause_no):
            return False
    if reference.section_path:
        expected = re.sub(r"\s+", "", reference.section_path)
        actual = re.sub(r"\s+", "", source.section_path or "")
        if expected != actual:
            return False
    return True


def hit_matches_reference(hit: dict[str, Any], reference: EvidenceReference) -> bool:
    """Match a pre-Source candidate against one paired evidence reference."""

    if reference.document_id and str(hit.get("document_id") or "") != reference.document_id:
        return False
    if reference.standard_no:
        if normalize_document_number(hit.get("standard_no")) != normalize_document_number(
            reference.standard_no
        ):
            return False
    if reference.clause_no:
        actual_clause = (
            hit.get("clause_no")
            or hit.get("chapter")
            or hit.get("section_path")
        )
        if normalize_clause_no(actual_clause) != normalize_clause_no(reference.clause_no):
            return False
    if reference.section_path:
        expected = re.sub(r"\s+", "", reference.section_path)
        actual = re.sub(r"\s+", "", str(hit.get("section_path") or ""))
        if expected != actual:
            return False
    return True


def _hit_identity(hit: dict[str, Any]) -> tuple[str, str]:
    return (
        str(hit.get("document_id") or ""),
        str(
            hit.get("retrieval_unit_id")
            or hit.get("unit_id")
            or hit.get("chunk_id")
            or ""
        ),
    )


def _source_identity(source: Source) -> tuple[str, str]:
    return (
        str(source.document_id or ""),
        str(source.retrieval_unit_id or source.unit_id or source.chunk_id or ""),
    )


def _candidate_matches_final_source(hit: Mapping[str, Any], source: Source) -> bool:
    """Verify every stable locator a reranker candidate actually declares.

    Candidate quotes may be longer than the final public quote after governed
    trimming, so text equality is intentionally not used here.  Document and
    retrieval-leaf identity are mandatory; standard, clause/section and
    content-unit locators become mandatory comparisons whenever the candidate
    provides them.  Missing optional fields preserve compatibility with older
    candidate payloads without allowing contradictory fields to be ignored.
    """

    if _hit_identity(dict(hit)) != _source_identity(source):
        return False
    candidate_standard = normalize_document_number(hit.get("standard_no"))
    if candidate_standard and candidate_standard != normalize_document_number(
        source.standard_no
    ):
        return False

    candidate_clause = hit.get("clause_no") or hit.get("chapter")
    if candidate_clause and normalize_clause_no(str(candidate_clause)) != normalize_clause_no(
        source.chapter
    ):
        return False
    candidate_section = str(hit.get("section_path") or "").strip()
    if candidate_section:
        expected_section = re.sub(r"\s+", "", candidate_section)
        actual_section = re.sub(r"\s+", "", source.section_path or "")
        if expected_section != actual_section:
            return False

    source_content_ids = {
        str(value).strip()
        for value in source.content_unit_ids
        if str(value or "").strip()
    }
    for field in ("source_unit_ids", "content_unit_ids"):
        raw_content_ids = hit.get(field)
        if isinstance(raw_content_ids, str):
            candidate_content_ids = (
                (raw_content_ids.strip(),) if raw_content_ids.strip() else ()
            )
        elif isinstance(raw_content_ids, (list, tuple, set, frozenset)):
            candidate_content_ids = tuple(
                str(value).strip()
                for value in raw_content_ids
                if str(value or "").strip()
            )
        else:
            candidate_content_ids = ()
        if candidate_content_ids and set(candidate_content_ids) != source_content_ids:
            return False
    return True


@dataclass(frozen=True)
class TargetAssessment:
    coverage: tuple[EvidenceTargetCoverage, ...]
    required_labels: tuple[str, ...]
    missing_labels: tuple[str, ...]
    has_clause_level_evidence: bool
    all_required_covered: bool
    auditable_source_indices: tuple[int, ...]


@dataclass(frozen=True)
class UncoveredTargetFate:
    """Explain where evidence for currently uncovered targets was lost."""

    target_mapping_failure: bool = False
    retrieval_miss: bool = False
    governance_blocked: bool = False


def build_evidence_relations(
    coverage: Iterable[EvidenceTargetCoverage],
    sources: list[Source],
    *,
    governed_relations: Iterable[Mapping[str, Any]] = (),
    target_relations: Mapping[str, Mapping[str, Any]] | None = None,
    corpus_snapshot_id: str | None = None,
) -> tuple[EvidenceRelation, ...]:
    """Bind target support and optional governed relations to final Sources.

    ``supports`` is derived from the already-audited target coverage.  More
    interpretive relations (limits, exception, conflicts) are accepted only
    from an explicit governed payload and only after their source indices are
    rebound to the final response.  Keyword proximity never creates a
    conflict relation.
    """

    relations: list[EvidenceRelation] = []
    seen: set[tuple[Any, ...]] = set()
    valid_indices = set(range(1, len(sources) + 1))
    target_ids = {item.target_id for item in coverage}
    target_relations = target_relations or {}
    for item in coverage:
        indices = sorted(
            index for index in item.covered_source_indices if index in valid_indices
        )
        if not indices:
            continue
        relation = EvidenceRelation(
            relation="supports",
            target_id=item.target_id,
            source_indices=indices,
            governed=True,
        )
        key = (relation.relation, relation.target_id, tuple(indices), None, None, None)
        if key not in seen:
            seen.add(key)
            relations.append(relation)

        role = target_relations.get(item.target_id) or {}
        role_name = str(role.get("relation") or "supports")
        if role_name in {"limits", "exception"}:
            scoped_relation = EvidenceRelation(
                relation=role_name,  # type: ignore[arg-type]
                target_id=item.target_id,
                source_indices=indices,
                applicability_scope=(
                    str(role.get("applicability_scope") or "").strip() or None
                ),
                condition=str(role.get("condition") or "").strip() or None,
                governed=True,
            )
            scoped_key = (
                scoped_relation.relation,
                scoped_relation.target_id,
                tuple(indices),
                None,
                scoped_relation.applicability_scope,
                scoped_relation.condition,
                (),
            )
            if scoped_key not in seen:
                seen.add(scoped_key)
                relations.append(scoped_relation)

    for raw in governed_relations:
        if raw.get("governed") is not True:
            continue
        relation_name = str(raw.get("relation") or "").strip()
        if relation_name not in {"limits", "exception", "conflicts"}:
            continue
        target_id = str(raw.get("target_id") or "").strip() or None
        if target_id is not None and target_id not in target_ids:
            continue
        dimension = str(raw.get("comparison_dimension") or "").strip() or None
        applicability_scope = str(raw.get("applicability_scope") or "").strip() or None
        condition = str(raw.get("condition") or "").strip() or None
        sides: list[EvidenceRelationSide] = []
        if relation_name == "conflicts":
            bound_conflict = _bind_governed_conflict_proof(
                raw,
                sources,
                corpus_snapshot_id=corpus_snapshot_id,
            )
            if bound_conflict is None:
                continue
            indices, sides, dimension = bound_conflict
        else:
            indices = _governed_relation_source_indices(raw, sources)
        if not indices:
            continue
        key = (
            relation_name,
            target_id,
            tuple(indices),
            dimension,
            applicability_scope,
            condition,
            tuple(
                (
                    tuple(side.source_indices),
                    side.applicability_scope,
                    side.condition,
                )
                for side in sides
            ),
        )
        if key in seen:
            continue
        seen.add(key)
        relations.append(
            EvidenceRelation(
                relation=relation_name,  # type: ignore[arg-type]
                target_id=target_id,
                source_indices=indices,
                comparison_dimension=dimension,
                applicability_scope=applicability_scope,
                condition=condition,
                sides=sides,
                governed=True,
            )
        )
    return tuple(relations)


def _governed_relation_source_indices(
    raw: Mapping[str, Any],
    sources: list[Source],
) -> list[int]:
    """Rebind governed relation locators to the final public Source list.

    Retrieval-candidate indices are deliberately not trusted because quote
    trimming and final governance can remove or reorder sources.  Non-conflict
    relation producers may either supply stable source locators, or explicitly
    declare that their indices are already in the final response index space.
    Conflict proofs use the stricter binder below and never trust an index
    space declaration.
    """

    valid_indices = set(range(1, len(sources) + 1))
    if raw.get("index_space") == "final_sources":
        raw_indices = raw.get("source_indices") or []
        return sorted(
            {
                index
                for index in raw_indices
                if isinstance(index, int) and index in valid_indices
            }
        )
    raw_refs = raw.get("source_refs")
    if not isinstance(raw_refs, (list, tuple)):
        return []
    matched: list[int] = []
    for raw_ref in raw_refs:
        if not isinstance(raw_ref, Mapping):
            continue
        document_id = str(raw_ref.get("document_id") or "")
        retrieval_unit_id = str(raw_ref.get("retrieval_unit_id") or "")
        unit_id = str(raw_ref.get("unit_id") or "")
        content_unit_id = str(raw_ref.get("content_unit_id") or "")
        standard_no = str(raw_ref.get("standard_no") or "")
        clause_no = str(raw_ref.get("clause_no") or "") or None
        section_path = str(raw_ref.get("section_path") or "") or None
        quote_sha256 = str(raw_ref.get("quote_sha256") or "").strip().lower()
        if quote_sha256 and not re.fullmatch(r"[0-9a-f]{64}", quote_sha256):
            continue
        if not any(
            (
                document_id,
                retrieval_unit_id,
                unit_id,
                content_unit_id,
                standard_no,
            )
        ):
            continue
        authority_reference = (
            EvidenceReference(
                standard_no=standard_no or None,
                clause_no=clause_no,
                document_id=document_id or None,
                section_path=section_path,
            )
            if (standard_no or document_id) and (clause_no or section_path)
            else None
        )
        for index, source in enumerate(sources, 1):
            if document_id and source.document_id != document_id:
                continue
            if retrieval_unit_id and source.retrieval_unit_id != retrieval_unit_id:
                continue
            if unit_id and source.unit_id != unit_id:
                continue
            if content_unit_id and content_unit_id not in source.content_unit_ids:
                continue
            if authority_reference and not source_matches_reference(
                source,
                authority_reference,
            ):
                continue
            if quote_sha256 and hashlib.sha256(
                (source.quote or "").strip().encode("utf-8")
            ).hexdigest() != quote_sha256:
                continue
            matched.append(index)
    return sorted(set(matched))


def _normalized_relation_scope(value: Any) -> str:
    if isinstance(value, Mapping):
        if not value:
            return ""
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    return str(value or "").strip()


def _conflict_source_ref_has_dual_locator(raw_ref: Mapping[str, Any]) -> bool:
    """Require both normative and immutable-asset locators for a proof ref."""

    standard_no = str(raw_ref.get("standard_no") or "").strip()
    clause_no = str(raw_ref.get("clause_no") or "").strip()
    section_path = str(raw_ref.get("section_path") or "").strip()
    document_id = str(raw_ref.get("document_id") or "").strip()
    stable_unit_locator = any(
        str(raw_ref.get(field) or "").strip()
        for field in (
            "retrieval_unit_id",
            "unit_id",
            "content_unit_id",
        )
    )
    quote_sha256 = str(raw_ref.get("quote_sha256") or "").strip().lower()
    return bool(
        (standard_no or document_id)
        and (clause_no or section_path)
        and document_id
        and stable_unit_locator
        and re.fullmatch(r"[0-9a-f]{64}", quote_sha256)
    )


def _strict_conflict_ref_source_index(
    raw_ref: Mapping[str, Any],
    sources: list[Source],
) -> int | None:
    """Resolve exactly one final Source from one fully located proof ref."""

    if not _conflict_source_ref_has_dual_locator(raw_ref):
        return None
    matches = _governed_relation_source_indices(
        {"source_refs": [raw_ref]},
        sources,
    )
    if len(matches) != 1 or not source_is_auditable_direct(sources[matches[0] - 1]):
        return None
    return matches[0]


def _bind_governed_conflict_proof(
    raw: Mapping[str, Any],
    sources: list[Source],
    *,
    corpus_snapshot_id: str | None,
) -> tuple[list[int], list[EvidenceRelationSide], str] | None:
    """Validate a reviewed conflict proof and rebind it to final Sources.

    ``governed=true`` is only a transport marker.  A conflict edge additionally
    needs a reviewed proof bound to the current corpus snapshot.  Candidate or
    purported final-source indices are intentionally ignored; every proof ref
    must resolve uniquely by its normative locator, immutable asset locator and
    quotation digest after final Source governance.
    """

    if raw.get("governed") is not True:
        return None
    if str(raw.get("relation") or "").strip() != "conflicts":
        return None
    if str(raw.get("status") or "").strip() != "conflict":
        return None
    if str(raw.get("review_status") or "").strip() not in {
        "approved",
        "approved_for_service",
    }:
        return None
    proof_id = str(raw.get("proof_id") or "").strip()
    dimension = str(raw.get("comparison_dimension") or "").strip()
    proof_snapshot_id = str(raw.get("corpus_snapshot_id") or "").strip()
    if (
        not proof_id
        or not dimension
        or not corpus_snapshot_id
        or proof_snapshot_id != corpus_snapshot_id
    ):
        return None
    raw_sides = raw.get("sides")
    if not isinstance(raw_sides, (list, tuple)) or len(raw_sides) < 2:
        return None

    sides: list[EvidenceRelationSide] = []
    occupied_indices: set[int] = set()
    for raw_side in raw_sides:
        if not isinstance(raw_side, Mapping):
            return None
        scope = _normalized_relation_scope(raw_side.get("applicability_scope"))
        raw_refs = raw_side.get("source_refs")
        if not scope or not isinstance(raw_refs, (list, tuple)) or not raw_refs:
            return None
        side_indices: list[int] = []
        for raw_ref in raw_refs:
            if not isinstance(raw_ref, Mapping):
                return None
            source_index = _strict_conflict_ref_source_index(raw_ref, sources)
            if source_index is None:
                return None
            side_indices.append(source_index)
        unique_side_indices = sorted(set(side_indices))
        if not unique_side_indices or occupied_indices.intersection(unique_side_indices):
            return None
        occupied_indices.update(unique_side_indices)
        sides.append(
            EvidenceRelationSide(
                source_indices=unique_side_indices,
                applicability_scope=scope,
                condition=str(raw_side.get("condition") or "").strip() or None,
            )
        )
    if len(occupied_indices) < 2:
        return None
    return sorted(occupied_indices), sides, dimension


def governed_conflict_relation_payloads(
    governed_proofs: Iterable[Mapping[str, Any]],
    *,
    corpus_snapshot_id: str | None,
) -> tuple[dict[str, Any], ...]:
    """Translate only independently reviewed conflict proofs into relations.

    An uncertain comparison remains represented by the P0
    ``conflict_or_uncertain`` signal.  It never becomes a proven ``conflicts``
    edge merely because two quotations use different wording.
    """

    if not corpus_snapshot_id:
        return ()
    payloads: list[dict[str, Any]] = []
    for proof in governed_proofs:
        if str(proof.get("status") or "") != "conflict":
            continue
        if str(proof.get("review_status") or "") not in {
            "approved",
            "approved_for_service",
        }:
            continue
        if str(proof.get("corpus_snapshot_id") or "") != corpus_snapshot_id:
            continue
        dimension = str(proof.get("comparison_dimension") or "").strip()
        proof_id = str(proof.get("proof_id") or "").strip()
        raw_sides = proof.get("sides")
        if (
            not dimension
            or not proof_id
            or not isinstance(raw_sides, (list, tuple))
            or len(raw_sides) < 2
        ):
            continue
        sides: list[dict[str, Any]] = []
        valid = True
        for raw_side in raw_sides:
            if not isinstance(raw_side, Mapping):
                valid = False
                break
            scope = _normalized_relation_scope(
                raw_side.get("applicability_scope")
            )
            source_refs = raw_side.get("source_refs")
            if not scope or not isinstance(source_refs, (list, tuple)) or not source_refs:
                valid = False
                break
            if any(
                not isinstance(reference, Mapping)
                or not _conflict_source_ref_has_dual_locator(reference)
                for reference in source_refs
            ):
                valid = False
                break
            sides.append(
                {
                    "source_refs": [dict(reference) for reference in source_refs],
                    "applicability_scope": scope,
                    "condition": str(raw_side.get("condition") or "").strip() or None,
                }
            )
        if not valid or len(sides) < 2:
            continue
        payloads.append(
            {
                "governed": True,
                "relation": "conflicts",
                "proof_id": proof_id,
                "status": "conflict",
                "review_status": str(proof.get("review_status") or "").strip(),
                "corpus_snapshot_id": corpus_snapshot_id,
                "comparison_dimension": dimension,
                "condition": str(proof.get("condition") or "").strip() or None,
                "sides": sides,
            }
        )
    return tuple(payloads)


def classify_uncovered_target_fate(
    targets: Iterable[QueryVariant],
    sources: list[Source],
    merged_hits: list[dict[str, Any]],
    *,
    missing_target_ids: Iterable[str] = (),
    missing_labels: Iterable[str] = (),
) -> UncoveredTargetFate:
    """Classify candidate fate using the actual paired reference contract.

    A returned but unrelated Source does not prove a mapping failure.  For a
    target with deterministic references, a mapping failure is reported only
    when at least one still-missing reference exists in the merged candidate
    pool but does not survive as an auditable final Source.  If that reference
    never entered the candidate pool, it is a retrieval miss.  Targets without
    deterministic references retain the conservative semantic fallback: a
    non-empty candidate/final pool means the model-to-target mapping failed.
    """

    missing_ids = {str(value) for value in missing_target_ids if str(value)}
    missing_names = {str(value) for value in missing_labels if str(value)}
    active = [
        target
        for target in targets
        if target.required
        and (
            (missing_ids and target.target_id in missing_ids)
            or (not missing_ids and target.target in missing_names)
        )
    ]
    if not active and (missing_ids or missing_names):
        return UncoveredTargetFate(
            target_mapping_failure=bool(sources or merged_hits),
            retrieval_miss=not bool(sources or merged_hits),
        )

    mapping_failure = False
    retrieval_miss = False
    governance_blocked = False
    auditable_sources = [source for source in sources if source_is_auditable_direct(source)]

    for target in active:
        if target.coverage_binding == "status_metadata":
            # A document-status target has a deliberately separate evidence
            # contract.  Ordinary body text cannot prove that a catalog row
            # was retrieved (or that its audit trail was complete), so do not
            # let unrelated direct Sources turn this into a generic mapping
            # failure.  Distinguish the three observable fates instead:
            # no metadata at all, metadata rejected by governance, and a
            # governed row that could not be bound uniquely to the target.
            metadata_sources = [
                source
                for source in sources
                if source.source_type == "official_metadata"
            ]
            if metadata_sources:
                governed_metadata = [
                    source
                    for source in metadata_sources
                    if source_is_auditable_status_metadata(source)
                ]
                determinate_metadata = [
                    source
                    for source in governed_metadata
                    if source_has_determinate_status_metadata(source)
                ]
                if (
                    len(governed_metadata) != len(metadata_sources)
                    or len(determinate_metadata) != len(governed_metadata)
                ):
                    governance_blocked = True
                else:
                    # One fully governed row can still be missing because its
                    # exact document identity did not bind.  More than one is
                    # ambiguous/conflicting.  Both are mapping failures, not
                    # retrieval misses.
                    mapping_failure = True
                continue

            metadata_hits = [
                hit
                for hit in merged_hits
                if str(hit.get("source_type") or "") == "official_metadata"
            ]
            if metadata_hits:
                # A candidate entered the union but no governed final metadata
                # Source survived.  The final Source contract cannot safely
                # infer which audit field was lost, so report the observable
                # candidate-to-final mapping failure.
                mapping_failure = True
            else:
                retrieval_miss = True
            continue

        if not target.required_refs:
            if sources and not any(
                source_is_auditable_direct(source) for source in sources
            ):
                governance_blocked = True
            elif sources or merged_hits:
                mapping_failure = True
            else:
                retrieval_miss = True
            continue

        match_counts_by_ref = {
            reference: sum(
                source_matches_reference(source, reference)
                for source in auditable_sources
            )
            for reference in target.required_refs
        }
        if target.ref_operator == "one_of":
            if any(
                count == 1 if target.unique_ref_matches else count > 0
                for count in match_counts_by_ref.values()
            ):
                continue
            if target.unique_ref_matches and any(
                count > 1 for count in match_counts_by_ref.values()
            ):
                mapping_failure = True
                continue
            unauditable_match = any(
                source_matches_reference(source, reference)
                for source in sources
                if not source_is_auditable_direct(source)
                for reference in target.required_refs
            )
            if unauditable_match:
                governance_blocked = True
            elif any(
                hit_matches_reference(hit, reference)
                for hit in merged_hits
                for reference in target.required_refs
            ):
                mapping_failure = True
            else:
                retrieval_miss = True
            continue

        for reference, match_count in match_counts_by_ref.items():
            if target.unique_ref_matches and match_count > 1:
                mapping_failure = True
                continue
            if match_count:
                continue
            if any(
                source_matches_reference(source, reference)
                for source in sources
                if not source_is_auditable_direct(source)
            ):
                governance_blocked = True
            elif any(hit_matches_reference(hit, reference) for hit in merged_hits):
                mapping_failure = True
            else:
                retrieval_miss = True

    return UncoveredTargetFate(
        target_mapping_failure=mapping_failure,
        retrieval_miss=retrieval_miss,
        governance_blocked=governance_blocked,
    )


def assess_target_coverage(
    targets: Iterable[QueryVariant],
    sources: list[Source],
    *,
    document_structure_target_id_coverage: dict[str, tuple[int, ...]] | None = None,
    status_verification_target_id_coverage: dict[str, tuple[int, ...]] | None = None,
    reranker_target_id_coverage: dict[str, tuple[int, ...]] | None = None,
    reranker_candidates: list[dict[str, Any]] | None = None,
    allow_status_metadata: bool = False,
    legacy_single_target_sufficient: bool = False,
) -> TargetAssessment:
    """Recompute coverage after final source filtering and governance.

    Required-reference targets are resolved deterministically.  A governed
    document-structure route or an explicit document-status route may supply
    a narrow mapping to *final* Source indices; these are deliberately
    separate from model selections, which are rebound from reranker candidate
    identities.  The legacy sufficiency flag is accepted only for call
    compatibility: it must never turn an otherwise-unmapped Source into target
    coverage.  Auditability says that a Source may be cited, not that it
    supports this particular target.
    """

    # Older callers still pass this keyword.  Deliberately consume but do not
    # use it: model-level ``sufficient=true`` is not a target-to-Source map.
    del legacy_single_target_sufficient

    active_targets = tuple(targets)
    direct_auditable_indices = tuple(
        index
        for index, source in enumerate(sources, 1)
        if source_is_auditable_direct(source)
    )
    auditable_indices = tuple(
        index
        for index, source in enumerate(sources, 1)
        if source_is_auditable_direct(source)
        or (allow_status_metadata and source_is_auditable_status_metadata(source))
    )
    direct_auditable_set = set(direct_auditable_indices)
    auditable_set = set(auditable_indices)
    final_indices_by_identity: dict[tuple[str, str], list[int]] = {}
    for index, source in enumerate(sources, 1):
        # Reranker mappings are semantic body-content mappings. Official
        # metadata has its own deterministic status contract and can never be
        # rebound to a body target merely because document identity matches.
        if index in direct_auditable_set:
            final_indices_by_identity.setdefault(_source_identity(source), []).append(index)
    candidates = list(reranker_candidates or [])[:14]
    model_coverage = reranker_target_id_coverage or {}
    structure_coverage = document_structure_target_id_coverage or {}
    status_coverage = status_verification_target_id_coverage or {}
    active_target_ids = {target.target_id for target in active_targets}

    # This input is a narrow, final-Source contract produced only after a
    # document-structure subtree has passed its own completeness and one-to-
    # one locator checks.  Reject the whole mapping if a caller supplies an
    # unknown target, more than one target, an invalid/duplicate index, or a
    # Source that no longer satisfies the direct-evidence audit invariant.
    # Partial acceptance would make a malformed mapping look authoritative.
    valid_structure_coverage: dict[str, tuple[int, ...]] = {}
    if structure_coverage and len(structure_coverage) == 1:
        structure_target_id, raw_indices = next(iter(structure_coverage.items()))
        indices = tuple(raw_indices)
        if (
            structure_target_id in active_target_ids
            and indices
            and len(indices) == len(set(indices))
            and all(
                isinstance(index, int)
                and not isinstance(index, bool)
                and index in direct_auditable_set
                for index in indices
            )
        ):
            valid_structure_coverage[structure_target_id] = indices

    # The producer of this mapping has already verified one explicit document
    # identity and one consistent official status assertion. Revalidate the
    # final index space so malformed input is rejected as a whole.
    valid_status_coverage: dict[str, tuple[int, ...]] = {}
    if status_coverage and len(status_coverage) == 1:
        status_target_id, raw_indices = next(iter(status_coverage.items()))
        indices = tuple(raw_indices)
        status_target = next(
            (
                target
                for target in active_targets
                if target.target_id == status_target_id
            ),
            None,
        )
        if (
            status_target is not None
            and status_target.coverage_binding == "status_metadata"
            and len(indices) == 1
            and len(indices) == len(set(indices))
            and all(
                isinstance(index, int)
                and not isinstance(index, bool)
                and 1 <= index <= len(sources)
                and source_has_determinate_status_metadata(sources[index - 1])
                for index in indices
            )
        ):
            valid_status_coverage[status_target_id] = indices
    payloads: list[EvidenceTargetCoverage] = []
    missing_labels: list[str] = []
    required_labels: list[str] = []

    for target in active_targets:
        if target.required:
            required_labels.append(target.target)
        covered_indices: list[int] = []
        missing_refs: list[EvidenceReference] = []
        if target.required_refs:
            matches_by_ref: list[list[int]] = []
            for reference in target.required_refs:
                matches = [
                    index
                    for index, source in enumerate(sources, 1)
                    if index in direct_auditable_set
                    and source_matches_reference(source, reference)
                ]
                if target.unique_ref_matches and len(matches) != 1:
                    matches = []
                matches_by_ref.append(matches)
                if not matches:
                    missing_refs.append(reference)
            if target.ref_operator == "one_of":
                covered = any(matches_by_ref)
                for matches in matches_by_ref:
                    covered_indices.extend(matches)
                if covered:
                    missing_refs = []
            else:
                covered = not missing_refs
                for matches in matches_by_ref:
                    covered_indices.extend(matches)
        else:
            if target.coverage_binding == "status_metadata":
                covered_indices.extend(
                    valid_status_coverage.get(target.target_id, ())
                )
            elif target.coverage_binding == "document_structure":
                covered_indices.extend(
                    valid_structure_coverage.get(target.target_id, ())
                )
            else:
                covered_indices.extend(
                    valid_structure_coverage.get(target.target_id, ())
                )
                for candidate_index in model_coverage.get(target.target_id, ()):
                    if 1 <= candidate_index <= len(candidates):
                        candidate = candidates[candidate_index - 1]
                        final_indices = final_indices_by_identity.get(
                            _hit_identity(candidate),
                            [],
                        )
                        if len(final_indices) != 1:
                            continue
                        final_index = final_indices[0]
                        if _candidate_matches_final_source(
                            candidate,
                            sources[final_index - 1],
                        ):
                            covered_indices.append(final_index)
            covered = bool(covered_indices)

        covered_indices = list(dict.fromkeys(covered_indices))
        if not target.required:
            status = "covered" if covered else "optional"
        elif covered:
            status = "covered"
        elif covered_indices:
            status = "partial"
        else:
            status = "missing"
        if target.required and status != "covered":
            missing_labels.append(target.target)
        payloads.append(
            EvidenceTargetCoverage(
                target_id=target.target_id,
                label=target.target,
                required=target.required,
                status=status,
                required_refs=[
                    EvidenceReferenceModel(**reference.to_payload())
                    for reference in target.required_refs
                ],
                covered_source_indices=covered_indices,
                missing_refs=[
                    EvidenceReferenceModel(**reference.to_payload())
                    for reference in missing_refs
                ],
            )
        )

    return TargetAssessment(
        coverage=tuple(payloads),
        required_labels=tuple(dict.fromkeys(required_labels)),
        missing_labels=tuple(dict.fromkeys(missing_labels)),
        has_clause_level_evidence=bool(direct_auditable_indices),
        all_required_covered=bool(required_labels) and not missing_labels,
        auditable_source_indices=auditable_indices,
    )


def direct_sources_only(sources: list[Source]) -> list[Source]:
    return [source for source in sources if source_is_auditable_direct(source)]


def norm_comparison_signal(
    question: str,
    sources: list[Source],
    *,
    governed_proofs: Iterable[Mapping[str, Any]] = (),
    corpus_snapshot_id: str | None = None,
) -> tuple[str, bool]:
    """Return a conservative, deterministic P0 comparison signal.

    P0 never asks a general model to decide normative equivalence.  Automatic
    equivalence requires an independently governed proof which names the
    comparison dimension, applicability scope, conditions, normalized effect,
    exact paired source references and the corpus snapshot it was reviewed
    against.  Literal quote equality is deliberately insufficient: identical
    wording can still operate in different scopes.
    """

    compact_question = re.sub(r"\s+", "", question or "")
    if not any(
        marker in compact_question
        for marker in ("比较", "对照", "区别", "差异", "异同", "是否一致", "是否等价")
    ):
        return "not_applicable", False
    governed = [source for source in sources if source_is_auditable_direct(source)]
    standards = {
        normalize_document_number(source.standard_no)
        for source in governed
        if normalize_document_number(source.standard_no)
    }
    if len(standards) < 2:
        return "conflict_or_uncertain", True

    for proof in governed_proofs:
        if _governed_equivalence_proof_matches(
            proof,
            governed,
            corpus_snapshot_id=corpus_snapshot_id,
        ):
            return "equivalent", False
    return "conflict_or_uncertain", True


def _governed_equivalence_proof_matches(
    proof: Mapping[str, Any],
    sources: list[Source],
    *,
    corpus_snapshot_id: str | None,
) -> bool:
    """Validate the minimum deterministic proof needed for ``equivalent``."""

    if str(proof.get("status") or "") != "equivalent":
        return False
    if str(proof.get("review_status") or "") not in {
        "approved",
        "approved_for_service",
    }:
        return False
    if not all(
        str(proof.get(field) or "").strip()
        for field in (
            "proof_id",
            "comparison_dimension",
            "normalized_effect",
            "corpus_snapshot_id",
        )
    ):
        return False
    if not corpus_snapshot_id or str(proof["corpus_snapshot_id"]) != corpus_snapshot_id:
        return False
    scope = proof.get("applicability_scope")
    conditions = proof.get("conditions")
    if not isinstance(scope, Mapping) or not scope:
        return False
    if not isinstance(conditions, (list, tuple)) or not conditions:
        return False
    raw_refs = proof.get("source_refs")
    if not isinstance(raw_refs, (list, tuple)) or len(raw_refs) < 2:
        return False
    references: list[tuple[EvidenceReference, str]] = []
    for raw_ref in raw_refs:
        if not isinstance(raw_ref, Mapping):
            return False
        standard_no = str(raw_ref.get("standard_no") or "").strip()
        clause_no = str(raw_ref.get("clause_no") or "").strip() or None
        document_id = str(raw_ref.get("document_id") or "").strip() or None
        section_path = str(raw_ref.get("section_path") or "").strip() or None
        quote_sha256 = str(raw_ref.get("quote_sha256") or "").strip().lower()
        if (
            not standard_no
            or not (clause_no or section_path)
            or not re.fullmatch(r"[0-9a-f]{64}", quote_sha256)
        ):
            return False
        references.append(
            (
                EvidenceReference(
                    standard_no=standard_no,
                    clause_no=clause_no,
                    document_id=document_id,
                    section_path=section_path,
                ),
                quote_sha256,
            )
        )
    if len(
        {
            normalize_document_number(reference.standard_no)
            for reference, _ in references
        }
    ) < 2:
        return False
    return all(
        any(
            source_matches_reference(source, reference)
            and hashlib.sha256(
                (source.quote or "").strip().encode("utf-8")
            ).hexdigest()
            == quote_sha256
            for source in sources
        )
        for reference, quote_sha256 in references
    )
