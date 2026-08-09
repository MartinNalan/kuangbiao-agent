from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from typing import Any


CLASSIFICATION_VERSION = "1.0"

ALLOWED_DOCUMENT_TYPES = frozenset(
    {
        "standard",
        "national_standard",
        "industry_standard",
        "policy_document",
        "policy_attachment",
        "law",
        "regulation",
        "department_rule",
        "guidance",
        "service_guide",
        "administrative_service_guide",
        "amendment",
    }
)


def controlled_document_types(
    values: Any,
    *,
    expand_standard: bool = False,
    limit: int = 12,
) -> tuple[str, ...]:
    """Return only document-type identifiers understood by the KB runtime.

    Model-facing schemas describe the values in Chinese, so a model can still
    occasionally return labels such as ``规范性文件``.  Those labels must not
    become exact database filters: an unknown filter would turn an otherwise
    healthy corpus into an empty one.  Invalid values are therefore discarded
    at every plan deserialization boundary.
    """

    if not isinstance(values, (list, tuple, set, frozenset)):
        return ()
    result: list[str] = []
    for raw in values:
        value = str(raw or "").strip()
        if value == "standard" and expand_standard:
            candidates = ("standard", "national_standard", "industry_standard")
        elif value in ALLOWED_DOCUMENT_TYPES:
            candidates = (value,)
        else:
            candidates = ()
        for candidate in candidates:
            if candidate not in result:
                result.append(candidate)
            if len(result) >= limit:
                return tuple(result)
    return tuple(result)

PRIMARY_INTENTS = {
    "standard_catalog_lookup",
    "status_verification",
    "clause_lookup",
    "definition_lookup",
    "numeric_table_lookup",
    "service_materials",
    "service_workflow",
    "authority_jurisdiction",
    "eligibility_condition",
    "cross_document_comparison",
    "document_inventory",
    "document_structure_lookup",
    "reserve_estimation_basis",
    "technical_method",
    "out_of_scope",
}


_EXPLICIT_DOCUMENT_IDENTITY_RE = re.compile(
    r"(?<![A-Z0-9])(?:GB(?:\s*/\s*T)?|DZ(?:\s*/\s*T)?|TD\s*/\s*T|HJ|AQ|"
    r"MT\s*/\s*T|YS\s*/\s*T|XB\s*/\s*T|NB\s*/\s*T|EJ\s*/\s*T|SL\s*/\s*T)"
    r"\s*\d+(?:\s*\.\s*\d+)*\s*-\s*\d{4}(?!\d)"
    r"|(?:自然资规|国土资(?:厅)?发|国土资规|财建|财综字)\s*[〔\[]\s*\d{4}\s*[〕\]]\s*\d+\s*号"
    r"|(?:中华人民共和国国务院令|国务院令|国令)\s*第?\s*\d+\s*号"
    r"|(?:中华人民共和国主席令|主席令)\s*第?\s*(?:\d+|[零〇一二三四五六七八九十百千两]+)\s*号"
    r"|第?\s*(?:\d+|[零〇一二三四五六七八九十百千两]+)\s*号(?:中华人民共和国)?主席令"
    r"|地发\s*[〔\[]\s*\d{4}\s*[〕\]]\s*\d+\s*号"
    r"|《[^》\r\n]{2,80}》",
    flags=re.IGNORECASE,
)


