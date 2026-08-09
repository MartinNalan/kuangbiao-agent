from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    PrivateAttr,
    model_validator,
)


SourceType = Literal[
    "local_kb",
    "official_metadata",
    "official_fulltext",
    "official_visual",
    "third_party_candidate",
    "unavailable",
]

TextAccess = Literal[
    "metadata_only",
    "html_text",
    "pdf_text",
    "image_ocr_required",
    "ocr_text",
    "unavailable",
]

EvidenceReasonCode = Literal[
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
]

NormComparisonStatus = Literal[
    "not_applicable",
    "equivalent",
    "conflict_or_uncertain",
]

RecommendedActionCode = Literal[
    "supplement_snapshot",
    "repair_retrieval_or_mapping",
    "repair_document_structure",
    "resolve_governance",
    "retry_planning_or_reranking",
    "async_research",
    "manual_review",
]

RecommendedActionMethod = Literal[
    "knowledge_governance",
    "deterministic_structure_lookup",
    "retry_current_request",
    "async_research",
    "manual_review",
]

EvidenceRelationType = Literal["supports", "limits", "exception", "conflicts"]


class AuthorityReferenceFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    standard_no: str = Field(min_length=2, max_length=100)
    clause_no: str = Field(min_length=1, max_length=100)


class AuthorityClauseRangeFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    standard_no: str = Field(min_length=2, max_length=100)
    start_clause: str = Field(min_length=1, max_length=100)
    end_clause: str = Field(min_length=1, max_length=100)


class AskFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str | None = None
    document_types: list[str] = Field(default_factory=list)
    standard_numbers: list[str] = Field(default_factory=list, max_length=8)
    authority_refs: list[AuthorityReferenceFilter] = Field(
        default_factory=list,
        max_length=50,
    )
    clause_ranges: list[AuthorityClauseRangeFilter] = Field(
        default_factory=list,
        max_length=8,
    )

    @model_validator(mode="after")
    def validate_authority_scope(self) -> "AskFilters":
        # The compiler is shared with the Store so validation, normalization,
        # range expansion and the no-Cartesian-product rule cannot drift
        # between the public contract and retrieval execution.
        from .authority_anchor import (
            authority_anchor_from_filters,
            normalize_clause_ref,
        )
        from .mnr_policy_allowlist import normalize_document_number

        payload = {
            "standard_numbers": self.standard_numbers,
            "authority_refs": [
                reference.model_dump(mode="json")
                for reference in self.authority_refs
            ],
            "clause_ranges": [
                clause_range.model_dump(mode="json")
                for clause_range in self.clause_ranges
            ],
        }
        authority_anchor_from_filters(payload)
        self.standard_numbers = list(
            dict.fromkeys(
                normalize_document_number(value).upper()
                for value in self.standard_numbers
                if normalize_document_number(value)
            )
        )
        self.authority_refs = list(
            {
                (
                    normalize_document_number(reference.standard_no).upper(),
                    normalize_clause_ref(reference.clause_no),
                ): AuthorityReferenceFilter(
                    standard_no=normalize_document_number(
                        reference.standard_no
                    ).upper(),
                    clause_no=normalize_clause_ref(reference.clause_no),
                )
                for reference in self.authority_refs
            }.values()
        )
        self.clause_ranges = [
            AuthorityClauseRangeFilter(
                standard_no=normalize_document_number(value.standard_no).upper(),
                start_clause=normalize_clause_ref(value.start_clause),
                end_clause=normalize_clause_ref(value.end_clause),
            )
            for value in self.clause_ranges
        ]
        return self


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = ""
    session_id: str | None = None
    clarification_id: str | None = None
    option_id: str | None = None
    filters: AskFilters = Field(default_factory=AskFilters)
    _retrieval_question: str | None = PrivateAttr(default=None)
    _query_plan: Any = PrivateAttr(default=None)
    _prepared_planner_result: Any = PrivateAttr(default=None)
    _request_id: str | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def validate_question_or_clarification(self) -> "AskRequest":
        has_selection = bool(self.clarification_id and self.option_id)
        if bool(self.clarification_id) != bool(self.option_id):
            raise ValueError("clarification_id and option_id must be supplied together")
        if not self.question.strip() and not has_selection:
            raise ValueError("question is required")
        return self

    @property
    def retrieval_question(self) -> str:
        return self._retrieval_question or self.question

    @property
    def query_plan(self) -> Any:
        return self._query_plan

    @property
    def prepared_planner_result(self) -> Any:
        return self._prepared_planner_result

    @property
    def request_id(self) -> str | None:
        return self._request_id


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None
    filters: AskFilters = Field(default_factory=AskFilters)


