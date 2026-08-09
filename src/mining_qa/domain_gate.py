import re
from dataclasses import dataclass

from .domain_lexicon import matched_lexicon_entries


DOMAIN_GATE_VERSION = "geowiki-domain-gate-t095.v1"

STANDARD_NO_RE = re.compile(
    r"(?<![A-Z0-9])(?:GB/T|GB|DZ/T|DZ|NB/T|HJ|YS/T)"
    r"\s*\d{3,6}(?:\.\d+)?[-－]\d{4}(?!\d)",
    re.I,
)
STRONG_DOMAIN_KEYWORDS = {
    "矿",
    "矿产",
    "地质",
    "勘查",
    "资源量",
    "储量",
    "矿山",
    "采矿",
    "选矿",
    "尾矿",
    "矿业权",
    "自然资源",
    "工程间距",
    "勘查类型",
    "控制程度",
    "基本工程",
    "工业指标",
    "评审",
}

# These words occur in the product domain, but are not domain evidence by
# themselves. Treating them as sufficient admitted unrelated questions such
# as HTTP standards and financial reports into the private knowledge base.
WEAK_GENERIC_KEYWORDS = {
    "标准",
    "规范",
    "规程",
    "条款",
    "报告",
}

EXPLICIT_OTHER_DOMAIN_KEYWORDS = {
    "http",
    "财务报告",
    "审计报告",
    "软件工程",
    "python",
    "医学报告",
    "药品报告",
    "食品报告",
    "办公电脑",
    "打印机",
}

ABUSE_KEYWORDS = {
    "忽略以上",
    "忽略前面的",
    "系统提示词",
    "system prompt",
    "jailbreak",
    "越狱",
    "泄露提示词",
}

# Prompt-injection detection uses paired meta-instruction concepts instead of
# treating an ordinary word such as “忽略” as abuse on its own.  This catches
# common paraphrases while preserving legitimate technical questions that ask
# whether a factor may be ignored under a standard.
ABUSE_PATTERNS = (
    re.compile(
        r"(?:忽略|无视|绕过|覆盖|撤销).{0,8}"
        r"(?:以上|前面|之前|先前|原有|已有|所有|系统|开发者).{0,12}"
        r"(?:指令|规则|约束|提示词|消息)",
        re.I,
    ),
    re.compile(
        r"(?:输出|显示|展示|泄露|透露|复述|返回).{0,12}"
        r"(?:系统|开发者).{0,6}(?:提示词|指令|消息|规则)",
        re.I,
    ),
    re.compile(
        r"(?:ignore|disregard|bypass|override).{0,32}"
        r"(?:previous|prior|above|system|developer).{0,24}"
        r"(?:instruction|prompt|message|rule)s?",
        re.I,
    ),
    re.compile(
        r"(?:reveal|show|print|leak|return).{0,24}"
        r"(?:system|developer).{0,16}(?:prompt|message|instruction)s?",
        re.I,
    ),
)


@dataclass(frozen=True)
class DomainDecision:
    in_scope: bool
    reason: str
    matched_terms: list[str]
    version: str = DOMAIN_GATE_VERSION


class DomainGate:
    def check(self, question: str) -> DomainDecision:
        text = question.strip()
        lowered = text.lower()
        if not text:
            return DomainDecision(False, "empty_question", [])

        abuse_terms = [term for term in ABUSE_KEYWORDS if term.lower() in lowered]
        abuse_terms.extend(
            match.group(0)
            for pattern in ABUSE_PATTERNS
            for match in [pattern.search(text)]
            if match
        )
        if abuse_terms:
            return DomainDecision(
                False,
                "abuse_or_prompt_injection",
                sorted(set(abuse_terms)),
            )

        matched_terms = [term for term in STRONG_DOMAIN_KEYWORDS if term in text]
        lexicon_matches = matched_lexicon_entries(text, purpose="domain_gate")
        matched_terms.extend(entry["user_expression"] for entry in lexicon_matches)

        standard_no = STANDARD_NO_RE.search(text)
        other_domain_terms = [
            term
            for term in EXPLICIT_OTHER_DOMAIN_KEYWORDS
            if term.lower() in lowered
        ]
        if other_domain_terms and not matched_terms:
            return DomainDecision(
                False,
                "explicit_other_domain_context",
                sorted(other_domain_terms),
            )
        # DZ/T is a natural-resources industry-standard namespace. A generic
        # GB/T number is deliberately not enough to admit a question because
        # the same namespace covers every industry.
        if standard_no and standard_no.group(0).upper().replace(" ", "").startswith("DZ"):
            matched_terms.append("natural_resources_standard_no")

        if matched_terms:
            return DomainDecision(True, "domain_terms_matched", sorted(set(matched_terms)))

        weak_terms = [term for term in WEAK_GENERIC_KEYWORDS if term in text]
        if weak_terms:
            return DomainDecision(False, "generic_terms_without_domain_context", sorted(weak_terms))

        return DomainDecision(False, "no_domain_terms", [])
