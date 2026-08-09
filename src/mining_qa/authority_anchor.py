from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import re
from typing import Any, Iterable
import unicodedata

from .mnr_policy_allowlist import normalize_document_number
from .query_classification import is_pure_document_status_question


AUTHORITY_ANCHOR_NONE = "none"
AUTHORITY_ANCHOR_STRICT = "strict_authority"
AUTHORITY_ANCHOR_STATUS = "status_lookup"
AUTHORITY_ANCHOR_RELATION = "comparison_or_relation"
AUTHORITY_ANCHOR_INCIDENTAL = "incidental_mention"

_RELATION_MARKERS = (
    "比较",
    "区别",
    "差异",
    "异同",
    "关系",
    "关联",
    "衔接",
    "同时适用",
    "哪个优先",
    "优先适用",
    "相对于",
)
_STRICT_MARKERS = (
    "严格依据",
    "仅依据",
    "只依据",
    "请依据",
    "必须依据",
    "以该标准为准",
    "按照该标准",
    "根据该标准",
)
_BOUND_AUTHORITY_DIRECTIVES = (
    "严格依据",
    "仅依据",
    "只依据",
    "必须依据",
    "请依据",
    "请根据",
    "依据",
    "根据",
    "按照",
    "按",
    "以",
)
_DIRECT_PROVISION_MARKERS = (
    "如何规定",
    "怎么规定",
    "怎样规定",
    "规定了什么",
    "具体规定",
    "具体要求",
    "条款内容",
)
_CLAUSE_MARKER_RE = re.compile(
    r"第\s*(?:\d+(?:\.\d+)*|[零〇一二三四五六七八九十百两]+)\s*(?:条|款|项|章|节)",
    flags=re.IGNORECASE,
)
_ARABIC_CLAUSE_RE = re.compile(
    r"第\s*(?P<value>\d+(?:\.\d+)*)\s*(?:条|款|项|章|节)",
    flags=re.IGNORECASE,
)
_CHINESE_CLAUSE_RE = re.compile(
    r"第\s*(?P<value>[零〇一二三四五六七八九十百两]+)\s*(?:条|款|项|章|节)"
)
_LETTER_CLAUSE_RE = re.compile(
    r"(?<![A-Z0-9/])(?P<value>[A-Z]\.\d+(?:\.\d+)*)\s*(?:条|款|项|章|节)?",
    flags=re.IGNORECASE,
)
_BARE_HIERARCHICAL_CLAUSE_RE = re.compile(
    # A bare locator has to contain at least two hierarchy separators.  A
    # one-dot value (for example 6.5 tonnes or 1.5%) is an ordinary decimal,
    # not enough evidence of a structural clause on its own.
    r"(?<![A-Z0-9./%+-])(?P<value>\d+(?:\.\d+){2,})"
    r"(?!\.\d)(?![A-Z0-9/%+-])",
    flags=re.IGNORECASE,
)
_SOURCE_ARABIC_RE = re.compile(r"(?<![A-Z0-9/-])(?:[A-Z]\.)?\d+(?:\.\d+)*(?![A-Z0-9/-])", re.IGNORECASE)