class QuotaInfo(BaseModel):
    date: str
    daily_limit: int
    bonus: int
    effective_limit: int
    used: int
    reserved: int
    remaining: int
    consumed: bool = False
    consumed_units: int = 0


class KnowledgeGapTask(BaseModel):
    task_id: str
    status: Literal["queued", "searching", "ocr_pending", "ocr_running", "review_pending", "approved_for_kb", "rejected", "done"] = "queued"
    type: Literal["knowledge_gap"] = "knowledge_gap"
    message: str


class Source(BaseModel):
    document_id: str | None = None
    unit_id: str | None = None
    retrieval_unit_id: str | None = None
    content_unit_ids: list[str] = Field(default_factory=list)
    chunk_id: str | None = None
    title: str
    standard_no: str | None = None
    chapter: str | None = None
    page: int | None = None
    page_end: int | None = None
    section_path: str | None = None
    quote: str | None = None
    score: float | None = None
    retrieval_routes: list[str] = Field(default_factory=list)
    source_type: SourceType = "unavailable"
    text_access: TextAccess = "unavailable"
    url: str | None = None
    source_platform: str | None = None
    source_role: str | None = None
    validation_status: str | None = None
    effective_status: str | None = None
    status_source: str | None = None
    status_evidence: str | None = None
    status_checked_at: str | None = None
    ocr_confidence: float | None = None


class RetrievalStats(BaseModel):
    full_text_hits: int = 0
    vector_hits: int = 0
    graph_hits: int = 0
    web_hits: int = 0
    direct_evidence_hits: int = 0
    retrieval_rounds: int = 0
    planner_used: bool = False
    reranker_used: bool = False
    ann_used: bool = False
    query_count: int = 0
    multi_query_used: bool = False
    multi_query_count: int = 0
    mmr_used: bool = False
    planner_ms: float = 0.0
    knowledge_ms: float = 0.0
    reranker_ms: float = 0.0
    mmr_ms: float = 0.0
    synthesis_ms: float = 0.0
    total_ms: float = 0.0


class Limitations(BaseModel):
    has_clause_level_evidence: bool = False
    notes: list[str] = Field(default_factory=list)


class KnowledgeSnapshot(BaseModel):
    """Producer-owned identity of the immutable evidence runtime.

    These three fields are the minimum handshake between Knowledge Service
    and the public evidence layer.  In particular, the Agent must validate
    the version emitted by Knowledge Service; it must never infer or repair
    it on the producer's behalf.
    """

    evidence_runtime_id: str = Field(min_length=1)
    corpus_snapshot_id: str = Field(min_length=1)
    evidence_contract_version: Literal["1.1"]
    runtime_manifest_sha256: str | None = None
    application_version: str | None = None
    asset_snapshot_id: str | None = None
    algorithm_snapshot_id: str | None = None
    retrieval_build_id: str | None = None
    retrieval_units_sha256: str | None = None
    fts_build_id: str | None = None
    fts_index_sha256: str | None = None
    vector_build_id: str | None = None
    vector_index_sha256: str | None = None
    structure_build_id: str | None = None
    structure_index_sha256: str | None = None
    decision_version: str | None = None
    decision_sha256: str | None = None
    runtime_import_closure_sha256: str | None = None
    private_reference_registry_sha256: str | None = None

    @model_validator(mode="after")
    def validate_minimum_identity(self) -> "KnowledgeSnapshot":
        if not self.evidence_runtime_id.strip():
            raise ValueError("evidence_runtime_id must not be blank")
        if not self.corpus_snapshot_id.strip():
            raise ValueError("corpus_snapshot_id must not be blank")
        return self


class EvidenceAppliedFilters(BaseModel):
    domain: str | None = None
    document_types: list[str] = Field(default_factory=list)
    standard_numbers: list[str] = Field(default_factory=list)
    authority_refs: list[AuthorityReferenceFilter] = Field(default_factory=list)
    clause_ranges: list[AuthorityClauseRangeFilter] = Field(default_factory=list)
    scope_origin: Literal["none", "question", "request_filter", "merged"] = "none"
    exact_authority_scope: bool = False


class EvidenceRelationSide(BaseModel):
    source_indices: list[int] = Field(default_factory=list)
    applicability_scope: str
    condition: str | None = None