_DOCUMENT_TITLE_RE = re.compile(r"《(?P<title>[^》\r\n]{2,120})》")
# Document status is a separate fact from document body content.  Keep the
# status grammar finite, but determine body content from the semantic residue
# after removing identity and status language.  Enumerating body nouns (for
# example, every future technical term) inevitably turns new questions into
# metadata-only false positives.
_EXPLICIT_DOCUMENT_STATUS_RE = re.compile(
    r"(?:"
    r"是否(?:为|是)(?:现行有效|最新版本|最新版|现行版本|当前版本|现行文本|有效文本|最新|现行|有效)"
    r"|是否(?:仍然?|还)?(?:现行|有效|生效|存在|(?:仍在|正在|在)?执行|(?:已|已经)?(?:废止|失效)|被[^，。；;？！?]{0,20}?替代)"
    r"|是不是(?:仍然?|还)?(?:现行有效|现行|有效|已经?(?:废止|失效))"
    r"|(?:还|仍然?)(?:在)?(?:现行|有效|生效)"
    r"|(?:有没有|有无)(?:被替代|废止|失效|效力|这个标准|该标准|本标准|现行版本)"
    r"|(?:现行|有效|废止|失效)(?:了)?(?:吗|么|没有)"
    r"|(?:废止|失效)了吗"
    r"|(?:被|由)(?:哪个|哪一个|哪项)(?:标准|规范|文件)?替代(?:了)?(?:吗)?"
    r"|(?:被|由)(?:标准|规范|文件)?替代(?:了)?(?:吗|么|没有)"
    r"|(?:现行|时效|有效)(?:状态|性)(?:是什么|如何|怎么样|怎样|怎么)?"
    r"|(?:现在|当前|目前)(?:应|在)?执行(?:的)?(?:是)?(?:哪个|哪一个|哪一版)版本?"
    r")",
    flags=re.IGNORECASE,
)
_DOCUMENT_STATUS_SPAN_RE = re.compile(
    rf"(?:{_EXPLICIT_DOCUMENT_STATUS_RE.pattern}"
    r"|最新版|最新版本|现行版本|当前版本|现行文本|有效文本|已废止|已经废止|被替代)",
    flags=re.IGNORECASE,
)
_STATUS_RESIDUAL_NOISE_RE = re.compile(
    r"(?:请问|请|麻烦|帮我|查一下|查询|核实|确认一下|确认|告诉我|"
    r"这个|这项|这份|该|本|此|一个|一项|一份|"
    r"标准|规范|文件|文本|版本|"
    r"并且|而且|同时|另外|以及|并|且|还|"
    r"回答|说明一下|说明|给出|判断|看看|"
    r"是不是|是否|是什么|怎么样|怎样|怎么|如何|"
    r"的吗|了吗|吗|呢|么|的|了|是|有)",
    flags=re.IGNORECASE,
)
_STATUS_CONTEXT_MODIFIER_RE = re.compile(
    r"(?:截至|截止)(?:今天|今日|目前|现在|当前|本日|\d{4}(?:年|[-/.])\d{1,2}(?:月|[-/.])?\d{0,2}日?)"
    r"|(?:依据|根据|按照)?[^，。；;？！?]{2,50}?(?:平台|目录|数据库|官网|网站)(?:查询|核实|检索|确认)?",
    flags=re.IGNORECASE,
)


def normalize_document_title(value: str | None) -> str:
    """Normalize a user-supplied title for exact identity comparison only."""

    normalized = unicodedata.normalize("NFKC", str(value or "")).strip()
    normalized = normalized.removeprefix("《").removesuffix("》")
    return re.sub(r"\s+", "", normalized)


def explicit_document_titles(question: str) -> tuple[str, ...]:
    """Return explicit book-title identities without guessing partial titles."""

    return tuple(
        dict.fromkeys(
            title
            for match in _DOCUMENT_TITLE_RE.finditer(question or "")
            if (title := normalize_document_title(match.group("title")))
        )
    )


def _document_status_semantics(question: str) -> tuple[bool, bool, str]:
    """Return ``(has_status, explicit_status_request, semantic_residue)``.

    The residue is used only as a routing predicate; it never rewrites the user
    question or becomes answer text.  A named document plus status language and
    no residue is a pure metadata request.  Residue with an explicit status
    question is a compound request.  Residue with qualifier-only language such
    as ``最新版`` is a body request whose admissibility happens to be current.
    """

    normalized = unicodedata.normalize("NFKC", question or "")
    without_identity = _EXPLICIT_DOCUMENT_IDENTITY_RE.sub(" ", normalized)
    has_status = bool(_DOCUMENT_STATUS_SPAN_RE.search(without_identity))
    explicit_match = _EXPLICIT_DOCUMENT_STATUS_RE.search(without_identity)
    explicit_status = bool(explicit_match)
    residue = _DOCUMENT_STATUS_SPAN_RE.sub(" ", without_identity)
    residue = _STATUS_CONTEXT_MODIFIER_RE.sub(" ", residue)
    residue = _STATUS_RESIDUAL_NOISE_RE.sub(" ", residue)
    residue = re.sub(r"[\s，,。；;：:、！？?!（）()《》【】\[\]·—–~～/\\]+", "", residue)
    if explicit_match and explicit_match.group(0) in {"是否有效", "是否存在"} and residue:
        # These predicates also describe body behavior ("是否存在某项规定",
        # "是否有效控制矿体").  They become an independent document-status
        # question only when syntactically closed before the body predicate.
        tail = without_identity[explicit_match.end() :]
        explicit_status = bool(
            re.match(r"\s*(?:[，,；;。！？?!]|并且|而且|同时|且|并)", tail)
        )
    return has_status, explicit_status, residue


def is_pure_document_status_question(question: str) -> bool:
    """Recognize a document-status request, not a body question with a status qualifier.

    ``现行`` and ``最新版`` often constrain which text is admissible while the
    actual requested fact is a scope, clause, material list or numeric rule.
    Routing those compound questions to catalog metadata discards the body
    objective.  A pure status route therefore requires one explicit document
    identity and rejects every independently requested body-content signal.
    """

    normalized = unicodedata.normalize("NFKC", question or "")
    if not _EXPLICIT_DOCUMENT_IDENTITY_RE.search(normalized):
        return False
    has_status, _, residue = _document_status_semantics(normalized)
    return has_status and not residue


