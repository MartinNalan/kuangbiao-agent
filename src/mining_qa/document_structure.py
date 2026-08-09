from __future__ import annotations

"""Versionable, deterministic structure trees for governed documents."""

from dataclasses import dataclass, replace
import hashlib
import json
import re
from typing import Any, Iterable, Mapping, Sequence

from .structure_parsing import (
    extract_cross_references,
    immediate_parent_number,
    normalize_appendix_number,
    normalize_structure_number,
    parse_line_start_heading,
    structure_level,
)


STRUCTURE_SCHEMA_VERSION = "geowiki.document-structure.v1"
DEFAULT_MINIMUM_LINE_CONFIDENCE = 0.70


def _stable_id(*parts: object, prefix: str) -> str:
    encoded = "\n".join("" if value is None else str(value) for value in parts)
    return f"{prefix}-{hashlib.sha1(encoded.encode('utf-8')).hexdigest()[:16]}"


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SourceLine:
    page: int | None
    source_global_page: int | None
    source_page_ref: str | None
    line_index: int
    text: str
    confidence: float | None = None
    box: tuple[int, int, int, int] | None = None

    @property
    def locator(self) -> str:
        return f"{self.source_page_ref or self.source_global_page or self.page}:{self.line_index}"


@dataclass(frozen=True)
class StructureNode:
    node_id: str
    document_id: str
    standard_no: str | None
    appendix: str
    clause_no: str | None
    title: str
    parent_clause_no: str | None
    level: int
    source_order: int
    page: int | None
    source_global_page: int | None
    source_page_ref: str | None
    line_index: int
    line_confidence: float | None
    line_box: tuple[int, int, int, int] | None
    node_role: str
    raw_heading: str
    raw_heading_sha256: str
    reference_target: str | None = None
    reference_cue: str | None = None
    source_unit_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": STRUCTURE_SCHEMA_VERSION,
            "node_id": self.node_id,
            "document_id": self.document_id,
            "standard_no": self.standard_no,
            "appendix": self.appendix,
            "clause_no": self.clause_no,
            "title": self.title,
            "parent_clause_no": self.parent_clause_no,
            "level": self.level,
            "source_order": self.source_order,
            "page": self.page,
            "source_global_page": self.source_global_page,
            "source_page_ref": self.source_page_ref,
            "line_index": self.line_index,
            "line_confidence": self.line_confidence,
            "line_box": list(self.line_box) if self.line_box else None,
            "node_role": self.node_role,
            "raw_heading": self.raw_heading,
            "raw_heading_sha256": self.raw_heading_sha256,
            "reference_target": self.reference_target,
            "reference_cue": self.reference_cue,
            "source_unit_id": self.source_unit_id,
        }


@dataclass(frozen=True)
class StructureBlock:
    block_id: str
    node_id: str
    document_id: str
    appendix: str
    clause_no: str
    parent_clause_no: str | None
    title: str
    node_role: str
    lines: tuple[SourceLine, ...]

    @property
    def page_start(self) -> int | None:
        return next((line.page for line in self.lines if line.page is not None), None)

    @property
    def page_end(self) -> int | None:
        return next(
            (line.page for line in reversed(self.lines) if line.page is not None),
            None,
        )

    @property
    def source_page_refs(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                line.source_page_ref
                for line in self.lines
                if line.source_page_ref
            )
        )

    @property
    def raw_text(self) -> str:
        return "\n".join(line.text for line in self.lines).strip()


@dataclass(frozen=True)
class StructureAnomaly:
    anomaly_type: str
    severity: str
    appendix: str
    parent_clause_no: str | None
    clause_no: str | None
    detail: str
    node_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "anomaly_type": self.anomaly_type,
            "severity": self.severity,
            "appendix": self.appendix,
            "parent_clause_no": self.parent_clause_no,
            "clause_no": self.clause_no,
            "detail": self.detail,
            "node_ids": list(self.node_ids),
        }


@dataclass(frozen=True)
class DocumentStructure:
    document_id: str
    standard_no: str | None
    nodes: tuple[StructureNode, ...]
    blocks: tuple[StructureBlock, ...]
    anomalies: tuple[StructureAnomaly, ...]

    def with_unit_ids(self, unit_id_by_node: Mapping[str, str]) -> "DocumentStructure":
        nodes = tuple(
            replace(node, source_unit_id=unit_id_by_node.get(node.node_id))
            if node.node_role != "cross_reference"
            else replace(
                node,
                source_unit_id=unit_id_by_node.get(
                    next(
                        (
                            block.node_id
                            for block in self.blocks
                            if node.raw_heading in {line.text for line in block.lines}
                            and block.appendix == node.appendix
                        ),
                        "",
                    )
                ),
            )
            for node in self.nodes
        )
        return replace(self, nodes=nodes)