class EvidenceRelation(BaseModel):
    relation: EvidenceRelationType
    target_id: str | None = None
    source_indices: list[int] = Field(default_factory=list)
    comparison_dimension: str | None = None
    applicability_scope: str | None = None
    condition: str | None = None
    sides: list[EvidenceRelationSide] = Field(default_factory=list)
    governed: bool = True


class RecommendedAction(BaseModel):
    code: RecommendedActionCode
    method: RecommendedActionMethod
    reason_codes: list[EvidenceReasonCode] = Field(default_factory=list)
    message: str
    endpoint: str | None = None
    blocking: bool = True


class EvidenceReferenceModel(BaseModel):
    # Numbered authorities use ``standard_no + clause_no``.  Official
    # unnumbered documents (for example, a service guide) use the equally
    # auditable ``document_id + clause_no/section_path`` locator instead.
    standard_no: str | None = None
    clause_no: str | None = None
    document_id: str | None = None
    section_path: str | None = None

    @model_validator(mode="after")
    def validate_locator(self) -> "EvidenceReferenceModel":
        if not (
            str(self.standard_no or "").strip()
            or str(self.document_id or "").strip()
        ):
            raise ValueError("standard_no or document_id is required")
        if not (str(self.clause_no or "").strip() or str(self.section_path or "").strip()):
            raise ValueError("clause_no or section_path is required")
        return self


class EvidenceTargetCoverage(BaseModel):
    target_id: str
    label: str
    required: bool = True
    status: Literal["covered", "partial", "missing", "optional"]
    required_refs: list[EvidenceReferenceModel] = Field(default_factory=list)
    covered_source_indices: list[int] = Field(default_factory=list)
    missing_refs: list[EvidenceReferenceModel] = Field(default_factory=list)


class DocumentStructureItem(BaseModel):
    node_id: str
    unit_id: str | None = None
    content_unit_ids: list[str] = Field(default_factory=list)
    clause_no: str
    title: str
    parent_clause_no: str | None = None
    level: int = Field(ge=1)
    order: int = Field(ge=1)
    page: int | None = Field(default=None, ge=1)
    node_role: Literal["heading", "cross_reference", "table", "figure"] = "heading"


class DocumentStructureResult(BaseModel):
    document_id: str
    standard_no: str | None = None
    parent: str
    expected_range: str | None = None
    complete: bool = False
    items: list[DocumentStructureItem] = Field(default_factory=list)
    anomalies: list[dict[str, Any]] = Field(default_factory=list)


class ClarificationOption(BaseModel):
    option_id: str
    label: str
    question: str
    description: str | None = None
    slot_updates: dict[str, str] = Field(default_factory=dict)


class Clarification(BaseModel):
    clarification_id: str | None = None
    parent_request_id: str | None = None
    pending_slot: str | None = None
    resolved_slots: dict[str, str] = Field(default_factory=dict)
    interpreted_question: str
    reason: str
    options: list[ClarificationOption] = Field(default_factory=list)
    allow_free_text: bool = True


class AskResponse(BaseModel):
    answer: str
    session_id: str
    request_id: str | None = None
    trace_id: str | None = None
    status: Literal[
        "answered",
        "insufficient_evidence",
        "out_of_scope",
        "queued_for_enrichment",
        "clarification_required",
    ] = "answered"
    sources: list[Source] = Field(default_factory=list)
    retrieval: RetrievalStats = Field(default_factory=RetrievalStats)
    limitations: Limitations = Field(default_factory=Limitations)
    knowledge_gap_task: KnowledgeGapTask | None = None
    confidence: Literal["low", "medium", "high"] = "low"
    quota: QuotaInfo | None = None
    mode: Literal["basic", "deep"] = "basic"
    quota_cost: int = 1
    mode_recommendation: Literal["deep"] | None = None
    mode_recommendation_reason: str | None = None
    clarification: Clarification | None = None
    query_classification: dict[str, Any] | None = None
    reason_codes: list[EvidenceReasonCode] = Field(default_factory=list)
    knowledge_snapshot: KnowledgeSnapshot | None = None
    recommended_action: RecommendedAction | None = None