def is_compound_document_status_question(question: str) -> bool:
    """Return true when status and body content are separate requested facts."""

    normalized = unicodedata.normalize("NFKC", question or "")
    if not _EXPLICIT_DOCUMENT_IDENTITY_RE.search(normalized):
        return False
    _, explicit_status, residue = _document_status_semantics(normalized)
    return explicit_status and bool(residue)


def _is_explicit_document_status_question(question: str) -> bool:
    """Return true only for a status predicate bound to one named document.

    Words such as ``现行`` and ``最新版`` also occur as eligibility
    constraints in catalog/applicability questions (for example, asking which
    current standard applies).  They become a status-verification intent only
    when the user supplies an immutable document number or an explicit title.
    """

    return is_pure_document_status_question(question)


@dataclass(frozen=True)
class RetrievalStrategy:
    strategy_id: str
    document_types: tuple[str, ...]
    evidence_slots: tuple[str, ...]
    output_shape: str
    search_mode: str = "default"
    deep_recommended: bool = False


STRATEGY_REGISTRY: dict[str, RetrievalStrategy] = {
    "standard_catalog_lookup": RetrievalStrategy(
        strategy_id="catalog_then_scope",
        document_types=("standard", "national_standard", "industry_standard", "policy_document", "guidance"),
        evidence_slots=("正式标题", "标准号或文号", "文件类型", "现行状态", "官方链接", "适用范围"),
        output_shape="document_list",
        search_mode="catalog",
    ),
    "status_verification": RetrievalStrategy(
        strategy_id="official_metadata_status",
        document_types=("standard", "national_standard", "industry_standard", "policy_document"),
        evidence_slots=("状态", "发布日期", "实施日期", "废止日期", "替代关系", "官方链接"),
        output_shape="status_summary",
        search_mode="catalog",
    ),
    "clause_lookup": RetrievalStrategy(
        strategy_id="hard_scope_clause",
        document_types=("standard", "national_standard", "industry_standard", "policy_document", "law", "regulation", "guidance"),
        evidence_slots=("目标文件", "条款号", "直接原文", "适用条件", "官方链接"),
        output_shape="clause_answer",
        search_mode="scoped",
    ),
    "definition_lookup": RetrievalStrategy(
        strategy_id="definition_first",
        document_types=("standard", "national_standard", "industry_standard"),
        evidence_slots=("术语", "直接定义", "条款号", "适用语境", "官方链接"),
        output_shape="definition",
        search_mode="scoped",
    ),
    "numeric_table_lookup": RetrievalStrategy(
        strategy_id="schema_table_cell",
        document_types=("standard", "national_standard", "industry_standard", "service_guide"),
        evidence_slots=("表名", "目标行", "目标列", "数值", "单位", "表注", "适用条件"),
        output_shape="structured_table",
        search_mode="scoped",
    ),
    "service_materials": RetrievalStrategy(
        strategy_id="service_material_inventory",
        document_types=("service_guide", "administrative_service_guide", "policy_attachment", "policy_document"),
        evidence_slots=("适用事项", "办理类型", "材料目录", "必交或按情形", "提交形式", "免提交说明"),
        output_shape="numbered_materials",
        search_mode="scoped",
    ),
    "service_workflow": RetrievalStrategy(
        strategy_id="stage_relation_workflow",
        document_types=("service_guide", "administrative_service_guide", "policy_attachment", "policy_document", "regulation"),
        evidence_slots=("适用范围", "当前阶段", "待办事项", "办理顺序", "办理结果", "条件"),
        output_shape="ordered_procedure",
        search_mode="scoped",
    ),
    "authority_jurisdiction": RetrievalStrategy(
        strategy_id="authority_relation",
        document_types=("policy_document", "law", "regulation", "department_rule", "service_guide"),
        evidence_slots=("责任主体", "权限关系", "具体事项", "决定条件", "例外", "核验方式"),
        output_shape="conditional_conclusion",
        search_mode="scoped",
    ),
    "eligibility_condition": RetrievalStrategy(
        strategy_id="condition_matrix",
        document_types=("policy_document", "law", "regulation", "department_rule", "guidance", "standard", "industry_standard"),
        evidence_slots=("目标动作", "一般条件", "特殊条件", "限制", "例外", "待确认条件"),
        output_shape="condition_matrix",
        search_mode="comparison",
    ),
    "cross_document_comparison": RetrievalStrategy(
        strategy_id="enumerate_then_compare",
        document_types=("standard", "national_standard", "industry_standard", "policy_document", "law", "regulation", "guidance"),
        evidence_slots=("比较主题", "候选范围", "统一维度", "直接条款", "具体差异", "适用条件", "覆盖率"),
        output_shape="comparison_matrix",
        search_mode="comparison",
        deep_recommended=True,
    ),
    "document_inventory": RetrievalStrategy(
        strategy_id="stage_profession_inventory",
        document_types=("standard", "national_standard", "industry_standard", "policy_document", "service_guide", "guidance"),
        evidence_slots=("项目阶段", "专业", "文件", "用途", "现行状态", "适用层级", "缺口"),
        output_shape="grouped_inventory",
        search_mode="exhaustive",
        deep_recommended=True,
    ),
    "document_structure_lookup": RetrievalStrategy(
        strategy_id="scoped_document_outline",
        document_types=("standard", "national_standard", "industry_standard"),
        evidence_slots=(
            "目标标准",
            "结构根节点",
            "章节编号",
            "章节名称",
            "章节层级",
            "条件章节",
            "完整性",
        ),
        output_shape="ordered_outline",
        search_mode="scoped",
    ),
    "reserve_estimation_basis": RetrievalStrategy(
        strategy_id="reserve_stage_basis",
        document_types=("standard", "national_standard", "industry_standard", "guidance"),
        evidence_slots=(
            "资源量转换为储量的最低评价要求",
            "储量形成或提交阶段",
            "各阶段技术经济依据材料",
            "转换因素及适用限制",
        ),
        output_shape="stage_basis_matrix",
        search_mode="scoped",
    ),
    "technical_method": RetrievalStrategy(
        strategy_id="requirements_then_advice",
        document_types=("standard", "national_standard", "industry_standard", "guidance"),
        evidence_slots=("技术目标", "约束条件", "规范要求", "方法选择条件", "工作步骤", "不确定性"),
        output_shape="requirements_and_advice",
        search_mode="default",
    ),
    "out_of_scope": RetrievalStrategy(
        strategy_id="reject_without_retrieval",
        document_types=(),
        evidence_slots=(),
        output_shape="scope_rejection",
    ),
}