@dataclass(frozen=True)
class AuthorityReference:
    """One inseparable document-and-clause authority reference.

    Keeping the two fields in one value prevents a request containing several
    standards and several clauses from being widened into a Cartesian product.
    """

    standard_no: str
    clause_no: str

    def to_payload(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class AuthorityAnchor:
    mode: str = AUTHORITY_ANCHOR_NONE
    standard_numbers: tuple[str, ...] = ()
    clause_refs: tuple[str, ...] = ()
    authority_refs: tuple[AuthorityReference, ...] = ()
    scope_origin: str = "none"

    @property
    def is_strict(self) -> bool:
        return self.mode == AUTHORITY_ANCHOR_STRICT

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


class AuthorityScopeConflict(ValueError):
    """The public hard scope contradicts an explicit scope in the question."""


@dataclass(frozen=True)
class AuthorityCatalogDecision:
    anchor: AuthorityAnchor
    proceed: bool
    filter_standard_numbers: tuple[str, ...] = ()
    matched_standard_numbers: tuple[str, ...] = ()
    missing_standard_numbers: tuple[str, ...] = ()
    blocked_standard_numbers: tuple[str, ...] = ()
    reason: str | None = None
    knowledge_snapshot: dict[str, str] | None = None

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["anchor"] = self.anchor.to_payload()
        return payload


def classify_authority_anchor(
    question: str,
    standard_numbers: Iterable[str],
    *,
    scope_origin: str,
) -> AuthorityAnchor:
    numbers = tuple(
        dict.fromkeys(
            normalized
            for value in standard_numbers
            if (normalized := normalize_document_number(value).upper())
        )
    )
    if not numbers or scope_origin != "user":
        return AuthorityAnchor(scope_origin=scope_origin)

    compact = re.sub(r"\s+", "", question or "")
    # Clause recognition runs on a normalized *copy*.  ``question`` remains
    # byte-for-byte untouched for audit, retrieval and answer generation.
    # A naked hierarchy such as 6.5.3 is only admitted here when exactly one
    # document number was explicitly extracted from the user's text.  With
    # several documents the numeric locator cannot be paired reliably.
    clauses = extract_requested_clause_refs(
        question,
        allow_bare_hierarchy=len(numbers) == 1,
    )
    if is_pure_document_status_question(question):
        mode = AUTHORITY_ANCHOR_STATUS
    elif any(marker in compact for marker in _RELATION_MARKERS):
        mode = AUTHORITY_ANCHOR_RELATION
    elif (
        any(marker in compact for marker in _STRICT_MARKERS)
        or _has_bound_authority_directive(compact, numbers)
        or bool(clauses)
        or (
            any(marker in compact for marker in _DIRECT_PROVISION_MARKERS)
            and bool(_CLAUSE_MARKER_RE.search(compact) or numbers)
        )
    ):
        mode = AUTHORITY_ANCHOR_STRICT
    else:
        mode = AUTHORITY_ANCHOR_INCIDENTAL
    authority_refs = _explicit_multi_document_clause_refs(
        question,
        numbers,
        clauses,
    )
    return AuthorityAnchor(
        mode=mode,
        standard_numbers=numbers,
        clause_refs=clauses,
        authority_refs=authority_refs,
        scope_origin=scope_origin,
    )


def evaluate_authority_catalog(
    anchor: AuthorityAnchor,
    catalog_items: Iterable[Any],
) -> AuthorityCatalogDecision:
    if not anchor.is_strict:
        return AuthorityCatalogDecision(anchor=anchor, proceed=True)

    items = list(catalog_items)
    matched: list[str] = []
    missing: list[str] = []
    blocked: list[str] = []
    eligible: list[str] = []
    for requested in anchor.standard_numbers:
        normalized_requested = normalize_document_number(requested)
        matches = [
            item
            for item in items
            if normalize_document_number(_item_value(item, "standard_no"))
            == normalized_requested
        ]
        if not matches:
            missing.append(requested)
            continue
        matched.append(requested)
        answerable = [item for item in matches if _catalog_item_can_answer(item)]
        if not answerable:
            blocked.append(requested)
            continue
        eligible.append(requested)

    if missing:
        reason = "当前知识库无法核验用户指定的标准号：" + "、".join(missing)
    elif blocked:
        reason = "用户指定的标准已收录，但当前不能作为回答依据：" + "、".join(blocked)
    else:
        reason = None
    proceed = not missing and not blocked and len(eligible) == len(anchor.standard_numbers)
    return AuthorityCatalogDecision(
        anchor=anchor,
        proceed=proceed,
        filter_standard_numbers=tuple(eligible) if proceed else (),
        matched_standard_numbers=tuple(matched),
        missing_standard_numbers=tuple(missing),
        blocked_standard_numbers=tuple(blocked),
        reason=reason,
    )


def _has_bound_authority_directive(compact: str, standard_numbers: Iterable[str]) -> bool:
    """Detect instructions that directly bind an action to a named document.

    A bare document mention remains incidental. Phrases such as ``根据DZ/T``
    and ``按照《GB/T...》`` are strict because falling back to another document
    would silently change the user's requested authority.
    """

    for standard_no in standard_numbers:
        target = re.sub(r"\s+", "", str(standard_no or ""))
        if not target:
            continue
        offset = 0
        while True:
            index = compact.find(target, offset)
            if index < 0:
                break
            prefix = compact[max(0, index - 12) : index].rstrip("《（([【")
            if any(prefix.endswith(marker) for marker in _BOUND_AUTHORITY_DIRECTIVES):
                return True
            offset = index + len(target)
    return False


def strict_sources_satisfy_anchor(
    anchor: AuthorityAnchor,
    sources: Iterable[Any],
) -> bool:
    if not anchor.is_strict:
        return True
    source_items = list(sources)
    if not source_items:
        return False
    allowed = {
        normalize_document_number(value)
        for value in anchor.standard_numbers
        if normalize_document_number(value)
    }
    source_numbers = [
        normalize_document_number(_item_value(source, "standard_no"))
        for source in source_items
    ]
    if not source_numbers or any(not value or value not in allowed for value in source_numbers):
        return False
    if not allowed.issubset(set(source_numbers)):
        return False
    if anchor.authority_refs:
        observed = {
            (
                normalize_document_number(_item_value(source, "standard_no")),
                normalize_clause_ref(
                    _item_value(source, "chapter")
                    or _item_value(source, "clause_no")
                    or _item_value(source, "section_path")
                ),
            )
            for source in source_items
        }
        expected = {
            (
                normalize_document_number(reference.standard_no),
                normalize_clause_ref(reference.clause_no),
            )
            for reference in anchor.authority_refs
        }
        return expected.issubset(observed) and observed.issubset(expected)
    # Several named documents plus several marked clauses are not two
    # independent sets.  If syntax analysis could not preserve their pairs,
    # accepting a source merely because both sets appear would also accept the
    # clauses after they were swapped between documents.  Fail closed instead
    # of constructing an implicit Cartesian product.
    if len(allowed) > 1 and anchor.clause_refs:
        return False
    if not anchor.clause_refs:
        return True
    source_refs = tuple(
        ref
        for source in source_items
        for ref in extract_source_clause_refs(
            str(
                _item_value(source, "chapter")
                or _item_value(source, "clause_no")
                or _item_value(source, "section_path")
                or ""
            )
        )
    )
    return all(any(_clause_ref_matches(target, actual) for actual in source_refs) for target in anchor.clause_refs)


def filter_sources_to_anchor(anchor: AuthorityAnchor, sources: Iterable[Any]) -> list[Any]:
    source_items = list(sources)
    if not anchor.is_strict:
        return source_items
    allowed = {
        normalize_document_number(value)
        for value in anchor.standard_numbers
        if normalize_document_number(value)
    }
    filtered = [
        source
        for source in source_items
        if normalize_document_number(_item_value(source, "standard_no")) in allowed
    ]
    if not anchor.authority_refs:
        return filtered
    allowed_refs = {
        (
            normalize_document_number(reference.standard_no),
            normalize_clause_ref(reference.clause_no),
        )
        for reference in anchor.authority_refs
    }
    return [
        source
        for source in filtered
        if (
            normalize_document_number(_item_value(source, "standard_no")),
            normalize_clause_ref(
                _item_value(source, "chapter")
                or _item_value(source, "clause_no")
                or _item_value(source, "section_path")
            ),
        )
        in allowed_refs
    ]


def authority_anchor_from_filters(
    filters: Mapping[str, Any] | None,
) -> AuthorityAnchor | None:
    """Compile the public hard scope without separating standard/clause pairs."""

    value = filters or {}
    raw_numbers = value.get("standard_numbers")
    if isinstance(raw_numbers, str):
        numbers = (raw_numbers.strip(),) if raw_numbers.strip() else ()
    elif isinstance(raw_numbers, (list, tuple)):
        numbers = tuple(
            dict.fromkeys(str(item).strip() for item in raw_numbers if str(item).strip())
        )
    else:
        numbers = ()
    numbers = tuple(
        dict.fromkeys(
            normalized
            for item in numbers
            if (normalized := normalize_document_number(item).upper())
        )
    )
    raw_refs = list(value.get("authority_refs") or [])
    for raw_range in value.get("clause_ranges") or []:
        if not isinstance(raw_range, Mapping):
            raise ValueError("each clause_ranges item must be an object")
        standard_no = str(raw_range.get("standard_no") or "").strip()
        for clause_no in _expand_clause_range(
            raw_range.get("start_clause"),
            raw_range.get("end_clause"),
        ):
            raw_refs.append(
                {"standard_no": standard_no, "clause_no": clause_no}
            )
    refs = (
        authority_references_from_filters({"authority_refs": raw_refs})
        if raw_refs
        else ()
    )
    if refs:
        ref_numbers = tuple(
            dict.fromkeys(reference.standard_no for reference in refs)
        )
        if numbers and not set(ref_numbers).issubset(set(numbers)):
            raise ValueError("authority_refs conflict with standard_numbers")
        numbers = numbers or ref_numbers
    if not numbers:
        return None
    return AuthorityAnchor(
        mode=AUTHORITY_ANCHOR_STRICT,
        standard_numbers=numbers,
        clause_refs=tuple(reference.clause_no for reference in refs),
        authority_refs=refs,
        scope_origin="request_filter",
    )


def pair_single_standard_clause_refs(anchor: AuthorityAnchor) -> AuthorityAnchor:
    """Make an unambiguous one-document clause scope explicit as pairs."""

    if (
        anchor.authority_refs
        or len(anchor.standard_numbers) != 1
        or not anchor.clause_refs
    ):
        return anchor
    references = tuple(
        AuthorityReference(
            standard_no=normalize_document_number(anchor.standard_numbers[0]).upper(),
            clause_no=normalize_clause_ref(clause_no),
        )
        for clause_no in anchor.clause_refs
        if normalize_clause_ref(clause_no)
    )
    return AuthorityAnchor(
        mode=anchor.mode,
        standard_numbers=tuple(
            dict.fromkeys(reference.standard_no for reference in references)
        ),
        clause_refs=tuple(reference.clause_no for reference in references),
        authority_refs=references,
        scope_origin=anchor.scope_origin,
    )


def _explicit_multi_document_clause_refs(
    text: str,
    standard_numbers: tuple[str, ...],
    clause_refs: tuple[str, ...],
) -> tuple[AuthorityReference, ...]:
    """Pair only clauses explicitly attached to each named document.

    The recognition copy is normalized and compacted solely for locating
    syntax.  Each document occurrence owns the marked clauses between it and
    the next document occurrence.  Pairing succeeds only when every named
    document owns at least one clause and every extracted clause participates;
    partial or ambiguous parses return no pairs and are rejected by the strict
    source gate rather than widened.
    """

    if len(standard_numbers) < 2 or not clause_refs:
        return ()
    compact = normalize_document_number(
        normalize_clause_recognition_text(text)
    ).upper()
    occurrences: list[tuple[int, int, str]] = []
    normalized_numbers = tuple(
        normalize_document_number(value).upper()
        for value in standard_numbers
        if normalize_document_number(value)
    )
    if len(normalized_numbers) != len(standard_numbers):
        return ()
    for standard_no in normalized_numbers:
        matches = list(re.finditer(re.escape(standard_no), compact))
        if not matches:
            return ()
        occurrences.extend(
            (match.start(), match.end(), standard_no) for match in matches
        )
    occurrences.sort()

    references: list[AuthorityReference] = []
    standards_with_clauses: set[str] = set()
    paired_clauses: list[str] = []
    for index, (_, end, standard_no) in enumerate(occurrences):
        next_start = (
            occurrences[index + 1][0]
            if index + 1 < len(occurrences)
            else len(compact)
        )
        segment = compact[end:next_start]
        segment_clauses = extract_requested_clause_refs(
            segment,
            allow_bare_hierarchy=False,
        )
        if not segment_clauses:
            continue
        standards_with_clauses.add(standard_no)
        for clause_no in segment_clauses:
            normalized_clause = normalize_clause_ref(clause_no)
            if not normalized_clause:
                continue
            paired_clauses.append(normalized_clause)
            references.append(
                AuthorityReference(
                    standard_no=standard_no,
                    clause_no=normalized_clause,
                )
            )

    expected_clauses = {
        normalized
        for value in clause_refs
        if (normalized := normalize_clause_ref(value))
    }
    if (
        standards_with_clauses != set(normalized_numbers)
        or set(paired_clauses) != expected_clauses
    ):
        return ()
    return tuple(dict.fromkeys(references))


def merge_authority_scopes(
    question_anchor: AuthorityAnchor,
    filter_anchor: AuthorityAnchor | None,
) -> AuthorityAnchor:
    """Combine request filters with explicit question scope without widening.

    Public filters are hard constraints, but they must not silently replace an
    equally hard scope written in the natural-language question.  A compatible
    filter may narrow an otherwise document-only question to exact paired
    clauses; an exact clause written in the question remains exact when the
    filter merely repeats its document.
    """

    question_anchor = pair_single_standard_clause_refs(question_anchor)
    if filter_anchor is None:
        return question_anchor
    filter_anchor = pair_single_standard_clause_refs(filter_anchor)
    if not question_anchor.is_strict:
        return filter_anchor

    question_numbers = {
        normalize_document_number(value).upper()
        for value in question_anchor.standard_numbers
        if normalize_document_number(value)
    }
    filter_numbers = {
        normalize_document_number(value).upper()
        for value in filter_anchor.standard_numbers
        if normalize_document_number(value)
    }
    if question_numbers != filter_numbers:
        raise AuthorityScopeConflict(
            "request filters conflict with the explicit standard scope in question"
        )

    question_refs = tuple(question_anchor.authority_refs)
    filter_refs = tuple(filter_anchor.authority_refs)
    if question_refs and filter_refs and set(question_refs) != set(filter_refs):
        raise AuthorityScopeConflict(
            "request filters conflict with the explicit clause scope in question"
        )
    effective_refs = question_refs or filter_refs
    return AuthorityAnchor(
        mode=AUTHORITY_ANCHOR_STRICT,
        standard_numbers=tuple(sorted(question_numbers)),
        clause_refs=tuple(reference.clause_no for reference in effective_refs),
        authority_refs=effective_refs,
        scope_origin="merged",
    )


def _expand_clause_range(start: object, end: object) -> tuple[str, ...]:
    start_value = normalize_clause_ref(start)
    end_value = normalize_clause_ref(end)
    start_match = re.fullmatch(r"(?P<prefix>(?:[A-Z]\.)?(?:\d+\.)*)(?P<n>\d+)", start_value)
    end_match = re.fullmatch(r"(?P<prefix>(?:[A-Z]\.)?(?:\d+\.)*)(?P<n>\d+)", end_value)
    if not start_match or not end_match:
        raise ValueError("clause range endpoints must be numeric structural clauses")
    if start_match.group("prefix") != end_match.group("prefix"):
        raise ValueError("clause range endpoints must share one direct parent")
    first = int(start_match.group("n"))
    last = int(end_match.group("n"))
    if first > last or last - first + 1 > 50:
        raise ValueError("clause range must be ascending and contain at most 50 leaves")
    prefix = start_match.group("prefix")
    return tuple(f"{prefix}{number}" for number in range(first, last + 1))


def normalize_clause_recognition_text(text: object) -> str:
    """Return a controlled recognition copy without rewriting user content.

    This normalization is deliberately narrower than general query rewriting:
    it makes Unicode-equivalent digits and hierarchy separators comparable,
    removes invisible controls, and otherwise preserves the sentence so that
    contextual false-positive guards can still inspect it.
    """

    normalized = unicodedata.normalize("NFKC", str(text or ""))
    normalized = "".join(
        character
        for character in normalized
        if unicodedata.category(character) not in {"Cf", "Cc"}
    )
    normalized = normalized.translate(
        str.maketrans(
            {
                "。": ".",
                "．": ".",
                "﹒": ".",
            }
        )
    )
    # OCR and layout extraction may introduce spaces immediately around a
    # hierarchy separator (``6. 5. 3`` or ``C. 10``).  Collapse only that
    # locally provable structural shape; do not compact the whole question.
    return re.sub(r"(?<=[A-Z0-9])\s*\.\s*(?=\d)", ".", normalized, flags=re.I)


def extract_requested_clause_refs(
    text: str,
    *,
    allow_bare_hierarchy: bool = False,
) -> tuple[str, ...]:
    """Extract structural locators from a normalized recognition copy.

    Marked forms (``第6.5.3条`` and appendix forms such as ``C.10``) carry
    their own structural signal.  A naked numeric hierarchy does not, so the
    caller must explicitly assert that it can be bound to a named document or
    a public paired authority reference.
    """

    recognition_text = normalize_clause_recognition_text(text)
    refs: list[str] = []
    for match in _ARABIC_CLAUSE_RE.finditer(recognition_text):
        refs.append(normalize_clause_ref(match.group("value")))
    for match in _CHINESE_CLAUSE_RE.finditer(recognition_text):
        number = _chinese_integer(match.group("value"))
        if number is not None:
            refs.append(str(number))
    for match in _LETTER_CLAUSE_RE.finditer(recognition_text):
        refs.append(normalize_clause_ref(match.group("value")))
    if allow_bare_hierarchy:
        for match in _BARE_HIERARCHICAL_CLAUSE_RE.finditer(recognition_text):
            if _bare_hierarchy_is_non_clause(
                recognition_text,
                match.start("value"),
                match.end("value"),
                match.group("value"),
            ):
                continue
            refs.append(normalize_clause_ref(match.group("value")))
    return tuple(dict.fromkeys(ref for ref in refs if ref))


def _bare_hierarchy_is_non_clause(
    text: str,
    start: int,
    end: int,
    value: str,
) -> bool:
    """Reject high-confidence date/version/quantity lookalikes.

    This is not a semantic guesser.  It only blocks shapes that have explicit
    non-structural evidence; everything else still needs the caller's unique
    document binding before it can become an Authority Reference.
    """

    left = re.sub(r"\s+", "", text[max(0, start - 12) : start]).lower()
    right = re.sub(r"\s+", "", text[end : end + 12]).lower()
    if re.search(
        r"(?:(?:软件|程序|客户端|系统|文档)?(?:版本|版本号|版次|修订版)"
        r"|(?:软件|程序|客户端|系统)?(?:升级|更新)(?:到|至|为)"
        r"|version|ver|v)(?:号)?(?:为|是|[:=])?$",
        left,
        flags=re.I,
    ):
        return True
    if re.search(
        r"(?:日期|时间|ip(?:地址)?|互联网协议地址|坐标)(?:为|是|[:=])?$",
        left,
        flags=re.I,
    ):
        return True
    if re.match(r"(?:版本|版本号|版次|修订版)(?:[，,.。；;：:]|$)", right):
        return True
    if right.startswith(
        (
            "%",
            "％",
            ":",
            "：",
            "∶",
            "吨",
            "万吨",
            "亿吨",
            "kg",
            "g",
            "克",
            "米",
            "m3",
            "m³",
        )
    ):
        return True

    parts = value.split(".")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        year, month, day = (int(part) for part in parts)
        if 1900 <= year <= 2199 and 1 <= month <= 12 and 1 <= day <= 31:
            return True
    return False


def extract_source_clause_refs(text: str) -> tuple[str, ...]:
    requested = list(extract_requested_clause_refs(text))
    requested.extend(
        normalize_clause_ref(match.group(0))
        for match in _SOURCE_ARABIC_RE.finditer(text or "")
    )
    return tuple(dict.fromkeys(ref for ref in requested if ref))


def normalize_clause_ref(value: object) -> str:
    """Normalize a structural clause locator without losing hierarchy depth.

    The normalizer accepts common user-facing forms such as ``第６．５．３条``,
    ``6。5。3`` and ``C． 10``.  Both requested values and stored structural
    fields pass through this function, so Chinese-numbered legal provisions
    remain exactly addressable as well.  It deliberately never truncates
    ``6.5.3`` to its parent ``6.5``.
    """

    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        character
        for character in text
        if unicodedata.category(character) not in {"Cf", "Cc"}
    )
    text = text.translate(
        str.maketrans(
            {
                "。": ".",
                "．": ".",
                "﹒": ".",
                "·": ".",
            }
        )
    )
    text = re.sub(r"\s+", "", text).upper()
    text = text.strip("《》()（）[]【】,:：;；?？")
    text = text.rstrip(".、")

    wrapped = re.fullmatch(
        r"第(?P<value>.+?)(?:条|款|项|章|节)",
        text,
        flags=re.IGNORECASE,
    )
    if wrapped:
        text = wrapped.group("value")
    else:
        text = re.sub(r"(?:条|款|项|章|节)$", "", text)
    text = text.rstrip(".、")

    if re.fullmatch(r"[零〇一二三四五六七八九十百两]+", text):
        number = _chinese_integer(text)
        return str(number) if number is not None else ""
    if re.fullmatch(r"(?:[A-Z]\.)?\d+(?:\.\d+)*", text):
        return text
    return text