class EvidenceBundleResponse(BaseModel):
    """Answer-model-independent output from the shared governed evidence layer."""

    schema_version: Literal["1.1"] = "1.1"
    request_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    session_id: str
    question: str
    retrieval_question: str
    status: Literal[
        "ready",
        "insufficient_evidence",
        "out_of_scope",
        "clarification_required",
    ]
    answerable: bool = False
    sources: list[Source] = Field(default_factory=list)
    retrieval: RetrievalStats = Field(default_factory=RetrievalStats)
    limitations: Limitations = Field(default_factory=Limitations)
    confidence: Literal["low", "medium", "high"] = "low"
    query_classification: dict[str, Any] | None = None
    evidence_targets: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    target_coverage: list[EvidenceTargetCoverage] = Field(default_factory=list)
    evidence_relations: list[EvidenceRelation] = Field(default_factory=list)
    reason_codes: list[EvidenceReasonCode] = Field(default_factory=list)
    knowledge_snapshot: KnowledgeSnapshot | None = None
    applied_filters: EvidenceAppliedFilters | None = None
    document_structure: DocumentStructureResult | None = None
    norm_comparison_status: NormComparisonStatus = "not_applicable"
    manual_review_required: bool = False
    recommended_action: RecommendedAction | None = None
    clarification: Clarification | None = None
    quota: QuotaInfo | None = None
    quota_cost: int = 1

    @model_validator(mode="after")
    def validate_contract_snapshot(self) -> "EvidenceBundleResponse":
        if (
            self.knowledge_snapshot is not None
            and self.schema_version
            != self.knowledge_snapshot.evidence_contract_version
        ):
            raise ValueError(
                "schema_version must match knowledge_snapshot.evidence_contract_version"
            )
        if self.status == "ready" and self.knowledge_snapshot is None:
            raise ValueError("ready evidence requires a validated knowledge_snapshot")
        return self


ResearchTaskStatus = Literal[
    "queued",
    "planning",
    "retrieving",
    "analyzing",
    "completed",
    "partial",
    "insufficient_evidence",
    "failed",
    "cancelled",
]


class ResearchTaskCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(default="", max_length=4000)
    session_id: str | None = None
    clarification_id: str | None = None
    option_id: str | None = None
    filters: AskFilters = Field(default_factory=AskFilters)
    source_request_id: str | None = None

    @model_validator(mode="after")
    def validate_question_or_clarification(self) -> "ResearchTaskCreateRequest":
        has_selection = bool(self.clarification_id and self.option_id)
        if bool(self.clarification_id) != bool(self.option_id):
            raise ValueError("clarification_id and option_id must be supplied together")
        if not self.question.strip() and not has_selection:
            raise ValueError("question is required")
        return self


class ResearchProgress(BaseModel):
    stage: ResearchTaskStatus = "queued"
    percent: int = Field(default=0, ge=0, le=100)
    message: str = "任务已进入队列。"
    examined_documents: int = 0
    total_documents: int = 0
    evidence_documents: int = 0


class ResearchCoverage(BaseModel):
    examined_documents: int = 0
    total_documents: int = 0
    evidence_documents: int = 0
    candidate_truncated: bool = False
    knowledge_snapshot: str | None = None
    notes: list[str] = Field(default_factory=list)


class ResearchTaskResponse(BaseModel):
    task_id: str
    request_id: str
    question: str
    session_id: str
    status: ResearchTaskStatus
    mode: Literal["deep"] = "deep"
    quota_cost: int = 3
    reserved_quota_units: int = 3
    progress: ResearchProgress = Field(default_factory=ResearchProgress)
    result_available: bool = False
    quota: QuotaInfo | None = None
    query_classification: dict[str, Any] | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None


class ResearchResult(BaseModel):
    task_id: str
    request_id: str
    question: str
    session_id: str
    answer: str
    status: Literal["completed", "partial", "insufficient_evidence"]
    mode: Literal["deep"] = "deep"
    quota_cost: int = 3
    reserved_quota_units: int = 3
    sources: list[Source] = Field(default_factory=list)
    limitations: Limitations = Field(default_factory=Limitations)
    coverage: ResearchCoverage = Field(default_factory=ResearchCoverage)
    confidence: Literal["low", "medium", "high"] = "low"
    quota: QuotaInfo | None = None
    query_classification: dict[str, Any] | None = None


class FeedbackRequest(BaseModel):
    session_id: str
    request_id: str | None = None
    rating: Literal["satisfied", "unsatisfied"]
    question: str | None = None
    comment: str | None = None
    reason: Literal[
        "wrong_standard",
        "wrong_clause",
        "missing_evidence",
        "quote_too_long",
        "answer_too_vague",
        "format_issue",
        "other",
    ] | None = None