LEGACY_TO_PRIMARY = {
    "standard_selection": "standard_catalog_lookup",
    "related_documents": "standard_catalog_lookup",
    "regulation_lookup": "clause_lookup",
    "definition_explanation": "definition_lookup",
    "engineering_distance_lookup": "numeric_table_lookup",
    "projection_numeric_rule": "numeric_table_lookup",
    "exploration_type_factors": "numeric_table_lookup",
    "basic_analysis_items": "numeric_table_lookup",
    "companion_resource_type": "clause_lookup",
    "service_materials": "service_materials",
    "service_procedure_basis": "service_workflow",
    "service_time_limit": "service_workflow",
    "authority_responsibility": "authority_jurisdiction",
    "exploration_to_mining_eligibility": "eligibility_condition",
    "legal_responsibility": "clause_lookup",
    "projection_comparison": "cross_document_comparison",
    "clause_comparison": "cross_document_comparison",
    "cross_document_audit": "cross_document_comparison",
    "document_structure_lookup": "document_structure_lookup",
    "reserve_estimation_basis": "reserve_estimation_basis",
}

PRIMARY_TO_LEGACY = {
    "standard_catalog_lookup": "standard_selection",
    "status_verification": "standard_selection",
    "clause_lookup": "regulation_lookup",
    "definition_lookup": "definition_explanation",
    "numeric_table_lookup": "general",
    "service_materials": "service_materials",
    "service_workflow": "service_procedure_basis",
    "authority_jurisdiction": "authority_responsibility",
    "eligibility_condition": "general",
    "cross_document_comparison": "projection_comparison",
    "document_inventory": "related_documents",
    "document_structure_lookup": "document_structure_lookup",
    "reserve_estimation_basis": "reserve_estimation_basis",
    "technical_method": "general",
    "out_of_scope": "general",
}


APPLICATION_LABELS = {
    "new": "新立",
    "renewal": "延续",
    "change": "变更",
    "cancellation": "注销",
}

CHANGE_SUBTYPE_LABELS = {
    "expand_area": "扩大矿区范围",
    "shrink_area": "缩小矿区范围",
    "mineral_or_mining_method": "变更开采主矿种或开采方式",
    "holder_name": "变更采矿权人名称",
    "transfer": "采矿权转让",
}


@dataclass(frozen=True)
class QueryClassification:
    version: str
    primary_intent: str
    secondary_intents: tuple[str, ...] = ()
    target_entity: str | None = None
    mineral: str | None = None
    business_action: str | None = None
    completed_stage: str | None = None
    target_outcome: str | None = None
    document_types: tuple[str, ...] = ()
    evidence_slots: tuple[str, ...] = ()
    output_shape: str = "default"
    ambiguities: tuple[str, ...] = ()
    missing_slots: tuple[str, ...] = ()
    confidence: float = 0.0
    application_type: str | None = None
    change_subtype: str | None = None
    authority_relation: str | None = None
    license_issuer_level: str = "unknown"
    comparison_topic: str | None = None
    comparison_scope: str | None = None
    # Deterministic/model classification provenance is deliberately generated
    # by the server.  Model payloads never populate this field.  It is included
    # in the existing classification payload so API usage logs and retrieval
    # traces can explain which guard kept or changed a classification.
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def resolved_slots(self) -> dict[str, str]:
        values = {
            "application_type": self.application_type,
            "change_subtype": self.change_subtype,
            "authority_relation": self.authority_relation,
            "license_issuer_level": (
                self.license_issuer_level
                if self.license_issuer_level in {"ministry", "province"}
                else None
            ),
            "completed_stage": self.completed_stage,
            "target_outcome": self.target_outcome,
            "comparison_topic": self.comparison_topic,
            "comparison_scope": self.comparison_scope,
        }
        return {key: value for key, value in values.items() if value}


