import asyncio
import json
import math
import re
import unicodedata
from dataclasses import replace
from time import perf_counter
from uuid import uuid4

from pydantic import ValidationError

from .authority_anchor import (
    AUTHORITY_ANCHOR_STRICT,
    AuthorityAnchor,
    AuthorityCatalogDecision,
    authority_anchor_from_filters,
    classify_authority_anchor,
    evaluate_authority_catalog,
    filter_sources_to_anchor,
    merge_authority_scopes,
    strict_sources_satisfy_anchor,
)
from .config import Settings
from .domain_gate import DomainGate
from .engineering_distance import render_engineering_distance_answer
from .evidence_reranker import EvidenceReranker, RerankResult
from .evidence_contract import (
    assess_target_coverage,
    build_evidence_relations,
    classify_uncovered_target_fate,
    governed_conflict_relation_payloads,
    normalize_clause_no,
    norm_comparison_signal,
    source_has_determinate_status_metadata,
    source_is_auditable_direct,
    source_is_auditable_status_metadata,
)
from .evidence_text import (
    contains_evidence_anchor_group,
    extract_evidence_by_anchor_sequences,
)
from .execution_routing import requires_deep_research
from .gap_tasks import KnowledgeGapTaskStore
from .knowledge_client import (
    T092_DECISION_HANDSHAKE_KEY,
    T092_DECISION_TRACE_KEY,
    T092_DECISION_VERSION,
    KnowledgeClient,
    build_t092_decision_envelope,
)
from .mnr_policy_allowlist import normalize_document_number
from .llm_client import LLMClient
from .llm_observability import llm_call_context
from .prompt_registry import prompt_text
from .query_classification import explicit_document_titles, normalize_document_title
from .query_understanding import (
    PROJECTION_REFERENCE_STANDARD_NUMBERS,
    QueryPlan,
    TRANSFER_CONDITION_TERMS,
    TRANSFER_EQUIVALENT_TERMS,
    TRANSFER_REPORT_OBJECT_TERMS,
    is_post_filing_license_steps_query,
    is_reserve_filing_materials_query,
    normalize_user_query,
    understand_query,
)
from .retrieval_planner import EvidenceReference, QueryVariant, RetrievalPlanner
from .retrieval_trace import RetrievalTraceLogger
from .schemas import (
    AskRequest,
    AskResponse,
    DocumentStructureResult,
    EvidenceAppliedFilters,
    EvidenceBundleResponse,
    EvidenceRelation,
    AuthorityReferenceFilter,
    KnowledgeSnapshot,
    Limitations,
    NormComparisonStatus,
    RecommendedAction,
    RetrievalStats,
    Source,
)
from .technical_test_hierarchy import (
    MINERAL_PROCESSING_TEST_LEVELS,
    actual_level_from_sufficiency_question,
    level_covers,
    levels_in_text,
    required_level_from_sufficiency_question,
)
from .technical_stage_requirements import (
    ROCK_GOLD_EXPLORATION_CLAUSE,
    ROCK_GOLD_STANDARD_NO,
    TECHNICAL_REQUIREMENT_APPLICABILITY_CLAUSE,
    TECHNICAL_REQUIREMENT_STANDARD_NO,
    TECHNICAL_REQUIREMENT_STANDARD_TITLE,
    explicit_resource_scale_from_text,
    stage_requirement_clauses,
    stage_requirement_evidence_refs,
    stage_requirement_exception_clauses,
    stage_requirement_label,
    stage_requirement_matrix_clauses,
)
from .technical_level_evidence_chain import (
    TechnicalSufficiencyDecision,
    compile_technical_sufficiency_decision,
    level_by_key,
)
from .technical_sufficiency_decision_t092 import (
    compile_technical_sufficiency_decision_t092,
    decision_evidence_is_source_verified,
)
from .web_supplement import WebSupplement


ANSWER_CACHE_ENABLED = False
ANSWER_CACHE: dict[str, AskResponse] = {}
_TECHNICAL_DECISION_UNSET = object()
KNOWLEDGE_SNAPSHOT_INTEGRITY_PREFIX = "knowledge_snapshot_integrity:"
KNOWLEDGE_SERVICE_UNAVAILABLE_PREFIX = "knowledge_service_unavailable:"
T092_DECISION_COMPATIBLE_RUNTIME_IDS = frozenset(
    {
        "v4-hybrid-fixed20-p1fix-t092-v2",
        "v4-hybrid-fixed20-p1fix-t094-v1",
        "v4-hybrid-fixed20-structure-t095-v1",
        "v4-hybrid-fixed20-structure-t096-v1",
    }
)
CACHEABLE_COMPARISON_TERMS = ("不一致", "差异", "不同", "比较", "列举", "哪些标准", "哪些规范")
PROJECTION_DISTANCE_TERMS = ("外推所依据的距离", "外推依据", "外推距离", "依据的距离")
SERVICE_CHANGE_SECTIONS = {
    "expand_area": "扩大矿区范围",
    "shrink_area": "缩小矿区范围",
    "mineral_or_mining_method": "开采主矿种、开采方式",
    "holder_name": "采矿权人名称",
    "transfer": "转让",
}
OIL_GAS_CLASSIFICATION_STANDARD_NO = "GB/T 19492-2020"
OIL_GAS_CLASSIFICATION_CLAUSES = ("4.1", "4.2", "4.3", "4.7", "4.8")
DETERMINISTIC_FAST_INTENTS = {
    "engineering_distance_lookup",
    "projection_numeric_rule",
    "legal_responsibility",
    "service_materials",
    "service_procedure_basis",
    "service_time_limit",
    "authority_responsibility",
    "standard_selection",
    "exploration_to_mining_eligibility",
    "companion_resource_type",
    "exploration_type_factors",
    "basic_analysis_items",
    "projection_comparison",
    "definition_explanation",
    "technical_requirement_sufficiency",
    "technical_stage_requirement",
    "reserve_estimation_basis",
    "document_structure_lookup",
}
SYSTEM_PROMPT = """你是矿产资源标准知识问答 agent。

必须遵守：
1. 只根据给定证据回答标准条款级问题。
2. 如果没有条款级证据，必须明确说明证据不足，不能编造标准条文。
3. 回答优先包含：结论、依据标准名称、标准号、条款、原文片段、适用条件、不确定性。
4. 不要输出大段标准全文；只输出必要引用和摘要。
5. 如果来源存在限制或冲突，必须提示。
6. 涉及表格时，必须按表头、子表头、行名和列名交叉读取，不得把多列数值合并成一个笼统结论。
7. 如果同一问题的高置信证据集中在某一个标准，不要引用低相关度的其他标准。
8. 如果用户询问“应使用哪个标准/适用哪个规范/采用哪个标准”，可以根据标准标题、标准号和目录证据回答，不强制要求条款号。
9. 必须区分勘查程度、报告名称和行政许可条件；不得把“达到详查程度”改写成任何名为“详查报告”的文件都满足转采条件。
10. 回答通常控制在600个汉字以内；比较类问题只保留代表性差异和直接相关短引文。
11. 标准号、文号、文件名称、条款号、外部链接和“建议参考的文件”均属于可核验事实；只能引用本次给定证据中的内容。不得根据模型记忆补充、猜测或推荐任何未出现在证据中的文件。
12. 矿石加工选冶试验程度问题必须同时核对适用矿种勘查规范和 DZ/T 0340-2020：前者用于确定矿种、阶段要求，后者用于核对试验分类和层级。只有给定条款明确显示前置或包含关系时，才可认定高级试验覆盖低级试验；两类规范不一致时应并列说明，不得自行消解。
13. 必须区分“估算或提交储量所依据的技术经济材料”与“储量评审备案申请材料”。前者按储量形成阶段和转换要求回答；后者只按目标办事指南列报件，不得把采矿权申请需要备案文件的关系反向使用。
"""

UNRESOLVED_CONFIRMATION_LINE = re.compile(
    r"(?:请先确认办理类型|变更申请还需进一步说明具体变更事项|请选择更接近你实际需求的方向)"
)
STANDARD_REFERENCE_RE = re.compile(
    r"\b(?:GB|DZ|MT|YS|HJ|JGJ|SL|TD|AQ|NB|DB)(?:[/／][A-Z]{0,4})?\s*\d{2,6}(?:\.\d+)?[-－]\d{4}\b",
    flags=re.IGNORECASE,
)
POLICY_REFERENCE_RE = re.compile(
    r"[\u4e00-\u9fff]{1,12}〔\d{4}〕\d{1,4}号"
)
CONCRETE_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9])\d+(?:\.\d+)?\s*(?:[-~～至]\s*\d+(?:\.\d+)?)?\s*(?:%|％|件|项|个|份|天|日|小时|h|m|米|千米|吨|t|克|kg|公斤|页|条|次|个月|年|万元|元)(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)
FRACTION_RE = re.compile(r"(?<![0-9])\d+\s*[／/]\s*\d+(?![0-9])")
DATE_RE = re.compile(r"\d{4}年(?:\d{1,2}月(?:\d{1,2}日)?)?")
AUTHORITY_ASSERTION_RE = re.compile(
    r"(?P<subject>自然资源部|(?:省|市|县)级自然资源主管部门|自然资源主管部门|国务院)"
    r"[^。；;\n]{0,48}?(?P<verb>负责|主管|审批|登记|备案|颁发)"
)
NORMATIVE_CLAIM_MARKERS = ("仅限", "仅在", "前提", "条件", "除非", "不得", "必须", "应当", "可以", "需要", "需", "为准")