def source_lines_from_governed_document(payload: Mapping[str, Any]) -> tuple[SourceLine, ...]:
    lines: list[SourceLine] = []
    for page in payload.get("pages") or []:
        page_no = page.get("standard_page")
        global_page = page.get("source_global_page")
        page_ref = page.get("source_page_json")
        source_lines = page.get("lines") or []
        for fallback_index, item in enumerate(source_lines):
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            index = int(item.get("index", fallback_index))
            edge = index < 2 or index >= len(source_lines) - 2
            if edge and (
                re.fullmatch(r"[-—–― ]*\d{1,4}[-—–― ]*", text)
                or text in {"一", "二", "三", "四", "五", "六", "七", "八", "九", "十"}
            ):
                continue
            box_value = item.get("box")
            box = (
                tuple(int(value) for value in box_value)
                if isinstance(box_value, list) and len(box_value) == 4
                else None
            )
            lines.append(
                SourceLine(
                    page=int(page_no) if page_no is not None else None,
                    source_global_page=(
                        int(global_page) if global_page is not None else None
                    ),
                    source_page_ref=str(page_ref) if page_ref else None,
                    line_index=index,
                    text=text,
                    confidence=(
                        float(item["score"]) if item.get("score") is not None else None
                    ),
                    box=box,
                )
            )
    return tuple(lines)


def _appendix_letter(number: str) -> str | None:
    appendix = normalize_appendix_number(number)
    if appendix:
        return appendix[-1]
    clause = normalize_structure_number(number)
    if clause and clause[0].isalpha() and "." in clause:
        return clause.split(".", 1)[0]
    return None


def _node(
    *,
    document_id: str,
    standard_no: str | None,
    appendix: str,
    clause_no: str | None,
    title: str,
    parent_clause_no: str | None,
    level: int,
    source_order: int,
    line: SourceLine,
    node_role: str,
    reference_target: str | None = None,
    reference_cue: str | None = None,
) -> StructureNode:
    identifier = _stable_id(
        STRUCTURE_SCHEMA_VERSION,
        document_id,
        appendix,
        node_role,
        clause_no,
        reference_target,
        line.source_page_ref,
        line.page,
        line.line_index,
        line.text,
        prefix="snode",
    )
    return StructureNode(
        node_id=identifier,
        document_id=document_id,
        standard_no=standard_no,
        appendix=appendix,
        clause_no=clause_no,
        title=title,
        parent_clause_no=parent_clause_no,
        level=level,
        source_order=source_order,
        page=line.page,
        source_global_page=line.source_global_page,
        source_page_ref=line.source_page_ref,
        line_index=line.line_index,
        line_confidence=line.confidence,
        line_box=line.box,
        node_role=node_role,
        raw_heading=line.text,
        raw_heading_sha256=_sha256_text(line.text),
        reference_target=reference_target,
        reference_cue=reference_cue,
    )