def strategy_for(primary_intent: str) -> RetrievalStrategy:
    return STRATEGY_REGISTRY.get(primary_intent, STRATEGY_REGISTRY["technical_method"])


def legacy_primary_intent(intent: str) -> str:
    return LEGACY_TO_PRIMARY.get(intent, "technical_method")


def legacy_intent_for_primary(primary_intent: str, fallback: str = "general") -> str:
    value = PRIMARY_TO_LEGACY.get(primary_intent, fallback)
    if primary_intent == "numeric_table_lookup" and fallback != "general":
        return fallback
    if primary_intent == "eligibility_condition" and fallback != "general":
        return fallback
    if primary_intent == "cross_document_comparison" and fallback not in {"general", "projection_rule"}:
        return fallback
    if primary_intent == "service_workflow" and fallback in {
        "service_procedure_basis",
        "service_time_limit",
    }:
        # The primary classification groups procedure and time-limit questions
        # under one workflow strategy. Preserve the legacy sub-intent because
        # it carries a distinct evidence validator and renderer.
        return fallback
    return value


def _clean_optional(value: object, limit: int = 160) -> str | None:
    text = re.sub(r"\s+", " ", str(value or "")).strip()[:limit]
    return text or None


def _clean_values(value: object, *, limit: int = 12) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    result: list[str] = []
    for item in value:
        text = _clean_optional(item, 120)
        if text and text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return tuple(result)


def extract_application_slots(question: str) -> tuple[str | None, str | None]:
    compact = re.sub(r"\s+", "", question or "")
    subtype: str | None = None
    if re.search(r"(?:扩大|扩展|扩界|增加).{0,6}(?:矿区|开采)?范围|扩大范围", compact):
        subtype = "expand_area"
    elif re.search(r"(?:缩小|缩减|减小).{0,6}(?:矿区|开采)?范围|缩小范围", compact):
        subtype = "shrink_area"
    elif any(term in compact for term in ("开采主矿种", "开采矿种", "开采方式", "矿种或开采方式")):
        subtype = "mineral_or_mining_method"
    elif any(term in compact for term in ("采矿权人名称", "矿业权人名称", "权人名称", "名称变更")):
        subtype = "holder_name"
    elif any(term in compact for term in ("采矿权转让", "矿业权转让", "转让申请", "采矿权转移")):
        subtype = "transfer"

    if subtype:
        return "change", subtype
    if any(term in compact for term in ("新立", "首次登记", "首次申请", "探矿权转采矿权", "探转采")):
        return "new", None
    if any(term in compact for term in ("延续", "续期")):
        return "renewal", None
    if "注销" in compact:
        return "cancellation", None
    if any(term in compact for term in ("变更", "转让", "转移")):
        return "change", None
    return None, None


def extract_authority_relation(question: str) -> str | None:
    compact = re.sub(r"\s+", "", question or "")
    if any(term in compact for term in ("资源储量评审备案", "储量评审备案", "储量报告评审", "储量备案")):
        return "reserve_filing"
    if any(term in compact for term in ("压覆审批", "压覆矿产资源审批")):
        return "overlap_approval"
    if any(term in compact for term in ("出让权限", "矿业权出让", "谁出让")):
        return "granting"
    if any(term in compact for term in ("登记机关", "登记权限", "采矿权登记")):
        return "registration"
    if any(term in compact for term in ("发证机关", "谁发证", "颁发采矿许可证")):
        return "license_issuance"
    return None


def _mineral_from_question(question: str) -> str | None:
    common = (
        "岩金", "砂金", "沙金", "金", "银", "铜", "铅", "锌", "钼", "钨", "锡", "铁", "锰", "铬",
        "铝土", "稀土", "煤", "煤层气", "石油", "天然气", "石灰岩", "白云岩", "菱镁", "方解石",
    )
    for mineral in common:
        if f"{mineral}矿" in question or mineral in {"煤", "煤层气", "石油", "天然气"} and mineral in question:
            return "砂金" if mineral == "沙金" else mineral
    return None


def _comparison_topic(question: str) -> str | None:
    for topic in ("有限外推", "无限外推", "矿体外推", "工程间距", "选冶试验", "转采", "勘查程度"):
        if topic in question:
            return topic
    return None


