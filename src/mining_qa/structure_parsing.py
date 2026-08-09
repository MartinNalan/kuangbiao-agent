from __future__ import annotations

"""Deterministic parsing primitives for standard-document structure.

The functions in this module deliberately keep citation text untouched.  Only
the structural-number metadata is normalised.  A line-start heading and an
inline cross-reference are different concepts and are therefore parsed by
different functions.
"""

from dataclasses import dataclass
import re
import unicodedata


_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_TOKEN_BODY = (
    r"(?:[0-9０-９]+|[A-ZＡ-Ｚ])"
    r"(?:\s*[.．]\s*[0-9０-９A-ZＡ-Ｚ]+){0,8}"
)
_TOKEN_AT_START = re.compile(rf"^(?P<number>{_TOKEN_BODY})")
_TOKEN_ANYWHERE = re.compile(rf"(?P<number>{_TOKEN_BODY})")
_APPENDIX_AT_START = re.compile(
    r"^附录\s*(?P<appendix>[A-ZＡ-Ｚ])(?P<title>.*)$",
    flags=re.IGNORECASE,
)
_PREFIXED_AT_START = re.compile(
    rf"^(?P<prefix>表|图)\s*(?P<number>{_TOKEN_BODY})",
    flags=re.IGNORECASE,
)
_REFERENCE_CUES = (
    "参见",
    "参考",
    "见",
    "依据",
    "按照",
    "附录",
)


@dataclass(frozen=True)
class HeadingMatch:
    raw_number: str
    normalized_number: str
    title: str
    role: str
    number_start: int
    number_end: int
    reliable: bool
    reliability_reason: str


@dataclass(frozen=True)
class CrossReferenceMatch:
    raw_number: str
    normalized_number: str
    cue: str
    number_start: int
    number_end: int


def normalize_structure_number(value: str) -> str | None:
    """Return a canonical structural number without changing source text.

    Examples: ``C. 10`` -> ``C.10`` and ``Ｅ．１． １１．１`` ->
    ``E.1.11.1``.  Invalid or ambiguous tokens return ``None``.
    """

    normalized = unicodedata.normalize("NFKC", value or "").upper().strip()
    normalized = normalized.replace("．", ".")
    normalized = re.sub(r"\s*\.\s*", ".", normalized)
    normalized = re.sub(r"\s+", "", normalized).rstrip(".")
    if not re.fullmatch(r"(?:[0-9]+|[A-Z])(?:\.[0-9A-Z]+){0,8}", normalized):
        return None
    return normalized


def normalize_appendix_number(value: str) -> str | None:
    normalized = unicodedata.normalize("NFKC", value or "").upper().strip()
    normalized = re.sub(r"\s+", "", normalized)
    match = re.fullmatch(r"(?:附录)?([A-Z])", normalized)
    return f"附录{match.group(1)}" if match else None


def _meaningful_title(title: str) -> bool:
    compact = re.sub(r"\s+", "", title or "")
    if not compact:
        return False
    if not re.search(rf"[{_CJK}A-Za-z]", compact):
        return False
    # Numeric table cells such as ``1. 01 ~1.30`` are not headings.
    if re.fullmatch(r"[0-9.+\-~～—–≤≥<>=/%℃°A-Za-z]+", compact):
        return False
    return True