class MiningQAAgent:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.knowledge = KnowledgeClient(settings)
        self.llm = LLMClient(settings)
        self.web = WebSupplement(settings, self.llm)
        self.domain_gate = DomainGate()
        self.gap_tasks = KnowledgeGapTaskStore()
        self.planner = RetrievalPlanner(settings, self.llm)
        self.reranker = EvidenceReranker(settings, self.llm)
        self.trace = RetrievalTraceLogger(
            settings.retrieval_trace_path,
            enabled=settings.retrieval_trace_enabled,
        )

    async def aclose(self) -> None:
        await self.knowledge.aclose()
        await self.llm.aclose()

    async def ask(self, request: AskRequest) -> AskResponse:
        response = await self._execute_evidence_pipeline(request, evidence_only=False)
        if not isinstance(response, AskResponse):  # pragma: no cover - invariant guard
            raise RuntimeError("answer pipeline returned an evidence bundle")
        return response

    async def generate_evidence(self, request: AskRequest) -> EvidenceBundleResponse:
        """Run the governed retrieval and evidence checks without answer synthesis."""

        response = await self._execute_evidence_pipeline(request, evidence_only=True)
        if not isinstance(response, EvidenceBundleResponse):  # pragma: no cover - invariant guard
            raise RuntimeError("evidence pipeline returned an answer")
        return response

    async def _execute_evidence_pipeline(
        self,
        request: AskRequest,
        *,
        evidence_only: bool,
    ) -> AskResponse | EvidenceBundleResponse:
        started = perf_counter()
        trace_id = "trace_" + uuid4().hex
        request_id = request.request_id or "req_" + uuid4().hex
        session_id = request.session_id or str(uuid4())
        question = request.retrieval_question
        t092_decision_enabled = (
            self.settings.technical_sufficiency_decision_version.strip().lower()
            == T092_DECISION_VERSION
        )
        technical_sufficiency_decision = (
            compile_technical_sufficiency_decision_t092(question)
            if t092_decision_enabled
            else compile_technical_sufficiency_decision(question)
        )
        t092_decision_envelope = (
            build_t092_decision_envelope(
                question,
                technical_sufficiency_decision,
            )
            if t092_decision_enabled
            else None
        )
        t092_decision_sha256 = (
            str(t092_decision_envelope["decision_sha256"])
            if t092_decision_envelope
            and t092_decision_envelope.get("decision_sha256")
            else None
        )
        technical_decision_search_kwargs = (
            {
                "technical_decision": technical_sufficiency_decision,
                "decision_question": question,
            }
            if t092_decision_enabled
            else {}
        )
        cache_key = self._cache_key(question, t092_decision_sha256)
        if not evidence_only and ANSWER_CACHE_ENABLED and cache_key in ANSWER_CACHE:
            cached = ANSWER_CACHE[cache_key].model_copy(deep=True)
            cached.session_id = session_id
            self._write_trace(
                trace_id,
                question,
                request.query_plan,
                cached,
                {"cache": {"hit": True}},
                request_id=request_id,
            )
            return cached

        domain_decision = self.domain_gate.check(question)
        if not domain_decision.in_scope:
            limitations = Limitations(
                has_clause_level_evidence=False,
                notes=["问题不属于矿产资源标准规范及相关政策技术服务范围，已拒绝处理。"],
            )
            response = AskResponse(
                answer="本服务仅回答矿产资源、地质勘查、矿山设计、自然资源管理、标准规范及相关政策技术问题，无法处理该问题。",
                session_id=session_id,
                status="out_of_scope",
                limitations=limitations,
                confidence="low",
            )
            response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
            output = (
                self._evidence_bundle_from_response(
                    response,
                    request_id=request_id,
                    trace_id=trace_id,
                    original_question=request.question,
                    retrieval_question=question,
                )
                if evidence_only
                else response
            )
            self._write_trace(
                trace_id, question, None, output, {}, request_id=request_id
            )
            return output

        public_filters = request.filters.model_dump(exclude_none=True)
        filters = {
            key: value
            for key, value in public_filters.items()
            if key in {"domain", "document_types"} and value
        }
        base_plan = request.query_plan or understand_query(question)
        if (
            base_plan.classification
            and base_plan.classification.primary_intent == "out_of_scope"
        ):
            limitations = Limitations(
                has_clause_level_evidence=False,
                notes=["问题理解阶段判定为领域外，未执行知识库检索。"],
            )
            response = AskResponse(
                answer="本服务仅回答矿产资源、地质勘查、矿山设计、自然资源管理及相关标准政策问题，无法处理该问题。",
                session_id=session_id,
                status="out_of_scope",
                limitations=limitations,
                confidence="low",
            )
            response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
            output = (
                self._evidence_bundle_from_response(
                    response,
                    request_id=request_id,
                    trace_id=trace_id,
                    original_question=request.question,
                    retrieval_question=question,
                )
                if evidence_only
                else response
            )
            self._write_trace(
                trace_id, question, base_plan, output, {}, request_id=request_id
            )
            return output

        question_authority_anchor = classify_authority_anchor(
            question,
            base_plan.standard_numbers,
            scope_origin=base_plan.scope_origin,
        )
        filter_authority_anchor = authority_anchor_from_filters(public_filters)
        authority_anchor = merge_authority_scopes(
            question_authority_anchor,
            filter_authority_anchor,
        )
        if (
            base_plan.intent == "document_structure_lookup"
            and authority_anchor.scope_origin == "user"
            and authority_anchor.standard_numbers
        ):
            # Asking for the structure of a named document is itself a hard
            # document-identity request even when the user names only an
            # appendix (for example “附录C”) and no numbered leaf.  Verify the
            # document in the immutable catalog before consulting structure
            # assets; otherwise a nonexistent standard is misdiagnosed as a
            # damaged structure snapshot.  Numeric endpoints such as C.1 and
            # C.15 describe one structure range, not two body-clause targets.
            # The deterministic structure contract validates that range, so
            # keep the hard document identity but remove body authority refs
            # that would clip the subtree to its endpoints.
            authority_anchor = replace(
                authority_anchor,
                mode=AUTHORITY_ANCHOR_STRICT,
                clause_refs=(),
                authority_refs=(),
            )
        applied_filters = EvidenceAppliedFilters(
            domain=public_filters.get("domain"),
            document_types=list(public_filters.get("document_types") or []),
            standard_numbers=list(authority_anchor.standard_numbers),
            authority_refs=[
                AuthorityReferenceFilter(
                    standard_no=reference.standard_no,
                    clause_no=reference.clause_no,
                )
                for reference in authority_anchor.authority_refs
            ],
            clause_ranges=list(request.filters.clause_ranges),
            scope_origin=(
                "merged"
                if authority_anchor.scope_origin == "merged"
                else "request_filter"
                if filter_authority_anchor is not None
                else "question"
                if authority_anchor.is_strict
                else "none"
            ),
            exact_authority_scope=bool(authority_anchor.authority_refs),
        )
        authority_decision = await self._authority_anchor_preflight(authority_anchor)
        if authority_anchor.is_strict and not authority_decision.proceed:
            response = self._authority_anchor_rejection_response(
                request.question,
                session_id,
                base_plan,
                authority_decision,
                started,
            )
            output = (
                self._evidence_bundle_from_response(
                    response,
                    request_id=request_id,
                    trace_id=trace_id,
                    original_question=request.question,
                    retrieval_question=question,
                    applied_filters=applied_filters,
                )
                if evidence_only
                else response
            )
            self._write_trace(
                trace_id,
                question,
                base_plan,
                output,
                {"authority_anchor": authority_decision.to_payload()},
                request_id=request_id,
            )
            return output
        if authority_decision.filter_standard_numbers:
            filters = dict(filters)
            if len(authority_decision.filter_standard_numbers) == 1:
                scoped_standard = authority_decision.filter_standard_numbers[0]
                filters["standard_no"] = scoped_standard
                if authority_anchor.clause_refs:
                    filters["authority_refs"] = [
                        {
                            "standard_no": scoped_standard,
                            "clause_no": clause_ref,
                        }
                        for clause_ref in authority_anchor.clause_refs
                    ]
                    if len(authority_anchor.clause_refs) == 1:
                        filters["clause_no"] = authority_anchor.clause_refs[0]
            else:
                filters["standard_no"] = list(authority_decision.filter_standard_numbers)
            if authority_anchor.authority_refs:
                filters["authority_refs"] = [
                    reference.to_payload()
                    for reference in authority_anchor.authority_refs
                ]

        planner_result = (
            request.prepared_planner_result
            if request.prepared_planner_result is not None
            else await self.planner.plan(question, base_plan)
        )
        plan = planner_result.plan
        if planner_result.error == RetrievalPlanner.PRIVATE_REFERENCE_ERROR:
            # Some unnumbered official materials can only be addressed through
            # a private, snapshot-bound alias registry.  If that binding is
            # missing or tampered with, do not fall back to a title/semantic
            # search: the same words could silently select a different guide
            # or interpretation.  This is a controlled evidence-integrity
            # stop before any Knowledge search, not a corpus gap.
            reason_codes = ["decision_integrity_error"]
            notes = [
                "本次问题所需的私有证据定位无法与当前知识快照完成一致性核验，已在检索前停止。"
            ]
            recommended_action = self._recommended_action(
                reason_codes=reason_codes,
                plan=plan,
                manual_review_required=False,
                document_structure=None,
            )
            response = AskResponse(
                answer=self._insufficient_answer(
                    request.question,
                    notes,
                    reason_codes=reason_codes,
                    recommended_action=recommended_action,
                ),
                session_id=session_id,
                status="insufficient_evidence",
                sources=[],
                retrieval=RetrievalStats(retrieval_rounds=0, query_count=0),
                limitations=Limitations(
                    has_clause_level_evidence=False,
                    notes=notes,
                ),
                confidence="low",
                query_classification=(
                    plan.classification.to_payload()
                    if plan.classification
                    else None
                ),
                reason_codes=reason_codes,
                recommended_action=recommended_action,
            )
            response.retrieval.total_ms = round(
                (perf_counter() - started) * 1000,
                3,
            )
            output = (
                self._evidence_bundle_from_response(
                    response,
                    request_id=request_id,
                    trace_id=trace_id,
                    original_question=request.question,
                    retrieval_question=question,
                    evidence_targets=[],
                    missing_evidence=[],
                    applied_filters=applied_filters,
                    recommended_action=recommended_action,
                )
                if evidence_only
                else response
            )
            self._write_trace(
                trace_id,
                question,
                plan,
                output,
                self._trace_details(
                    planner_result,
                    [],
                    None,
                    {"used": False, "reason": "private_reference_integrity"},
                    authority_decision,
                    [],
                ),
                request_id=request_id,
            )
            return output
        evidence_targets = planner_result.evidence_targets
        decision_evidence_refs = tuple(
            EvidenceReference(
                standard_no=str(reference[0]),
                clause_no=str(reference[1]),
            )
            for reference in (
                getattr(technical_sufficiency_decision, "evidence_refs", ())
                if technical_sufficiency_decision is not None
                else ()
            )
            if isinstance(reference, (list, tuple))
            and len(reference) == 2
            and str(reference[0]).strip()
            and str(reference[1]).strip()
        )
        if decision_evidence_refs:
            # A compiled technical-sufficiency decision already declares the
            # exact normative requirement and the evidence needed to identify
            # the achieved test level.  Bind the public target to those paired
            # references instead of relying on the removed legacy rule that
            # allowed any Source to cover a generic single target.  The
            # decision's logical ``one_of`` describes acceptable technical
            # options; every reference carried by the accepted decision is
            # still required to audit why the selected option satisfies it.
            evidence_targets = (
                QueryVariant(
                    target="技术试验充分性决策的规范依据",
                    query=question,
                    document_types=plan.document_types,
                    required_refs=decision_evidence_refs,
                    ref_operator="all_of",
                ).with_contract(1),
            )
        if authority_anchor.is_strict and authority_anchor.authority_refs:
            evidence_targets = tuple(
                QueryVariant(
                    target=(
                        f"用户指定条款 {reference.standard_no} "
                        f"{reference.clause_no}"
                    ),
                    query=f"{reference.standard_no} {reference.clause_no}",
                    document_types=plan.document_types,
                    required_refs=(
                        EvidenceReference(
                            reference.standard_no,
                            reference.clause_no,
                        ),
                    ),
                ).with_contract(index)
                for index, reference in enumerate(authority_anchor.authority_refs, 1)
            )
        elif (
            authority_anchor.is_strict
            and len(authority_decision.filter_standard_numbers) == 1
            and authority_anchor.clause_refs
        ):
            exact_standard = authority_decision.filter_standard_numbers[0]
            evidence_targets = tuple(
                QueryVariant(
                    target=f"用户指定条款 {exact_standard} {clause_ref}",
                    query=f"{exact_standard} {clause_ref}",
                    document_types=plan.document_types,
                    required_refs=(
                        EvidenceReference(exact_standard, clause_ref),
                    ),
                ).with_contract(index)
                for index, clause_ref in enumerate(authority_anchor.clause_refs, 1)
            )
        compound_status_required = bool(
            plan.classification is not None
            and "status_verification" in plan.classification.secondary_intents
        )
        if compound_status_required and not any(
            target.coverage_binding == "status_metadata"
            for target in evidence_targets
        ):
            evidence_targets = (
                *evidence_targets,
                RetrievalPlanner._status_metadata_variant(plan).with_contract(
                    len(evidence_targets) + 1
                ),
            )
        technical_stage_authority_refs: tuple[EvidenceReference, ...] = ()
        retrieval_filters = filters
        compound_document_titles = (
            explicit_document_titles(plan.original_query)
            if compound_status_required
            else ()
        )
        if compound_status_required:
            # Both branches answer facts about one explicitly named document.
            # Scope the body search by the same deterministic identity used by
            # the status branch; this is an internal Knowledge filter, not a
            # public title-search API.
            requested_numbers = tuple(
                dict.fromkeys(
                    normalized
                    for value in plan.standard_numbers
                    if (normalized := normalize_document_number(value))
                )
            )
            if len(requested_numbers) == 1 or len(compound_document_titles) == 1:
                retrieval_filters = dict(retrieval_filters)
                if len(requested_numbers) == 1:
                    retrieval_filters["standard_no"] = requested_numbers[0]
                if len(compound_document_titles) == 1:
                    retrieval_filters["document_title"] = compound_document_titles[0]
        if plan.intent == "technical_stage_requirement":
            required_stage_refs = tuple(
                dict.fromkeys(
                    reference
                    for target in evidence_targets
                    if target.required
                    for reference in target.required_refs
                )
            )
            useful_stage_refs = list(required_stage_refs)
            if not authority_anchor.authority_refs:
                allowed_standards = {
                    self._normalized_standard_no(value)
                    for value in authority_decision.filter_standard_numbers
                }
                useful_stage_refs.extend(
                    EvidenceReference(standard_no, clause_no)
                    for standard_no, clause_no in stage_requirement_evidence_refs(
                        question
                    )
                    if (
                        not authority_anchor.is_strict
                        or self._normalized_standard_no(standard_no)
                        in allowed_standards
                    )
                )
            technical_stage_authority_refs = tuple(
                dict.fromkeys(useful_stage_refs)
            )
            if technical_stage_authority_refs:
                # The stage matrix has a deterministic, governed clause
                # contract.  Route those paired references directly instead
                # of asking several relevance searches to rediscover them.
                # Non-blocking contextual/exception clauses may be carried in
                # the same package, but target sufficiency is still computed
                # only from ``required_stage_refs``.
                # The public applied_filters remain the caller's scope; this
                # internal narrowing is visible in the Knowledge trace.
                retrieval_filters = dict(retrieval_filters)
                retrieval_filters["authority_refs"] = [
                    reference.to_payload()
                    for reference in technical_stage_authority_refs
                ]
                if len(technical_stage_authority_refs) != 1:
                    retrieval_filters.pop("clause_no", None)
        # A single direct clause can support a simple lookup. Once the model
        # identifies multiple independent targets, every target must be
        # supported before an answer is treated as complete.
        semantic_evidence_required = bool(
            technical_sufficiency_decision is None
            and
            len(evidence_targets) > 1
            and plan.intent
            not in {"technical_stage_requirement", "document_structure_lookup"}
        )
        semantic_target_payload = tuple(
            variant.to_target_payload() for variant in evidence_targets
        )
        required_evidence_targets = [
            variant.target for variant in evidence_targets if variant.required
        ]
        rounds = max(1, min(2, int(self.settings.max_retrieval_rounds)))
        merged_hits: list[dict] = []
        kb_results = []
        rerank_result: RerankResult | None = None
        reranker_ms = 0.0
        knowledge_ms = 0.0
        generation_details: dict[str, object] = {"used": False}
        logical_rounds = 1
        multi_query_count = 0
        supplemental_error_count = 0
        knowledge_errors: list[dict[str, object]] = []

        kb_started = perf_counter()
        initial_plans = (
            [plan]
            if technical_stage_authority_refs
            else self._initial_retrieval_plans(
                plan,
                planner_result.query_variants,
            )
        )
        if compound_status_required:
            initial_plans.append(self._status_metadata_query_plan(plan))
        initial_results = await asyncio.gather(
            *(
                self.knowledge.search(
                    question,
                    retrieval_filters,
                    retrieval_plan,
                    retrieval_round=1,
                    **technical_decision_search_kwargs,
                )
                for index, retrieval_plan in enumerate(initial_plans)
            ),
            return_exceptions=True,
        )
        knowledge_ms += (perf_counter() - kb_started) * 1000
        for index, result in enumerate(initial_results):
            if isinstance(result, Exception):
                supplemental_error_count += 1
                knowledge_errors.append(
                    {
                        "phase": "initial",
                        "route_index": index,
                        "primary": index == 0,
                        "error_type": type(result).__name__,
                    }
                )
                continue
            kb_results.append(result)
            merged_hits = self._merge_hits(merged_hits, result.results)
        multi_query_count = max(0, len(initial_plans) - 1)
        if not kb_results:
            response = self._knowledge_unavailable_response(
                session_id=session_id,
                plan=plan,
                planner_result=planner_result,
                started=started,
                knowledge_ms=knowledge_ms,
                planned_query_count=len(initial_plans),
            )
            output = (
                self._evidence_bundle_from_response(
                    response,
                    request_id=request_id,
                    trace_id=trace_id,
                    original_question=request.question,
                    retrieval_question=question,
                    evidence_targets=required_evidence_targets,
                    missing_evidence=required_evidence_targets,
                )
                if evidence_only
                else response
            )
            self._write_trace(
                trace_id,
                question,
                plan,
                output,
                self._trace_details(
                    planner_result,
                    [],
                    None,
                    {"used": False, "reason": "knowledge_unavailable"},
                    authority_decision,
                    knowledge_errors,
                ),
                request_id=request_id,
            )
            return output
        t092_decision_integrity_error = (
            self._t092_knowledge_integrity_error(
                kb_results,
                t092_decision_envelope or {},
            )
            if t092_decision_enabled
            else None
        )
        knowledge_snapshot, snapshot_integrity_error = (
            self._knowledge_snapshot_validation(
                kb_results,
                catalog_snapshot=authority_decision.knowledge_snapshot,
            )
        )
        if snapshot_integrity_error:
            knowledge_errors.append(
                {
                    "phase": "snapshot_validation",
                    "error_type": snapshot_integrity_error,
                }
            )
        if plan.intent == "technical_stage_requirement":
            merged_hits = self._preserve_technical_stage_contract_hits(
                merged_hits,
                kb_results,
                question,
            )
        kb_result = kb_results[0]
        use_model_evidence = bool(
            not t092_decision_integrity_error
            and not snapshot_integrity_error
            and
            technical_sufficiency_decision is None
            and (
                semantic_evidence_required
                or self.reranker.needs_model(plan)
            )
        )
        audit_hits = self._evidence_audit_hits(
            merged_hits,
            kb_results,
            semantic_evidence_required,
        )

        if use_model_evidence:
            rerank_result = await self.reranker.judge(
                question,
                plan,
                audit_hits,
                force_model=semantic_evidence_required,
                evidence_targets=semantic_target_payload,
            )
            reranker_ms += rerank_result.elapsed_ms
            if not rerank_result.sufficient and rounds > 1:
                supplemental = self._supplemental_plans(
                    plan,
                    planner_result.query_variants,
                    rerank_result,
                )
                if supplemental:
                    logical_rounds = 2
                    multi_query_count += sum(1 for _, is_multi_query in supplemental if is_multi_query)
                    batch_started = perf_counter()
                    batch_results = await asyncio.gather(
                        *(
                            self.knowledge.search(
                                question,
                                retrieval_filters,
                                supplemental_plan,
                                retrieval_round=2,
                                **technical_decision_search_kwargs,
                            )
                            for supplemental_plan, _ in supplemental
                        ),
                        return_exceptions=True,
                    )
                    knowledge_ms += (perf_counter() - batch_started) * 1000
                    for index, result in enumerate(batch_results):
                        if isinstance(result, Exception):
                            supplemental_error_count += 1
                            knowledge_errors.append(
                                {
                                    "phase": "supplemental",
                                    "route_index": index,
                                    "primary": False,
                                    "error_type": type(result).__name__,
                                }
                            )
                            continue
                        kb_results.append(result)
                        merged_hits = self._merge_hits(merged_hits, result.results)
                    if t092_decision_enabled:
                        t092_decision_integrity_error = (
                            self._t092_knowledge_integrity_error(
                                kb_results,
                                t092_decision_envelope or {},
                            )
                        )
                    knowledge_snapshot, snapshot_integrity_error = (
                        self._knowledge_snapshot_validation(
                            kb_results,
                            catalog_snapshot=authority_decision.knowledge_snapshot,
                        )
                    )
                    if snapshot_integrity_error and not any(
                        row.get("phase") == "snapshot_validation"
                        and row.get("error_type") == snapshot_integrity_error
                        for row in knowledge_errors
                    ):
                        knowledge_errors.append(
                            {
                                "phase": "snapshot_validation",
                                "error_type": snapshot_integrity_error,
                            }
                        )
                    audit_hits = self._evidence_audit_hits(
                        merged_hits,
                        kb_results,
                        semantic_evidence_required,
                    )
                    rerank_result = await self.reranker.judge(
                        question,
                        plan,
                        audit_hits,
                        force_model=semantic_evidence_required,
                        evidence_targets=semantic_target_payload,
                    )
                    reranker_ms += rerank_result.elapsed_ms

        if use_model_evidence:
            if rerank_result is None:
                rerank_result = await self.reranker.judge(
                    question,
                    plan,
                    audit_hits,
                    force_model=semantic_evidence_required,
                    evidence_targets=semantic_target_payload,
                )
                reranker_ms += rerank_result.elapsed_ms
            evidence_hits = list(rerank_result.hits)
            if plan.intent in {
                "projection_comparison",
                "reserve_estimation_basis",
                "technical_requirement_sufficiency",
            } or technical_sufficiency_decision is not None:
                concrete_hits = self._select_evidence_hits(
                    merged_hits,
                    question,
                    plan,
                    **(
                        {"technical_decision": technical_sufficiency_decision}
                        if t092_decision_enabled
                        else {}
                    ),
                )
                if concrete_hits:
                    evidence_hits = concrete_hits
        else:
            evidence_hits = self._select_evidence_hits(
                merged_hits,
                question,
                plan,
                **(
                    {"technical_decision": technical_sufficiency_decision}
                    if t092_decision_enabled
                    else {}
                ),
            )
        if any(
            target.coverage_binding == "status_metadata"
            for target in evidence_targets
        ):
            # Status rows are protected governance evidence.  Preserve every
            # row that reached the union so a reranker cannot delete a
            # competing assertion before deterministic conflict checks.
            status_hits = [
                hit
                for hit in merged_hits
                if hit.get("source_type") == "official_metadata"
                or "governance_status" in (hit.get("hit_type") or [])
            ]
            evidence_hits = self._merge_hits(evidence_hits, status_hits)
        sources = [self._source_from_hit(hit) for hit in evidence_hits]
        if t092_decision_enabled and not t092_decision_integrity_error:
            t092_decision_integrity_error = self._t092_one_of_source_integrity_error(
                technical_sufficiency_decision,
                sources,
                t092_decision_envelope or {},
            )
        if t092_decision_integrity_error or snapshot_integrity_error:
            # Evidence whose producer identity is invalid cannot be exposed as
            # a reusable citation, even under an insufficient status.  Keep
            # only sanitized trace diagnostics and require a clean retry.
            sources = []
        sources = self._trim_source_quotes(question, sources, plan)
        status_contract_present = any(
            target.coverage_binding == "status_metadata"
            for target in evidence_targets
        )
        if status_contract_present:
            status_candidates = [
                source
                for source in sources
                if source.source_type == "official_metadata"
            ]
            body_candidates = [
                source
                for source in sources
                if source.source_type != "official_metadata"
            ]
            body_candidates = self._bind_compound_body_to_status_document(
                plan,
                body_candidates,
                status_candidates,
            )
            sources = [
                *filter_sources_to_anchor(authority_anchor, body_candidates),
                *status_candidates,
            ]
        else:
            sources = filter_sources_to_anchor(authority_anchor, sources)
        # ``sources`` is the public evidence surface. Standard-body evidence
        # must satisfy the schema-1.1 direct-source invariant. The only narrow
        # exception is an explicit status-verification request backed by an
        # approved, document-identified official metadata row. Keep the pre-
        # partition list only for insufficiency-cause classification so a
        # rejected locator is reported as governance-blocked rather than as a
        # fictitious corpus/retrieval gap.
        diagnostic_sources = list(sources)
        status_metadata_allowed = status_contract_present
        sources = [
            source
            for source in sources
            if source_is_auditable_direct(source)
            or (
                status_metadata_allowed
                and source_is_auditable_status_metadata(source)
            )
        ]
        document_structure = self._document_structure_from_results(
            kb_results,
            require_all=plan.intent == "document_structure_lookup",
        )
        authority_evidence_consistent = strict_sources_satisfy_anchor(
            authority_anchor,
            (
                [source for source in sources if source_is_auditable_direct(source)]
                if status_contract_present
                else sources
            ),
        )
        if rerank_result is not None and use_model_evidence:
            deterministic_usable, deterministic_clause = self._evaluate_evidence(
                question,
                kb_result.coverage,
                sources,
                plan,
                **(
                    {"technical_decision": technical_sufficiency_decision}
                    if t092_decision_enabled
                    else {}
                ),
            )
            deterministic_override = bool(
                plan.intent
                in {
                    "projection_comparison",
                    "reserve_estimation_basis",
                    "technical_requirement_sufficiency",
                }
                or technical_sufficiency_decision is not None
            )
            has_usable_evidence = rerank_result.sufficient or (
                deterministic_override and deterministic_usable
            )
            has_clause_evidence = bool(sources) and (
                rerank_result.sufficient
                or (deterministic_override and deterministic_clause)
            )
        else:
            has_usable_evidence, has_clause_evidence = self._evaluate_evidence(
                question,
                kb_result.coverage,
                sources,
                plan,
                **(
                    {"technical_decision": technical_sufficiency_decision}
                    if t092_decision_enabled
                    else {}
                ),
            )
        if plan.intent == "document_structure_lookup":
            auditable_sources = [
                source for source in sources if source_is_auditable_direct(source)
            ]
            source_unit_ids = {
                unit_id
                for source in auditable_sources
                for unit_id in source.content_unit_ids
                if unit_id
            }
            structure_unit_ids = {
                item.unit_id
                for item in (document_structure.items if document_structure else [])
                if item.unit_id
            }
            has_clause_evidence = bool(auditable_sources)
            has_usable_evidence = bool(
                document_structure
                and document_structure.complete
                and document_structure.items
                and len(auditable_sources) == len(sources)
                and structure_unit_ids
                and structure_unit_ids.issubset(source_unit_ids)
            )
        legacy_usable_evidence = has_usable_evidence
        document_structure_target_coverage = (
            self._document_structure_target_source_coverage(
                plan,
                evidence_targets,
                document_structure,
                sources,
            )
        )
        status_verification_target_coverage = (
            self._status_verification_target_source_coverage(
                plan,
                evidence_targets,
                sources,
                diagnostic_sources=diagnostic_sources,
            )
        )
        target_assessment = assess_target_coverage(
            evidence_targets,
            sources,
            document_structure_target_id_coverage=(
                document_structure_target_coverage
            ),
            status_verification_target_id_coverage=(
                status_verification_target_coverage
            ),
            reranker_target_id_coverage=(
                rerank_result.target_id_coverage
                if (
                    rerank_result
                    and plan.intent != "document_structure_lookup"
                )
                else None
            ),
            reranker_candidates=audit_hits,
            allow_status_metadata=status_metadata_allowed,
            legacy_single_target_sufficient=legacy_usable_evidence,
        )
        governed_evidence_relations = [
            relation
            for result in kb_results
            for relation in (result.coverage.get("evidence_relations") or [])
            if isinstance(relation, dict)
        ]
        norm_comparison_proofs = [
            proof
            for result in kb_results
            for proof in (result.coverage.get("norm_comparison_proofs") or [])
            if isinstance(proof, dict)
        ]
        governed_evidence_relations.extend(
            governed_conflict_relation_payloads(
                norm_comparison_proofs,
                corpus_snapshot_id=(
                    knowledge_snapshot.corpus_snapshot_id
                    if knowledge_snapshot is not None
                    else None
                ),
            )
        )
        evidence_relations = list(
            build_evidence_relations(
                target_assessment.coverage,
                sources,
                governed_relations=governed_evidence_relations,
                target_relations={
                    target.target_id: {
                        "relation": target.relation_role,
                        "condition": target.relation_condition,
                    }
                    for target in evidence_targets
                    if target.relation_role != "supports"
                },
                corpus_snapshot_id=(
                    knowledge_snapshot.corpus_snapshot_id
                    if knowledge_snapshot is not None
                    else None
                ),
            )
        )
        has_reference_contract = any(
            target.required and target.required_refs for target in evidence_targets
        )
        if has_reference_contract or semantic_evidence_required:
            has_usable_evidence = target_assessment.all_required_covered
        else:
            has_usable_evidence = bool(
                legacy_usable_evidence and target_assessment.all_required_covered
            )
        # Clause-level presence is intentionally independent from whether all
        # required targets are complete.
        has_clause_evidence = target_assessment.has_clause_level_evidence
        if t092_decision_integrity_error:
            has_usable_evidence = False
            has_clause_evidence = False
        if authority_anchor.is_strict and not authority_evidence_consistent:
            has_usable_evidence = False
            has_clause_evidence = False
        notes = list(dict.fromkeys(
            note
            for result in kb_results
            for note in result.coverage.get("notes", [])
        ))
        if t092_decision_integrity_error:
            notes.append(
                "T092 技术充分性决策与知识库运行时或证据哈希不一致，已安全停止作答。"
            )
        if has_usable_evidence:
            notes = [note for note in notes if "未命中可引用证据" not in note]
        if logical_rounds > 1:
            notes.append("首轮证据不足，已按证据缺口执行第二轮受控检索。")
        if multi_query_count:
            notes.append(f"首轮使用 {multi_query_count} 条按证据目标约束的子查询补充召回。")
        if target_assessment.missing_labels:
            notes.append(
                "以下独立证据目标未获得直接条款："
                + "；".join(target_assessment.missing_labels)
            )
        if supplemental_error_count:
            notes.append("部分检索查询执行失败，已使用其余成功结果继续完成证据审查。")
        if planner_result.error:
            notes.append("查询规划器不可用，本次已使用确定性理解方案降级检索。")
        if rerank_result and rerank_result.error:
            notes.append("证据审查器不可用，本次已使用证据关系组进行确定性审查。")
        if authority_anchor.is_strict and not authority_evidence_consistent:
            notes.append(
                "检索结果未同时满足用户指定的标准号和条款锚点，已禁止使用其他依据替代作答。"
            )

        retrieval = RetrievalStats(
            full_text_hits=sum(int(result.retrieval.get("full_text_hits", 0)) for result in kb_results),
            vector_hits=sum(int(result.retrieval.get("vector_hits", 0)) for result in kb_results),
            graph_hits=sum(int(result.retrieval.get("graph_hits", 0)) for result in kb_results),
            web_hits=sum(int(result.retrieval.get("web_hits", 0)) for result in kb_results),
            direct_evidence_hits=(
                max(rerank_result.direct_evidence_count, len(evidence_hits))
                if rerank_result
                else len(evidence_hits)
            ),
            retrieval_rounds=logical_rounds,
            planner_used=planner_result.used,
            reranker_used=bool(rerank_result and rerank_result.used),
            ann_used=any(bool(result.retrieval.get("ann_used")) for result in kb_results),
            query_count=len(kb_results),
            multi_query_used=multi_query_count > 0,
            multi_query_count=multi_query_count,
            mmr_used=any(bool(result.retrieval.get("mmr_used")) for result in kb_results),
            planner_ms=round(planner_result.elapsed_ms, 3),
            knowledge_ms=round(knowledge_ms, 3),
            reranker_ms=round(reranker_ms, 3),
            mmr_ms=round(
                sum(
                    float((result.retrieval.get("timings_ms") or {}).get("mmr") or 0.0)
                    for result in kb_results
                ),
                3,
            ),
        )
        if snapshot_integrity_error:
            # Evidence 1.1 is an auditable contract.  A bundle that cannot be
            # bound to the exact runtime and corpus snapshot must never be
            # advertised as ready, even when its quotations otherwise look
            # sufficient.  Keep clause presence separate so callers can still
            # distinguish usable-looking evidence from a complete evidence
            # package.
            has_usable_evidence = False
            notes.append(
                "知识服务未返回一致、可验证的运行时与语料快照，当前证据包不能标记为 ready。"
            )
        exhaustive_research_required = bool(
            plan.intent == "related_documents"
            and plan.exhaustive_search
            and not (
                document_structure
                and document_structure.complete
                and document_structure.items
            )
        )
        if exhaustive_research_required:
            has_usable_evidence = False
            notes.append(
                "该问题要求全库穷举，当前同步证据检索不能证明清单完整性。"
            )
        reason_codes = (
            []
            if has_usable_evidence
            else self._insufficiency_reason_codes(
                kb_results=kb_results,
                sources=diagnostic_sources,
                merged_hits=merged_hits,
                missing_targets=target_assessment.missing_labels,
                missing_target_ids=tuple(
                    item.target_id
                    for item in target_assessment.coverage
                    if item.required and item.status != "covered"
                ),
                evidence_targets=evidence_targets,
                planner_error=planner_result.error,
                reranker_error=(rerank_result.error if rerank_result else None),
                authority_consistent=authority_evidence_consistent,
                decision_integrity_error=(
                    t092_decision_integrity_error or snapshot_integrity_error
                ),
                allow_status_metadata=status_metadata_allowed,
            )
        )
        if (
            exhaustive_research_required
            and "exhaustive_research_required" not in reason_codes
        ):
            reason_codes.append("exhaustive_research_required")
        if (
            plan.intent == "document_structure_lookup"
            and not has_usable_evidence
            and "structure_incomplete" not in reason_codes
        ):
            explicit_structure_failure = bool(
                document_structure is not None
                and (
                    not document_structure.complete
                    or bool(document_structure.anomalies)
                )
            )
            otherwise_unexplained_missing_structure = bool(
                document_structure is None and not reason_codes
            )
            if explicit_structure_failure or otherwise_unexplained_missing_structure:
                reason_codes.append("structure_incomplete")
        true_document_gap = "snapshot_document_absent" in reason_codes
        if t092_decision_integrity_error:
            notes.append("决策完整性错误不作为知识缺口，也不触发联网补充。")
        elif true_document_gap:
            notes.append(
                "当前已验证知识快照未收录目标文件，已返回受治理的补库动作；"
                "本次公共读请求不自动联网，也不写入候选暂存区或正式知识库。"
            )
        elif not has_usable_evidence:
            notes.append("本次不足源于检索、映射、结构或治理状态，不作为普通文档补库任务。")

        limitations = Limitations(has_clause_level_evidence=has_clause_evidence, notes=notes)
        norm_status, manual_review_required = norm_comparison_signal(
            question,
            sources,
            governed_proofs=norm_comparison_proofs,
            corpus_snapshot_id=(
                knowledge_snapshot.corpus_snapshot_id
                if knowledge_snapshot is not None
                else None
            ),
        )
        if any(relation.relation == "conflicts" for relation in evidence_relations):
            norm_status = "conflict_or_uncertain"
            manual_review_required = True
        recommended_action = self._recommended_action(
            reason_codes=reason_codes,
            plan=plan,
            manual_review_required=manual_review_required,
            document_structure=document_structure,
        )

        if not has_usable_evidence:
            # Public read requests return a deterministic governance action;
            # they do not create a persistent task as a hidden side effect.
            # This makes repeated Ask/Evidence calls idempotent.  Candidate
            # discovery, OCR and snapshot promotion remain explicit governed
            # workflows outside the immutable production corpus.
            gap_task = None
            response = AskResponse(
                answer=self._insufficient_answer(
                    request.question,
                    notes,
                    reason_codes=reason_codes,
                    recommended_action=recommended_action,
                ),
                session_id=session_id,
                status="insufficient_evidence",
                sources=sources,
                retrieval=retrieval,
                limitations=limitations,
                knowledge_gap_task=gap_task,
                confidence="low",
                mode_recommendation=("deep" if requires_deep_research(plan, question) else None),
                mode_recommendation_reason=(
                    "该问题需要扩大候选范围并逐文件核验，建议使用深度模式。"
                    if requires_deep_research(plan, question)
                    else None
                ),
                query_classification=(
                    plan.classification.to_payload() if plan.classification else None
                ),
                reason_codes=reason_codes,
                knowledge_snapshot=knowledge_snapshot,
                recommended_action=recommended_action,
            )
            response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
            missing_evidence = list(target_assessment.missing_labels)
            output = (
                self._evidence_bundle_from_response(
                    response,
                    request_id=request_id,
                    trace_id=trace_id,
                    original_question=request.question,
                    retrieval_question=question,
                    evidence_targets=required_evidence_targets,
                    missing_evidence=missing_evidence,
                    target_coverage=list(target_assessment.coverage),
                    evidence_relations=evidence_relations,
                    applied_filters=applied_filters,
                    document_structure=document_structure,
                    norm_comparison_status=norm_status,
                    manual_review_required=manual_review_required,
                    recommended_action=recommended_action,
                )
                if evidence_only
                else response
            )
            self._write_trace(
                trace_id,
                question,
                plan,
                output,
                self._trace_details(
                    planner_result,
                    kb_results,
                    rerank_result,
                    generation_details,
                    authority_decision,
                    knowledge_errors,
                ),
                request_id=request_id,
            )
            return output

        if evidence_only:
            confidence = (
                "high"
                if rerank_result and rerank_result.confidence >= 0.8
                else "medium" if sources else "low"
            )
            response = EvidenceBundleResponse(
                request_id=request_id,
                trace_id=trace_id,
                session_id=session_id,
                question=request.question,
                retrieval_question=question,
                status="ready",
                answerable=True,
                sources=sources,
                retrieval=retrieval,
                limitations=limitations,
                confidence=confidence,
                query_classification=(
                    plan.classification.to_payload() if plan.classification else None
                ),
                evidence_targets=required_evidence_targets,
                missing_evidence=[],
                target_coverage=list(target_assessment.coverage),
                evidence_relations=evidence_relations,
                reason_codes=[],
                knowledge_snapshot=knowledge_snapshot,
                applied_filters=applied_filters,
                norm_comparison_status=norm_status,
                manual_review_required=manual_review_required,
                document_structure=document_structure,
                recommended_action=recommended_action,
            )
            response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
            self._write_trace(
                trace_id,
                question,
                plan,
                response,
                self._trace_details(
                    planner_result,
                    kb_results,
                    rerank_result,
                    {"used": False, "reason": "evidence_only"},
                    authority_decision,
                    knowledge_errors,
                ),
                request_id=request_id,
            )
            return response

        def deterministic_fast_answer(answer_sources: list[Source]) -> str | None:
            return self._fast_answer(
                question,
                answer_sources,
                plan,
                **(
                    {"technical_decision": technical_sufficiency_decision}
                    if t092_decision_enabled
                    else {}
                ),
            )

        synthesis_started = perf_counter()
        answer = (
            None
            if semantic_evidence_required
            else deterministic_fast_answer(sources)
            if (
                plan.intent in DETERMINISTIC_FAST_INTENTS
                or self._is_oil_gas_resource_classification_question(question)
                or technical_sufficiency_decision is not None
            )
            else None
        )
        if answer is not None:
            generation_details = {
                "used": False,
                "reason": (
                    "deterministic_definition_template"
                    if plan.intent == "definition_explanation"
                    else "deterministic_answer_template"
                ),
            }
        if (
            answer is None
            and not (t092_decision_enabled and technical_sufficiency_decision is not None)
            and rerank_result
            and rerank_result.sufficient
            and rerank_result.grounded_answer
        ):
            answer = rerank_result.grounded_answer
        if answer is None and (not self.llm.enabled or bool(rerank_result and rerank_result.error)):
            answer = deterministic_fast_answer(sources)
        if (
            answer is None
            and not (t092_decision_enabled and technical_sufficiency_decision is not None)
        ):
            try:
                max_tokens = (
                    self._definition_max_tokens(sources, plan)
                    if plan.intent == "definition_explanation"
                    else self.settings.answer_max_tokens
                )
                temperature = 0.0 if plan.intent == "definition_explanation" else None
                with llm_call_context("answer_generation"):
                    completion = await self.llm.complete_detailed(
                        self._messages(
                            question,
                            sources,
                            limitations,
                            plan,
                            rerank_result.facts if rerank_result else (),
                        ),
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                answer = completion.content
                generation_details = {
                    "used": True,
                    "finish_reason": completion.finish_reason,
                    "prompt_tokens": completion.prompt_tokens,
                    "completion_tokens": completion.completion_tokens,
                    "temperature": (
                        temperature if temperature is not None else self.settings.answer_temperature
                    ),
                    "max_tokens": max_tokens,
                    "truncated": completion.finish_reason == "length",
                }
                if completion.finish_reason == "length":
                    # A token-limited draft may end in the middle of a clause
                    # even when the provider exposes a non-empty body.  Never
                    # publish that fragment after the evidence gate passed;
                    # use the same deterministic, source-only fallback as an
                    # empty completion.
                    answer = deterministic_fast_answer(sources) or self._evidence_summary_answer(sources)
                    limitations.notes.append(
                        "回答模型输出达到长度上限，已按审查通过的证据生成确定性答案。"
                    )
                    generation_details["truncated_completion_fallback"] = True
            except Exception:
                answer = deterministic_fast_answer(sources) or self._evidence_summary_answer(sources)
                limitations.notes.append("回答模型调用超时或不可用，已按审查通过的证据生成确定性降级答案。")
                generation_details = {"used": False, "error": "answer_model_unavailable"}
        t092_deterministic_answer_failed = bool(
            t092_decision_enabled
            and technical_sufficiency_decision is not None
            and not str(answer or "").strip()
        )
        if t092_deterministic_answer_failed:
            limitations.notes.append(
                "T092 决策虽已通过证据门，但确定性答案合同未能生成，已禁止降级到通用模型。"
            )
            answer = self._insufficient_answer(request.question, limitations.notes)
            generation_details = {
                "used": False,
                "reason": "t092_deterministic_answer_fail_closed",
            }
        elif not str(answer or "").strip():
            # Some OpenAI-compatible providers can consume the full token
            # budget in hidden reasoning and return an empty visible body with
            # finish_reason=length. Never expose an empty answer when the
            # evidence gate has already passed.
            answer = deterministic_fast_answer(sources) or self._evidence_summary_answer(sources)
            limitations.notes.append(
                "回答模型未返回可见正文，已按审查通过的证据生成确定性答案。"
            )
            generation_details["empty_completion_fallback"] = True
        retrieval.synthesis_ms = round((perf_counter() - synthesis_started) * 1000, 3)
        answer = self._remove_stale_confirmation(answer, plan)
        if (
            not t092_deterministic_answer_failed
            and self._answer_has_unverified_document_reference(answer, sources)
        ):
            # Prompting is not a sufficient integrity control. Reject the
            # entire model draft instead of attempting to delete individual
            # hallucinated references, which could leave an unsupported claim.
            answer = deterministic_fast_answer(sources) or self._evidence_summary_answer(sources)
            limitations.notes.append(
                "已拦截包含本次证据以外文件引用的生成内容，并改用可回溯证据答案。"
            )
            generation_details["grounding_guard_triggered"] = True
        elif (
            not t092_deterministic_answer_failed
            and self._answer_has_unsupported_factual_claim(answer, sources)
        ):
            # A real citation does not make an invented number, authority or
            # condition trustworthy. Fall back to the evidence itself when a
            # concrete claim cannot be traced to this request's sources.
            answer = deterministic_fast_answer(sources) or self._evidence_summary_answer(sources)
            limitations.notes.append(
                "已拦截本次证据未支撑的具体事实主张，并改用可回溯证据答案。"
            )
            generation_details["factual_grounding_guard_triggered"] = True
        answer = self._append_source_links(answer, sources)
        response = AskResponse(
            answer=answer,
            session_id=session_id,
            status=(
                "insufficient_evidence"
                if t092_deterministic_answer_failed
                else "answered"
            ),
            sources=sources,
            retrieval=retrieval,
            limitations=limitations,
            confidence="low"
            if t092_deterministic_answer_failed
            else "high"
            if rerank_result and rerank_result.confidence >= 0.8
            else "medium" if sources else "low",
            mode_recommendation=("deep" if requires_deep_research(plan, question) else None),
            mode_recommendation_reason=(
                "该问题涉及跨文件完整性核验或差异比较，深度模式会枚举候选文件并逐份审查。"
                if requires_deep_research(plan, question)
                else None
            ),
            query_classification=(
                plan.classification.to_payload() if plan.classification else None
            ),
            reason_codes=(
                ["decision_integrity_error"]
                if t092_deterministic_answer_failed
                else []
            ),
            knowledge_snapshot=knowledge_snapshot,
        )
        response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
        if ANSWER_CACHE_ENABLED and self._is_cacheable_question(question):
            ANSWER_CACHE[cache_key] = response.model_copy(deep=True)
        self._write_trace(
            trace_id,
            question,
            plan,
            response,
            self._trace_details(
                planner_result,
                kb_results,
                rerank_result,
                generation_details,
                authority_decision,
                knowledge_errors,
            ),
            request_id=request_id,
        )
        return response

    async def _authority_anchor_preflight(
        self,
        anchor: AuthorityAnchor,
    ) -> AuthorityCatalogDecision:
        if not anchor.is_strict:
            return evaluate_authority_catalog(anchor, ())
        try:
            responses = await asyncio.gather(
                *(
                    self.knowledge.standards(
                        {
                            "standard_no": standard_no,
                            "page": 1,
                            "page_size": 100,
                        }
                    )
                    for standard_no in anchor.standard_numbers
                )
            )
        except ValidationError:
            return AuthorityCatalogDecision(
                anchor=anchor,
                proceed=False,
                blocked_standard_numbers=anchor.standard_numbers,
                reason=(
                    KNOWLEDGE_SNAPSHOT_INTEGRITY_PREFIX
                    + "catalog_snapshot_schema_invalid"
                ),
            )
        except Exception:
            return AuthorityCatalogDecision(
                anchor=anchor,
                proceed=False,
                blocked_standard_numbers=anchor.standard_numbers,
                reason=(
                    KNOWLEDGE_SERVICE_UNAVAILABLE_PREFIX
                    + "catalog_request_failed"
                ),
            )
        items = [item for response in responses for item in response.items]
        snapshot, snapshot_error = self._knowledge_snapshot_from_payloads(
            [
                (
                    response.knowledge_snapshot.model_dump(mode="json")
                    if response.knowledge_snapshot is not None
                    else None
                )
                for response in responses
            ]
        )
        if snapshot_error:
            return AuthorityCatalogDecision(
                anchor=anchor,
                proceed=False,
                blocked_standard_numbers=anchor.standard_numbers,
                reason=KNOWLEDGE_SNAPSHOT_INTEGRITY_PREFIX + snapshot_error,
            )
        decision = evaluate_authority_catalog(anchor, items)
        return replace(
            decision,
            knowledge_snapshot=(
                snapshot.model_dump(mode="json") if snapshot is not None else None
            ),
        )

    @staticmethod
    def _authority_anchor_rejection_response(
        original_question: str,
        session_id: str,
        plan: QueryPlan,
        decision: AuthorityCatalogDecision,
        started: float,
    ) -> AskResponse:
        numbers = "、".join(decision.anchor.standard_numbers)
        clauses = "、".join(decision.anchor.clause_refs)
        snapshot_integrity_error = bool(
            decision.reason
            and decision.reason.startswith(KNOWLEDGE_SNAPSHOT_INTEGRITY_PREFIX)
        )
        knowledge_service_unavailable = bool(
            decision.reason
            and decision.reason.startswith(KNOWLEDGE_SERVICE_UNAVAILABLE_PREFIX)
        )
        if snapshot_integrity_error:
            answer = (
                "知识服务返回的证据快照身份缺失、版本不受支持或相互冲突，"
                f"因此当前无法核验用户指定依据 **{numbers}**，也不能形成条款级结论。"
            )
        elif knowledge_service_unavailable:
            answer = (
                f"知识服务暂时不可用，当前无法核验用户指定依据 **{numbers}**，"
                "因此本次停止作答。请稍后重试。"
            )
        elif decision.missing_standard_numbers:
            answer = (
                f"当前知识库无法核验用户指定的标准号 **{numbers}**，"
                f"因此不能依据该标准{f'第{clauses}条' if clauses else ''}给出结论。"
                "请核对标准号，或提供正式文本供核验。"
            )
        elif decision.blocked_standard_numbers:
            answer = (
                f"当前知识库已收录用户指定的标准 **{numbers}**，"
                "但其治理状态不允许作为现行回答依据，因此本次不形成肯定结论，"
                "也不会改用其他标准替代。"
            )
        else:
            answer = (
                f"当前无法完成对用户指定标准 **{numbers}** 的目录和治理状态核验，"
                "因此本次停止作答。"
            )
        notes = [decision.reason or "用户指定依据未通过确定性权威锚点验证。"]
        reason_codes = (
            ["decision_integrity_error"]
            if snapshot_integrity_error
            else ["knowledge_service_unavailable"]
            if knowledge_service_unavailable
            else ["snapshot_document_absent"]
            if decision.missing_standard_numbers
            else ["governance_blocked"]
            if decision.blocked_standard_numbers
            else ["knowledge_service_unavailable"]
        )
        recommended_action = MiningQAAgent._recommended_action(
            reason_codes=reason_codes,
            plan=plan,
            manual_review_required=False,
            document_structure=None,
        )
        response = AskResponse(
            answer=answer,
            session_id=session_id,
            status="insufficient_evidence",
            sources=[],
            retrieval=RetrievalStats(retrieval_rounds=0, query_count=0),
            limitations=Limitations(has_clause_level_evidence=False, notes=notes),
            confidence="low",
            query_classification=(
                plan.classification.to_payload() if plan.classification else None
            ),
            reason_codes=reason_codes,
            knowledge_snapshot=(
                KnowledgeSnapshot.model_validate(decision.knowledge_snapshot)
                if decision.knowledge_snapshot
                else None
            ),
            recommended_action=recommended_action,
        )
        response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
        return response

    @staticmethod
    def _knowledge_unavailable_response(
        *,
        session_id: str,
        plan: QueryPlan,
        planner_result,
        started: float,
        knowledge_ms: float,
        planned_query_count: int,
    ) -> AskResponse:
        notes = [
            "知识库检索服务暂时不可用或超过安全等待时限；本次未取得可核验条款证据，"
            "未生成结论，也未将基础设施故障登记为知识缺口。"
        ]
        response = AskResponse(
            answer="当前知识库检索暂时不可用，无法取得可核验的条款证据，因此本次停止作答。请稍后重试。",
            session_id=session_id,
            status="insufficient_evidence",
            sources=[],
            retrieval=RetrievalStats(
                retrieval_rounds=1,
                planner_used=planner_result.used,
                query_count=0,
                multi_query_used=planned_query_count > 1,
                multi_query_count=max(0, planned_query_count - 1),
                planner_ms=round(planner_result.elapsed_ms, 3),
                knowledge_ms=round(knowledge_ms, 3),
            ),
            limitations=Limitations(
                has_clause_level_evidence=False,
                notes=notes,
            ),
            confidence="low",
            query_classification=(
                plan.classification.to_payload() if plan.classification else None
            ),
            reason_codes=["knowledge_service_unavailable"],
        )
        response.retrieval.total_ms = round((perf_counter() - started) * 1000, 3)
        return response

    @staticmethod
    def _remove_stale_confirmation(answer: str, plan: QueryPlan) -> str:
        classification = plan.classification
        if not classification or classification.missing_slots:
            return answer
        lines = [
            line
            for line in answer.splitlines()
            if not UNRESOLVED_CONFIRMATION_LINE.search(line)
        ]
        return "\n".join(lines).strip()

    def _initial_retrieval_plans(
        self,
        plan: QueryPlan,
        variants: tuple[QueryVariant, ...],
    ) -> list[QueryPlan]:
        """Build independent first-round searches for model-identified evidence goals."""
        plans = [plan]
        if plan.intent == "document_structure_lookup":
            # A structure lookup is a deterministic, single-document subtree
            # enumeration.  Additional semantic variants would only repeat
            # the same subtree and could introduce cross-round disagreement.
            return plans
        if not self.settings.controlled_multi_query_enabled:
            return plans
        # A simple deterministic lookup has one evidence objective.  A model
        # paraphrase of that same objective must not launch a second copy of
        # the primary v4 fixed-20 search.  Independent multi-part objectives
        # still retain their separate routes below.
        needs_controlled_supplement = bool(
            plan.intent == "reserve_estimation_basis"
            or plan.intent == "technical_stage_requirement"
            or (
                plan.intent == "service_materials"
                and is_reserve_filing_materials_query(plan.normalized_query)
            )
        )
        if (
            plan.intent in DETERMINISTIC_FAST_INTENTS
            and len(variants) <= 1
            and not needs_controlled_supplement
        ):
            return plans

        limit = max(1, min(3, int(self.settings.controlled_multi_query_max)))
        if plan.intent == "technical_stage_requirement":
            # Exploration-stage review uses two compact general-standard
            # queries (matrix/exception) plus the applicable mineral standard.
            # They run concurrently and are deterministically validated.
            limit = max(3, limit)
        seen = {normalize_user_query(plan.retrieval_query)}
        preserve_explicit_scope = plan.scope_origin == "user"
        for variant in variants:
            retrieval_query = normalize_user_query(variant.query)
            if not retrieval_query or retrieval_query in seen:
                continue
            seen.add(retrieval_query)
            plans.append(
                replace(
                    plan,
                    retrieval_query=retrieval_query,
                    # A deterministic anchor is useful for the primary search,
                    # but must not suppress a second relation discovered by
                    # the semantic planner.  Explicit authority remains
                    # enforced by the separate governed Knowledge filters.
                    candidate_title_terms=(
                        plan.candidate_title_terms if preserve_explicit_scope else ()
                    ),
                    standard_numbers=plan.standard_numbers if preserve_explicit_scope else (),
                    scope_origin="semantic_target",
                    document_types=variant.document_types or plan.document_types,
                    # The target query supplies its own relation. Reusing the
                    # parent query's AND groups can otherwise discard a valid
                    # policy clause that answers a different evidence slot.
                    required_evidence_groups=(),
                    alternative_terms=tuple(
                        dict.fromkeys(
                            (*plan.alternative_terms, *variant.alternative_terms, variant.target)
                        )
                    ),
                )
            )
            if len(plans) > limit:
                break
        return plans

    @staticmethod
    def _status_metadata_query_plan(plan: QueryPlan) -> QueryPlan:
        """Compile the status branch of an explicit compound question.

        The original body plan remains untouched for clause retrieval.  This
        sibling plan exists only to ask the immutable Store for the exact
        document's official status row, so status words cannot redirect the
        body route and body relevance cannot stand in for metadata.
        """

        if plan.classification is None:
            return plan
        return replace(
            plan,
            intent="standard_selection",
            retrieval_query=plan.normalized_query,
            search_mode="catalog",
            required_evidence_groups=(),
            comparison_dimensions=(),
            exhaustive_search=False,
            classification=replace(
                plan.classification,
                primary_intent="status_verification",
                secondary_intents=(),
            ),
            retrieval_branch="status_metadata",
        )

    @staticmethod
    def _bind_compound_body_to_status_document(
        plan: QueryPlan,
        body_sources: list[Source],
        status_sources: list[Source],
    ) -> list[Source]:
        """Keep body evidence bound to the compound request's status document.

        A status row and a body clause are two evidence roles, not two document
        identities.  The body can survive only when exactly one determinate
        official metadata row matches every explicit identity supplied by the
        user, and its immutable ``document_id`` matches the body Source.  This
        prevents a reranker from composing ``document A status + document B
        body`` into an apparently complete answer.
        """

        classification = plan.classification
        if (
            classification is None
            or "status_verification" not in classification.secondary_intents
        ):
            return body_sources
        requested_numbers = {
            normalize_document_number(value)
            for value in plan.standard_numbers
            if normalize_document_number(value)
        }
        requested_titles = set(explicit_document_titles(plan.original_query))
        if (
            len(requested_numbers) > 1
            or len(requested_titles) > 1
            or (not requested_numbers and not requested_titles)
        ):
            return []

        def matches_identity(source: Source) -> bool:
            return bool(
                (
                    not requested_numbers
                    or normalize_document_number(source.standard_no)
                    in requested_numbers
                )
                and (
                    not requested_titles
                    or normalize_document_title(source.title)
                    in requested_titles
                )
            )

        matching_status = [
            source
            for source in status_sources
            if matches_identity(source)
            and source_has_determinate_status_metadata(source)
        ]
        if len(matching_status) != 1:
            return []
        document_id = matching_status[0].document_id
        return [
            source
            for source in body_sources
            if source.document_id == document_id and matches_identity(source)
        ]

    @staticmethod
    def _evidence_audit_hits(
        merged_hits: list[dict],
        kb_results: list,
        semantic_evidence_required: bool,
    ) -> list[dict]:
        if not semantic_evidence_required:
            return merged_hits

        selected: list[dict] = []
        seen: set[str] = set()

        def add(hit: dict) -> None:
            key = str(hit.get("chunk_id") or hit.get("document_id") or "")
            if not key or key in seen:
                return
            seen.add(key)
            selected.append(hit)

        # Preserve a small evidence set from each independent target before
        # global score ordering. A material row may legitimately rank above a
        # policy clause, but cannot replace that clause's legal relation.
        for result in kb_results:
            for hit in result.results[:3]:
                add(hit)
        for hit in merged_hits:
            if len(selected) >= 14:
                break
            add(hit)
        return selected[:14]

    @classmethod
    def _preserve_technical_stage_contract_hits(
        cls,
        merged_hits: list[dict],
        kb_results: list,
        question: str,
    ) -> list[dict]:
        """Keep exact fixed-item evidence outside generic score truncation."""

        expected = {
            (cls._normalized_standard_no(standard_no), clause)
            for standard_no, clause in stage_requirement_evidence_refs(question)
        }
        all_hits = [
            hit
            for result in kb_results
            for hit in getattr(result, "results", [])
        ]
        required: list[dict] = []
        for ref in expected:
            matches = [
                hit
                for hit in all_hits
                if (
                    cls._normalized_standard_no(hit.get("standard_no")),
                    str(hit.get("clause_no") or hit.get("section_path") or ""),
                )
                == ref
            ]
            if matches:
                required.append(
                    max(matches, key=lambda hit: float(hit.get("score") or 0.0))
                )

        output: list[dict] = []
        seen: set[str] = set()
        for hit in (*required, *merged_hits):
            key = str(
                hit.get("chunk_id")
                or hit.get("unit_id")
                or (
                    cls._normalized_standard_no(hit.get("standard_no")),
                    hit.get("clause_no") or hit.get("section_path"),
                )
            )
            if not key or key in seen:
                continue
            seen.add(key)
            output.append(hit)
        return output[:64]

    def _merge_hits(self, existing: list[dict], incoming: list[dict]) -> list[dict]:
        merged: dict[tuple[str, str, str], dict] = {}
        order: list[tuple[str, str, str]] = []
        for hit in [*existing, *incoming]:
            key = (
                str(hit.get("chunk_id") or hit.get("document_id") or ""),
                str(hit.get("clause_no") or hit.get("section_path") or ""),
                str(hit.get("quote") or "")[:120],
            )
            if key not in merged:
                merged[key] = dict(hit)
                order.append(key)
                continue
            current = merged[key]
            if float(hit.get("score") or 0.0) > float(current.get("score") or 0.0):
                preserved_routes = current.get("hit_type") or []
                current = dict(hit)
                current["hit_type"] = preserved_routes
                merged[key] = current
            current["hit_type"] = sorted(
                set(current.get("hit_type") or []) | set(hit.get("hit_type") or [])
            )
        return sorted(
            (merged[key] for key in order),
            key=lambda hit: float(hit.get("score") or 0.0),
            reverse=True,
        )[:48]

    def _refined_plan(self, plan: QueryPlan, result: RerankResult) -> QueryPlan:
        refined_query = normalize_user_query(result.refined_query)
        refined_terms = tuple(
            dict.fromkeys(
                term
                for term in (*plan.alternative_terms, *result.refined_terms)
                if term
            )
        )
        parts = [refined_query, *refined_terms, *plan.required_terms, *plan.standard_numbers]
        retrieval_query = " ".join(dict.fromkeys(part for part in parts if part))[:1000]
        return replace(
            plan,
            retrieval_query=retrieval_query or plan.retrieval_query,
            alternative_terms=refined_terms,
            search_mode="exhaustive" if plan.search_mode == "comparison" else plan.search_mode,
            exhaustive_search=True,
        )

    def _supplemental_plans(
        self,
        plan: QueryPlan,
        variants: tuple[QueryVariant, ...],
        result: RerankResult,
    ) -> list[tuple[QueryPlan, bool]]:
        limit = max(1, min(3, int(self.settings.controlled_multi_query_max)))
        supplemental: list[tuple[QueryPlan, bool]] = []
        seen = {plan.retrieval_query}
        refined = self._refined_plan(plan, result)
        if refined.retrieval_query not in seen:
            supplemental.append((refined, False))
            seen.add(refined.retrieval_query)

        multi_query_allowed = (
            self.settings.controlled_multi_query_enabled
            and not plan.has_hard_candidate_scope
            and not plan.standard_numbers
            and (
                plan.search_mode in {"comparison", "exhaustive"}
                or plan.intent in {
                    "general",
                    "regulation_lookup",
                    "related_documents",
                    "projection_comparison",
                    "clause_comparison",
                }
            )
        )
        if multi_query_allowed:
            for variant in variants:
                retrieval_query = normalize_user_query(variant.query)
                if not retrieval_query or retrieval_query in seen:
                    continue
                seen.add(retrieval_query)
                supplemental.append(
                    (
                        replace(
                            plan,
                            retrieval_query=retrieval_query,
                            alternative_terms=tuple(
                                dict.fromkeys((*plan.alternative_terms, variant.target))
                            ),
                            exhaustive_search=True,
                        ),
                        True,
                    )
                )
                if len(supplemental) >= limit:
                    break
        return supplemental[:limit]

    def _trace_details(
        self,
        planner_result,
        kb_results: list,
        rerank_result: RerankResult | None,
        generation: dict[str, object] | None = None,
        authority_decision: AuthorityCatalogDecision | None = None,
        knowledge_errors: list[dict[str, object]] | None = None,
    ) -> dict:
        snapshot_integrity_failed = any(
            row.get("phase") == "snapshot_validation"
            for row in (knowledge_errors or [])
        )

        def trace_coverage(result) -> dict:
            coverage = dict(result.coverage)
            if snapshot_integrity_failed:
                # On a producer-identity conflict, recording either side's raw
                # runtime/corpus/version/hash values can misleadingly bless one
                # of the conflicting identities and unnecessarily expands the
                # trace surface.  Keep only the sanitized conflict class in
                # knowledge_errors.  Normal traces retain the full snapshot.
                coverage.pop("knowledge_snapshot", None)
            return coverage

        authority_payload = (
            authority_decision.to_payload() if authority_decision else None
        )
        if snapshot_integrity_failed and authority_payload is not None:
            authority_payload.pop("knowledge_snapshot", None)
        return {
            "authority_anchor": authority_payload,
            "planner": {
                "used": planner_result.used,
                "elapsed_ms": round(planner_result.elapsed_ms, 3),
                "error": planner_result.error,
                "query_variants": [
                    {
                        "target": variant.target,
                        "query": variant.query,
                        "document_types": variant.document_types,
                        "alternative_terms": variant.alternative_terms,
                    }
                    for variant in planner_result.query_variants
                ],
                "evidence_targets": [
                    {
                        "target_id": target.target_id,
                        "target": target.target,
                        "query": target.query,
                        "document_types": target.document_types,
                        "required": target.required,
                        "required_refs": [
                            reference.to_payload()
                            for reference in target.required_refs
                        ],
                        "ref_operator": target.ref_operator,
                    }
                    for target in planner_result.evidence_targets
                ],
            },
            "knowledge_rounds": [
                {
                    "retrieval": result.retrieval,
                    "coverage": trace_coverage(result),
                    "candidate_count_returned": len(result.results),
                    "candidate_sources": [
                        {
                            "document_id": hit.get("document_id"),
                            "chunk_id": hit.get("chunk_id"),
                            "standard_no": hit.get("standard_no"),
                            "clause": hit.get("clause_no") or hit.get("section_path"),
                            "score": hit.get("score"),
                            "routes": hit.get("hit_type") or [],
                        }
                        for hit in result.results
                    ],
                }
                for result in kb_results
            ],
            "knowledge_errors": knowledge_errors or [],
            "reranker": {
                "used": rerank_result.used,
                "elapsed_ms": round(rerank_result.elapsed_ms, 3),
                "sufficient": rerank_result.sufficient,
                "direct_evidence_count": rerank_result.direct_evidence_count,
                "refined_query": rerank_result.refined_query,
                "missing_evidence_groups": rerank_result.missing_evidence_groups,
                "grounded_answer_generated": bool(rerank_result.grounded_answer),
                "error": rerank_result.error,
            }
            if rerank_result
            else None,
            "generation": generation or {"used": False},
        }

    @staticmethod
    def _knowledge_snapshot_from_payloads(
        raw_snapshots: list[object],
    ) -> tuple[KnowledgeSnapshot | None, str | None]:
        """Validate producer-owned snapshot identities without repairing them.

        A quotation and its snapshot identity are one auditable fact.  The
        consumer cannot invent a missing contract version or normalize a
        conflicting runtime into agreement.  Error values intentionally name
        only the conflict class so traces do not need to copy producer values.
        """

        if not raw_snapshots:
            return None, "snapshot_missing"
        if any(not isinstance(raw, dict) for raw in raw_snapshots):
            return None, "snapshot_missing"
        payloads = [raw for raw in raw_snapshots if isinstance(raw, dict)]

        versions = [raw.get("evidence_contract_version") for raw in payloads]
        if any(value is None or not str(value).strip() for value in versions):
            return None, "contract_version_missing"
        if len({str(value) for value in versions}) != 1:
            return None, "contract_version_conflict"
        if str(versions[0]) != "1.1":
            return None, "contract_version_unsupported"

        runtime_ids = [raw.get("evidence_runtime_id") for raw in payloads]
        if any(value is None or not str(value).strip() for value in runtime_ids):
            return None, "runtime_id_missing"
        if len({str(value) for value in runtime_ids}) != 1:
            return None, "runtime_conflict"

        corpus_ids = [raw.get("corpus_snapshot_id") for raw in payloads]
        if any(value is None or not str(value).strip() for value in corpus_ids):
            return None, "corpus_snapshot_id_missing"
        if len({str(value) for value in corpus_ids}) != 1:
            return None, "corpus_conflict"

        snapshots: list[KnowledgeSnapshot] = []
        for raw in payloads:
            try:
                snapshots.append(KnowledgeSnapshot.model_validate(raw))
            except (TypeError, ValueError):
                return None, "snapshot_schema_invalid"
        canonical = {
            json.dumps(
                snapshot.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            for snapshot in snapshots
        }
        if len(canonical) != 1:
            return None, "snapshot_metadata_conflict"
        return snapshots[0], None

    @staticmethod
    def _knowledge_snapshot_validation(
        kb_results: list,
        *,
        catalog_snapshot: dict | None = None,
    ) -> tuple[KnowledgeSnapshot | None, str | None]:
        raw_snapshots: list[object] = []
        if catalog_snapshot is not None:
            raw_snapshots.append(catalog_snapshot)
        raw_snapshots.extend(
            result.coverage.get("knowledge_snapshot") for result in kb_results
        )
        return MiningQAAgent._knowledge_snapshot_from_payloads(raw_snapshots)

    @staticmethod
    def _knowledge_snapshot_from_results(kb_results: list) -> KnowledgeSnapshot | None:
        """Compatibility accessor; validation details are available separately."""

        snapshot, _ = MiningQAAgent._knowledge_snapshot_validation(kb_results)
        return snapshot

    @staticmethod
    def _document_structure_from_results(
        kb_results: list,
        *,
        require_all: bool = False,
    ) -> DocumentStructureResult | None:
        """Return one validated structure subtree shared by all search rounds.

        Structure enumeration is an auditable deterministic route.  A missing,
        malformed, or conflicting payload must therefore fail closed instead
        of choosing whichever round happened to be first.
        """

        if not kb_results:
            return None
        structures: list[DocumentStructureResult] = []
        for result in kb_results:
            raw = result.coverage.get("document_structure")
            if raw is None:
                if require_all:
                    return None
                continue
            if not isinstance(raw, dict):
                return None
            try:
                structures.append(DocumentStructureResult.model_validate(raw))
            except (TypeError, ValueError):
                return None
        if not structures:
            return None
        canonical = {
            json.dumps(
                item.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            for item in structures
        }
        if len(canonical) == 1:
            return structures[0]
        first = structures[0]
        return first.model_copy(
            update={
                "complete": False,
                "anomalies": [
                    *first.anomalies,
                    {
                        "anomaly_type": "structure_snapshot_mismatch",
                        "severity": "error",
                        "detail": (
                            "retrieval rounds returned different structure subtrees"
                        ),
                    },
                ],
            }
        )

    @staticmethod
    def _normalized_structure_standard_no(value: object) -> str:
        normalized = unicodedata.normalize("NFKC", str(value or "")).upper()
        return re.sub(r"[^A-Z0-9]+", "", normalized)

    @staticmethod
    def _normalized_structure_parent(value: object) -> str:
        normalized = unicodedata.normalize("NFKC", str(value or "")).upper()
        normalized = re.sub(r"\s+", "", normalized)
        return normalized.removeprefix("附录")

    @staticmethod
    def _structure_range(value: object) -> tuple[str, ...] | None:
        """Return one exact, contiguous appendix-child range when declared."""

        normalized = unicodedata.normalize("NFKC", str(value or "")).upper()
        normalized = normalized.translate(
            str.maketrans({"。": ".", "．": ".", "–": "—", "－": "—"})
        )
        matches = re.findall(
            r"(?<![A-Z0-9])([A-Z])\s*\.\s*(\d{1,3})\s*"
            r"(?:—|-|~|～|至)\s*(?:([A-Z])\s*\.\s*)?(\d{1,3})"
            r"(?![A-Z0-9])",
            normalized,
        )
        if len(matches) != 1:
            return None
        start_prefix, start_raw, end_prefix, end_raw = matches[0]
        end_prefix = end_prefix or start_prefix
        start = int(start_raw)
        end = int(end_raw)
        if start_prefix != end_prefix or start < 1 or end < start or end - start > 200:
            return None
        return tuple(f"{start_prefix}.{number}" for number in range(start, end + 1))

    @classmethod
    def _document_structure_target_source_coverage(
        cls,
        plan: QueryPlan,
        targets: tuple[QueryVariant, ...],
        document_structure: DocumentStructureResult | None,
        sources: list[Source],
    ) -> dict[str, tuple[int, ...]]:
        """Bind a complete governed outline to its one evidence target.

        This is not a relevance shortcut.  It accepts only the specialised
        single-document structure route and proves a one-to-one relationship
        between every governed heading node and every final, auditable Source.
        Any ambiguity fails closed and leaves target coverage unresolved.
        """

        if plan.intent != "document_structure_lookup" or document_structure is None:
            return {}
        if (
            not document_structure.complete
            or not document_structure.items
            or document_structure.anomalies
        ):
            return {}

        required_targets = [target for target in targets if target.required]
        if (
            len(required_targets) != 1
            or not required_targets[0].target_id
            or required_targets[0].required_refs
        ):
            return {}
        target = required_targets[0]

        requested_standards = {
            cls._normalized_structure_standard_no(value)
            for value in plan.standard_numbers
            if cls._normalized_structure_standard_no(value)
        }
        structure_standard = cls._normalized_structure_standard_no(
            document_structure.standard_no
        )
        if (
            len(requested_standards) != 1
            or not structure_standard
            or requested_standards != {structure_standard}
            or not document_structure.document_id.strip()
        ):
            return {}

        query_text = unicodedata.normalize(
            "NFKC",
            plan.original_query or plan.normalized_query,
        ).upper()
        requested_parents = {
            cls._normalized_structure_parent(f"附录{letter}")
            for letter in re.findall(r"附录\s*([A-Z])", query_text)
        }
        structure_parent = cls._normalized_structure_parent(document_structure.parent)
        if (
            len(requested_parents) != 1
            or not structure_parent
            or requested_parents != {structure_parent}
        ):
            return {}

        requested_range = cls._structure_range(query_text)
        declared_range = cls._structure_range(document_structure.expected_range)
        query_has_range_syntax = bool(
            re.search(
                r"[A-Z]\s*[.。．]\s*\d{1,3}\s*(?:—|–|－|-|~|～|至)",
                query_text,
            )
        )
        if declared_range is None or (query_has_range_syntax and requested_range is None):
            return {}
        if requested_range is not None:
            if requested_range != declared_range:
                return {}

        items = document_structure.items
        if any(item.node_role != "heading" for item in items):
            return {}
        node_ids = [item.node_id.strip() for item in items]
        clauses = [
            re.sub(r"\s+", "", unicodedata.normalize("NFKC", item.clause_no)).upper()
            for item in items
        ]
        orders = [item.order for item in items]
        if (
            any(not node_id for node_id in node_ids)
            or len(node_ids) != len(set(node_ids))
            or any(not clause for clause in clauses)
            or len(clauses) != len(set(clauses))
            or orders != list(range(1, len(items) + 1))
            or any(
                cls._normalized_structure_parent(item.parent_clause_no)
                != structure_parent
                for item in items
            )
        ):
            return {}
        effective_range = requested_range or declared_range
        if effective_range is not None and tuple(clauses) != effective_range:
            return {}

        if len(sources) != len(items):
            return {}
        source_locators: list[set[str]] = []
        for source in sources:
            if (
                not source_is_auditable_direct(source)
                or source.document_id != document_structure.document_id
                or cls._normalized_structure_standard_no(source.standard_no)
                != structure_standard
            ):
                return {}
            locators = {
                str(value).strip()
                for value in (
                    source.retrieval_unit_id,
                    source.unit_id,
                    source.chunk_id,
                    *source.content_unit_ids,
                )
                if str(value or "").strip()
            }
            if not locators:
                return {}
            source_locators.append(locators)

        covered_indices: list[int] = []
        used_source_indices: set[int] = set()
        for item, clause in zip(items, clauses):
            unit_id = str(item.unit_id or "").strip()
            content_unit_ids = {
                str(value).strip()
                for value in item.content_unit_ids
                if str(value or "").strip()
            }
            if not unit_id or not content_unit_ids or unit_id not in content_unit_ids:
                return {}
            node_locators = {unit_id, *content_unit_ids}
            matches = [
                index
                for index, (source, locators) in enumerate(
                    zip(sources, source_locators),
                    1,
                )
                if node_locators.intersection(locators)
                and re.sub(
                    r"\s+",
                    "",
                    unicodedata.normalize("NFKC", str(source.chapter or "")),
                ).upper()
                == clause
            ]
            if len(matches) != 1 or matches[0] in used_source_indices:
                return {}
            used_source_indices.add(matches[0])
            covered_indices.append(matches[0])

        if used_source_indices != set(range(1, len(sources) + 1)):
            return {}
        return {target.target_id: tuple(covered_indices)}

    @staticmethod
    def _status_verification_target_source_coverage(
        plan: QueryPlan,
        targets: tuple[QueryVariant, ...],
        sources: list[Source],
        *,
        diagnostic_sources: list[Source] | None = None,
    ) -> dict[str, tuple[int, ...]]:
        """Bind one named document's status target to official metadata.

        Status is a governance assertion, not an inference from body text.
        The query must name exactly one document by number, exact book title,
        or both, and exactly one approved metadata Source must assert a
        determinate status. Duplicate rows, partial-title matches, ordinary
        body Sources and conflicting status rows all fail closed.
        """

        if (
            plan.classification is None
            or (
                plan.classification.primary_intent != "status_verification"
                and "status_verification"
                not in plan.classification.secondary_intents
            )
        ):
            return {}
        requested_standards = {
            normalize_document_number(value)
            for value in plan.standard_numbers
            if normalize_document_number(value)
        }
        status_targets = [
            target
            for target in targets
            if target.required and target.coverage_binding == "status_metadata"
        ]
        requested_titles = explicit_document_titles(plan.original_query)
        if (
            len(status_targets) != 1
            or not status_targets[0].target_id
            or status_targets[0].required_refs
            or len(requested_standards) > 1
            or len(requested_titles) > 1
            or (not requested_standards and not requested_titles)
        ):
            return {}

        requested_standard = (
            next(iter(requested_standards)) if requested_standards else None
        )
        requested_title = requested_titles[0] if requested_titles else None
        identity_pool = (
            diagnostic_sources if diagnostic_sources is not None else sources
        )
        identity_matches = [
            source
            for source in identity_pool
            if source.source_type == "official_metadata"
            and (
                requested_standard is None
                or normalize_document_number(source.standard_no)
                == requested_standard
            )
            and (
                requested_title is None
                or normalize_document_title(source.title) == requested_title
            )
        ]
        if len(identity_matches) != 1:
            return {}
        source = identity_matches[0]
        if not source_has_determinate_status_metadata(source):
            return {}
        final_matches = [
            index
            for index, final_source in enumerate(sources, 1)
            if final_source.document_id == source.document_id
            and (
                requested_standard is None
                or normalize_document_number(final_source.standard_no)
                == requested_standard
            )
            and (
                requested_title is None
                or normalize_document_title(final_source.title) == requested_title
            )
            and source_has_determinate_status_metadata(final_source)
        ]
        if len(final_matches) != 1:
            return {}
        return {status_targets[0].target_id: (final_matches[0],)}

    @staticmethod
    def _insufficiency_reason_codes(
        *,
        kb_results: list,
        sources: list[Source],
        merged_hits: list[dict],
        missing_targets: tuple[str, ...],
        evidence_targets: tuple[QueryVariant, ...] = (),
        missing_target_ids: tuple[str, ...] = (),
        planner_error: str | None,
        reranker_error: str | None,
        authority_consistent: bool,
        decision_integrity_error: str | None,
        allow_status_metadata: bool = False,
    ) -> list[str]:
        allowed = {
            "snapshot_document_absent",
            "snapshot_clause_absent",
            "retrieval_miss",
            "target_mapping_failure",
            "structure_incomplete",
            "governance_blocked",
            "planner_or_reranker_error",
            "knowledge_service_unavailable",
            "decision_integrity_error",
            "exhaustive_research_required",
        }
        internal_reason_map = {
            "scope_filter_conflict": "planner_or_reranker_error",
            "invalid_authority_scope": "planner_or_reranker_error",
        }
        if decision_integrity_error:
            # A producer-identity failure means the remaining payload cannot
            # establish independent corpus facts.  Do not blend untrusted
            # absence/mapping claims into the public diagnosis.
            return ["decision_integrity_error"]
        codes: list[str] = []
        store_reason_rows: list[tuple[set[str], dict]] = []
        for result in kb_results:
            coverage = result.coverage if isinstance(result.coverage, dict) else {}
            row_codes: set[str] = set()
            for value in coverage.get("reason_codes") or []:
                code = internal_reason_map.get(str(value), str(value))
                if code in allowed and code not in codes:
                    codes.append(code)
                if code in allowed:
                    row_codes.add(code)
            if row_codes:
                store_reason_rows.append((row_codes, coverage))
        # Failing a strict authority match is an outcome, not a cause.  The
        # independent Store/catalog facts below determine whether the cause is
        # an absent leaf, a retrieval miss, a mapping failure or a real
        # governance block.  Never manufacture governance_blocked merely from
        # authority_consistent=False.
        del authority_consistent
        route_auditable = any(
            source_is_auditable_direct(source) for source in sources
        )
        status_metadata = [
            source
            for source in sources
            if source_is_auditable_status_metadata(source)
        ]
        if allow_status_metadata:
            route_auditable = route_auditable or bool(status_metadata)
            if status_metadata and not any(
                source_has_determinate_status_metadata(source)
                for source in status_metadata
            ):
                codes.append("governance_blocked")
        if sources and not route_auditable:
            codes.append("governance_blocked")
        if (planner_error or reranker_error) and missing_targets:
            codes.append("planner_or_reranker_error")

        # Store facts and candidate fate describe different layers.  A store
        # reason may account for one missing target without explaining another
        # target in the same compound request.  Bind exact Store scope facts
        # to the targets they actually describe, then classify only the
        # remaining targets.  This preserves the simple one-target behaviour
        # while allowing independent multi-cause diagnoses.
        missing_id_set = {str(value) for value in missing_target_ids if str(value)}
        missing_label_set = {str(value) for value in missing_targets if str(value)}
        active_targets = tuple(
            target
            for target in evidence_targets
            if target.required
            and (
                (missing_id_set and target.target_id in missing_id_set)
                or (not missing_id_set and target.target in missing_label_set)
            )
        )

        def reference_key(value: object) -> tuple[str, str, str, str]:
            raw = value if isinstance(value, dict) else {}
            return (
                normalize_document_number(raw.get("standard_no")),
                normalize_clause_no(raw.get("clause_no")),
                str(raw.get("document_id") or "").strip(),
                re.sub(r"\s+", "", str(raw.get("section_path") or "")),
            )

        target_reference_keys = {
            target.target_id: {
                reference_key(reference.to_payload())
                for reference in target.required_refs
            }
            for target in active_targets
        }
        accounted_target_ids: set[str] = set()
        terminal_store_codes = {
            "snapshot_document_absent",
            "snapshot_clause_absent",
            "structure_incomplete",
            "governance_blocked",
            "planner_or_reranker_error",
            "knowledge_service_unavailable",
        }
        for row_codes, coverage in store_reason_rows:
            relevant_codes = row_codes.intersection(terminal_store_codes)
            if not relevant_codes:
                continue
            query_plan = coverage.get("query_plan")
            query_plan = query_plan if isinstance(query_plan, dict) else {}
            scope = query_plan.get("scope")
            scope = scope if isinstance(scope, dict) else {}
            scoped_reference_values: list[object] = []
            if "snapshot_clause_absent" in relevant_codes:
                scoped_reference_values.extend(
                    scope.get("missing_authority_refs") or []
                )
            if "governance_blocked" in relevant_codes:
                scoped_reference_values.extend(
                    scope.get("blocked_authority_refs") or []
                )
            scoped_reference_keys = {
                reference_key(value)
                for value in scoped_reference_values
                if isinstance(value, dict)
            }
            if scoped_reference_keys:
                accounted_target_ids.update(
                    target.target_id
                    for target in active_targets
                    if target_reference_keys.get(target.target_id, set()).intersection(
                        scoped_reference_keys
                    )
                )
            branch = str(query_plan.get("retrieval_branch") or "")
            if branch == "status_metadata":
                accounted_target_ids.update(
                    target.target_id
                    for target in active_targets
                    if target.coverage_binding == "status_metadata"
                )
            if "structure_incomplete" in relevant_codes:
                accounted_target_ids.update(
                    target.target_id
                    for target in active_targets
                    if target.coverage_binding == "document_structure"
                )
            # Synthetic/legacy Knowledge clients may expose only a reason code
            # and no scope trace.  The fact is still unambiguous when exactly
            # one required target is missing; never extrapolate it to several.
            if len(active_targets) == 1 and not accounted_target_ids:
                accounted_target_ids.add(active_targets[0].target_id)

        fate_targets = tuple(
            target
            for target in active_targets
            if target.target_id not in accounted_target_ids
        )
        target_fate = (
            classify_uncovered_target_fate(
                fate_targets,
                sources,
                merged_hits,
                missing_target_ids=tuple(target.target_id for target in fate_targets),
                missing_labels=tuple(target.target for target in fate_targets),
            )
            if fate_targets
            else None
        )
        if target_fate is not None and target_fate.governance_blocked:
            codes.append("governance_blocked")
        if missing_targets and target_fate is not None:
            if target_fate.target_mapping_failure:
                codes.append("target_mapping_failure")
            if target_fate.retrieval_miss:
                codes.append("retrieval_miss")
            if (
                not target_fate.target_mapping_failure
                and not target_fate.retrieval_miss
                and not target_fate.governance_blocked
            ):
                codes.append("retrieval_miss")
        elif missing_targets and not codes:
            codes.append("retrieval_miss")
        return list(dict.fromkeys(code for code in codes if code in allowed))

    @staticmethod
    def _recommended_action(
        *,
        reason_codes: list[str],
        plan: QueryPlan,
        manual_review_required: bool,
        document_structure: DocumentStructureResult | None,
    ) -> RecommendedAction | None:
        public_codes = [
            code
            for code in reason_codes
            if code
            in {
                "snapshot_document_absent",
                "snapshot_clause_absent",
                "retrieval_miss",
                "target_mapping_failure",
                "structure_incomplete",
                "governance_blocked",
                "planner_or_reranker_error",
                "knowledge_service_unavailable",
                "decision_integrity_error",
                "exhaustive_research_required",
            }
        ]
        if manual_review_required:
            return RecommendedAction(
                code="manual_review",
                method="manual_review",
                reason_codes=public_codes,
                message="现行规范的等价性或冲突尚不能自动裁决，请保留两侧证据并转人工复核。",
                blocking=True,
            )
        codes = set(reason_codes)
        if "decision_integrity_error" in codes:
            return RecommendedAction(
                code="retry_planning_or_reranking",
                method="retry_current_request",
                reason_codes=public_codes,
                message="知识快照或确定性决策身份不完整、版本不受支持或相互冲突，请修复生产者合同后安全重试。",
                blocking=True,
            )
        if "snapshot_document_absent" in codes or "snapshot_clause_absent" in codes:
            return RecommendedAction(
                code="supplement_snapshot",
                method="knowledge_governance",
                reason_codes=public_codes,
                message="请先补充或核验当前知识快照中的目标文件、条款及其治理状态。",
                blocking=True,
            )
        if "structure_incomplete" in codes:
            return RecommendedAction(
                code="repair_document_structure",
                method="deterministic_structure_lookup",
                reason_codes=public_codes,
                message="请修复或重新执行受治理的单文档结构枚举，不能用普通相关性检索补齐缺失节点。",
                blocking=True,
            )
        if "governance_blocked" in codes:
            return RecommendedAction(
                code="resolve_governance",
                method="knowledge_governance",
                reason_codes=public_codes,
                message="来源现行性、正文访问或服务准入状态未通过，请先完成知识治理复核。",
                blocking=True,
            )
        if "planner_or_reranker_error" in codes:
            return RecommendedAction(
                code="retry_planning_or_reranking",
                method="retry_current_request",
                reason_codes=public_codes,
                message="查询规划、证据映射或确定性决策完整性失败，建议在同一知识快照下安全重试。",
                blocking=True,
            )
        if "exhaustive_research_required" in codes or (
            plan.intent == "related_documents"
            and plan.exhaustive_search
            and not (document_structure and document_structure.complete)
        ):
            return RecommendedAction(
                code="async_research",
                method="async_research",
                reason_codes=public_codes,
                message="该问题要求穷举全库材料，建议创建异步研究任务并等待完整性审查。",
                endpoint="/api/research/tasks",
                blocking=True,
            )
        if codes & {"retrieval_miss", "target_mapping_failure", "knowledge_service_unavailable"}:
            return RecommendedAction(
                code="repair_retrieval_or_mapping",
                method="retry_current_request",
                reason_codes=public_codes,
                message="目标文件可能已入库，但召回、映射或知识服务未形成完整证据，请检查检索trace后重试。",
                blocking=True,
            )
        return None

    @staticmethod
    def _t092_knowledge_integrity_error(
        kb_results: list,
        expected_envelope: dict,
    ) -> str | None:
        """Require a complete KB handshake bound to the canonical envelope."""

        if not expected_envelope:
            return "missing_expected_t092_decision_envelope"
        expected_decision_sha256 = expected_envelope.get("decision_sha256")
        expected_transport_sha256 = expected_envelope.get("transport_sha256")
        expected_payload = expected_envelope.get("decision_payload")
        expected_status = (
            "accepted" if expected_payload is not None else "not_applicable"
        )
        expected_operator = (
            expected_payload.get("operator")
            if isinstance(expected_payload, dict)
            else None
        )
        expected_refs = (
            expected_payload.get("evidence_refs")
            if isinstance(expected_payload, dict)
            else []
        )
        required_handshake_fields = {
            "status",
            "decision_version",
            "runtime_id",
            "decision_status",
            "decision_sha256",
            "transport_sha256",
            "trace_decision_sha256",
            "trace_key",
        }
        for result in kb_results:
            retrieval_handshake = result.retrieval.get(
                T092_DECISION_HANDSHAKE_KEY
            )
            coverage_handshake = result.coverage.get(
                T092_DECISION_HANDSHAKE_KEY
            )
            if not isinstance(retrieval_handshake, dict):
                return "missing_t092_decision_handshake"
            if not isinstance(coverage_handshake, dict):
                return "missing_t092_coverage_decision_handshake"
            if retrieval_handshake != coverage_handshake:
                return "t092_retrieval_coverage_handshake_mismatch"
            handshake = retrieval_handshake
            missing_fields = required_handshake_fields - handshake.keys()
            if missing_fields:
                return "t092_decision_handshake_field_missing"
            if handshake.get("status") != "verified":
                return "t092_decision_handshake_not_verified"
            if str(handshake.get("decision_version") or "").lower() != (
                T092_DECISION_VERSION
            ):
                return "t092_decision_handshake_version_mismatch"
            runtime_id = str(handshake.get("runtime_id") or "").lower()
            if runtime_id not in T092_DECISION_COMPATIBLE_RUNTIME_IDS:
                return "t092_runtime_id_mismatch"
            if handshake.get("decision_status") != expected_status:
                return "t092_decision_status_mismatch"
            if handshake.get("decision_sha256") != expected_decision_sha256:
                return "t092_decision_handshake_sha_mismatch"
            if handshake.get("transport_sha256") != expected_transport_sha256:
                return "t092_decision_transport_sha_mismatch"
            if handshake.get("trace_key") != T092_DECISION_TRACE_KEY:
                return "t092_decision_trace_key_mismatch"
            query_plan = result.coverage.get("query_plan")
            traces = (
                query_plan.get("structure_traces", {})
                if isinstance(query_plan, dict)
                else {}
            )
            trace = traces.get(T092_DECISION_TRACE_KEY)
            trace_sha = handshake.get("trace_decision_sha256")
            if expected_status == "accepted":
                if not isinstance(trace, dict):
                    return "missing_t092_decision_trace"
                if trace.get("decision_sha256") != expected_decision_sha256:
                    return "t092_decision_trace_sha_mismatch"
                if trace.get("operator") != expected_operator:
                    return "t092_decision_trace_operator_mismatch"
                if trace.get("evidence_refs") != expected_refs:
                    return "t092_decision_trace_refs_mismatch"
                if trace_sha != expected_decision_sha256:
                    return "t092_handshake_trace_sha_mismatch"
            elif trace_sha is not None:
                return "t092_handshake_trace_sha_mismatch"
            elif isinstance(trace, dict) and (
                trace.get("decision_sha256") is not None
                or trace.get("operator") is not None
                or trace.get("evidence_refs") not in (None, [])
            ):
                return "t092_not_applicable_trace_mismatch"
        return None

    @staticmethod
    def _t092_one_of_source_integrity_error(
        decision: TechnicalSufficiencyDecision | None,
        sources: list[Source],
        envelope: dict,
    ) -> str | None:
        """Re-hash the complete Source quotes for a strict T092 one_of."""

        del envelope
        if decision is None or decision.operator != "one_of":
            return None
        if not decision_evidence_is_source_verified(decision, sources):
            return "t092_one_of_source_citation_sha_mismatch"
        return None

    @staticmethod
    def _evidence_bundle_from_response(
        response: AskResponse,
        *,
        request_id: str,
        trace_id: str,
        original_question: str,
        retrieval_question: str,
        evidence_targets: list[str] | None = None,
        missing_evidence: list[str] | None = None,
        target_coverage: list | None = None,
        evidence_relations: list[EvidenceRelation] | None = None,
        applied_filters: EvidenceAppliedFilters | None = None,
        document_structure: DocumentStructureResult | None = None,
        norm_comparison_status: NormComparisonStatus = "not_applicable",
        manual_review_required: bool = False,
        recommended_action: RecommendedAction | None = None,
    ) -> EvidenceBundleResponse:
        status_map = {
            "answered": "ready",
            "out_of_scope": "out_of_scope",
            "clarification_required": "clarification_required",
            "insufficient_evidence": "insufficient_evidence",
            "queued_for_enrichment": "insufficient_evidence",
        }
        return EvidenceBundleResponse(
            request_id=request_id,
            trace_id=trace_id,
            session_id=response.session_id,
            question=original_question,
            retrieval_question=retrieval_question,
            status=status_map[response.status],
            answerable=response.status == "answered",
            sources=response.sources,
            retrieval=response.retrieval,
            limitations=response.limitations,
            confidence=response.confidence,
            query_classification=response.query_classification,
            evidence_targets=evidence_targets or [],
            missing_evidence=missing_evidence or [],
            target_coverage=target_coverage or [],
            evidence_relations=evidence_relations or [],
            reason_codes=response.reason_codes,
            knowledge_snapshot=response.knowledge_snapshot,
            applied_filters=applied_filters,
            document_structure=document_structure,
            norm_comparison_status=norm_comparison_status,
            manual_review_required=manual_review_required,
            recommended_action=recommended_action or response.recommended_action,
            clarification=response.clarification,
            quota=response.quota,
            quota_cost=(
                0
                if response.status in {"out_of_scope", "clarification_required"}
                else response.quota_cost
            ),
        )

    def _write_trace(
        self,
        trace_id: str,
        question: str,
        plan: QueryPlan | None,
        response: AskResponse | EvidenceBundleResponse,
        details: dict,
        *,
        request_id: str | None = None,
    ) -> None:
        response.trace_id = trace_id
        if request_id:
            response.request_id = request_id
        domain_gate = getattr(self, "domain_gate", None) or DomainGate()
        gate_decision = domain_gate.check(question)
        self.trace.write(
            {
                "trace_id": trace_id,
                "request_id": response.request_id,
                "session_id": response.session_id,
                "question": question,
                "plan": plan.to_payload() if plan else None,
                "gate_decision": {
                    "static_domain_gate": {
                        "version": getattr(gate_decision, "version", None),
                        "in_scope": gate_decision.in_scope,
                        "reason": gate_decision.reason,
                        "matched_terms": list(gate_decision.matched_terms),
                    },
                    "classification_version": (
                        plan.classification.version
                        if plan and plan.classification
                        else None
                    ),
                },
                "status": response.status,
                "confidence": response.confidence,
                "reason_codes": list(response.reason_codes),
                "knowledge_snapshot": (
                    response.knowledge_snapshot.model_dump(mode="json")
                    if response.knowledge_snapshot
                    else None
                ),
                "target_coverage": (
                    [
                        item.model_dump(mode="json")
                        for item in response.target_coverage
                    ]
                    if isinstance(response, EvidenceBundleResponse)
                    else []
                ),
                "norm_comparison_status": (
                    response.norm_comparison_status
                    if isinstance(response, EvidenceBundleResponse)
                    else "not_applicable"
                ),
                "manual_review_required": (
                    response.manual_review_required
                    if isinstance(response, EvidenceBundleResponse)
                    else False
                ),
                "applied_filters": (
                    response.applied_filters.model_dump(mode="json")
                    if isinstance(response, EvidenceBundleResponse)
                    and response.applied_filters is not None
                    else None
                ),
                "evidence_relations": (
                    [
                        relation.model_dump(mode="json")
                        for relation in response.evidence_relations
                    ]
                    if isinstance(response, EvidenceBundleResponse)
                    else []
                ),
                "recommended_action": (
                    response.recommended_action.model_dump(mode="json")
                    if isinstance(response, EvidenceBundleResponse)
                    and response.recommended_action is not None
                    else None
                ),
                "document_structure": (
                    {
                        "document_id": response.document_structure.document_id,
                        "parent": response.document_structure.parent,
                        "complete": response.document_structure.complete,
                        "item_count": len(response.document_structure.items),
                        "anomalies": response.document_structure.anomalies,
                    }
                    if isinstance(response, EvidenceBundleResponse)
                    and response.document_structure is not None
                    else None
                ),
                "retrieval": response.retrieval.model_dump(mode="json"),
                "selected_sources": [
                    {
                        "standard_no": source.standard_no,
                        "document_id": source.document_id,
                        "retrieval_unit_id": source.retrieval_unit_id,
                        "content_unit_ids": list(source.content_unit_ids),
                        "title": source.title,
                        "clause": source.chapter,
                        "score": source.score,
                    }
                    for source in response.sources
                ],
                **details,
            }
        )

    def _evaluate_evidence(
        self,
        question: str,
        coverage: dict,
        sources: list[Source],
        plan: QueryPlan | None = None,
        *,
        technical_decision: TechnicalSufficiencyDecision | None | object = (
            _TECHNICAL_DECISION_UNSET
        ),
    ) -> tuple[bool, bool]:
        effective_plan = plan or understand_query(question)
        if self._is_oil_gas_resource_classification_question(question):
            clauses = {
                source.chapter
                for source in sources
                if self._normalized_standard_no(source.standard_no)
                == self._normalized_standard_no(OIL_GAS_CLASSIFICATION_STANDARD_NO)
            }
            found = set(OIL_GAS_CLASSIFICATION_CLAUSES).issubset(clauses)
            return found, found
        if self._is_general_basic_analysis_sample_length_question(question):
            found = any(
                self._normalized_standard_no(source.standard_no) == "GB/T13908-2020"
                and source.chapter == "8.7.2.3"
                and "基本分析取样的样品长度应根据" in re.sub(
                    r"\s+", "", source.quote or ""
                )
                for source in sources
            )
            return found, found
        if effective_plan.intent == "definition_explanation":
            matched = {
                term
                for source in sources
                for term in [self._definition_term_from_source(source, effective_plan)]
                if term
            }
            found = bool(effective_plan.definition_slots) and set(
                effective_plan.definition_slots
            ).issubset(matched)
            return found, found
        if effective_plan.intent == "standard_selection":
            if (
                effective_plan.classification is not None
                and effective_plan.classification.primary_intent
                == "status_verification"
            ):
                # Status metadata can make a status question answerable, but
                # it is never standard-body clause evidence.
                found = any(
                    source_has_determinate_status_metadata(source)
                    for source in sources
                )
                return found, False
            found = any(source_is_auditable_direct(source) for source in sources)
            return found, found

        if effective_plan.intent == "exploration_to_mining_eligibility":
            has_policy = any(
                "自然资规〔2023〕4号" in (source.standard_no or "")
                and "经评审备案的矿产资源储量报告" in (source.quote or "")
                and (
                    "详查（含）以上程度" in (source.quote or "")
                    or "详查(含)以上程度" in (source.quote or "")
                )
                for source in sources
            )
            # The policy clause itself states the report prerequisite and the
            # complete stage matrix. DZ/T 0430-2023 may clarify that a reserve
            # verification report cannot replace the required exploration
            # report, but that clarification is optional evidence, not a
            # prerequisite for answering the user's stage question.
            return has_policy, has_policy

        if effective_plan.intent == "companion_resource_type":
            clauses = {source.chapter for source in sources}
            found = {"9.2", "9.3", "9.4"}.issubset(clauses)
            return found, found

        if effective_plan.intent == "exploration_type_factors":
            tables = {
                match.group(1)
                for source in sources
                if (match := re.search(r"表\s*E\.([1-5])", source.chapter or "", flags=re.IGNORECASE))
            }
            found = tables == {"1", "2", "3", "4", "5"}
            return found, found

        effective_technical_decision = (
            compile_technical_sufficiency_decision(question)
            if technical_decision is _TECHNICAL_DECISION_UNSET
            else technical_decision
        )
        if effective_technical_decision is not None:
            required_refs = {
                (self._normalized_standard_no(standard_no), clause)
                for standard_no, clause in effective_technical_decision.evidence_refs
            }
            found_refs = {
                (
                    self._normalized_standard_no(source.standard_no),
                    str(source.chapter or ""),
                )
                for source in sources
            }
            found = required_refs.issubset(found_refs)
            return found, found

        if effective_plan.intent == "technical_requirement_sufficiency":
            actual_level = actual_level_from_sufficiency_question(question)
            explicit_required_level = required_level_from_sufficiency_question(question)
            stage_sources = [
                source
                for source in sources
                if self._is_technical_stage_requirement_text(source.quote or "", question)
            ]
            required_level = explicit_required_level or max(
                (
                    level
                    for source in stage_sources
                    for level in levels_in_text(source.quote or "")
                ),
                key=lambda item: item.rank,
                default=None,
            )
            actual_level_source = next(
                (
                    source
                    for source in sources
                    if actual_level and self._is_technical_test_level_source(source, actual_level)
                ),
                None,
            )
            found = bool(
                actual_level
                and required_level
                and actual_level_source
                and (stage_sources or explicit_required_level)
            )
            return found, found

        if effective_plan.intent == "technical_stage_requirement":
            expected_refs = {
                (self._normalized_standard_no(standard_no), clause)
                for standard_no, clause in stage_requirement_evidence_refs(question)
            }
            found_refs = {
                (self._normalized_standard_no(source.standard_no), source.chapter or "")
                for source in sources
            }
            found = bool(expected_refs) and expected_refs.issubset(found_refs)
            return found, found

        if effective_plan.intent == "reserve_estimation_basis":
            has_normative_rule = any(
                self._is_reserve_normative_basis_source(source) for source in sources
            )
            has_stage_basis = any(
                self._is_reserve_stage_basis_source(source) for source in sources
            )
            found = has_normative_rule and has_stage_basis
            return found, found

        if (
            effective_plan.intent == "service_materials"
            and is_reserve_filing_materials_query(effective_plan.normalized_query)
        ):
            material_text = " ".join(
                source.quote or ""
                for source in sources
                if self._is_reserve_filing_material_source(source)
            )
            found = all(
                term in material_text
                for term in ("申请函", "矿产资源储量信息表", "矿产资源储量报告")
            )
            return found, found

        validators = {
            "engineering_distance_lookup": self._is_engineering_distance_source,
            "authority_responsibility": self._is_policy_authority_source,
            "service_materials": self._is_service_material_source,
            "service_procedure_basis": self._is_service_procedure_source,
            "service_time_limit": self._is_service_time_limit_source,
            "projection_numeric_rule": self._is_projection_numeric_source,
            "legal_responsibility": self._is_legal_responsibility_source,
            "basic_analysis_items": self._is_basic_analysis_source,
        }
        validator = validators.get(effective_plan.intent)
        if validator:
            found = any(validator(source) for source in sources)
            return found, found

        has_clause = bool(coverage.get("has_clause_level_evidence", False)) and bool(sources)
        return has_clause, has_clause

    async def _fallback_retrieval_query(self, question: str) -> str | None:
        if not self.llm.enabled:
            return None
        messages = [
            {
                "role": "system",
                "content": (
                    "你只负责把矿产资源、地质勘查、矿业权管理或标准规范问题改写为检索查询，"
                    "不得回答问题。保留矿种、文号、条款号、数值、办理事项和责任主体。"
                    "返回JSON：{\"rewritten_query\":\"...\",\"keywords\":[\"...\"]}。"
                ),
            },
            {"role": "user", "content": question},
        ]
        try:
            with llm_call_context("fallback_query_rewrite"):
                payload = json.loads(await self.llm.complete_json(messages))
        except (json.JSONDecodeError, TypeError, ValueError, OSError):
            return None
        except Exception:
            return None
        rewritten = str(payload.get("rewritten_query") or "").strip()
        keywords = payload.get("keywords") or []
        if not rewritten or len(rewritten) > 300:
            return None
        clean_keywords = [str(item).strip() for item in keywords if str(item).strip()][:8]
        return " ".join(dict.fromkeys([rewritten, *clean_keywords]))

    def _messages(
        self,
        question: str,
        sources: list[Source],
        limitations: Limitations,
        plan: QueryPlan | None = None,
        facts: tuple[dict, ...] = (),
    ) -> list[dict[str, str]]:
        evidence_lines = []
        for index, source in enumerate(sources, start=1):
            quote = self._evidence_quote_for_prompt(question, source.quote, plan)
            evidence_lines.append(
                "\n".join(
                    [
                        f"[{index}] {source.title}",
                        f"标准号: {source.standard_no or '未知'}",
                        f"章节/条款: {source.chapter or '未知'}",
                        f"页码: {source.page if source.page is not None else '未知'}",
                        f"来源类型: {source.source_type}",
                        f"证据角色: {source.source_role or '未标注'}",
                        f"正文访问: {source.text_access}",
                        f"官方链接: {source.url or '无'}",
                        f"原文片段: {quote or '无'}",
                    ]
                )
            )

        user_content = "\n\n".join(
            [
                f"用户问题：{question}",
                "检索计划：",
                json.dumps((plan or understand_query(question)).to_llm_payload(), ensure_ascii=False),
                "证据：",
                "\n\n".join(evidence_lines) if evidence_lines else "无",
                "证据审查提取事实：",
                json.dumps(facts, ensure_ascii=False) if facts else "无",
                "限制：",
                "\n".join(limitations.notes) if limitations.notes else "无",
            ]
        )
        return [
            {
                "role": "system",
                "content": "\n\n".join(
                    part
                    for part in (
                        SYSTEM_PROMPT,
                        prompt_text(
                            self.settings,
                            "answer",
                            primary_intent=(
                                plan.classification.primary_intent
                                if plan and plan.classification
                                else None
                            ),
                        ),
                    )
                    if part
                ),
            },
            {"role": "user", "content": user_content},
        ]

    @staticmethod
    def _is_technical_stage_requirement_text(text: str, question: str) -> bool:
        compact = re.sub(r"\s+", "", text or "")
        requested_stages = [
            stage
            for stage in ("普查阶段", "详查阶段", "勘探阶段")
            if stage in re.sub(r"\s+", "", question or "")
        ]
        stages = requested_stages or ["普查阶段", "详查阶段", "勘探阶段"]
        study_terms = (
            "类比研究",
            "工艺矿物学研究",
            "可选性试验",
            "实验室流程试验",
            "实验室扩大连续试验",
            "半工业试验",
            "工业试验",
            "初步测试研究",
            "基本测试研究",
            "详细测试研究",
        )
        return (
            any(stage in compact for stage in stages)
            and "应" in compact
            and any(term in compact for term in study_terms)
        )

    @staticmethod
    def _is_technical_study_hierarchy_text(text: str) -> bool:
        compact = re.sub(r"\s+", "", text or "")
        study_terms = (
            "类比研究",
            "工艺矿物学研究",
            "可选性试验",
            "实验室流程试验",
            "实验室扩大连续试验",
            "半工业试验",
            "工业试验",
            "初步测试研究",
            "基本测试研究",
            "详细测试研究",
        )
        return bool(
            re.search(r"在[^。；]{0,40}(?:试验|测试)[^。；]{0,16}基础上", compact)
            and sum(term in compact for term in study_terms) >= 2
        )

    @staticmethod
    def _is_technical_test_level_source(source: Source, level: object) -> bool:
        clause = str(source.chapter or "")
        standard_no = re.sub(r"\s+", "", source.standard_no or "").upper()
        source_clause = str(getattr(level, "source_clause", ""))
        source_standard_no = re.sub(
            r"\s+", "", str(getattr(level, "source_standard_no", ""))
        ).upper()
        return bool(
            source_clause
            and (
                clause == source_clause
                or clause.startswith(f"{source_clause} ")
                or source_clause in clause
            )
            and (not source_standard_no or standard_no == source_standard_no)
        )

    def _select_evidence_hits(
        self,
        hits: list[dict],
        question: str,
        plan: QueryPlan | None = None,
        *,
        technical_decision: TechnicalSufficiencyDecision | None | object = (
            _TECHNICAL_DECISION_UNSET
        ),
    ) -> list[dict]:
        if not hits:
            return []
        effective_plan = plan or understand_query(question)
        if effective_plan.intent == "document_structure_lookup":
            selected: list[dict] = []
            seen: set[tuple[str, str]] = set()
            for hit in hits:
                if "document_structure" not in (hit.get("hit_type") or []):
                    continue
                identity = (
                    str(hit.get("document_id") or ""),
                    str(
                        hit.get("retrieval_unit_id")
                        or hit.get("unit_id")
                        or hit.get("chunk_id")
                        or ""
                    ),
                )
                if not all(identity) or identity in seen:
                    continue
                seen.add(identity)
                selected.append(hit)
            return selected
        # Catalog hits answer only a genuine standard-selection request. For
        # clause, table, materials and authority questions they are metadata
        # hints, not evidence; otherwise a synthetic 0.99 catalog score can
        # suppress the lower-scored but directly relevant clause rows from the
        # same document.
        if effective_plan.intent != "standard_selection":
            direct_hits = [
                hit for hit in hits if "catalog" not in (hit.get("hit_type") or [])
            ]
            if direct_hits:
                hits = direct_hits
        if self._is_oil_gas_resource_classification_question(question):
            selected = []
            for clause in OIL_GAS_CLASSIFICATION_CLAUSES:
                candidates = [
                    hit
                    for hit in hits
                    if self._normalized_standard_no(hit.get("standard_no"))
                    == self._normalized_standard_no(OIL_GAS_CLASSIFICATION_STANDARD_NO)
                    and str(hit.get("clause_no") or hit.get("section_path") or "") == clause
                ]
                if candidates:
                    selected.append(
                        max(
                            candidates,
                            key=lambda hit: (
                                float(hit.get("score") or 0.0),
                                len(self._hit_evidence_text(hit)),
                            ),
                        )
                    )
            if selected:
                return selected
        if self._is_general_basic_analysis_sample_length_question(question):
            candidates = [
                hit
                for hit in hits
                if self._normalized_standard_no(hit.get("standard_no")) == "GB/T13908-2020"
                and str(hit.get("clause_no") or hit.get("section_path") or "") == "8.7.2.3"
                and "基本分析取样的样品长度应根据" in re.sub(
                    r"\s+", "", self._hit_evidence_text(hit)
                )
            ]
            if candidates:
                return [
                    max(
                        candidates,
                        key=lambda hit: (
                            float(hit.get("score") or 0.0),
                            len(self._hit_evidence_text(hit)),
                        ),
                    )
                ]
        if effective_plan.intent == "definition_explanation" and effective_plan.definition_slots:
            selected: list[dict] = []
            for slot in effective_plan.definition_slots:
                candidates = [
                    hit
                    for hit in hits
                    if self._definition_term_from_text(self._hit_evidence_text(hit), effective_plan) == slot
                ]
                if candidates:
                    selected.append(
                        max(
                            candidates,
                            key=lambda hit: (
                                bool(hit.get("clause_no")),
                                float(hit.get("score") or 0.0),
                                len(self._hit_evidence_text(hit)),
                            ),
                        )
                    )
            if selected:
                return selected
        effective_technical_decision = (
            compile_technical_sufficiency_decision(question)
            if technical_decision is _TECHNICAL_DECISION_UNSET
            else technical_decision
        )
        if effective_technical_decision is not None:
            selected = []
            for standard_no, clause in effective_technical_decision.evidence_refs:
                candidates = [
                    hit
                    for hit in hits
                    if self._normalized_standard_no(hit.get("standard_no"))
                    == self._normalized_standard_no(standard_no)
                    and str(hit.get("clause_no") or hit.get("section_path") or "")
                    == clause
                ]
                if candidates:
                    selected.append(
                        max(
                            candidates,
                            key=lambda hit: (
                                float(hit.get("score") or 0.0),
                                len(self._hit_evidence_text(hit)),
                            ),
                        )
                    )
            if selected:
                deduplicated = []
                seen_ids: set[str] = set()
                for hit in selected:
                    identifier = str(
                        hit.get("retrieval_unit_id")
                        or hit.get("chunk_id")
                        or (
                            f"{hit.get('document_id')}#"
                            f"{hit.get('clause_no') or hit.get('section_path')}"
                        )
                    )
                    if identifier in seen_ids:
                        continue
                    seen_ids.add(identifier)
                    deduplicated.append(hit)
                return deduplicated
        if effective_plan.intent == "technical_requirement_sufficiency":
            actual_level = actual_level_from_sufficiency_question(question)
            explicit_required_level = required_level_from_sufficiency_question(question)
            # When the user explicitly names the target level, the level relation
            # is answerable from the controlled hierarchy alone. Do not attach an
            # arbitrary stage clause from an unrelated mineral standard merely
            # because it also contains that level name.
            stage_hits = (
                []
                if explicit_required_level
                else [
                    hit
                    for hit in hits
                    if self._is_technical_stage_requirement_text(
                        self._hit_evidence_text(hit), question
                    )
                ]
            )
            hierarchy_hits = [
                hit
                for hit in hits
                if actual_level
                and self._is_technical_test_level_source(self._source_from_hit(hit), actual_level)
            ]
            selected = []
            if stage_hits:
                selected.append(
                    max(
                        stage_hits,
                        key=lambda hit: (
                            float(hit.get("score") or 0.0),
                            len(self._hit_evidence_text(hit)),
                        ),
                    )
                )
            if hierarchy_hits:
                hierarchy = max(
                    hierarchy_hits,
                    key=lambda hit: (
                        str(hit.get("clause_no") or hit.get("section_path") or "")
                        == actual_level.source_clause,
                        float(hit.get("score") or 0.0),
                        len(self._hit_evidence_text(hit)),
                    ),
                )
                if hierarchy not in selected:
                    selected.append(hierarchy)
            if selected:
                return selected
        if effective_plan.intent == "technical_stage_requirement":
            expected_refs = stage_requirement_evidence_refs(question)
            selected = []
            for standard_no, clause in expected_refs:
                candidates = [
                    hit
                    for hit in hits
                    if self._normalized_standard_no(hit.get("standard_no"))
                    == self._normalized_standard_no(standard_no)
                    and str(hit.get("clause_no") or hit.get("section_path") or "") == clause
                ]
                if candidates:
                    selected.append(
                        max(
                            candidates,
                            key=lambda hit: (
                                "reference" in (hit.get("hit_type") or []),
                                float(hit.get("score") or 0.0),
                                len(self._hit_evidence_text(hit)),
                            ),
                        )
                    )
            if selected:
                return selected
        if effective_plan.intent == "engineering_distance_lookup":
            required_labels = ("坑探-穿脉", "坑探-沿脉", "钻探-走向", "钻探-倾斜")
            if effective_plan.target_exploration_type:
                for hit in hits:
                    quote = hit.get("quote") or ""
                    title = hit.get("title") or ""
                    title_matches = not effective_plan.candidate_title_terms or any(
                        term in title for term in effective_plan.candidate_title_terms
                    )
                    if (
                        title_matches
                        and f"{effective_plan.target_exploration_type}类型" in quote
                        and all(label in quote for label in required_labels)
                    ):
                        return [hit]

            # The v4 fixed-20 pool can contain a complete normative table below
            # higher-ranked tables from a similarly named mineral family.  Once
            # the deterministic plan identifies rock gold, select the complete
            # F.1 evidence from the whole pool instead of following the first
            # document blindly.  A missing I/II/III type is not a corpus gap:
            # the complete matrix is itself a valid answerable evidence unit.
            matched = [
                hit
                for hit in hits
                if self._is_engineering_distance_source(self._source_from_hit(hit))
            ]
            if matched:
                def engineering_distance_quality(hit: dict) -> tuple[int, int, int, float]:
                    quote = self._hit_evidence_text(hit)
                    chapter = str(hit.get("clause_no") or hit.get("section_path") or "")
                    return (
                        int(chapter == "F.1"),
                        int(all(value in quote for value in ("80~160", "40~80", "20~40"))),
                        len(quote),
                        float(hit.get("score") or 0.0),
                    )

                return [max(matched, key=engineering_distance_quality)]
        if (
            effective_plan.intent == "standard_selection"
            and self._is_standard_selection_question(question)
        ):
            catalog_hits = [hit for hit in hits if "catalog" in (hit.get("hit_type") or [])]
            if catalog_hits:
                return catalog_hits[:1]

        if effective_plan.intent == "exploration_to_mining_eligibility":
            policy = next(
                (
                    hit
                    for hit in hits
                    if "自然资规〔2023〕4号" in str(hit.get("standard_no") or "")
                    and "经评审备案的矿产资源储量报告" in self._hit_evidence_text(hit)
                    and (
                        "详查（含）以上程度" in self._hit_evidence_text(hit)
                        or "详查(含)以上程度" in self._hit_evidence_text(hit)
                    )
                ),
                None,
            )
            report_limit = next(
                (
                    hit
                    for hit in hits
                    if str(hit.get("standard_no") or "").replace(" ", "").upper() == "DZ/T0430-2023"
                    and "不能替代探矿权转采矿权" in self._hit_evidence_text(hit)
                ),
                None,
            )
            special_by_document: dict[str, dict] = {}
            special_order: list[str] = []
            for hit in hits:
                context = " ".join(
                    str(hit.get(key) or "")
                    for key in ("evidence_text", "quote", "text")
                )
                if self._is_transfer_equivalent_evidence(context):
                    prepared = dict(hit)
                    if hit.get("evidence_text"):
                        prepared["quote"] = hit["evidence_text"]
                    document_id = str(hit.get("document_id") or hit.get("standard_no") or "")
                    if document_id not in special_by_document:
                        special_by_document[document_id] = prepared
                        special_order.append(document_id)
                    else:
                        current = special_by_document[document_id]
                        prepared_quality = (
                            int(bool(prepared.get("clause_no"))),
                            int(not self._hit_evidence_text(prepared).lstrip().startswith("前言")),
                            float(prepared.get("score") or 0.0),
                        )
                        current_quality = (
                            int(bool(current.get("clause_no"))),
                            int(not self._hit_evidence_text(current).lstrip().startswith("前言")),
                            float(current.get("score") or 0.0),
                        )
                        if prepared_quality > current_quality:
                            special_by_document[document_id] = prepared
            special = [special_by_document[key] for key in special_order[:4]]
            selected = [hit for hit in (policy, *special, report_limit) if hit]
            if selected:
                return selected

        if effective_plan.intent == "companion_resource_type":
            selected = []
            for clause in ("9.2", "9.3", "9.4"):
                candidates = [
                    hit
                    for hit in hits
                    if str(hit.get("standard_no") or "").replace(" ", "").upper() == "GB/T25283-2023"
                    and str(hit.get("clause_no") or hit.get("section_path") or "") == clause
                ]
                if candidates:
                    selected.append(max(candidates, key=lambda hit: len(self._hit_evidence_text(hit))))
            if selected:
                return selected

        if effective_plan.intent == "exploration_type_factors":
            tables = []
            seen_tables: set[str] = set()
            for hit in hits:
                if str(hit.get("standard_no") or "").replace(" ", "").upper() != "DZ/T0205-2020":
                    continue
                chapter = str(hit.get("section_path") or hit.get("clause_no") or "")
                match = re.search(r"表\s*E\.([1-5])", chapter, flags=re.IGNORECASE)
                if not match or match.group(1) in seen_tables:
                    continue
                seen_tables.add(match.group(1))
                tables.append(hit)
            if tables:
                return sorted(
                    tables,
                    key=lambda hit: int(re.search(r"表\s*E\.([1-5])", str(hit.get("section_path") or ""), flags=re.IGNORECASE).group(1)),
                )

        if effective_plan.intent == "basic_analysis_items":
            exact = [
                hit
                for hit in hits
                if self._is_basic_analysis_source(self._source_from_hit(hit))
                and any(
                    marker in self._hit_evidence_text(hit)
                    for marker in ("铁矿石基本分析项目", "锰矿石基本分析项目", "铬矿石基本分析项目")
                )
            ]
            if exact:
                return [max(exact, key=lambda hit: len(self._hit_evidence_text(hit)))]

        if effective_plan.intent == "reserve_estimation_basis":
            reserve_hits = [
                hit
                for hit in hits
                if self._is_reserve_estimation_basis_source(self._source_from_hit(hit))
            ]
            selected: list[dict] = []
            selectors = (
                self._is_reserve_normative_basis_source,
                self._is_reserve_stage_basis_source,
                self._is_reserve_scope_source,
                self._is_reserve_report_basis_source,
            )
            for selector in selectors:
                candidates = [
                    hit
                    for hit in reserve_hits
                    if selector(self._source_from_hit(hit))
                ]
                if not candidates:
                    continue
                preferred = max(
                    candidates,
                    key=lambda hit: (
                        str(hit.get("clause_no") or hit.get("section_path") or "")
                        in {"4.3", "16", "问题16", "24", "问题24", "6.8"},
                        float(hit.get("score") or 0.0),
                        len(self._hit_evidence_text(hit)),
                    ),
                )
                if preferred not in selected:
                    selected.append(preferred)
            if selected:
                return selected

        if (
            effective_plan.intent == "service_materials"
            and is_reserve_filing_materials_query(effective_plan.normalized_query)
        ):
            matched = [
                hit
                for hit in hits
                if self._is_reserve_filing_material_source(self._source_from_hit(hit))
            ]
            if matched:
                selected: list[dict] = []
                for marker in ("申请函", "矿产资源储量信息表", "矿产资源储量报告"):
                    candidates = [
                        hit for hit in matched if marker in self._hit_evidence_text(hit)
                    ]
                    if candidates:
                        preferred = max(
                            candidates,
                            key=lambda hit: (
                                f"提交材料名称:{marker}"
                                in re.sub(r"\s+", "", self._hit_evidence_text(hit)),
                                float(hit.get("score") or 0.0),
                                len(self._hit_evidence_text(hit)),
                            ),
                        )
                        if preferred not in selected:
                            selected.append(preferred)
                return selected or matched[:3]

        strict_validators = {
            "service_materials": self._is_service_material_source,
            "service_procedure_basis": self._is_service_procedure_source,
            "service_time_limit": self._is_service_time_limit_source,
            "projection_numeric_rule": self._is_projection_numeric_source,
            "legal_responsibility": self._is_legal_responsibility_source,
        }
        strict_validator = strict_validators.get(effective_plan.intent)
        if strict_validator:
            matched = [hit for hit in hits if strict_validator(self._source_from_hit(hit))]
            if effective_plan.intent == "service_materials":
                prepared_matches = []
                for hit in matched:
                    prepared = dict(hit)
                    if hit.get("evidence_text"):
                        prepared["quote"] = hit["evidence_text"]
                    prepared_matches.append(prepared)
                matched = prepared_matches
            if (
                effective_plan.intent in {"service_materials", "service_procedure_basis", "service_time_limit"}
                and effective_plan.candidate_title_terms
                and any(
                    term in effective_plan.normalized_query
                    for term in ("压矿", "压覆审批", "压覆矿产资源")
                )
            ):
                matched = [
                    hit
                    for hit in matched
                    if any(
                        term in str(hit.get("title") or "")
                        for term in effective_plan.candidate_title_terms
                    )
                ]
            if effective_plan.intent == "service_materials":
                attachment_hits = [
                    hit
                    for hit in matched
                    if hit.get("source_role") == "policy_attachment"
                ]
                if attachment_hits:
                    return attachment_hits[:20]
            if effective_plan.intent == "service_procedure_basis":
                section_priority = {
                    "办理基本流程": 0,
                    "办理流程": 0,
                    "办理方式": 1,
                    "申请材料提交": 2,
                }
                matched.sort(
                    key=lambda hit: min(
                        (
                            priority
                            for section, priority in section_priority.items()
                            if section in str(hit.get("section_path") or "")
                        ),
                        default=9,
                    )
                )
            if effective_plan.intent in {"projection_numeric_rule", "legal_responsibility"}:
                return matched[:1]
            return matched[:3]
        if self._is_projection_distance_question(question, effective_plan):
            selected = self._projection_comparison_hits(hits, question)
            if selected:
                return selected
        if self._is_policy_authority_question(question, effective_plan):
            selected = []
            for hit in hits:
                quote = hit.get("quote") or hit.get("text") or ""
                standard_no = hit.get("standard_no") or ""
                clause = hit.get("clause_no") or hit.get("section_path") or ""
                is_target_policy = "自然资规〔2023〕6号" in standard_no
                has_responsible_party = contains_evidence_anchor_group(
                    quote,
                    (
                        ("自然资源部", "本级", "许可证", "评审备案"),
                        ("省级", "自然资源主管部门", "负责"),
                        ("自然资源主管部门", "委托", "评审机构"),
                    ),
                )
                if has_responsible_party:
                    selected.append(hit)
                elif is_target_policy and ("九、" in clause or "强化矿产资源储量评审备案" in quote):
                    selected.append(hit)
                if len(selected) >= 2:
                    break
            if selected:
                return selected

        if effective_plan.intent == "related_documents" and effective_plan.focus_terms:
            anchor = max(effective_plan.focus_terms, key=len)
            selected = []
            seen_documents: set[str | None] = set()
            for hit in hits:
                context = " ".join(
                    str(hit.get(key) or "")
                    for key in ("title", "section_path", "clause_no", "quote", "text")
                )
                if anchor not in context or hit.get("document_id") in seen_documents:
                    continue
                selected.append(hit)
                seen_documents.add(hit.get("document_id"))
                if len(selected) >= 5:
                    break
            if selected:
                return selected

        top = hits[0]
        top_score = float(top.get("score") or 0)
        top_document_id = top.get("document_id")
        is_comparison_question = (
            self._is_comparison_question(question)
            or effective_plan.exhaustive_search
            or effective_plan.search_mode in {"comparison", "exhaustive"}
        )
        focused_terms = ("金矿", "岩金")
        has_focused_title_match = any(term in question for term in focused_terms) and "岩金" in str(top.get("title") or "")

        selected: list[dict] = []
        seen: set[tuple[str | None, str | None]] = set()
        seen_documents: set[str | None] = set()
        for hit in hits:
            score = float(hit.get("score") or 0)
            same_document = hit.get("document_id") == top_document_id
            if has_focused_title_match and not same_document and not is_comparison_question:
                continue
            if is_comparison_question:
                if hit.get("document_id") in seen_documents:
                    continue
            elif not same_document and score < max(0.55, top_score - 0.18):
                continue
            elif same_document and score < max(0.45, top_score - 0.28):
                continue
            key = (hit.get("standard_no"), hit.get("section_path") or hit.get("clause_no"))
            if key in seen:
                continue
            seen.add(key)
            seen_documents.add(hit.get("document_id"))
            selected.append(hit)
            limit = 5 if is_comparison_question else 3
            if len(selected) >= limit:
                break
        return selected or hits[: min(3, len(hits))]

    @staticmethod
    def _hit_evidence_text(hit: dict) -> str:
        return str(hit.get("quote") or hit.get("evidence_text") or hit.get("text") or "")

    @staticmethod
    def _normalized_standard_no(value: object) -> str:
        return re.sub(r"\s+", "", str(value or "")).upper()

    @staticmethod
    def _is_oil_gas_resource_classification_question(question: str) -> bool:
        compact = re.sub(r"\s+", "", question or "")
        return bool(
            any(term in compact for term in ("油气", "石油天然气"))
            and any(term in compact for term in ("资源储量", "资源量和储量"))
            and any(term in compact for term in ("分类", "划分", "类型", "怎么分"))
            and "规模" not in compact
        )

    @staticmethod
    def _is_general_basic_analysis_sample_length_question(question: str) -> bool:
        compact = re.sub(r"\s+", "", question or "")
        return bool(
            "固体矿产" in compact
            and "基本分析" in compact
            and any(term in compact for term in ("样品长度", "样长"))
            and any(term in compact for term in ("哪些因素", "根据", "合理确定"))
        )

    @staticmethod
    def _is_transfer_equivalent_evidence(text: str) -> bool:
        compact = re.sub(r"\s+", "", text or "")
        return bool(
            any(re.sub(r"\s+", "", term) in compact for term in TRANSFER_EQUIVALENT_TERMS)
            and any(re.sub(r"\s+", "", term) in compact for term in TRANSFER_REPORT_OBJECT_TERMS)
            and (
                "详终" in compact
                or any(re.sub(r"\s+", "", term) in compact for term in TRANSFER_CONDITION_TERMS)
            )
        )

    @classmethod
    def _projection_comparison_hits(cls, hits: list[dict], question: str = "") -> list[dict]:
        valid: list[dict] = []
        for hit in hits:
            quote = " ".join(
                str(hit.get(key) or "")
                for key in ("evidence_text", "quote", "text")
            ).strip()
            if not hit.get("standard_no"):
                continue
            if "具体要求按" in quote and not any(term in quote for term in ("1/2", "二分之一")):
                continue
            has_ratio = any(
                term in quote
                for term in (
                    "1/2",
                    "二分之一",
                    "１／２",
                    "1/4",
                    "四分之一",
                    "１／４",
                    "2/3",
                    "1/3",
                )
            )
            has_projection = any(term in quote for term in ("外推", "尖推", "平推", "尖灭"))
            has_distance_basis = any(
                term in quote
                for term in (
                    "工程间距",
                    "基本间距",
                    "实际间距",
                    "相应间距",
                    "理论工程间距",
                )
            )
            if has_ratio and has_projection and has_distance_basis:
                prepared = dict(hit)
                if hit.get("evidence_text"):
                    prepared["quote"] = hit["evidence_text"]
                valid.append(prepared)
        if not valid:
            return []

        def document_key(hit: dict) -> str:
            return str(hit.get("document_id") or hit.get("standard_no") or "")

        def standard_key(hit: dict) -> str:
            return re.sub(r"\s+", "", str(hit.get("standard_no") or "")).upper()

        def quality(hit: dict) -> tuple[int, int, int, float]:
            standard = standard_key(hit)
            clause = str(hit.get("clause_no") or hit.get("section_path") or "")
            exact_reference = int(
                (standard == "DZ/T0338.1-2020" and clause == "6.2.2.1")
                or (standard == "DZ/T0338.2-2020" and clause == "5.4.2")
            )
            quote = cls._hit_evidence_text(hit)
            focused_type = "无限外推" if "无限外推" in question else (
                "有限外推" if "有限外推" in question else ""
            )
            return (
                exact_reference,
                int(bool(focused_type) and focused_type in quote),
                int(bool(hit.get("clause_no"))),
                float(hit.get("score") or 0.0),
            )

        best_by_document: dict[str, dict] = {}
        order: list[str] = []
        for hit in valid:
            key = document_key(hit)
            if key not in best_by_document:
                best_by_document[key] = hit
                order.append(key)
            elif quality(hit) > quality(best_by_document[key]):
                best_by_document[key] = hit

        candidates = [best_by_document[key] for key in order]
        selected: list[dict] = []
        selected_documents: set[str] = set()

        for standard_no in PROJECTION_REFERENCE_STANDARD_NUMBERS:
            normalized = re.sub(r"\s+", "", standard_no).upper()
            match = next((hit for hit in candidates if standard_key(hit) == normalized), None)
            if match:
                selected.append(match)
                selected_documents.add(document_key(match))

        seen_signatures = {
            (cls._projection_type(cls._hit_evidence_text(hit)), cls._projection_distance_bucket(cls._hit_evidence_text(hit)))
            for hit in selected
        }
        for hit in candidates:
            if document_key(hit) in selected_documents:
                continue
            signature = (
                cls._projection_type(cls._hit_evidence_text(hit)),
                cls._projection_distance_bucket(cls._hit_evidence_text(hit)),
            )
            if signature in seen_signatures:
                continue
            selected.append(hit)
            selected_documents.add(document_key(hit))
            seen_signatures.add(signature)
            if len(selected) >= 7:
                return selected

        for hit in candidates:
            if document_key(hit) in selected_documents:
                continue
            selected.append(hit)
            selected_documents.add(document_key(hit))
            if len(selected) >= 7:
                break
        return selected

    def _is_comparison_question(self, question: str) -> bool:
        return any(term in question for term in CACHEABLE_COMPARISON_TERMS)

    def _is_cacheable_question(self, question: str) -> bool:
        return False

    def _cache_key(
        self,
        question: str,
        technical_decision_sha256: str | None = None,
    ) -> str:
        normalized = " ".join(question.split())
        return (
            f"{normalized}|technical_decision={technical_decision_sha256}"
            if technical_decision_sha256
            else normalized
        )

    def _evidence_quote_for_prompt(
        self,
        question: str,
        quote: str | None,
        plan: QueryPlan | None = None,
    ) -> str | None:
        effective_plan = plan or understand_query(question)
        if not quote or not (
            self._is_comparison_question(question)
            or effective_plan.search_mode in {"comparison", "exhaustive"}
        ):
            return quote
        clean = " ".join(quote.split())
        if self._is_projection_distance_question(question, effective_plan):
            return self._direct_projection_quote(clean)
        anchors = ("矿体外推", "外推", "尖推", "平推", "工程间距")
        idx = -1
        for anchor in anchors:
            idx = clean.find(anchor)
            if idx >= 0:
                break
        if idx < 0:
            return clean[:260] + ("..." if len(clean) > 260 else "")
        start = max(0, idx - 90)
        end = min(len(clean), idx + 260)
        return ("..." if start else "") + clean[start:end] + ("..." if end < len(clean) else "")

    def _is_projection_distance_question(
        self,
        question: str,
        plan: QueryPlan | None = None,
    ) -> bool:
        effective_plan = plan or understand_query(question)
        if effective_plan.intent != "projection_comparison":
            return False
        dimensions = " ".join(effective_plan.comparison_dimensions)
        return (
            any(term in question for term in PROJECTION_DISTANCE_TERMS)
            or "间距" in effective_plan.normalized_query
            or "距离" in dimensions
            or "间距" in dimensions
            or any("工程间距" in group for group in effective_plan.required_evidence_groups)
        )

    def _is_policy_authority_question(
        self,
        question: str,
        plan: QueryPlan | None = None,
    ) -> bool:
        return (plan or understand_query(question)).intent == "authority_responsibility"

    def _is_engineering_distance_source(self, source: Source) -> bool:
        quote = source.quote or ""
        if all(label in quote for label in ("坑探-穿脉", "坑探-沿脉", "钻探-走向", "钻探-倾斜")):
            return True
        context = f"{source.title} {source.chapter or ''} {quote}"
        return (
            "岩金" in source.title
            and any(term in context for term in ("表 F.1", "表F.1", "参考基本勘查工程间距"))
            and "工程间距" in context
        )

    @classmethod
    def _is_reserve_normative_basis_source(cls, source: Source) -> bool:
        standard_no = cls._normalized_standard_no(source.standard_no)
        quote = re.sub(r"\s+", "", source.quote or "")
        if standard_no == "GB/T17766-2020":
            return bool(
                (source.chapter in {"2.12", "4.3"} or "资源量转换为储量" in quote)
                and "储量" in quote
                and any(term in quote for term in ("预可行性研究", "可行性研究", "技术经济评价"))
            )
        if standard_no == "GB/T13908-2020":
            return bool(
                source.chapter == "11.3"
                and "储量" in quote
                and "技术可行" in quote
                and "经济合理" in quote
            )
        return False

    @staticmethod
    def _is_reserve_stage_basis_source(source: Source) -> bool:
        quote = re.sub(r"\s+", "", source.quote or "")
        return bool(
            "300问" in (source.title or "")
            and (source.chapter in {"16", "问题16"} or "勘查阶段拟提交储量" in quote)
            and "矿山建设阶段" in quote
            and "矿山正常生产阶段" in quote
            and any(term in quote for term in ("预可行性研究", "可行性研究"))
        )

    @staticmethod
    def _is_reserve_scope_source(source: Source) -> bool:
        quote = re.sub(r"\s+", "", source.quote or "")
        return bool(
            "300问" in (source.title or "")
            and (
                source.chapter in {"24", "问题24"}
                or "勘查阶段不提交储量" in quote
            )
            and "只评审备案资源量" in quote
            and "矿山建设生产阶段" in quote
        )

    @classmethod
    def _is_reserve_report_basis_source(cls, source: Source) -> bool:
        quote = re.sub(r"\s+", "", source.quote or "")
        return bool(
            cls._normalized_standard_no(source.standard_no) == "DZ/T0430-2023"
            and source.chapter in {"5.3", "6.8"}
            and any(term in quote for term in ("预可行性研究", "可行性研究", "技术经济评价"))
        )

    @classmethod
    def _is_reserve_estimation_basis_source(cls, source: Source) -> bool:
        return bool(
            cls._is_reserve_normative_basis_source(source)
            or cls._is_reserve_stage_basis_source(source)
            or cls._is_reserve_scope_source(source)
            or cls._is_reserve_report_basis_source(source)
        )

    @staticmethod
    def _is_reserve_filing_material_source(source: Source) -> bool:
        context = f"{source.chapter or ''} {source.quote or ''}"
        return bool(
            "矿产资源储量评审备案服务指南" in (source.title or "")
            and any(term in context for term in ("申请材料", "申请函", "矿产资源储量信息表", "矿产资源储量报告"))
        )

    def _is_service_material_source(self, source: Source) -> bool:
        quote = source.quote or ""
        title = source.title or ""
        if "服务指南" in title and "申请材料" in f"{source.chapter or ''} {quote}":
            return True
        if source.source_role == "policy_attachment":
            return title == "采矿权申请资料清单及要求" and (source.chapter or "").startswith("附件4")
        if "采矿权" in title and "延续" in f"{title} {source.chapter or ''} {quote}":
            if any(term in f"{source.chapter or ''} {quote}" for term in ("申请材料", "申请资料", "材料清单")):
                return True
        return (
            "自然资规〔2023〕4号" in (source.standard_no or "")
            and "采矿权申请资料清单" in quote
            and "附件4" in quote
        )

    def _is_service_procedure_source(self, source: Source) -> bool:
        context = f"{source.title} {source.chapter or ''} {source.quote or ''}"
        if "服务指南" in source.title and any(
            term in context for term in ("办理基本流程", "办理方式", "申请材料提交")
        ):
            return True
        if "采矿权" in source.title and any(term in context for term in ("审批依据", "办理流程", "申请材料")):
            return True
        return (
            "自然资规〔2023〕4号" in (source.standard_no or "")
            and "矿产资源勘查开采登记管理" in source.title
            and "采矿权" in context
            and any(term in context for term in ("申请资料", "登记管理", "附件4"))
        )

    def _is_service_time_limit_source(self, source: Source) -> bool:
        context = f"{source.title} {source.chapter or ''} {source.quote or ''}"
        return "服务指南" in source.title and "办结时限" in context and any(
            term in context for term in ("工作日", "日内", "即时办结")
        )

    def _is_projection_numeric_source(self, source: Source) -> bool:
        quote = re.sub(r"\s+", "", source.quote or "")
        return (
            (source.standard_no or "").replace(" ", "").upper() == "DZ/T0338.1-2020"
            and (source.chapter == "6.2.2.1" or "6.2.2.1" in quote or "无限外推" in quote)
            and "无限外推" in quote
            and "经验工程间距1/2尖推" in quote
        )

    def _is_legal_responsibility_source(self, source: Source) -> bool:
        quote = re.sub(r"\s+", "", source.quote or "")
        return (
            "国令第839号" in (source.standard_no or "")
            and (source.chapter == "第四十三条" or "第四十三条" in quote)
            and "矿业权人" in quote
            and "储量报告的真实性负责" in quote
            and "不得弄虚作假" in quote
        )

    def _is_basic_analysis_source(self, source: Source) -> bool:
        context = f"{source.title} {source.chapter or ''} {source.quote or ''}"
        if "基本分析" not in context or "分析项目" not in context:
            return False
        return any(
            marker in context
            for marker in ("铁矿石基本分析项目", "锰矿石基本分析项目", "铬矿石基本分析项目")
        )

    def _is_policy_authority_source(self, source: Source) -> bool:
        quote = source.quote or ""
        return contains_evidence_anchor_group(
            quote,
            (
                ("自然资源部", "本级", "许可证", "评审备案"),
                ("省级", "自然资源主管部门", "负责"),
                ("自然资源主管部门", "委托", "评审机构"),
            ),
        )

    def _trim_source_quotes(
        self,
        question: str,
        sources: list[Source],
        plan: QueryPlan | None = None,
    ) -> list[Source]:
        effective_plan = plan or understand_query(question)
        if (
            not self._is_projection_distance_question(question, effective_plan)
            and not self._is_policy_authority_question(question, effective_plan)
            and effective_plan.intent not in {
                "projection_numeric_rule",
                "legal_responsibility",
                "service_materials",
                "exploration_to_mining_eligibility",
            }
        ):
            return sources
        trimmed = []
        for source in sources:
            item = source.model_copy()
            if self._is_policy_authority_question(question, effective_plan):
                item.quote = self._direct_policy_authority_quote(source.quote or "")
            elif effective_plan.intent == "projection_numeric_rule":
                item.quote = self._direct_infinite_projection_quote(source.quote or "")
            elif effective_plan.intent == "legal_responsibility":
                item.quote = self._direct_legal_responsibility_quote(source.quote or "")
            elif effective_plan.intent == "service_materials":
                item.quote = self._direct_service_material_quote(source.quote or "")
            elif effective_plan.intent == "exploration_to_mining_eligibility":
                item.quote = self._direct_transfer_report_quote(source.quote or "")
            else:
                item.quote = self._evidence_quote_for_prompt(question, source.quote, effective_plan)
            trimmed.append(item)
        return trimmed

    def _direct_infinite_projection_quote(self, text: str) -> str:
        clean = re.sub(r"\s+", " ", text).strip()
        infinite_match = re.search(r"(b\)\s*无限外推：.*?经验工程间距\s*1/2\s*尖推。)", clean)
        if infinite_match:
            finite_match = re.search(r"(普查阶段.*?实际工程间距\s*的\s*1/4\s*平推处理。)", clean)
            excerpt = "".join(
                match.group(1).strip()
                for match in (finite_match, infinite_match)
                if match is not None
            )
        else:
            excerpt = clean[:260] + ("..." if len(clean) > 260 else "")
        return re.sub(
            r"(\d+\s*/\s*\d+)\s*(尖推|平推)",
            lambda match: "{} {}".format(
                re.sub(r"\s+", "", match.group(1)),
                match.group(2),
            ),
            excerpt,
        )

    def _direct_legal_responsibility_quote(self, text: str) -> str:
        clean = re.sub(r"\s+", " ", text).strip()
        match = extract_evidence_by_anchor_sequences(
            clean,
            (
                (("矿业权人", "储量报告", "真实性", "弄虚作假"),),
            ),
            limit=260,
        )
        if match:
            return match
        return clean[:260] + ("..." if len(clean) > 260 else "")

    def _direct_service_material_quote(self, text: str) -> str:
        clean = re.sub(r"\s+", " ", text).strip()
        if "申请材料目录" in clean and "矿业权出让收益" in clean:
            return clean[:1400] + ("..." if len(clean) > 1400 else "")
        match = extract_evidence_by_anchor_sequences(
            clean,
            (
                (("自然资源部", "矿业权", "附件2", "附件4", "执行"),),
            ),
            limit=260,
        )
        if match:
            return match
        return clean[:260] + ("..." if len(clean) > 260 else "")

    @staticmethod
    def _post_filing_license_steps_answer(sources: list[Source]) -> str | None:
        candidates = [
            source
            for source in sources
            if "采矿权变更（续期）登记临时服务指南" in source.title
            and "申请材料" in f"{source.chapter or ''} {source.quote or ''}"
            and "矿产资源储量评审备案文件" in (source.quote or "")
            and "矿业权出让收益" in (source.quote or "")
        ]
        if not candidates:
            return None
        source = max(candidates, key=lambda item: len(item.quote or ""))
        return "\n".join(
            [
                "**结论：资源储量评审备案完成后，还需要继续办理采矿权变更（续期）登记申请。**",
                "",
                f"根据《{source.title}》的申请材料目录，需要处理以下 5 项：",
                "",
                "1. **填写并提交采矿权登记申请书。**",
                "2. **确认企业法人营业执照信息可被在线核验。** 该材料由登记机关通过政府网站核查，申请人无需另行提交。",
                "3. **按适用情形提交不动产权证书（采矿权）或原采矿许可证。**",
                "4. **提交矿产资源储量评审备案文件或指南要求的矿山储量年报。** 非油气续期通常提交当年或上一年度矿山储量年报；累计查明资源量发生重大变化时提交评审备案文件。",
                "5. **完成矿业权出让收益（价款）缴纳或有偿处置，并取得相应证明材料。** 可使用缴款通知书、分期缴款批复、成交确认书、出让合同、缴纳票据或征收机关书面意见等证明。",
                "",
                "以上清单适用于该自然资源部采矿权变更（续期）办事指南覆盖的情形；其他登记类型或地方发证事项应以对应办事指南为准。",
            ]
        )

    def _direct_policy_authority_quote(self, text: str) -> str:
        clean = re.sub(r"\s+", " ", text).strip()
        match = extract_evidence_by_anchor_sequences(
            clean,
            (
                (("自然资源部", "本级", "许可证", "评审备案", "省级"),),
                (
                    ("自然资源部", "本级", "许可证", "评审备案"),
                    ("省级", "自然资源主管部门", "负责"),
                ),
                (("自然资源主管部门", "委托", "评审机构", "评审备案"),),
            ),
            limit=260,
        )
        if match:
            return match
        anchors = ("自然资源部负责", "省级自然资源主管部门负责", "委托矿产资源储量评审机构")
        for anchor in anchors:
            idx = clean.find(anchor)
            if idx >= 0:
                end = clean.find("。", idx)
                if end >= 0:
                    return clean[idx : end + 1]
                return clean[idx : idx + 220].rstrip()
        return clean[:260] + ("..." if len(clean) > 260 else "")

    def _direct_transfer_report_quote(self, text: str) -> str:
        clean = re.sub(r"\s+", " ", text).strip()
        match = extract_evidence_by_anchor_sequences(
            clean,
            (
                (
                    ("探矿权转采矿权", "评审备案", "储量报告"),
                    ("大型", "勘探程度", "其他矿山", "详查"),
                ),
                (
                    (
                        "探矿权转采矿权",
                        "评审备案",
                        "大型",
                        "勘探程度",
                        "其他矿山",
                        "详查",
                    ),
                ),
                (("核实报告", "不能替代", "转采矿权", "地质勘查报告"),),
            ),
            limit=700,
        )
        if match:
            return match
        patterns = [
            r"((?:卤水.*?|深层固体盐类.*?|详查报告.*?)(?:可作为矿山设计开采依据|供矿山设计开采|作为矿山建设设计的依据).*?。)",
        ]
        for pattern in patterns:
            special_match = re.search(pattern, clean)
            if special_match:
                return special_match.group(1)
        for sentence in re.split(r"(?<=[。！？；;])\s*", clean):
            if self._is_transfer_equivalent_evidence(sentence):
                return sentence[:700].strip()
        return clean[:260] + ("..." if len(clean) > 260 else "")

    def _direct_projection_quote(self, text: str) -> str:
        normalized = re.sub(r"\s+", " ", text).strip()
        patterns = [
            r"(6\.2\.2\.1\s*采用几何法时.*?a\)有限外推：.*?b\)无限外推：.*?经验工程间距\s*1/2\s*尖推。)",
            r"(5\.4\.2\s*相邻的两个工程一个见矿.*?推断资源量工程间距.*?1/2尖推。)",
            r"(8\.3\.4\.5\.3\s*无限外推：.*?1/2尖推、1/4平推。)",
            r"(8\.2\.3\.2\s*无限外推原则：.*?1/2尖推或1/4平推。)",
            r"(J\.3\.2\.1\s*无限外推.*?1/2尖\s*推或1/4平推。)",
            r"(8\.3\.4\.5\.2\s*有限外推：\s*a\).*?实际间距1/2尖推、1/4平推。)",
            r"(8\.2\.3\.1\s*有限外推原则：.*?实际工程间距2/3尖推或1/3平推。)",
            r"(G\.1\.3\s*应根据矿体.*?基本勘查工程间距的四分之一平推。)",
            r"(a\)当见矿工程与相邻工程.*?按推断资源量.*?1/2尖推或1/4平推推断\s*资源量。.*?b\)当见矿工程与相邻工程.*?实际.*?1/2尖推或1/4平推推断资源量)",
            r"(\d+(?:\.\d+)+\s*矿体外推应合理.*?a\).*?)(?=b\)|$)",
        ]
        for pattern in patterns:
            match = re.search(pattern, normalized)
            if match:
                quote = match.group(1).strip()
                return quote[:520].rstrip() + ("..." if len(quote) > 520 else "")

        sentences = re.split(r"(?<=[。；;])\s*", text)
        candidates = []
        seen = set()
        for index, sentence in enumerate(sentences):
            sentence = sentence.strip()
            if not sentence:
                continue
            has_ratio = any(term in sentence for term in ("1/2", "二分之一", "１／２", "1/4", "四分之一", "１／４"))
            has_projection = any(term in sentence for term in ("外推", "尖推", "平推", "尖灭"))
            has_distance = "工程间距" in sentence or "基本间距" in sentence or "实际间距" in sentence
            if has_ratio and has_projection and has_distance:
                previous = sentences[index - 1].strip() if index > 0 else ""
                if previous and ("有限外推" in previous or re.search(r"\d+(?:\.\d+)+", previous)):
                    candidate = previous + sentence
                else:
                    candidate = sentence
                if candidate not in seen:
                    seen.add(candidate)
                    candidates.append(candidate)
            if len(candidates) >= 2:
                break
        if candidates:
            quote = "".join(candidates)
            return quote[:520].rstrip() + ("..." if len(quote) > 520 else "")
        anchors = ("5.4.2", "有限外推", "外推", "尖推", "平推", "工程间距")
        idx = -1
        for anchor in anchors:
            idx = text.find(anchor)
            if idx >= 0:
                break
        if idx < 0:
            return text[:180] + ("..." if len(text) > 180 else "")
        end_candidates = [pos for pos in (text.find("。", idx), text.find("；", idx), text.find("; ", idx)) if pos >= 0]
        end = min(end_candidates) + 1 if end_candidates else min(len(text), idx + 220)
        next_period = text.find("。", end)
        if next_period >= 0 and next_period - idx < 320:
            end = next_period + 1
        return text[idx:end].strip()

    def _is_standard_selection_question(self, question: str) -> bool:
        return any(
            term in question
            for term in (
                "使用哪个标准",
                "用哪个标准",
                "适用哪个标准",
                "采用哪个标准",
                "使用哪个规范",
                "用哪个规范",
                "适用哪个规范",
                "采用哪个规范",
                "应该使用",
                "应该用",
            )
        )

    def _technical_sufficiency_answer(
        self,
        question: str,
        sources: list[Source],
        decision: TechnicalSufficiencyDecision | None | object = (
            _TECHNICAL_DECISION_UNSET
        ),
    ) -> str | None:
        effective_decision = (
            compile_technical_sufficiency_decision(question)
            if decision is _TECHNICAL_DECISION_UNSET
            else decision
        )
        if effective_decision is None:
            return None
        by_ref = {
            (
                self._normalized_standard_no(source.standard_no),
                str(source.chapter or ""),
            ): source
            for source in sources
        }
        required_refs = tuple(
            (self._normalized_standard_no(standard_no), clause)
            for standard_no, clause in effective_decision.evidence_refs
        )
        if not all(ref in by_ref for ref in required_refs):
            return None

        def source_for(clause: str) -> Source:
            return by_ref[
                (self._normalized_standard_no(TECHNICAL_REQUIREMENT_STANDARD_NO), clause)
            ]

        def excerpt(source: Source, limit: int = 260) -> str:
            quote = re.sub(r"\s+", " ", source.quote or "").strip()
            return quote[:limit].rstrip() + ("…" if len(quote) > limit else "")

        decision = effective_decision
        actual = level_by_key(decision.actual_level_key)
        requirement_source = source_for(decision.requirement_clause)
        actual_source = source_for(actual.source_clause)

        if decision.operator == "single":
            required = level_by_key(decision.paths[0].required_value)
            required_source = source_for(required.source_clause)
            satisfies = decision.overall_status == "satisfied"
            relation = (
                "高于"
                if actual.rank > required.rank
                else "等同于"
                if actual.rank == required.rank
                else "低于"
            )
            return "\n".join(
                [
                    f"**结论：{'满足' if satisfies else '不满足'}（仅比较试验研究程度等级）。**",
                    "",
                    f"- **阶段和条件要求**：{required.label}；依据 "
                    f"{requirement_source.standard_no}《{requirement_source.title}》"
                    f"第{decision.requirement_clause}条。",
                    f"- **等级比较**：已完成的{actual.label}{relation}要求的{required.label}；"
                    + (
                        "因此在试验等级这一维度可以覆盖。"
                        if satisfies
                        else f"因此仍需达到{required.label}或满足规范另列的可选路径。"
                    ),
                    f"- **要求条款原文**：{excerpt(requirement_source)}",
                    f"- **已完成等级依据（{actual.source_clause}）**：{excerpt(actual_source)}",
                    f"- **要求等级依据（{required.source_clause}）**：{excerpt(required_source)}",
                    "- **判断范围**：这里只判断规范中的研究程度关系；具体试验的样品、设备、时长和成果质量是否达到该等级，仍需另行核验。",
                ]
            )

        if decision.operator == "any_of":
            required = level_by_key(decision.paths[0].required_value)
            required_source = source_for(required.source_clause)
            independent_paths = [
                path for path in decision.paths if path.axis != decision.paths[0].axis
            ]
            independent_status = (
                independent_paths[0].status if independent_paths else "not_evidenced"
            )
            relation = (
                "高于"
                if actual.rank > required.rank
                else "等同于"
                if actual.rank == required.rank
                else "低于"
            )
            return "\n".join(
                [
                    (
                        f"**结论：满足第{decision.requirement_clause}条的要求。**"
                        if decision.overall_status == "satisfied"
                        else f"**结论：尚不能满足第{decision.requirement_clause}条的要求。**"
                    ),
                    "",
                    "- **该条是两条可选满足路径**；每条路径都按自己的证据状态核验。",
                    f"- **要求条款**：{excerpt(requirement_source)}",
                    f"- **选冶试验路径**：已完成的{actual.label}{relation}{required.label}；"
                    f"Decision 状态为“{decision.paths[0].status}”。",
                    f"- **物化性能路径**：属于独立技术轴，证据状态为“{independent_status}”；"
                    "不同技术轴不能只凭等级高低互相替代。",
                    f"- **已完成等级依据（{actual.source_clause}）**：{excerpt(actual_source)}",
                    f"- **要求等级依据（{required.source_clause}）**：{excerpt(required_source)}",
                    "这里只按已验证 Decision 中的路径关系判断，不补写条款未表达的替代关系。",
                ]
            )

        if decision.operator == "one_of":
            option_labels = [
                level_by_key(path.required_value).label for path in decision.paths
            ]
            return "\n".join(
                [
                    f"**结论：{'满足' if decision.overall_status == 'satisfied' else '不满足'}"
                    "已核验条款中的并列选择要求。**",
                    "",
                    f"- **并列选项**：{'或'.join(option_labels)}。",
                    f"- **已确认完成**：{actual.label}，直接命中其中一个选项。",
                    "- 该判断采用条款的并列成员关系，不把它改写成等级覆盖关系。",
                    f"- **要求条款（{decision.requirement_clause}）**：{excerpt(requirement_source)}",
                    f"- **{actual.label}依据（{actual.source_clause}）**：{excerpt(actual_source)}",
                    "- **适用条件**：仅在题目所述‘必要时’追加试验条件已经触发的前提下成立。",
                ]
            )
        return None

    def _fast_answer(
        self,
        question: str,
        sources: list[Source],
        plan: QueryPlan | None = None,
        *,
        technical_decision: TechnicalSufficiencyDecision | None | object = (
            _TECHNICAL_DECISION_UNSET
        ),
    ) -> str | None:
        effective_plan = plan or understand_query(question)
        if effective_plan.intent == "reserve_estimation_basis":
            normative = next(
                (
                    source
                    for source in sources
                    if self._is_reserve_normative_basis_source(source)
                ),
                None,
            )
            stage = next(
                (
                    source
                    for source in sources
                    if self._is_reserve_stage_basis_source(source)
                ),
                None,
            )
            scope = next(
                (
                    source
                    for source in sources
                    if self._is_reserve_scope_source(source)
                ),
                None,
            )
            report_basis = next(
                (
                    source
                    for source in sources
                    if self._is_reserve_report_basis_source(source)
                ),
                None,
            )
            if normative and stage:
                def evidence_line(label: str, source: Source) -> str:
                    quote = re.sub(r"\s+", " ", source.quote or "").strip()
                    identity = (
                        f"{source.standard_no or ''}《{source.title}》"
                        f"第{source.chapter or '相关'}条"
                    ).strip()
                    return f"- **{label}**（{identity}）：{quote}"

                lines = [
                    "**结论：应同时核对规范性转换条件和项目阶段材料，不能把单一材料名称用于所有阶段。**",
                    "",
                    evidence_line("规范性转换依据", normative),
                    evidence_line("分阶段材料口径（解读材料）", stage),
                ]
                if scope:
                    lines.append(evidence_line("适用阶段范围（解读材料）", scope))
                if report_basis:
                    lines.append(evidence_line("报告编制核对依据", report_basis))
                lines.append("解读材料只作补充说明，规范性结论以前述现行标准证据为准。")
                return "\n".join(lines)
        if self._is_oil_gas_resource_classification_question(question):
            by_clause = {
                source.chapter: source
                for source in sources
                if self._normalized_standard_no(source.standard_no)
                == self._normalized_standard_no(OIL_GAS_CLASSIFICATION_STANDARD_NO)
                and source.chapter in OIL_GAS_CLASSIFICATION_CLAUSES
            }
            if set(OIL_GAS_CLASSIFICATION_CLAUSES).issubset(by_clause):
                first = by_clause[OIL_GAS_CLASSIFICATION_CLAUSES[0]]
                lines = [
                    f"根据 **{first.standard_no}《{first.title}》**，完整分类体系需要联合读取以下条款：",
                    "",
                ]
                for clause in OIL_GAS_CLASSIFICATION_CLAUSES:
                    lines.append(f"- **第{clause}条**：{by_clause[clause].quote}")
                return "\n".join(lines)
        definition_answer = self._definition_answer(effective_plan, sources)
        if definition_answer:
            return definition_answer
        engineering_answer = self._engineering_distance_answer(effective_plan, sources)
        if engineering_answer:
            return engineering_answer

        effective_technical_decision = (
            compile_technical_sufficiency_decision(question)
            if technical_decision is _TECHNICAL_DECISION_UNSET
            else technical_decision
        )
        if effective_technical_decision is not None:
            technical_answer = self._technical_sufficiency_answer(
                question,
                sources,
                effective_technical_decision,
            )
            if technical_answer:
                return technical_answer

        if effective_plan.intent == "technical_requirement_sufficiency":
            actual_level = actual_level_from_sufficiency_question(question)
            explicit_required_level = required_level_from_sufficiency_question(question)
            stage_source = next(
                (
                    source
                    for source in sources
                    if self._is_technical_stage_requirement_text(source.quote or "", question)
                ),
                None,
            )
            stage_required_level = max(
                (
                    level
                    for level in levels_in_text(stage_source.quote if stage_source else "")
                ),
                key=lambda item: item.rank,
                default=None,
            )
            required_level = explicit_required_level or stage_required_level
            actual_source = next(
                (
                    source
                    for source in sources
                    if actual_level and self._is_technical_test_level_source(source, actual_level)
                ),
                None,
            )
            if (
                actual_level
                and required_level
                and actual_source
                and (stage_source or explicit_required_level)
            ):
                satisfies = level_covers(actual_level, required_level)
                relation = "高于" if actual_level.rank > required_level.rank else "等同于"
                chain = " -> ".join(
                    item.label
                    for item in MINERAL_PROCESSING_TEST_LEVELS
                    if item.rank <= actual_level.rank
                )
                lines = [
                    f"**结论：{'满足' if satisfies else '不满足'}（仅作试验等级满足判断）。**",
                    "",
                    f"- **用户所述试验等级**：{actual_level.label}。",
                    f"- **对应要求等级**：{required_level.label}。",
                    f"- **等级比较**：{actual_level.label}{relation}{required_level.label}；"
                    + ("因此可以覆盖该要求。" if satisfies else f"因此仍需达到{required_level.label}或更高等级。"),
                    f"- **等级依据**：{actual_source.standard_no or actual_level.source_standard_no}《{actual_source.title}》"
                    f"（{actual_source.chapter or actual_level.source_clause}，{actual_level.label}等级条款）。",
                ]
                if stage_source:
                    lines.append(
                        f"- **阶段依据**：{stage_source.standard_no or '未知标准号'}《{stage_source.title}》"
                        f"（{stage_source.chapter or '相关条款'}）：{stage_source.quote}"
                    )
                if chain:
                    lines.append(f"- **本次比较的等级链**：{chain}。")
                lines.append(
                    "- **判断范围**：本结论只比较标准中的试验等级；试验是否满足该等级的具体技术条件，属于单独的试验符合性核验。"
                )
                return "\n".join(lines)

        if effective_plan.intent == "technical_stage_requirement":
            expected_refs = stage_requirement_evidence_refs(question)
            by_ref = {
                (self._normalized_standard_no(source.standard_no), source.chapter or ""): source
                for source in sources
            }
            normalized_expected = tuple(
                (self._normalized_standard_no(standard_no), clause)
                for standard_no, clause in expected_refs
            )
            if normalized_expected and all(ref in by_ref for ref in normalized_expected):
                matrix_clauses = stage_requirement_matrix_clauses(question)
                exception_clauses = stage_requirement_exception_clauses(question)
                lines = [
                    f"{stage_requirement_label(question)}矿石加工选冶技术性能要求，"
                    "不能仅按矿种给出一个统一试验等级；应同时按资源量规模和矿石加工选冶难易程度确定。",
                    "",
                    f"依据 **{TECHNICAL_REQUIREMENT_STANDARD_NO}《{TECHNICAL_REQUIREMENT_STANDARD_TITLE}》**，"
                    "当前条件下应按下表选择对应要求：",
                    "",
                    "| 资源量规模与矿石类型 | 试验研究要求 | 依据条款 |",
                    "| --- | --- | --- |",
                ]
                for clause in matrix_clauses:
                    source = by_ref[(self._normalized_standard_no(TECHNICAL_REQUIREMENT_STANDARD_NO), clause)]
                    quote = self._stage_requirement_quote(source.quote or "", clause)
                    condition, requirement = self._split_stage_requirement_quote(quote, clause)
                    condition = self._stage_condition_for_question(
                        condition,
                        question,
                    )
                    lines.append(f"| {condition} | {requirement} | {clause} |")

                applicability = by_ref.get(
                    (
                        self._normalized_standard_no(TECHNICAL_REQUIREMENT_STANDARD_NO),
                        TECHNICAL_REQUIREMENT_APPLICABILITY_CLAUSE,
                    )
                )
                if applicability:
                    lines.extend(
                        [
                            "",
                            f"- **确定条件**（{TECHNICAL_REQUIREMENT_APPLICABILITY_CLAUSE}）：{applicability.quote}",
                        ]
                    )

                rock_gold = by_ref.get(
                    (
                        self._normalized_standard_no(ROCK_GOLD_STANDARD_NO),
                        ROCK_GOLD_EXPLORATION_CLAUSE,
                    )
                )
                if rock_gold:
                    lines.extend(
                        [
                            "",
                            f"- **岩金专项核对**（{ROCK_GOLD_STANDARD_NO} 第{ROCK_GOLD_EXPLORATION_CLAUSE}条）：{rock_gold.quote}",
                        ]
                    )

                for clause in exception_clauses:
                    exception = by_ref.get(
                        (self._normalized_standard_no(TECHNICAL_REQUIREMENT_STANDARD_NO), clause)
                    )
                    if exception:
                        lines.extend(
                            [
                                "",
                                f"- **采样困难例外**（{clause}）：{exception.quote}",
                            ]
                        )

                explicit_large = explicit_resource_scale_from_text(question) == "large"
                lines.extend(
                    [
                        "",
                        (
                            "本题已明确为大型资源量规模；要落到唯一一行，还需确定矿石属于易选、"
                            "较易选还是难选/新类型。上表及岩金专项条款已经覆盖该固定审查项目的条件分支。"
                            if explicit_large
                            else "要落到唯一一行，需要补充资源量规模以及矿石属于易选、较易选还是难选/新类型；"
                            f"在补充前，上表已覆盖本题应比较的全部"
                            f"{stage_requirement_label(question).removesuffix('阶段')}情形"
                            f"（即{stage_requirement_label(question)}核心条件组合）。"
                        ),
                    ]
                )
                return "\n".join(lines)

        if effective_plan.intent == "projection_numeric_rule":
            source = next((item for item in sources if self._is_projection_numeric_source(item)), None)
            if source:
                direct = self._direct_infinite_projection_quote(source.quote or "")
                selected_match = re.search(
                    r"无限外推.*?(\d+\s*/\s*\d+)\s*(尖推|平推)",
                    direct,
                )
                comparison_matches = re.findall(
                    r"(\d+\s*/\s*\d+)\s*(尖推|平推)",
                    direct,
                )

                def projection_label(parts: tuple[str, str]) -> str:
                    return "{} {}".format(re.sub(r"\s+", "", parts[0]), parts[1])

                selected = (
                    projection_label(selected_match.groups())
                    if selected_match
                    else None
                )
                alternatives = [
                    projection_label(parts)
                    for parts in comparison_matches
                    if not selected or projection_label(parts) != selected
                ]
                if selected and alternatives:
                    conclusion = f"**结论：无限外推采用{selected}，不是 {alternatives[0]}。**"
                elif selected:
                    conclusion = f"**结论：无限外推采用{selected}。**"
                else:
                    conclusion = "**结论：按命中的外推条款直接表述。**"
                return "\n".join(
                    [
                        conclusion,
                        "",
                        f"- **依据文件**：{source.standard_no or '未知标准号'}《{source.title}》",
                        f"- **依据条款**：{source.chapter or '6.2.2.1'}",
                        f"- **直接依据**：{direct}",
                    ]
                )

        if effective_plan.intent == "legal_responsibility":
            source = next((item for item in sources if self._is_legal_responsibility_source(item)), None)
            if source:
                compact_quote = re.sub(r"\s+", "", source.quote or "")
                subject_match = re.search(
                    r"(?P<subject>[\u4e00-\u9fff]{2,20}?)(?:应当)?对.{0,40}?真实性负责",
                    compact_quote,
                )
                conclusion = (
                    f"**结论：{subject_match.group('subject')}负责所报送材料的真实性。**"
                    if subject_match
                    else "**结论以命中的责任条款直接表述为准。**"
                )
                return "\n".join(
                    [
                        conclusion,
                        "",
                        f"- **依据文件**：{source.standard_no or '未知文号'}《{source.title}》",
                        f"- **依据条款**：{source.chapter or '第四十三条'}",
                        f"- **直接依据**：{source.quote}",
                    ]
                )

        if effective_plan.intent == "service_materials":
            if is_reserve_filing_materials_query(effective_plan.normalized_query):
                filing_sources = [
                    source
                    for source in sources
                    if self._is_reserve_filing_material_source(source)
                ]
                material_text = " ".join(source.quote or "" for source in filing_sources)
                if all(
                    term in material_text
                    for term in ("申请函", "矿产资源储量信息表", "矿产资源储量报告")
                ):
                    guide = filing_sources[0]
                    evidence_rows: list[str] = []
                    seen_rows: set[str] = set()
                    for source in filing_sources:
                        row = self._direct_service_material_quote(source.quote or "").strip()
                        if row and row not in seen_rows:
                            seen_rows.add(row)
                            evidence_rows.append(row)
                    if not evidence_rows:
                        return None
                    lines = [
                        f"按照《{guide.title}》的申请材料证据：",
                        "",
                    ]
                    lines.extend(
                        f"{index}. {row}" for index, row in enumerate(evidence_rows, 1)
                    )
                    lines.extend(
                        [
                            "",
                            "以上仅回答本次评审备案事项的材料证据；其他矿业权申请事项应另行确认。",
                        ]
                    )
                    return "\n".join(lines)
                return None
            if is_post_filing_license_steps_query(effective_plan.normalized_query):
                transition_answer = self._post_filing_license_steps_answer(sources)
                if transition_answer:
                    return transition_answer
            attachment_sources = [
                item
                for item in sources
                if item.source_role == "policy_attachment"
                and item.title == "采矿权申请资料清单及要求"
            ]
            if attachment_sources:
                application_label = None
                change_section = None
                classification = effective_plan.classification
                if classification:
                    application_label = {
                        "new": "新立",
                        "renewal": "延续",
                        "change": "变更",
                        "cancellation": "注销",
                    }.get(classification.application_type or "")
                    change_section = SERVICE_CHANGE_SECTIONS.get(
                        classification.change_subtype or ""
                    )
                if any(term in effective_plan.normalized_query for term in ("延续", "续期")):
                    application_label = application_label or "延续"
                elif "注销" in effective_plan.normalized_query:
                    application_label = application_label or "注销"
                elif any(term in effective_plan.normalized_query for term in ("首次", "新立")):
                    application_label = application_label or "新立"
                elif "变更" in effective_plan.normalized_query or any(
                    term in effective_plan.normalized_query for term in ("转让", "转移")
                ):
                    application_label = application_label or "变更"

                if application_label is None:
                    overview_sections = [
                        item
                        for item in attachment_sources
                        if (item.chapter or "") in {
                            "附件4 > 适用类型",
                            "附件4 > 新立",
                            "附件4 > 延续",
                            "附件4 > 变更",
                            "附件4 > 注销",
                        }
                    ]
                    overview_labels = {
                        "附件4 > 新立": "新立",
                        "附件4 > 延续": "延续",
                        "附件4 > 变更": "变更",
                        "附件4 > 注销": "注销",
                    }
                    if overview_sections and any(
                        (item.chapter or "") == "附件4 > 适用类型"
                        for item in overview_sections
                    ):
                        lines = [
                            "采矿权申请资料不适用一套统一清单。"
                            "**自然资规〔2023〕4号《采矿权申请资料清单及要求》的附件4已经完整、结构化入库，"
                            "应按办理类型确定要件：**",
                            "",
                        ]
                        for item in overview_sections:
                            label = overview_labels.get(item.chapter or "")
                            if label:
                                lines.append(f"- **{label}**：{item.quote}")
                        lines.extend(
                            [
                                "",
                                "请进一步明确是新立、延续、变更还是注销；变更还需明确具体变更事项，"
                                "才能列出逐项必须材料。",
                            ]
                        )
                        return "\n".join(lines)
                    return None

                def material_sequence(item: Source) -> int:
                    match = re.search(r"材料\s*(\d+)", item.chapter or "")
                    return int(match.group(1)) if match else 999

                if application_label:
                    prefix = f"附件4 > {application_label}"
                    if application_label == "变更" and change_section:
                        prefix = f"附件4 > 变更 > {change_section}"
                    attachment_sources = [
                        item
                        for item in attachment_sources
                        if (item.chapter or "").startswith(prefix)
                    ]
                if not attachment_sources:
                    return None
                attachment_sources.sort(key=material_sequence)
                application_name = (
                    f"变更（{change_section}）"
                    if application_label == "变更" and change_section
                    else application_label
                )
                lines = [
                    f"采矿权{application_name}申请应按 **自然资规〔2023〕4号附件4《采矿权申请资料清单及要求》** 提交以下材料：",
                    "",
                ]
                lines.extend(f"- {item.quote}" for item in attachment_sources)
                lines.extend(
                    [
                        "",
                        "表中“要求”栏的特殊规定优先于▲/—标记；部分材料还区分油气、非油气或由主管部门通过系统报送。",
                    ]
                )
                return "\n".join(lines)
            guide_sources = [
                item
                for item in sources
                if "服务指南" in item.title
                and "申请材料" in f"{item.chapter or ''} {item.quote or ''}"
            ]
            guide_source = max(
                guide_sources,
                key=lambda item: (
                    ">" in (item.chapter or ""),
                    len(item.quote or ""),
                ),
                default=None,
            )
            if guide_source:
                return "\n".join(
                    [
                        f"应按《{guide_source.title}》的申请材料目录提交材料。",
                        "",
                        f"- **申请材料**：{guide_source.quote}",
                        f"- **官方来源**：{guide_source.url or '未提供'}",
                    ]
                )
            source = next((item for item in sources if self._is_service_material_source(item)), None)
            if source:
                return "\n".join(
                    [
                        "采矿权延续登记的申请资料应按 **自然资规〔2023〕4号附件4《采矿权申请资料清单及要求》** 执行。",
                        "",
                        f"- **依据文件**：{source.standard_no or '自然资规〔2023〕4号'}《{source.title}》",
                        f"- **依据条款**：{source.chapter or '三、精简矿业权申请资料'}",
                        f"- **直接依据**：{source.quote}",
                        "- **当前限制**：本次检索只命中了父政策中的附件指引，未召回附件4的结构化材料记录；不能据此推断附件内容不存在。",
                    ]
                )

        if effective_plan.intent == "service_procedure_basis":
            source = next((item for item in sources if self._is_service_procedure_source(item)), None)
            if source:
                if "服务指南" in source.title:
                    return "\n".join(
                        [
                            f"《{source.title}》规定的办理要求如下：",
                            "",
                            f"- **{source.chapter or '办理流程'}**：{source.quote}",
                            f"- **官方来源**：{source.url or '未提供'}",
                        ]
                    )
                return "\n".join(
                    [
                        "采矿权登记办理应首先依据 **自然资规〔2023〕4号《自然资源部关于进一步完善矿产资源勘查开采登记管理的通知》**。",
                        "",
                        f"- **依据条款**：{source.chapter or '相关条款'}",
                        f"- **直接依据**：{source.quote}",
                        "- **说明**：具体办理类型还应结合附件4的申请资料清单及对应办事指南确定。",
                    ]
                )

        if effective_plan.intent == "service_time_limit":
            source = next((item for item in sources if self._is_service_time_limit_source(item)), None)
            if source:
                return "\n".join(
                    [
                        f"《{source.title}》的办结时限为：{source.quote}",
                        "",
                        f"- **官方来源**：{source.url or '未提供'}",
                    ]
                )

        if self._is_policy_authority_question(question, effective_plan) and sources:
            authority_source = next((source for source in sources if self._is_policy_authority_source(source)), None)
            if authority_source:
                issuer = effective_plan.license_issuer_level
                granting = effective_plan.mining_right_granting_level
                if issuer == "ministry":
                    conclusion = "应由 **自然资源部** 负责矿产资源储量评审备案。"
                elif issuer == "province":
                    conclusion = "应向 **省级自然资源主管部门** 申请矿产资源储量评审备案。"
                else:
                    conclusion = (
                        "评审备案机关取决于当前有效勘查许可证或采矿许可证的 **颁发机关**："
                        "自然资源部本级颁发的，由自然资源部负责；其他由省级自然资源主管部门负责。"
                    )
                lines = [
                    conclusion,
                    "",
                    f"- **依据文件**：{authority_source.standard_no or '未知文号'}《{authority_source.title}》",
                    f"- **依据条款**：{authority_source.chapter or '相关条款'}",
                    f"- **直接依据**：{authority_source.quote}",
                ]
                if issuer == "unknown":
                    lines.append("- **需要确认**：请查看现有有效许可证落款或发证机关，而不是仅按矿种、矿山规模判断。")
                if granting != "unknown":
                    lines.append(
                        "- **权限区分**：矿业权出让或配置权限与储量评审备案权限不是同一概念；"
                        "本条以许可证颁发机关为判断依据。"
                    )
                delegated_source = next(
                    (
                        source
                        for source in sources
                        if source is not authority_source and source.quote and "委托矿产资源储量评审机构" in source.quote
                    ),
                    None,
                )
                if delegated_source:
                    lines.extend(
                        [
                            "",
                            f"- **补充依据**：{delegated_source.quote}",
                            "该补充依据不改变前述责任主体判断。",
                        ]
                    )
                return "\n".join(lines)

        if effective_plan.intent == "exploration_to_mining_eligibility":
            policy_source = next(
                (
                    source
                    for source in sources
                    if "探矿权转采矿权" in (source.quote or "")
                    and "经评审备案" in (source.quote or "")
                    and "详查" in (source.quote or "")
                ),
                None,
            )
            if policy_source:
                lines = [
                    "**不能简单理解为“只要文件名是详查报告就可以转采”。**",
                    "",
                    "现行政策要求同时满足两个条件：",
                    "- 转采所依据的文件应是 **经评审备案的矿产资源储量报告**；",
                    "- 勘查程度方面，大型非煤矿山和大中型煤矿应达到 **勘探程度**，其他矿山应达到 **详查（含）以上程度**。",
                    "",
                    f"- **直接依据**：{policy_source.standard_no or '未知文号'}《{policy_source.title}》"
                    f"（{policy_source.chapter or '相关条款'}）：{policy_source.quote}",
                ]
                limiting_source = next(
                    (
                        source
                        for source in sources
                        if "不能替代探矿权转采矿权" in (source.quote or "")
                    ),
                    None,
                )
                if limiting_source:
                    lines.extend(
                        [
                            "",
                            "**报告类型限制**：矿产资源储量核实报告不能替代转采时应提交的地质勘查报告。",
                            f"- **限制依据**：{limiting_source.standard_no or '未知标准号'}《{limiting_source.title}》"
                            f"（{limiting_source.chapter or '相关条款'}）：{limiting_source.quote}",
                        ]
                    )
                special_sources = [
                    source
                    for source in sources
                    if self._is_transfer_equivalent_evidence(source.quote or "")
                ]
                if special_sources:
                    lines.extend(["", "**分矿种特殊规定**："])
                    for source in special_sources[:4]:
                        lines.append(
                            f"- **{source.standard_no or '未知标准号'}《{source.title}》**"
                            f"（{source.chapter or '相关条款'}）：{source.quote}"
                        )
                    lines.append(
                        "上述“可作为/供矿山设计开采”及“作为矿山建设设计依据”等受控表述，"
                        "在本项目业务语义中属于满足条款条件时可以转采的正向依据。"
                    )
                return "\n".join(lines)

        if effective_plan.intent == "companion_resource_type":
            clauses = {source.chapter: source for source in sources if source.chapter in {"9.2", "9.3", "9.4"}}
            if all(clause in clauses for clause in ("9.2", "9.3", "9.4")):
                return "\n".join(
                    [
                        "根据 **GB/T 25283-2023《矿产资源综合勘查评价规范》**，伴生矿产资源量类型按分析方式和研究程度确定：",
                        "",
                        "- **进行了基本分析且研究程度满足要求**：资源储量类型可以与主要矿产相同。研究内容包括地质研究程度、矿石加工选冶试验研究程度和可行性评价。",
                        "- **进行了基本分析但未满足上述研究要求**：应降低资源储量类型。",
                        "- **只进行了组合分析、未做基本分析**：划为推断资源量。",
                        "",
                        f"- **9.2 原文**：{clauses['9.2'].quote}",
                        f"- **9.3 原文**：{clauses['9.3'].quote}",
                        f"- **9.4 原文**：{clauses['9.4'].quote}",
                    ]
                )

        if effective_plan.intent == "exploration_type_factors":
            tables = [source for source in sources if re.search(r"表\s*E\.[1-5]", source.chapter or "", flags=re.IGNORECASE)]
            if tables:
                tables.sort(
                    key=lambda source: int(re.search(r"表\s*E\.([1-5])", source.chapter or "", flags=re.IGNORECASE).group(1))
                )
                return "\n\n".join(
                    [
                        "根据 **DZ/T 0205-2020《矿产地质勘查规范 岩金》附录 E.1**，岩金矿床勘查类型按矿体规模、形态变化程度、厚度稳定程度、构造与脉岩影响程度、主要有用组分分布均匀程度五项因素划分。",
                        *(source.quote or source.chapter or "" for source in tables),
                    ]
                )

        if effective_plan.intent == "basic_analysis_items":
            source = next((item for item in sources if self._is_basic_analysis_source(item)), None)
            if source:
                if "铁矿" in effective_plan.normalized_query:
                    conclusion = (
                        "- **磁性铁矿石**以及使用磁性铁含量圈定矿体的其他矿石：分析 **TFe、mFe**。\n"
                        "- **赤铁矿石、褐铁矿石、菱铁矿石**：分析 **TFe**。"
                    )
                else:
                    conclusion = source.quote or ""
                return "\n".join(
                    [
                        f"根据 **{source.standard_no or '相关标准'}《{source.title}》**，基本分析项目如下：",
                        "",
                        conclusion,
                        "",
                        f"- **依据条款**：{source.chapter or '相关条款'}",
                        f"- **直接依据**：{source.quote}",
                    ]
                )

        if effective_plan.intent == "standard_selection" and sources:
            source = sources[0]
            if (
                effective_plan.classification
                and effective_plan.classification.primary_intent == "status_verification"
            ):
                status = source.effective_status or "unverified"
                label = {
                    "current": "现行有效",
                    "effective": "现行有效",
                    "现行": "现行有效",
                    "有效": "现行有效",
                    "repealed": "已废止或失效",
                    "expired": "已失效",
                    "superseded": "已被替代",
                    "废止": "已废止或失效",
                    "失效": "已失效",
                    "governance_conflict": "时效状态存在冲突，待人工复核",
                    "unverified": "尚未完成官方时效核验",
                }.get(status, status)
                lines = [
                    f"**结论：{source.standard_no or '该文件'}《{source.title}》当前状态为：{label}。**",
                    "",
                    f"- **状态依据**：{source.status_evidence or '知识库未保存可核验的状态依据。'}",
                    f"- **状态来源**：{source.status_source or '未标注'}。",
                ]
                if source.status_checked_at:
                    lines.append(f"- **核验时间**：{source.status_checked_at}。")
                return "\n".join(lines)
            return (
                f"根据当前知识库和官方标准目录，建议使用 **{source.standard_no or '未知标准号'}"
                f"《{source.title}》**。\n\n"
                f"- **依据**：标准目录命中 `{source.standard_no or '未知标准号'}`，标准名称为《{source.title}》。\n"
                f"- **官方平台**：{source.source_platform or '官方标准平台'}。\n"
                "- **注意**：如果问题涉及具体技术条款，还应继续查询该标准正文中的对应章节或表格。"
            )

        if (
            self._is_projection_distance_question(question, effective_plan)
            and (self._is_comparison_question(question) or effective_plan.search_mode in {"comparison", "exhaustive"})
            and sources
        ):
            groups: dict[str, dict[str, list[tuple[Source, str]]]] = {}
            for source in sources:
                quote = self._evidence_quote_for_prompt(question, source.quote, effective_plan) or ""
                projection_type = self._projection_type(quote)
                bucket = self._projection_distance_bucket(quote)
                groups.setdefault(projection_type, {}).setdefault(bucket, []).append((source, quote))

            lines = [
                "存在不一致。不同标准对矿体外推时采用的“距离基准”并不完全相同，主要差异如下：",
                "",
            ]
            if "无限外推" in question and "有限外推" in groups:
                lines.extend(
                    [
                        "以下先列无限外推的直接规定，再单列有限外推对照。有限外推条款用于说明距离基准差异，不作为无限外推条款引用。",
                        "",
                    ]
                )
            index = 1
            type_order = ("无限外推", "有限外推", "有限与无限外推综合条款", "外推规则")
            for projection_type in type_order:
                type_groups = groups.get(projection_type) or {}
                if not type_groups:
                    continue
                type_label = projection_type
                if "无限外推" in question and projection_type == "有限外推":
                    type_label = "有限外推对照"
                lines.extend([f"**{type_label}**", ""])
                for bucket, items in type_groups.items():
                    lines.append(f"{index}. **{bucket}**")
                    for source, quote in items:
                        lines.append(
                            f"   - **{source.standard_no or '未知标准号'}《{source.title}》**"
                            f"（{source.chapter or '相关章节'}）：{quote}"
                        )
                    lines.append("")
                    index += 1
            lines.append(
                "结论：回答这类问题时，必须同时说明外推类型，以及比例所作用的“实际工程间距”"
                "“基本工程间距”“推断资源量工程间距”或“经验工程间距”，不能只给出1/2、1/4等比例。"
            )
            return "\n".join(lines).strip()

        if (
            effective_plan.intent == "projection_comparison"
            and (self._is_comparison_question(question) or effective_plan.search_mode in {"comparison", "exhaustive"})
            and sources
        ):
            lines = [
                "现有知识库证据显示，不同标准对“矿体外推”的规定存在不一致，主要体现在外推基准、外推比例、特殊情形和规定详略上。",
                "",
                "主要差异如下：",
            ]
            for index, source in enumerate(sources, start=1):
                quote = self._evidence_quote_for_prompt(question, source.quote, effective_plan) or ""
                lines.append(
                    f"{index}. **{source.standard_no or '未知标准号'}《{source.title}》**"
                    f"（{source.chapter or '相关章节'}）：{quote}"
                )
            lines.extend(
                [
                    "",
                    "初步判断：这些差异不一定是法律意义上的冲突，更可能是不同矿种、矿体形态和勘查控制程度下的专门化规定。实际使用时应优先采用对应矿种的现行勘查规范；跨矿种类比时，需要明确说明采用的外推基准和比例。",
                ]
            )
            return "\n".join(lines)

        return None

    @staticmethod
    def _stage_requirement_quote(text: str, clause: str) -> str:
        compact = re.sub(r"\s+", " ", text or "").strip()
        compact = re.sub(r"-\s*\d+\s*[一二三四五六七八九十]+", "", compact)
        compact = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", compact)
        section = clause.rsplit(".", 1)[0]
        match = re.search(
            rf"({re.escape(clause)}\s+.*?)(?=\s+{re.escape(section)}\.[0-9]+\s|\s+{re.escape(str(int(section.split('.')[0]) + 1))}\.\d|$)",
            compact,
        )
        return match.group(1).strip() if match else compact

    @staticmethod
    def _split_stage_requirement_quote(quote: str, clause: str) -> tuple[str, str]:
        text = re.sub(r"\s+", " ", quote or "").strip()
        text = re.sub(rf"^{re.escape(clause)}\s*", "", text)
        split_match = re.search(r"[，,]\s*(应?在)", text)
        if split_match:
            condition = text[: split_match.start()]
            requirement = text[split_match.end() :]
            return condition.strip(), f"{split_match.group(1)}{requirement.strip()}"
        return text or "相关条件", "见该条款原文"

    @staticmethod
    def _stage_condition_for_question(condition: str, question: str) -> str:
        if explicit_resource_scale_from_text(question) != "large":
            return condition
        alternatives = [
            value.strip()
            for value in re.split(r"或", condition)
            if value.strip()
        ]
        large = [
            value
            for value in alternatives
            if re.search(r"(?:大型|大中型|大、中型)资源量规模", value)
        ]
        narrowed = "或".join(large) if large else condition
        if "大中型资源量规模" in narrowed or "大、中型资源量规模" in narrowed:
            narrowed = re.sub(
                r"大(?:、)?中型资源量规模",
                "大型资源量规模",
                narrowed,
            )
            narrowed += "（原文适用于大、中型）"
        return narrowed

    @staticmethod
    def _definition_term_from_text(text: str, plan: QueryPlan) -> str | None:
        clean = re.sub(r"\s+", " ", text or "").strip()
        for term in sorted(plan.definition_slots, key=len, reverse=True):
            if re.search(
                rf"(?:^|\s)\d+(?:\.\d+)+\s+{re.escape(term)}(?=\s|[:：]|$)",
                clean,
            ):
                return term
            # Some standards define a quantity in an estimation clause rather
            # than in the terminology chapter, for example “A减去B为C”.  Treat
            # it as direct definition evidence only when the exact requested
            # term appears in the numbered heading and the clause body states
            # an explicit identity ending in that same term.  Mere topical
            # occurrence is deliberately insufficient.
            heading_and_body = re.search(
                rf"(?:^|\s)\d+(?:\.\d+)+\s+{re.escape(term)}(?:估算|计算|定义)?"
                rf"(?=\s|[:：]|$).*?(?:是指|定义为|称为|为){re.escape(term)}"
                rf"(?=\s|[。；;，,]|$)",
                clean,
            )
            if heading_and_body:
                return term
        return None

    def _definition_term_from_source(self, source: Source, plan: QueryPlan) -> str | None:
        return self._definition_term_from_text(source.quote or "", plan)

    def _definition_answer(self, plan: QueryPlan, sources: list[Source]) -> str | None:
        if plan.intent != "definition_explanation" or not plan.definition_slots:
            return None
        by_term: dict[str, Source] = {}
        for source in sources:
            term = self._definition_term_from_source(source, plan)
            if term and term not in by_term:
                by_term[term] = source
        if not set(plan.definition_slots).issubset(by_term):
            return None

        lines: list[str] = []
        if plan.definition_mode == "compound" and plan.target_terms:
            target = "、".join(plan.target_terms)
            lines.extend(
                [
                    f"**“{target}”在本次采用的现行分类标准中没有作为同名、独立术语给出定义。**",
                    "",
                    "应分别核验其组成概念：",
                    "",
                ]
            )
        elif len(plan.definition_slots) == 1:
            lines.extend([f"**{plan.definition_slots[0]}的标准定义如下：**", ""])
        else:
            lines.extend(["**相关术语的标准定义如下：**", ""])

        for index, term in enumerate(plan.definition_slots, start=1):
            source = by_term[term]
            prefix = f"{index}. " if len(plan.definition_slots) > 1 else ""
            lines.extend(
                [
                    f"{prefix}**{term}**",
                    f"   - **依据**：{source.standard_no or '未知标准号'}《{source.title}》"
                    f"（{source.chapter or '术语和定义'}）",
                    f"   - **原文**：{source.quote}",
                    "",
                ]
            )

        if plan.definition_mode == "compound" and set(plan.definition_slots) == {"资源量", "储量"}:
            lines.extend(
                [
                    "**关系说明**：日常业务文件中的“资源储量”常作为“资源量”和“储量”的总括表达；"
                    "在专业引用中应继续区分这两个标准术语。",
                ]
            )
        return "\n".join(lines).strip()

    def _definition_max_tokens(self, sources: list[Source], plan: QueryPlan) -> int:
        quote_chars = sum(
            len(source.quote or "")
            for source in sources
            if self._definition_term_from_source(source, plan)
        )
        requested = 650 + 1.5 * quote_chars + 100 * max(1, len(plan.definition_slots))
        bounded = min(float(self.settings.definition_answer_max_tokens), max(1000.0, requested))
        return int(math.ceil(bounded / 100.0) * 100)

    def _engineering_distance_answer(self, plan: QueryPlan, sources: list[Source]) -> str | None:
        if plan.intent != "engineering_distance_lookup":
            return None
        return render_engineering_distance_answer(
            sources,
            plan.target_exploration_type,
        )

    @staticmethod
    def _projection_type(quote: str) -> str:
        has_infinite = "无限外推" in quote or "见矿工程向外再没有工程控制" in quote
        has_finite = "有限外推" in quote or "相邻的两个工程一个见矿" in quote
        if has_infinite and not has_finite:
            return "无限外推"
        if has_finite and not has_infinite:
            return "有限外推"
        if has_infinite and has_finite:
            return "有限与无限外推综合条款"
        return "外推规则"

    @staticmethod
    def _projection_distance_bucket(quote: str) -> str:
        if "经验工程间距" in quote:
            return "以拟推资源量类型的经验工程间距为外推依据"
        if "理论工程" in quote or "理论工程间距" in quote:
            if "实际间距" in quote or "实际工程间距" in quote:
                return "按理论工程间距与实际间距分情形"
            return "以理论工程间距为外推依据"
        if "推断资源量" in quote and "实际" in quote and "工程间距" in quote:
            return "按推断资源量工程间距与实际工程间距分情形"
        if "推断资源量" in quote and "工程间距" in quote:
            return "以推断资源量工程间距为外推依据"
        if "基本" in quote and "工程间距" in quote:
            return "以基本工程间距为外推依据"
        if "实际工程间距" in quote or "实际 工程间距" in quote:
            return "以实际工程间距为外推依据"
        if "同类型资源量" in quote or "相应工程间距" in quote or "相应 工程间距" in quote:
            return "以同类型资源量/相应工程间距为外推依据"
        return "其他或需要结合上下文判断"

    def _source_from_hit(self, hit: dict) -> Source:
        routes = hit.get("hit_type") or hit.get("retrieval_routes") or []
        if isinstance(routes, str):
            routes = [routes]
        retrieval_unit_id = (
            hit.get("retrieval_unit_id")
            or hit.get("unit_id")
            or hit.get("chunk_id")
        )
        content_unit_ids = hit.get("source_unit_ids") or hit.get("content_unit_ids") or []
        if isinstance(content_unit_ids, str):
            content_unit_ids = [content_unit_ids]
        return Source(
            document_id=hit.get("document_id"),
            # Schema 1.0 exposed the retrieval leaf in unit_id. Keep that
            # compatibility field while making both locator layers explicit.
            unit_id=retrieval_unit_id,
            retrieval_unit_id=retrieval_unit_id,
            content_unit_ids=[
                str(value) for value in content_unit_ids if str(value).strip()
            ],
            chunk_id=hit.get("chunk_id"),
            title=hit.get("title") or "未知文件",
            standard_no=hit.get("standard_no"),
            chapter=hit.get("clause_no") or hit.get("chapter") or hit.get("section_path"),
            page=hit.get("page") or hit.get("page_start"),
            page_end=hit.get("page_end"),
            section_path=hit.get("section_path"),
            quote=hit.get("quote") or hit.get("text"),
            score=hit.get("score"),
            retrieval_routes=[str(route) for route in routes if str(route).strip()],
            source_type=hit.get("source_type", "unavailable"),
            text_access=hit.get("text_access", "unavailable"),
            url=hit.get("url") or hit.get("source_url"),
            validation_status=hit.get("validation_status"),
            source_platform=hit.get("source_platform"),
            source_role=hit.get("source_role"),
            effective_status=hit.get("effective_status"),
            status_source=hit.get("status_source"),
            status_evidence=hit.get("status_evidence"),
            status_checked_at=hit.get("status_checked_at"),
            ocr_confidence=hit.get("ocr_confidence"),
        )

    def _append_source_links(self, answer: str, sources: list[Source]) -> str:
        lines = []
        seen: set[tuple[str | None, str | None]] = set()
        for source in sources:
            if not source.url:
                continue
            key = (source.standard_no, source.url)
            if key in seen:
                continue
            seen.add(key)
            label = (
                f"{source.standard_no}《{source.title}》"
                if source.standard_no
                else f"《{source.title}》"
            )
            lines.append(f"- [{label}]({source.url})")
        if not lines:
            return answer
        return answer.rstrip() + "\n\n来源：\n" + "\n".join(lines)

    @staticmethod
    def _answer_has_unverified_document_reference(answer: str, sources: list[Source]) -> bool:
        """Reject generated document references that cannot be traced to sources."""
        if not answer:
            return False
        allowed_numbers = {
            MiningQAAgent._normalize_grounding_text(source.standard_no or "")
            for source in sources
            if source.standard_no
        }
        evidence_corpus = MiningQAAgent._evidence_corpus(sources)
        allowed_numbers.update(
            MiningQAAgent._normalize_grounding_text(match.group(0))
            for match in (*STANDARD_REFERENCE_RE.finditer(evidence_corpus), *POLICY_REFERENCE_RE.finditer(evidence_corpus))
        )
        allowed_titles = {
            MiningQAAgent._normalize_grounding_text(source.title or "")
            for source in sources
            if source.title
        }
        for match in (*STANDARD_REFERENCE_RE.finditer(answer), *POLICY_REFERENCE_RE.finditer(answer)):
            normalized = MiningQAAgent._normalize_grounding_text(match.group(0))
            if normalized not in allowed_numbers:
                return True
        for title in re.findall(r"《([^》]{2,120})》", answer):
            normalized = MiningQAAgent._normalize_grounding_text(title)
            if normalized and normalized not in allowed_titles and normalized not in MiningQAAgent._normalize_grounding_text(evidence_corpus):
                return True
        return False

    @staticmethod
    def _normalize_grounding_text(value: str) -> str:
        return re.sub(r"[\s\-－—~～,，。；;:：()（）\[\]【】]", "", value or "").upper()

    @staticmethod
    def _evidence_corpus(sources: list[Source]) -> str:
        return "\n".join(
            part
            for source in sources
            for part in (source.standard_no or "", source.title or "", source.chapter or "", source.quote or "")
            if part
        )

    @classmethod
    def _answer_has_unsupported_factual_claim(cls, answer: str, sources: list[Source]) -> bool:
        """Verify concrete output facts against the evidence supplied to generation.

        This is intentionally a conservative deterministic guard. It does not
        claim to solve full natural-language entailment; it prevents the common
        high-risk failure mode where a valid source is cited next to invented
        quantities, dates, authority assignments or normative conditions.
        """
        if not answer or not sources:
            return bool(answer)
        evidence = cls._evidence_corpus(sources)
        normalized_evidence = cls._normalize_grounding_text(evidence)

        concrete_values = [match.group(0) for match in CONCRETE_VALUE_RE.finditer(answer)]
        concrete_values.extend(match.group(0) for match in FRACTION_RE.finditer(answer))
        concrete_values.extend(match.group(0) for match in DATE_RE.finditer(answer))
        for value in concrete_values:
            if cls._normalize_grounding_text(value) not in normalized_evidence:
                return True

        for match in AUTHORITY_ASSERTION_RE.finditer(answer):
            subject = match.group("subject")
            verb = match.group("verb")
            if not re.search(
                rf"{re.escape(subject)}[^。；;\n]{{0,64}}{re.escape(verb)}",
                evidence,
            ):
                return True

        for sentence in re.split(r"[。；;\n]+", answer):
            compact = cls._normalize_grounding_text(sentence)
            if len(compact) < 12 or not any(marker in sentence for marker in NORMATIVE_CLAIM_MARKERS):
                continue
            if cls._claim_has_insufficient_textual_support(compact, normalized_evidence):
                return True
        return False

    @staticmethod
    def _claim_has_insufficient_textual_support(claim: str, evidence: str) -> bool:
        # Character bigrams are a language-independent fallback for Chinese
        # text. A claim with little overlap is a new substantive condition,
        # not merely a concise restatement of the source.
        bigrams = {
            claim[index:index + 2]
            for index in range(len(claim) - 1)
            if not claim[index:index + 2].isdigit()
        }
        if len(bigrams) < 5:
            return False
        supported = sum(1 for value in bigrams if value in evidence)
        return supported / len(bigrams) < 0.38

    def _insufficient_answer(
        self,
        question: str,
        notes: list[str],
        *,
        reason_codes: list[str] | None = None,
        recommended_action: RecommendedAction | None = None,
    ) -> str:
        details = "\n".join(f"- {note}" for note in notes) if notes else "- 当前没有可用条款级证据。"
        codes = set(reason_codes or ())
        if recommended_action is not None:
            advice = recommended_action.message
        elif codes & {"snapshot_document_absent", "snapshot_clause_absent"}:
            advice = "请补充或核验当前知识快照中的目标文件、条款及其治理状态。"
        elif codes & {
            "retrieval_miss",
            "target_mapping_failure",
            "planner_or_reranker_error",
            "knowledge_service_unavailable",
            "decision_integrity_error",
        }:
            advice = "请检查本次检索与证据映射记录，并在同一知识快照下安全重试。"
        elif "structure_incomplete" in codes:
            advice = "请修复或重新执行受治理的单文档结构枚举。"
        elif "governance_blocked" in codes:
            advice = "请先复核来源现行性、正文访问和服务准入状态。"
        else:
            advice = "请根据本次不足原因补充可定位、可审计的条款级证据后再作答。"
        return (
            "当前不能给出条款级结论。\n\n"
            f"问题：{question}\n\n"
            "原因：\n"
            f"{details}\n\n"
            f"建议：{advice}"
        )

    def _evidence_summary_answer(self, sources: list[Source]) -> str:
        lines = ["根据当前已审查通过的知识库证据：", ""]
        for index, source in enumerate(sources, start=1):
            lines.append(
                f"{index}. **{source.standard_no or '未知文号'}《{source.title}》**"
                f"（{source.chapter or '相关条款'}）：{source.quote or '当前仅有目录级证据。'}"
            )
        lines.extend(["", "以上仅概括已检索到的直接证据，具体适用时还应结合矿种、阶段和条款条件判断。"])
        return "\n".join(lines)