def _business_action(question: str, primary_intent: str, application_type: str | None, change_subtype: str | None) -> str | None:
    if primary_intent == "document_structure_lookup":
        return "列举标准文档结构"
    if primary_intent == "reserve_estimation_basis":
        return "矿产资源储量估算与提交"
    if primary_intent == "service_materials":
        if change_subtype:
            return CHANGE_SUBTYPE_LABELS[change_subtype]
        if application_type:
            return f"采矿权{APPLICATION_LABELS[application_type]}申请"
        if any(term in question for term in ("矿产资源储量评审备案", "资源储量评审备案", "储量评审备案")):
            return "矿产资源储量评审备案申请"
        return "采矿权申请"
    if primary_intent == "authority_jurisdiction":
        relation = extract_authority_relation(question)
        return {
            "reserve_filing": "矿产资源储量评审备案",
            "overlap_approval": "压覆矿产资源审批",
            "granting": "矿业权出让",
            "registration": "矿业权登记",
            "license_issuance": "许可证颁发",
        }.get(relation)
    if primary_intent == "technical_method" and any(
        term in question
        for term in (
            "矿石加工选冶技术性能",
            "矿石选冶技术性能",
            "选冶试验",
            "选矿试验",
            "试验研究程度",
        )
    ):
        return "确定勘查阶段矿石加工选冶试验研究程度"
    if "转采" in question or "探矿权转采矿权" in question:
        return "探矿权转采矿权"
    return None


def build_classification(
    question: str,
    legacy_intent: str,
    *,
    document_types: tuple[str, ...] = (),
    license_issuer_level: str = "unknown",
    confidence: float = 0.72,
) -> QueryClassification:
    primary = legacy_primary_intent(legacy_intent)
    if (
        legacy_intent == "standard_selection"
        and _is_explicit_document_status_question(question)
    ):
        primary = "status_verification"
    if legacy_intent == "related_documents" and any(
        term in question
        for term in ("全套资料", "全套文件", "全套执行文件", "全套标准", "项目需要哪些标准", "各阶段分别用什么规范", "项目资料体系")
    ):
        primary = "document_inventory"
    workflow_transition = bool(
        any(term in question for term in ("之后", "以后", "完成后", "办完", "备案后", "下一步", "接下来"))
        and any(term in question for term in ("之前", "以前", "领取", "取得", "还需要", "还需", "还要", "手续", "下一步"))
    )
    if legacy_intent == "service_materials" and workflow_transition:
        primary = "service_workflow"
    strategy = strategy_for(primary)
    application_type, change_subtype = extract_application_slots(question)
    if primary == "technical_method":
        # A transfer-to-mining phrase may be the business scenario surrounding
        # a technical review item.  It must not turn that item into a mining-
        # right application or leak an administrative application subtype into
        # the technical retrieval plan.
        application_type = None
        change_subtype = None
    authority_relation = extract_authority_relation(question)
    missing: list[str] = []
    ambiguities: list[str] = []

    is_mining_right_materials = primary == "service_materials" and any(
        term in question for term in ("采矿权", "采矿证", "采矿许可证")
    )
    is_mining_right_materials = is_mining_right_materials or (
        primary == "service_materials"
        and any(
            term in question
            for term in ("矿区范围", "扩大范围", "缩小范围", "开采方式", "开采主矿种", "采矿权人名称", "采矿权转让")
        )
    )
    if is_mining_right_materials and application_type is None:
        missing.append("application_type")
        ambiguities.append("采矿权申请材料按新立、延续、变更和注销分别规定。")
    elif is_mining_right_materials and application_type == "change" and change_subtype is None:
        missing.append("change_subtype")
        ambiguities.append("采矿权变更包含多个材料清单不同的子类型。")

    if primary == "authority_jurisdiction" and authority_relation == "reserve_filing":
        if license_issuer_level not in {"ministry", "province"}:
            missing.append("license_issuer_level")
            ambiguities.append("矿产资源储量评审备案权限取决于许可证颁发机关。")

    secondary: tuple[str, ...] = ()
    if primary == "service_workflow" and any(term in question for term in ("材料", "资料", "要件")):
        secondary = ("service_materials",)
    elif primary == "service_workflow" and legacy_intent == "service_materials":
        secondary = ("service_materials",)
    elif primary == "service_materials" and any(term in question for term in ("流程", "程序", "下一步", "手续")):
        secondary = ("service_workflow",)
    if (
        primary != "status_verification"
        and is_compound_document_status_question(question)
        and "status_verification" not in secondary
    ):
        secondary = (*secondary, "status_verification")

    target_entity = None
    if primary == "document_structure_lookup":
        target_entity = "标准文档章节结构"
    elif primary == "reserve_estimation_basis":
        target_entity = "矿产资源储量估算与转换"
    elif is_mining_right_materials:
        if change_subtype:
            target_entity = f"采矿权{CHANGE_SUBTYPE_LABELS[change_subtype]}登记"
        elif application_type:
            target_entity = f"采矿权{APPLICATION_LABELS[application_type]}登记"
        else:
            target_entity = "采矿权登记"
    elif primary == "service_materials" and any(
        term in question
        for term in ("矿产资源储量评审备案", "资源储量评审备案", "储量评审备案")
    ):
        target_entity = "矿产资源储量评审备案"
    elif primary == "authority_jurisdiction" and authority_relation == "reserve_filing":
        target_entity = "矿产资源储量评审备案"
    elif legacy_intent == "technical_stage_requirement":
        target_entity = "勘查阶段矿石加工选冶试验研究程度"

    completed_stage = None
    target_outcome = None
    if primary == "service_workflow":
        stage_match = re.search(r"(.{2,40}?)(?:完成后|办完后|备案后|以后|之后)", question)
        if stage_match:
            completed_stage = stage_match.group(1).strip("，,。；;?？ ")[-40:]
        if any(term in question for term in ("领取采矿证", "领取采矿许可证", "取得采矿证", "取得采矿许可证")):
            target_outcome = "取得采矿许可证"

    evidence_slots = strategy.evidence_slots
    output_shape = strategy.output_shape
    if legacy_intent == "technical_stage_requirement":
        evidence_slots = (
            "勘查阶段",
            "资源量规模",
            "矿石加工选冶难易程度",
            "试验研究等级",
            "矿种专项规定",
            "例外条件",
        )
        output_shape = "condition_matrix"

    return QueryClassification(
        version=CLASSIFICATION_VERSION,
        primary_intent=primary,
        secondary_intents=secondary,
        target_entity=target_entity,
        mineral=_mineral_from_question(question),
        business_action=_business_action(question, primary, application_type, change_subtype),
        completed_stage=completed_stage,
        target_outcome=target_outcome,
        document_types=document_types or strategy.document_types,
        evidence_slots=evidence_slots,
        output_shape=output_shape,
        ambiguities=tuple(ambiguities),
        missing_slots=tuple(missing),
        confidence=confidence,
        application_type=application_type,
        change_subtype=change_subtype,
        authority_relation=authority_relation,
        license_issuer_level=license_issuer_level,
        comparison_topic=_comparison_topic(question) if primary == "cross_document_comparison" else None,
        comparison_scope="representative" if primary == "cross_document_comparison" else None,
        diagnostics={
            "classification_version": CLASSIFICATION_VERSION,
            "deterministic_primary_intent": primary,
        },
    )