def build_document_structure(
    payload: Mapping[str, Any],
    *,
    expected_top_levels: Mapping[str, Sequence[str]] | None = None,
    minimum_line_confidence: float = DEFAULT_MINIMUM_LINE_CONFIDENCE,
) -> DocumentStructure:
    document_id = str(payload.get("document_id") or "").strip()
    bibliographic = payload.get("bibliographic") or {}
    standard_no = str(
        bibliographic.get("standard_code")
        or bibliographic.get("standard_no")
        or ""
    ).strip() or None
    if not document_id:
        raise ValueError("governed document is missing document_id")

    nodes: list[StructureNode] = []
    completed_blocks: list[StructureBlock] = []
    active_appendix: str | None = None
    active_clause: str | None = None
    active_node: StructureNode | None = None
    active_lines: list[SourceLine] = []

    def flush_block() -> None:
        nonlocal active_lines
        if active_node is None or not active_lines:
            active_lines = []
            return
        completed_blocks.append(
            StructureBlock(
                block_id=_stable_id(
                    STRUCTURE_SCHEMA_VERSION,
                    active_node.node_id,
                    *(line.locator for line in active_lines),
                    prefix="sblock",
                ),
                node_id=active_node.node_id,
                document_id=document_id,
                appendix=active_node.appendix,
                clause_no=active_node.clause_no or active_node.appendix,
                parent_clause_no=active_node.parent_clause_no,
                title=active_node.title,
                node_role=active_node.node_role,
                lines=tuple(active_lines),
            )
        )
        active_lines = []

    for line in source_lines_from_governed_document(payload):
        candidate = parse_line_start_heading(line.text)
        accepted: StructureNode | None = None
        heading_span: tuple[tuple[int, int], ...] = ()
        if candidate and candidate.role == "appendix_heading":
            flush_block()
            active_appendix = candidate.normalized_number
            active_clause = active_appendix
            accepted = _node(
                document_id=document_id,
                standard_no=standard_no,
                appendix=active_appendix,
                clause_no=active_appendix,
                title=candidate.title,
                parent_clause_no=None,
                level=0,
                source_order=len(nodes) + 1,
                line=line,
                node_role="appendix_heading",
            )
            heading_span = ((candidate.number_start, candidate.number_end),)
        elif candidate and active_appendix and candidate.reliable:
            confidence_ok = (
                line.confidence is None or line.confidence >= minimum_line_confidence
            )
            appendix_letter = active_appendix[-1]
            candidate_letter = _appendix_letter(candidate.normalized_number)
            if confidence_ok and (
                candidate.role in {"table_heading", "figure_heading"}
                or candidate_letter == appendix_letter
            ):
                flush_block()
                if candidate.role == "heading":
                    parent = immediate_parent_number(candidate.normalized_number)
                    active_clause = candidate.normalized_number
                else:
                    parent = active_clause or active_appendix
                accepted = _node(
                    document_id=document_id,
                    standard_no=standard_no,
                    appendix=active_appendix,
                    clause_no=candidate.normalized_number,
                    title=candidate.title,
                    parent_clause_no=parent,
                    level=(
                        structure_level(candidate.normalized_number)
                        if candidate.role == "heading"
                        else structure_level(active_clause or active_appendix) + 1
                    ),
                    source_order=len(nodes) + 1,
                    line=line,
                    node_role=candidate.role,
                )
                heading_span = ((candidate.number_start, candidate.number_end),)
        if accepted is not None:
            nodes.append(accepted)
            active_node = accepted
            active_lines = [line]
        elif active_node is not None:
            active_lines.append(line)

        if active_appendix:
            for reference in extract_cross_references(
                line.text,
                exclude_spans=heading_span,
            ):
                nodes.append(
                    _node(
                        document_id=document_id,
                        standard_no=standard_no,
                        appendix=active_appendix,
                        clause_no=None,
                        title="",
                        parent_clause_no=active_clause or active_appendix,
                        level=(
                            structure_level(active_clause or active_appendix) + 1
                        ),
                        source_order=len(nodes) + 1,
                        line=line,
                        node_role="cross_reference",
                        reference_target=reference.normalized_number,
                        reference_cue=reference.cue,
                    )
                )
    flush_block()
    anomalies = detect_structure_anomalies(
        nodes,
        expected_top_levels=expected_top_levels,
    )
    return DocumentStructure(
        document_id=document_id,
        standard_no=standard_no,
        nodes=tuple(nodes),
        blocks=tuple(completed_blocks),
        anomalies=tuple(anomalies),
    )