def authority_references_from_filters(
    filters: Mapping[str, Any] | None,
) -> tuple[AuthorityReference, ...]:
    """Compile the internal exact-scope filter into validated reference pairs.

    ``authority_refs`` is the canonical representation.  A single standard
    combined with one or more clauses is accepted for compatibility, as are
    equal-length standard/clause lists (paired by position).  Ambiguous list
    shapes fail closed instead of being expanded into a Cartesian product.
    """

    value = filters or {}
    if "authority_refs" in value:
        raw_refs = value.get("authority_refs")
        if not isinstance(raw_refs, (list, tuple)) or not raw_refs:
            raise ValueError("authority_refs must be a non-empty list of pairs")
        pairs: list[tuple[object, object]] = []
        for raw_ref in raw_refs:
            if not isinstance(raw_ref, Mapping):
                raise ValueError("each authority_refs item must be an object")
            pairs.append((raw_ref.get("standard_no"), raw_ref.get("clause_no")))
    else:
        raw_clauses = _filter_values(value.get("clause_no"), "clause_no")
        if not raw_clauses:
            return ()
        raw_standards = _filter_values(value.get("standard_no"), "standard_no")
        if not raw_standards:
            raise ValueError("clause_no requires a paired standard_no")
        if len(raw_standards) == 1:
            pairs = [(raw_standards[0], clause) for clause in raw_clauses]
        elif len(raw_standards) == len(raw_clauses):
            pairs = list(zip(raw_standards, raw_clauses, strict=True))
        else:
            raise ValueError(
                "multiple standard_no and clause_no values require explicit authority_refs"
            )

    references: list[AuthorityReference] = []
    seen: set[tuple[str, str]] = set()
    for raw_standard, raw_clause in pairs:
        standard_no = normalize_document_number(raw_standard).upper()
        clause_no = normalize_clause_ref(raw_clause)
        if not standard_no or not clause_no:
            raise ValueError("authority reference fields must be non-empty")
        key = (standard_no, clause_no)
        if key in seen:
            continue
        seen.add(key)
        references.append(
            AuthorityReference(standard_no=standard_no, clause_no=clause_no)
        )
    if not references or len(references) > 50:
        raise ValueError("authority reference count must be between 1 and 50")
    return tuple(references)