def classification_from_payload(
    payload: dict[str, Any] | None,
    fallback: QueryClassification,
) -> QueryClassification:
    if not isinstance(payload, dict):
        return fallback
    primary = str(payload.get("primary_intent") or fallback.primary_intent).strip()
    if primary not in PRIMARY_INTENTS:
        primary = fallback.primary_intent
    if fallback.primary_intent == "status_verification":
        # Document status is a deterministic governance route.  A model cannot
        # downgrade a pure status request into an ordinary body search.
        primary = "status_verification"
    elif primary == "status_verification":
        # Conversely, a model cannot erase a body objective or inject a status
        # lookup into qualifier-only text such as "最新版的工程间距".
        primary = fallback.primary_intent
    strategy = strategy_for(primary)
    try:
        confidence = max(0.0, min(1.0, float(payload.get("confidence", fallback.confidence))))
    except (TypeError, ValueError):
        confidence = fallback.confidence
    application_type = _clean_optional(payload.get("application_type"), 40) or fallback.application_type
    if application_type not in {*APPLICATION_LABELS, None}:
        application_type = fallback.application_type
    change_subtype = _clean_optional(payload.get("change_subtype"), 60) or fallback.change_subtype
    if change_subtype not in {*CHANGE_SUBTYPE_LABELS, None}:
        change_subtype = fallback.change_subtype
    issuer = str(payload.get("license_issuer_level") or fallback.license_issuer_level).strip().lower()
    if issuer not in {"unknown", "ministry", "province"}:
        issuer = fallback.license_issuer_level
    known_missing_slots = {
        "application_type",
        "change_subtype",
        "authority_relation",
        "license_issuer_level",
        "completed_stage",
        "target_outcome",
        "comparison_topic",
        "comparison_scope",
        "technical_goal",
    }
    model_missing_slots = tuple(
        value
        for value in _clean_values(payload.get("missing_slots"))
        if value in known_missing_slots
    )
    result = QueryClassification(
        version=str(payload.get("version") or CLASSIFICATION_VERSION)[:20],
        primary_intent=primary,
        secondary_intents=tuple(
            dict.fromkeys(
                value
                for value in (
                    *fallback.secondary_intents,
                    *(
                        item
                        for item in _clean_values(
                            payload.get("secondary_intents"), limit=4
                        )
                        if item in PRIMARY_INTENTS
                        and (
                            item != "status_verification"
                            or "status_verification" in fallback.secondary_intents
                        )
                    ),
                )
                if value in PRIMARY_INTENTS and value != primary
            )
        ),
        target_entity=_clean_optional(payload.get("target_entity")) or fallback.target_entity,
        mineral=_clean_optional(payload.get("mineral"), 40) or fallback.mineral,
        business_action=_clean_optional(payload.get("business_action")) or fallback.business_action,
        completed_stage=_clean_optional(payload.get("completed_stage")) or fallback.completed_stage,
        target_outcome=_clean_optional(payload.get("target_outcome")) or fallback.target_outcome,
        document_types=controlled_document_types(payload.get("document_types"))
        or controlled_document_types(fallback.document_types)
        or strategy.document_types,
        evidence_slots=_clean_values(payload.get("evidence_slots")) or fallback.evidence_slots or strategy.evidence_slots,
        output_shape=_clean_optional(payload.get("output_shape"), 80) or fallback.output_shape or strategy.output_shape,
        ambiguities=tuple(
            dict.fromkeys((*fallback.ambiguities, *_clean_values(payload.get("ambiguities"))))
        ),
        missing_slots=tuple(dict.fromkeys((*fallback.missing_slots, *model_missing_slots))),
        confidence=confidence,
        application_type=application_type,
        change_subtype=change_subtype,
        authority_relation=_clean_optional(payload.get("authority_relation"), 60) or fallback.authority_relation,
        license_issuer_level=issuer,
        comparison_topic=_clean_optional(payload.get("comparison_topic")) or fallback.comparison_topic,
        comparison_scope=_clean_optional(payload.get("comparison_scope"), 80) or fallback.comparison_scope,
        diagnostics=dict(fallback.diagnostics),
    )
    return validate_required_slots(result)