def detect_structure_anomalies(
    nodes: Iterable[StructureNode],
    *,
    expected_top_levels: Mapping[str, Sequence[str]] | None = None,
) -> list[StructureAnomaly]:
    headings = [node for node in nodes if node.node_role == "heading"]
    roots = {
        node.clause_no
        for node in nodes
        if node.node_role == "appendix_heading" and node.clause_no
    }
    by_clause: dict[tuple[str, str], list[StructureNode]] = {}
    for node in headings:
        if node.clause_no:
            by_clause.setdefault((node.appendix, node.clause_no), []).append(node)
    anomalies: list[StructureAnomaly] = []
    for (appendix, clause), values in sorted(by_clause.items()):
        if len(values) > 1:
            anomalies.append(
                StructureAnomaly(
                    anomaly_type="duplicate_heading",
                    severity="error",
                    appendix=appendix,
                    parent_clause_no=values[0].parent_clause_no,
                    clause_no=clause,
                    detail=f"heading {clause} occurs {len(values)} times",
                    node_ids=tuple(node.node_id for node in values),
                )
            )
    known = roots | {node.clause_no for node in headings if node.clause_no}
    for node in headings:
        if node.parent_clause_no and node.parent_clause_no not in known:
            anomalies.append(
                StructureAnomaly(
                    anomaly_type="orphan_heading",
                    severity="error",
                    appendix=node.appendix,
                    parent_clause_no=node.parent_clause_no,
                    clause_no=node.clause_no,
                    detail="immediate parent heading is absent",
                    node_ids=(node.node_id,),
                )
            )
    sibling_groups: dict[tuple[str, str | None], list[StructureNode]] = {}
    for node in headings:
        sibling_groups.setdefault((node.appendix, node.parent_clause_no), []).append(node)
    for (appendix, parent), siblings in sibling_groups.items():
        numeric: list[tuple[int, StructureNode]] = []
        for node in siblings:
            final = str(node.clause_no or "").rsplit(".", 1)[-1]
            if final.isdigit():
                numeric.append((int(final), node))
        observed = [value for value, _ in numeric]
        if observed != sorted(observed):
            anomalies.append(
                StructureAnomaly(
                    anomaly_type="out_of_order_siblings",
                    severity="error",
                    appendix=appendix,
                    parent_clause_no=parent,
                    clause_no=None,
                    detail=f"observed sibling order is {observed}",
                    node_ids=tuple(node.node_id for _, node in numeric),
                )
            )
        if len(set(observed)) == len(observed) and len(observed) >= 2:
            missing = sorted(set(range(min(observed), max(observed) + 1)) - set(observed))
            if missing:
                anomalies.append(
                    StructureAnomaly(
                        anomaly_type="sibling_number_gap",
                        severity="warning",
                        appendix=appendix,
                        parent_clause_no=parent,
                        clause_no=None,
                        detail=f"missing sibling numbers: {missing}",
                        node_ids=tuple(node.node_id for _, node in numeric),
                    )
                )
    for raw_appendix, raw_expected in (expected_top_levels or {}).items():
        appendix = normalize_appendix_number(raw_appendix)
        if appendix is None:
            raise ValueError(f"invalid expected appendix: {raw_appendix!r}")
        expected = {
            normalized
            for value in raw_expected
            if (normalized := normalize_structure_number(value)) is not None
        }
        observed = {
            node.clause_no
            for node in headings
            if node.appendix == appendix and node.parent_clause_no == appendix
        }
        missing = sorted(expected - observed)
        unexpected = sorted(observed - expected)
        if missing:
            anomalies.append(
                StructureAnomaly(
                    anomaly_type="missing_expected_heading",
                    severity="error",
                    appendix=appendix,
                    parent_clause_no=appendix,
                    clause_no=None,
                    detail=f"missing expected headings: {missing}",
                )
            )
        if unexpected:
            anomalies.append(
                StructureAnomaly(
                    anomaly_type="unexpected_top_level_heading",
                    severity="warning",
                    appendix=appendix,
                    parent_clause_no=appendix,
                    clause_no=None,
                    detail=f"unexpected top-level headings: {unexpected}",
                )
            )
    return anomalies


def enumerate_children(
    structure: DocumentStructure,
    parent: str,
    *,
    expected_numbers: Sequence[str] | None = None,
) -> dict[str, Any]:
    normalized_parent = (
        normalize_appendix_number(parent)
        or normalize_structure_number(parent)
    )
    if normalized_parent is None:
        raise ValueError(f"invalid structure parent: {parent!r}")
    items = [
        node
        for node in structure.nodes
        if node.node_role == "heading"
        and node.parent_clause_no == normalized_parent
    ]
    expected = {
        value
        for raw in (expected_numbers or ())
        if (value := normalize_structure_number(raw)) is not None
    }
    observed = {node.clause_no for node in items if node.clause_no}
    relevant_errors = [
        anomaly
        for anomaly in structure.anomalies
        if anomaly.severity == "error"
        and (
            anomaly.parent_clause_no == normalized_parent
            or anomaly.clause_no in observed
        )
    ]
    missing = sorted(expected - observed)
    complete = not relevant_errors and not missing and (
        not expected or observed == expected
    )
    return {
        "schema_version": STRUCTURE_SCHEMA_VERSION,
        "document_id": structure.document_id,
        "standard_no": structure.standard_no,
        "parent": normalized_parent,
        "complete": complete,
        "expected_numbers": sorted(expected),
        "items": [node.to_dict() for node in items],
        "missing_numbers": missing,
        "anomalies": [item.to_dict() for item in relevant_errors],
    }


def stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