class FeedbackResponse(BaseModel):
    ok: bool = True
    message: str = "feedback recorded"
    feedback_id: str | None = None
    review_lane: Literal["no_action", "product", "kb_review", "manual_review"] | None = None
    status: Literal["open", "in_progress", "kb_review", "resolved", "dismissed", "closed"] | None = None


class FeedbackStatusUpdateRequest(BaseModel):
    status: Literal["open", "in_progress", "kb_review", "resolved", "dismissed", "closed"]
    resolution_note: str | None = Field(default=None, max_length=1000)


class LexiconCandidateRequest(BaseModel):
    target_lexicon_id: str | None = Field(default=None, max_length=120)
    user_expression: str = Field(min_length=2, max_length=120)
    canonical_term: str = Field(min_length=2, max_length=200)
    intent_label: str = Field(min_length=2, max_length=80)
    domain: str = Field(min_length=2, max_length=80)
    aliases: list[str] = Field(default_factory=list, max_length=30)
    positive_expansions: list[str] = Field(default_factory=list, max_length=40)
    negative_terms: list[str] = Field(default_factory=list, max_length=40)
    evidence_required_patterns: list[str] = Field(default_factory=list, max_length=30)
    required_context_terms: list[str] = Field(default_factory=list, max_length=30)
    forbidden_context_terms: list[str] = Field(default_factory=list, max_length=30)
    positive_examples: list[str] = Field(default_factory=list, max_length=20)
    negative_examples: list[str] = Field(default_factory=list, max_length=20)
    match_type: Literal["phrase", "exact"] = "phrase"
    domain_gate_enabled: bool = False
    intent_trigger_enabled: bool = True
    priority: int = Field(default=50, ge=0, le=100)
    risk_level: Literal["low", "medium", "high"] = "medium"
    status: Literal["draft", "pending"] = "draft"
    source_type: Literal["manual", "user_feedback", "query_mining", "kb_schema"] = "manual"
    source_reference: str | None = Field(default=None, max_length=1000)
    review_note: str | None = Field(default=None, max_length=1000)


class LexiconReviewRequest(BaseModel):
    action: Literal["approve", "reject"]
    note: str = Field(min_length=2, max_length=1000)


class LexiconEntryStatusRequest(BaseModel):
    status: Literal["active", "disabled"]
    note: str = Field(min_length=2, max_length=1000)


class LexiconPreviewRequest(BaseModel):
    candidate_id: str | None = Field(default=None, max_length=120)
    query: str = Field(min_length=1, max_length=1000)
    candidate: LexiconCandidateRequest


class StandardItem(BaseModel):
    document_id: str
    title: str
    standard_no: str | None = None
    document_type: str | None = None
    status: str | None = None
    source_type: SourceType = "unavailable"
    text_access: TextAccess = "unavailable"
    validation_status: str | None = None
    can_answer: bool = False
    publish_date: str | None = None
    implementation_date: str | None = None
    ingestion_time: str | None = None
    url: str | None = None
    source_platform: str | None = None


class Pagination(BaseModel):
    page: int = 1
    page_size: int = 20
    total: int = 0


class StandardsResponse(BaseModel):
    items: list[StandardItem] = Field(default_factory=list)
    pagination: Pagination = Field(default_factory=Pagination)
    knowledge_snapshot: KnowledgeSnapshot | None = None


class KnowledgeSearchRequest(BaseModel):
    query: str
    filters: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)


class KnowledgeSearchResponse(BaseModel):
    results: list[dict[str, Any]] = Field(default_factory=list)
    retrieval: dict[str, Any] = Field(default_factory=dict)
    coverage: dict[str, Any] = Field(default_factory=dict)


class EmailCodeRequest(BaseModel):
    email: EmailStr
    invite_code: str = Field(min_length=6, max_length=64)


class RegisterRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=8, max_length=128)
    invite_code: str = Field(min_length=6, max_length=64)
    email_code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class LoginRequest(BaseModel):
    account: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class InvitationCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    max_uses: int = Field(default=1, ge=1, le=100)
    expires_in_days: int | None = Field(default=30, ge=1, le=365)


class DailyLimitUpdateRequest(BaseModel):
    daily_limit: int = Field(ge=1, le=100_000)
    reason: str = Field(min_length=2, max_length=200)


class DailyQuotaAdjustmentRequest(BaseModel):
    extra_requests: int = Field(ge=1, le=100_000)
    reason: str = Field(min_length=2, max_length=200)
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class UserStatusRequest(BaseModel):
    status: Literal["active", "suspended"]