def parse_line_start_heading(line: str) -> HeadingMatch | None:
    """Parse a reliable heading candidate anchored at the beginning of a line.

    This function never searches inside prose.  Prefixed table and figure
    titles receive distinct roles so callers can split them without adding
    them to a clause hierarchy.
    """

    source = (line or "").strip()
    if not source:
        return None

    appendix = _APPENDIX_AT_START.match(source)
    if appendix:
        raw = appendix.group("appendix")
        # ``附录 C.15`` is a reference to a clause, not an appendix heading.
        # Keep the appendix recogniser anchored at a real heading boundary so
        # a line-start cross-reference cannot become a second root node.
        if appendix.group("title").lstrip().startswith((".", "．")):
            return None
        canonical = normalize_appendix_number(raw)
        if canonical is None:
            return None
        return HeadingMatch(
            raw_number=raw,
            normalized_number=canonical,
            title=appendix.group("title").strip(),
            role="appendix_heading",
            number_start=appendix.start("appendix"),
            number_end=appendix.end("appendix"),
            reliable=True,
            reliability_reason="appendix_marker_at_line_start",
        )

    prefixed = _PREFIXED_AT_START.match(source)
    if prefixed:
        raw = prefixed.group("number")
        canonical = normalize_structure_number(raw)
        if canonical is None:
            return None
        title = source[prefixed.end("number") :].strip()
        prefix = prefixed.group("prefix")
        return HeadingMatch(
            raw_number=raw,
            normalized_number=canonical,
            title=title,
            role="table_heading" if prefix == "表" else "figure_heading",
            number_start=prefixed.start("number"),
            number_end=prefixed.end("number"),
            reliable=_meaningful_title(title),
            reliability_reason=(
                "prefixed_title_at_line_start"
                if _meaningful_title(title)
                else "prefixed_title_has_no_semantic_label"
            ),
        )

    match = _TOKEN_AT_START.match(source)
    if not match:
        return None
    raw = match.group("number")
    canonical = normalize_structure_number(raw)
    if canonical is None:
        return None
    end = match.end("number")
    if end < len(source) and not (
        source[end].isspace()
        or re.match(rf"[{_CJK}（(]", source[end])
    ):
        return None
    title = source[end:].strip()
    reliable = _meaningful_title(title)
    return HeadingMatch(
        raw_number=raw,
        normalized_number=canonical,
        title=title,
        role="heading",
        number_start=match.start("number"),
        number_end=end,
        reliable=reliable,
        reliability_reason=(
            "number_and_semantic_title_at_line_start"
            if reliable
            else "line_start_number_has_no_semantic_title"
        ),
    )


def extract_cross_references(
    line: str,
    *,
    exclude_spans: tuple[tuple[int, int], ...] = (),
) -> tuple[CrossReferenceMatch, ...]:
    """Extract reference tokens from prose without treating them as headings."""

    source = line or ""
    results: list[CrossReferenceMatch] = []
    for match in _TOKEN_ANYWHERE.finditer(source):
        start, end = match.span("number")
        if any(start < excluded_end and end > excluded_start for excluded_start, excluded_end in exclude_spans):
            continue
        raw = match.group("number")
        canonical = normalize_structure_number(raw)
        if canonical is None or "." not in canonical:
            continue
        prefix = source[max(0, start - 16) : start]
        cue = next((value for value in _REFERENCE_CUES if value in prefix), "")
        if not cue:
            continue
        # Reject a trailing piece of a spaced heading such as ``A. 11.5``.
        if start > 0 and source[start - 1] in ".．":
            continue
        results.append(
            CrossReferenceMatch(
                raw_number=raw,
                normalized_number=canonical,
                cue=cue,
                number_start=start,
                number_end=end,
            )
        )
    unique: dict[tuple[str, int, int], CrossReferenceMatch] = {}
    for result in results:
        unique[(result.normalized_number, result.number_start, result.number_end)] = result
    return tuple(unique.values())


def immediate_parent_number(value: str) -> str | None:
    canonical = normalize_structure_number(value)
    if canonical is None or "." not in canonical:
        return None
    parts = canonical.split(".")
    if len(parts) == 2 and parts[0].isalpha():
        return f"附录{parts[0]}"
    return ".".join(parts[:-1])


def structure_level(value: str) -> int:
    if normalize_appendix_number(value):
        return 0
    canonical = normalize_structure_number(value)
    if canonical is None:
        raise ValueError(f"invalid structure number: {value!r}")
    return max(1, len(canonical.split(".")) - 1)