def validate_required_slots(classification: QueryClassification) -> QueryClassification:
    missing = [value for value in classification.missing_slots if value]
    ambiguities = [value for value in classification.ambiguities if value]

    def require(slot: str, reason: str) -> None:
        if slot not in missing:
            missing.append(slot)
        if reason not in ambiguities:
            ambiguities.append(reason)

    if classification.primary_intent == "service_materials" and classification.target_entity and "采矿权" in classification.target_entity:
        if not classification.application_type:
            require("application_type", "采矿权申请材料按新立、延续、变更和注销分别规定。")
        elif classification.application_type == "change" and not classification.change_subtype:
            require("change_subtype", "采矿权变更包含多个材料清单不同的子类型。")
    if classification.primary_intent == "authority_jurisdiction" and classification.authority_relation == "reserve_filing":
        if classification.license_issuer_level not in {"ministry", "province"}:
            require("license_issuer_level", "矿产资源储量评审备案权限取决于许可证颁发机关。")

    resolved = classification.resolved_slots
    missing = [slot for slot in missing if slot not in resolved]
    return replace(
        classification,
        missing_slots=tuple(dict.fromkeys(missing)),
        ambiguities=tuple(dict.fromkeys(ambiguities)),
    )


def merge_slot_updates(
    classification: QueryClassification,
    slot_updates: dict[str, Any] | None,
) -> QueryClassification:
    if not slot_updates:
        return validate_required_slots(classification)
    allowed = {
        "application_type",
        "change_subtype",
        "authority_relation",
        "license_issuer_level",
        "completed_stage",
        "target_outcome",
        "comparison_topic",
        "comparison_scope",
    }
    updates = {
        key: str(value).strip()
        for key, value in slot_updates.items()
        if key in allowed and value is not None and str(value).strip()
    }
    if updates.get("application_type") not in {*APPLICATION_LABELS, None}:
        updates.pop("application_type", None)
    if updates.get("change_subtype") not in {*CHANGE_SUBTYPE_LABELS, None}:
        updates.pop("change_subtype", None)
    if updates.get("license_issuer_level") not in {"ministry", "province", "unknown", None}:
        updates.pop("license_issuer_level", None)
    merged = replace(classification, **updates)
    if merged.change_subtype and merged.application_type != "change":
        merged = replace(merged, application_type="change")
    target_entity = merged.target_entity
    business_action = merged.business_action
    if merged.primary_intent == "service_materials":
        if merged.change_subtype:
            target_entity = f"采矿权{CHANGE_SUBTYPE_LABELS[merged.change_subtype]}登记"
            business_action = CHANGE_SUBTYPE_LABELS[merged.change_subtype]
        elif merged.application_type:
            target_entity = f"采矿权{APPLICATION_LABELS[merged.application_type]}登记"
            business_action = f"采矿权{APPLICATION_LABELS[merged.application_type]}申请"
    return validate_required_slots(
        replace(merged, target_entity=target_entity, business_action=business_action)
    )