def canonical_authority_filters(filters: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return filters with an unambiguous, normalized exact-authority scope."""

    canonical = dict(filters or {})
    references = authority_references_from_filters(canonical)
    if not references:
        return canonical
    canonical["authority_refs"] = [reference.to_payload() for reference in references]
    canonical.pop("clause_no", None)
    standard_numbers = tuple(
        dict.fromkeys(reference.standard_no for reference in references)
    )
    canonical["standard_no"] = (
        standard_numbers[0] if len(standard_numbers) == 1 else list(standard_numbers)
    )
    return canonical


def _catalog_item_can_answer(item: Any) -> bool:
    status = str(_item_value(item, "status") or "").strip().lower()
    if any(marker in status for marker in ("废止", "失效", "repealed", "withdrawn")):
        return False
    return bool(_item_value(item, "can_answer"))


def _item_value(item: Any, name: str) -> Any:
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def _clause_ref_matches(target: str, actual: str) -> bool:
    target = normalize_clause_ref(target)
    actual = normalize_clause_ref(actual)
    return actual == target or actual.startswith(target + ".")


def _filter_values(value: object, field_name: str) -> list[object]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ValueError(f"{field_name} must be a string or list")


def _chinese_integer(value: str) -> int | None:
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    units = {"十": 10, "百": 100}
    if not value:
        return None
    if all(char in digits for char in value):
        return int("".join(str(digits[char]) for char in value))
    total = 0
    current = 0
    for char in value:
        if char in digits:
            current = digits[char]
        elif char in units:
            unit = units[char]
            total += (current or 1) * unit
            current = 0
        else:
            return None
    return total + current
