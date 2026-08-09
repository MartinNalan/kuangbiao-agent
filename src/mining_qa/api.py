from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .account_store import (
    ActiveResearchTaskError,
    AccountStoreError,
    DailyQuotaExceededError,
    DuplicateAccountError,
    EmailCodeCooldownError,
    EmailCodeDailyLimitError,
    InvalidCredentialsError,
    InvalidEmailCodeError,
    InvalidInviteError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from .agent import MiningQAAgent
from .api_keys import ApiKeyRegistry
from .authority_anchor import (
    AuthorityScopeConflict,
    authority_anchor_from_filters,
    classify_authority_anchor,
    merge_authority_scopes,
)
from .auth import (
    Principal,
    get_account_store,
    require_admin_principal,
    require_session_principal,
    resolve_principal,
)
from .config import PROJECT_ROOT, get_settings
from .email_sender import EmailDeliveryError, send_verification_email
from .execution_routing import requires_deep_research
from .fast_path_shadow import (
    get_fast_path_shadow_service,
    shutdown_fast_path_shadow_service,
)
from .domain_gate import DomainGate
from .feedback_log import FeedbackLogger
from .knowledge_client import KnowledgeClient, primary_retrieval_question
from .lexicon_governance import (
    LexiconGovernanceError,
    LexiconRecordNotFoundError,
    LexiconReviewError,
    get_lexicon_governance_store,
)
from .query_understanding import (
    contextualize_follow_up,
    query_plan_from_payload,
    understand_query,
)
from .question_resolution import (
    QuestionResolution,
    QuestionResolver,
    clarification_answer,
)
from .retrieval_planner import RetrievalPlanner
from .retrieval_trace import RetrievalTraceLogger
from .rate_limit import RateLimiter
from .schemas import (
    ApiKeyCreateRequest,
    AskRequest,
    AskResponse,
    DailyLimitUpdateRequest,
    DailyQuotaAdjustmentRequest,
    EmailCodeRequest,
    EvidenceBundleResponse,
    EvidenceRequest,
    FeedbackRequest,
    FeedbackResponse,
    FeedbackStatusUpdateRequest,
    InvitationCreateRequest,
    LexiconCandidateRequest,
    LexiconEntryStatusRequest,
    LexiconPreviewRequest,
    LexiconReviewRequest,
    LoginRequest,
    PasswordChangeRequest,
    QuotaInfo,
    ResearchResult,
    ResearchTaskCreateRequest,
    ResearchTaskResponse,
    RegisterRequest,
    StandardsResponse,
    UserStatusRequest,
)
from .research import research_runner, research_task_response
from .usage_log import UsageLogger
from .usage_stats import UsageStats
from . import __version__


logger = logging.getLogger(__name__)

OPENAPI_TAGS = [
    {"name": "system", "description": "Service health and runtime metadata."},
    {"name": "auth", "description": "Invite-only registration and browser session authentication."},
    {"name": "account", "description": "Current account, API keys, daily quota, and conversation history."},
    {"name": "qa", "description": "Controlled public QA API for mineral-resource standards and policies."},
    {"name": "evidence", "description": "Structured, answer-model-independent evidence generation."},
    {"name": "research", "description": "Persistent deep-research tasks for cross-document review and comparison."},
    {"name": "catalog", "description": "Knowledge-base catalog lookup through the public API boundary."},
    {"name": "feedback", "description": "Answer-quality feedback for retrieval and KB improvement."},
    {"name": "usage", "description": "Account usage, daily quota, and rate-limit status."},
    {"name": "admin", "description": "Invite, account, daily-quota, and answer-feedback administration."},
]

app = FastAPI(
    title="geowiki API",
    version=__version__,
    description=(
        "一款专注地质领域的百科全搜。公网客户端只应使用 "
        "`/api/*` 与 `/health`；私有知识库服务不得暴露到公网。"
    ),
    openapi_tags=OPENAPI_TAGS,
)
app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "web" / "static"), name="static")
usage_logger = UsageLogger()
feedback_logger = FeedbackLogger()
usage_stats = UsageStats()
rate_limiter = RateLimiter()
domain_gate = DomainGate()
IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[\x21-\x7e]{1,128}$")


def idempotency_request_hash(payload) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_IDEMPOTENCY_KEY",
                "message": (
                    "Idempotency-Key must contain 1 to 128 visible ASCII characters "
                    "without whitespace."
                ),
            },
        )
    return value


def idempotency_owner(principal: Principal) -> str:
    if principal.user_id:
        return f"user:{principal.user_id}"
    return f"service:{principal.rate_limit_key}"


def begin_api_idempotency(
    *,
    request: Request,
    store,
    principal: Principal,
    endpoint: str,
    idempotency_key: str | None,
    payload,
) -> tuple[dict[str, object] | None, JSONResponse | None]:
    key = validate_idempotency_key(idempotency_key)
    if key is None:
        return None, None
    owner_id = idempotency_owner(principal)
    request_hash = idempotency_request_hash(payload)
    try:
        record = store.begin_idempotent_request(
            owner_id=owner_id,
            endpoint=endpoint,
            idempotency_key=key,
            request_hash=request_hash,
            ttl_seconds=IDEMPOTENCY_TTL_SECONDS,
        )
    except AccountStoreError as error:
        raise account_error(error) from error
    if record["state"] == "replay":
        return None, JSONResponse(
            status_code=int(record["response_status"]),
            content=record["response_body"],
            headers={"Idempotency-Replayed": "true"},
        )
    claim: dict[str, object] = {
        "store": store,
        "owner_id": owner_id,
        "endpoint": endpoint,
        "idempotency_key": key,
        "request_hash": request_hash,
        "completed": False,
    }
    request.state.idempotency_claim = claim
    return claim, None


def complete_api_idempotency(
    claim: dict[str, object] | None,
    result,
    response_status: int,
) -> None:
    if claim is None:
        return
    store = claim["store"]
    store.complete_idempotent_request(
        owner_id=str(claim["owner_id"]),
        endpoint=str(claim["endpoint"]),
        idempotency_key=str(claim["idempotency_key"]),
        request_hash=str(claim["request_hash"]),
        response_status=response_status,
        response_body=result.model_dump(mode="json"),
        ttl_seconds=IDEMPOTENCY_TTL_SECONDS,
    )
    claim["completed"] = True


def validate_request_authority_scope(question: str, filters, plan=None) -> None:
    effective_plan = plan or understand_query(question)
    question_anchor = classify_authority_anchor(
        question,
        effective_plan.standard_numbers,
        scope_origin=effective_plan.scope_origin,
    )
    filter_anchor = authority_anchor_from_filters(filters.model_dump(mode="json"))
    try:
        merge_authority_scopes(question_anchor, filter_anchor)
    except AuthorityScopeConflict as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "AUTHORITY_SCOPE_CONFLICT",
                "message": str(error),
            },
        ) from error


@app.middleware("http")
async def cleanup_incomplete_idempotency_claim(request: Request, call_next):
    try:
        return await call_next(request)
    finally:
        claim = getattr(request.state, "idempotency_claim", None)
        if claim and not claim.get("completed"):
            try:
                claim["store"].abandon_idempotent_request(
                    owner_id=str(claim["owner_id"]),
                    endpoint=str(claim["endpoint"]),
                    idempotency_key=str(claim["idempotency_key"]),
                    request_hash=str(claim["request_hash"]),
                )
            except Exception:
                logger.exception("Unable to release unfinished idempotency claim")


def record_api_gate_trace(
    *,
    settings,
    request_id: str,
    question: str,
    session_id: str,
    status_value: str,
    domain_decision,
    resolution: QuestionResolution | None,
    trace_id: str | None = None,
) -> str:
    """Persist API-level stops that occur before the Agent is constructed."""

    trace_id = trace_id or "trace_" + uuid4().hex
    RetrievalTraceLogger(
        settings.retrieval_trace_path,
        enabled=settings.retrieval_trace_enabled,
    ).write(
        {
            "trace_id": trace_id,
            "request_id": request_id,
            "session_id": session_id,
            "question": question,
            "status": status_value,
            "gate_decision": {
                "static_domain_gate": {
                    "version": getattr(domain_decision, "version", None),
                    "in_scope": bool(domain_decision.in_scope),
                    "reason": domain_decision.reason,
                    "matched_terms": list(domain_decision.matched_terms),
                },
                "question_resolution": (
                    {
                        "model_used": resolution.model_used,
                        "error": resolution.error,
                        "classification": (
                            resolution.plan.classification.to_payload()
                            if resolution.plan.classification
                            else None
                        ),
                    }
                    if resolution
                    else None
                ),
            },
        }
    )
    return trace_id


def authenticated_principal(
    request: Request,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> Principal:
    return resolve_principal(request, x_api_key=x_api_key, authorization=authorization)


def browser_principal(request: Request) -> Principal:
    return require_session_principal(request)


def admin_principal(request: Request) -> Principal:
    return require_admin_principal(request)


async def enforce_rate_limit(rate_limit_key: str) -> None:
    result = await rate_limiter.check(rate_limit_key, get_settings())
    rate_limiter.raise_if_limited(result)


async def resolve_question(
    settings,
    question: str,
    *,
    mode: str,
    conversation_context: tuple[str, ...] = (),
    inherited_plan=None,
    resolved_slots: dict[str, str] | None = None,
) -> QuestionResolution:
    resolver = QuestionResolver(settings)
    planner = None
    try:
        resolution_call = resolver.resolve(
            question,
            mode=mode,
            conversation_context=conversation_context,
            inherited_plan=inherited_plan,
            resolved_slots=resolved_slots,
        )
        if not settings.parallel_query_analysis_enabled:
            return await resolution_call

        planner = RetrievalPlanner(settings)
        resolution, preliminary = await asyncio.gather(
            resolution_call,
            planner.plan(question, understand_query(question)),
        )
        if (
            resolution.requires_clarification
            or resolution_is_out_of_scope(resolution)
            or not preliminary.used
        ):
            return resolution
        prepared = RetrievalPlanner.rebase_result(
            resolution.canonical_question,
            resolution.plan,
            preliminary,
        )
        return replace(
            resolution,
            plan=prepared.plan,
            prepared_planner_result=prepared,
        )
    finally:
        await resolver.aclose()
        if planner is not None:
            await planner.aclose()


def resolution_is_out_of_scope(resolution: QuestionResolution) -> bool:
    classification = resolution.plan.classification
    return bool(classification and classification.primary_intent == "out_of_scope")


def semantic_out_of_scope_response(
    resolution: QuestionResolution,
    *,
    session_id: str,
    request_id: str,
    mode: str,
    quota: dict[str, object] | None = None,
) -> AskResponse:
    quota_info = None
    if quota is not None:
        snapshot = dict(quota)
        snapshot["consumed"] = False
        snapshot["consumed_units"] = 0
        quota_info = QuotaInfo(**snapshot)
    return AskResponse(
        answer="本服务仅回答矿产资源、地质勘查、矿山设计、自然资源管理及相关标准政策问题，无法处理该问题。",
        session_id=session_id,
        request_id=request_id,
        status="out_of_scope",
        confidence="low",
        quota=quota_info,
        mode="deep" if mode == "deep" else "basic",
        quota_cost=0,
        query_classification=(
            resolution.plan.classification.to_payload()
            if resolution.plan.classification
            else None
        ),
        limitations={
            "has_clause_level_evidence": False,
            "notes": ["问题理解阶段判定为领域外，未执行知识库检索、联网补充或补库任务。"],
        },
    )


def clarification_response(
    resolution: QuestionResolution,
    *,
    session_id: str,
    request_id: str,
    mode: str,
    quota: dict[str, object] | None = None,
) -> AskResponse:
    clarification = resolution.clarification
    if clarification is None:
        raise ValueError("clarification response requires clarification data")
    quota_info = None
    if quota is not None:
        snapshot = dict(quota)
        snapshot["consumed"] = False
        snapshot["consumed_units"] = 0
        quota_info = QuotaInfo(**snapshot)
    return AskResponse(
        answer=clarification_answer(clarification),
        session_id=session_id,
        request_id=request_id,
        status="clarification_required",
        confidence="medium",
        quota=quota_info,
        mode="deep" if mode == "deep" else "basic",
        quota_cost=0,
        clarification=clarification,
        query_classification=(
            resolution.plan.classification.to_payload()
            if resolution.plan.classification
            else None
        ),
        limitations={
            "has_clause_level_evidence": False,
            "notes": ["问题尚未确认，本次未执行知识库检索，也未使用问答次数。"],
        },
    )


def clarification_owner(principal: Principal) -> str:
    return principal.user_id or principal.rate_limit_key


def persist_clarification(
    store,
    principal: Principal,
    resolution: QuestionResolution,
    *,
    conversation_id: str | None,
    parent_request_id: str,
    mode: str,
    original_question: str,
) -> QuestionResolution:
    clarification = resolution.clarification
    if clarification is None:
        return resolution
    clarification_id = "clarify_" + uuid4().hex
    persisted = clarification.model_copy(
        update={
            "clarification_id": clarification_id,
            "parent_request_id": parent_request_id,
            "resolved_slots": (
                resolution.plan.classification.resolved_slots
                if resolution.plan.classification
                else clarification.resolved_slots
            ),
        }
    )
    store.create_clarification_state(
        clarification_id=clarification_id,
        owner_id=clarification_owner(principal),
        user_id=principal.user_id,
        conversation_id=conversation_id,
        parent_request_id=parent_request_id,
        mode=mode,
        original_question=original_question,
        canonical_question=resolution.canonical_question,
        query_plan=resolution.plan.to_payload(),
        pending_slot=persisted.pending_slot,
        resolved_slots=persisted.resolved_slots,
        options=[item.model_dump(mode="json") for item in persisted.options],
    )
    return replace(resolution, clarification=persisted)


def clarification_selection(
    store,
    principal: Principal,
    clarification_id: str,
    option_id: str,
    *,
    expected_mode: str,
) -> tuple[dict[str, object], dict[str, object]]:
    owner_id = clarification_owner(principal)
    state = store.get_clarification_state(owner_id, clarification_id)
    if state.get("mode") != expected_mode:
        raise PermissionDeniedError("clarification mode mismatch")
    return store.select_clarification_option(owner_id, clarification_id, option_id)


def reserve_and_create_research_task(
    store,
    settings,
    principal: Principal,
    *,
    request_id: str,
    conversation_id: str,
    channel: str,
    question: str,
    retrieval_question: str,
    filters: dict[str, object],
    query_plan: dict[str, object],
    source_request_id: str | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Atomically account for quota around persistent task creation."""
    if not principal.user_id:
        raise PermissionDeniedError("account required")
    reserved_units = store.research_upgrade_quota_cost(
        principal.user_id,
        source_request_id,
        conversation_id,
        question,
    )
    quota = store.reserve_qa_quota(
        principal.user_id,
        request_id,
        channel,
        principal.credential_id if principal.auth_type == "api_key" else None,
        conversation_id,
        len(question),
        settings.quota_timezone,
        quota_units=reserved_units,
        request_mode="deep",
        parent_request_id=source_request_id,
    )
    try:
        task = store.create_research_task(
            task_id="research_" + uuid4().hex,
            request_id=request_id,
            user_id=principal.user_id,
            api_key_id=principal.credential_id if principal.auth_type == "api_key" else None,
            conversation_id=conversation_id,
            channel=channel,
            question=question,
            retrieval_question=retrieval_question,
            filters=filters,
            reserved_quota_units=reserved_units,
            query_plan=query_plan,
        )
    except Exception:
        store.fail_qa_quota(request_id, settings.quota_timezone)
        raise
    return task, quota


@app.on_event("startup")
async def recover_research_queue() -> None:
    settings = get_settings()
    try:
        get_lexicon_governance_store(settings).publish_runtime()
    except OSError:
        logger.exception("Unable to publish governed domain lexicon during startup")
    for task_id in get_account_store(settings).recover_research_tasks():
        research_runner.schedule(task_id)


@app.on_event("shutdown")
async def shutdown_shadow_tasks() -> None:
    await shutdown_fast_path_shadow_service()


def set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="lax",
        path="/",
    )


def account_error(error: Exception) -> HTTPException:
    if isinstance(error, DuplicateAccountError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ACCOUNT_EXISTS", "message": "该邮箱已注册。"},
        )
    if isinstance(error, InvalidInviteError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_INVITE", "message": "邀请码无效、已用完或已过期。"},
        )
    if isinstance(error, InvalidCredentialsError):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_CREDENTIALS", "message": "账号或密码不正确。"},
        )
    if isinstance(error, InvalidEmailCodeError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_EMAIL_CODE", "message": "邮箱验证码错误或已过期。"},
        )
    if isinstance(error, EmailCodeCooldownError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "EMAIL_CODE_COOLDOWN",
                "message": f"验证码发送过于频繁，请在 {error.retry_after_seconds} 秒后重试。",
                "retry_after_seconds": error.retry_after_seconds,
            },
            headers={"Retry-After": str(error.retry_after_seconds)},
        )
    if isinstance(error, EmailCodeDailyLimitError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "EMAIL_CODE_DAILY_LIMIT", "message": "该邮箱今天发送验证码的次数已达上限。"},
        )
    if isinstance(error, DailyQuotaExceededError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "DAILY_QUOTA_EXCEEDED",
                "message": "今日问答次数已用完，请明日再试或联系管理员调整。",
                "quota": error.quota,
            },
        )
    if isinstance(error, ActiveResearchTaskError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ACTIVE_RESEARCH_TASK_EXISTS",
                "message": "当前已有一个深度研究任务在排队或运行，请等待其完成后再创建新任务。",
                "task_id": error.task_id,
            },
        )
    if isinstance(error, IdempotencyConflictError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "IDEMPOTENCY_KEY_REUSED",
                "message": "该 Idempotency-Key 已用于不同的请求内容，请使用新键。",
            },
        )
    if isinstance(error, IdempotencyInProgressError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "IDEMPOTENCY_REQUEST_IN_PROGRESS",
                "message": "相同幂等请求仍在处理中，请稍后使用同一键重试。",
            },
            headers={"Retry-After": "2"},
        )
    if isinstance(error, ResourceNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NOT_FOUND", "message": "请求的记录不存在。"},
        )
    if isinstance(error, PermissionDeniedError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "FORBIDDEN", "message": "无权访问该记录。"},
        )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"code": "ACCOUNT_ERROR", "message": "账号操作失败。"},
    )


def lexicon_error(error: Exception) -> HTTPException:
    if isinstance(error, LexiconRecordNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "LEXICON_NOT_FOUND", "message": "词典记录不存在。"},
        )
    if isinstance(error, LexiconReviewError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "LEXICON_REVIEW_ERROR", "message": str(error)},
        )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"code": "LEXICON_ERROR", "message": "领域词典操作失败。"},
    )


def spa_index() -> FileResponse:
    return FileResponse(PROJECT_ROOT / "web" / "index.html")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return spa_index()


@app.get("/login", include_in_schema=False)
@app.get("/register", include_in_schema=False)
@app.get("/developer", include_in_schema=False)
@app.get("/usage", include_in_schema=False)
@app.get("/standards", include_in_schema=False)
@app.get("/admin", include_in_schema=False)
@app.get("/admin/lexicon", include_in_schema=False)
async def spa_page() -> FileResponse:
    return spa_index()


@app.get(
    "/health",
    tags=["system"],
    summary="Check service health",
    description="Returns runtime configuration flags without exposing secrets or knowledge-base content.",
)
async def health() -> dict[str, object]:
    settings = get_settings()
    store = get_account_store(settings)
    lexicon_summary = get_lexicon_governance_store(settings).summary()
    registry_path = Path(settings.api_key_registry_path) if settings.api_key_registry_path else None
    return {
        "ok": True,
        "version": app.version,
        "model": settings.openai_model,
        "knowledge_base_enabled": bool(settings.knowledge_base_url),
        "auth_required": settings.auth_required,
        "registration_enabled": settings.registration_enabled,
        "registered_users": store.user_count(),
        "legacy_api_auth_enabled": bool(settings.allowed_api_keys),
        "api_key_registry_enabled": ApiKeyRegistry(registry_path).exists(),
        "rate_limit_enabled": settings.rate_limit_enabled,
        "rate_limit_per_minute": settings.rate_limit_per_minute,
        "rate_limit_backend": rate_limiter.last_backend,
        "quota_mode": "daily_account_quota_units",
        "daily_quota_default": settings.daily_quota_default,
        "quota_timezone": settings.quota_timezone,
        "email_verification_ready": settings.email_verification_ready,
        "qa_modes": {"basic": 1, "deep": 3},
        "research_max_documents": settings.research_max_documents,
        "research_global_concurrency": settings.research_global_concurrency,
        "fast_path_shadow": get_fast_path_shadow_service(settings).health(),
        "domain_lexicon": lexicon_summary,
    }


@app.post("/api/auth/email-code", tags=["auth"], summary="Send a registration email code")
async def send_email_code(payload: EmailCodeRequest, request: Request) -> dict[str, object]:
    settings = get_settings()
    if not settings.registration_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "REGISTRATION_DISABLED", "message": "当前未开放注册。"},
        )
    if not settings.email_verification_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "EMAIL_NOT_CONFIGURED", "message": "邮箱验证服务尚未配置完成。"},
        )

    client_host = request.client.host if request.client else "unknown"
    email = str(payload.email).casefold()
    await enforce_rate_limit(f"email-code:{client_host}:{email}")
    store = get_account_store(settings)
    code = f"{secrets.randbelow(1_000_000):06d}"
    verification_id: str | None = None
    try:
        store.validate_invitation(payload.invite_code)
        verification_id = store.create_email_verification(
            email,
            code,
            settings.email_verification_secret,
            settings.email_code_ttl_minutes,
            settings.email_code_cooldown_seconds,
            settings.email_code_daily_limit,
            client_host,
        )
        await send_verification_email(settings, email, code)
    except EmailDeliveryError as error:
        if verification_id:
            store.cancel_email_verification(verification_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "EMAIL_DELIVERY_FAILED", "message": "验证码邮件发送失败，请稍后重试。"},
        ) from error
    except AccountStoreError as error:
        raise account_error(error) from error

    result: dict[str, object] = {
        "ok": True,
        "message": "验证码已发送，请检查邮箱。",
        "expires_in_seconds": settings.email_code_ttl_minutes * 60,
        "cooldown_seconds": settings.email_code_cooldown_seconds,
    }
    if settings.email_debug:
        result["debug_code"] = code
    return result


@app.post("/api/auth/register", tags=["auth"], summary="Register with an invitation code")
async def register(payload: RegisterRequest, request: Request, response: Response) -> dict[str, object]:
    settings = get_settings()
    if not settings.registration_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "REGISTRATION_DISABLED", "message": "当前未开放注册。"},
        )
    if not settings.email_verification_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "EMAIL_NOT_CONFIGURED", "message": "邮箱验证服务尚未配置完成。"},
        )
    await enforce_rate_limit(f"auth:{request.client.host if request.client else 'unknown'}")
    store = get_account_store(settings)
    try:
        user = store.register_user(
            str(payload.email),
            payload.password,
            payload.display_name,
            payload.invite_code,
            payload.email_code,
            settings.daily_quota_default,
            settings.email_verification_secret,
        )
        _, token = store.create_session(user["user_id"], settings.session_ttl_hours)
    except AccountStoreError as error:
        raise account_error(error) from error
    set_session_cookie(response, token)
    return {"ok": True, "user": user}


@app.post("/api/auth/login", tags=["auth"], summary="Log in and create a browser session")
async def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, object]:
    settings = get_settings()
    await enforce_rate_limit(f"auth:{request.client.host if request.client else 'unknown'}")
    store = get_account_store(settings)
    try:
        user = store.authenticate_user(payload.account, payload.password)
        _, token = store.create_session(user["user_id"], settings.session_ttl_hours)
    except AccountStoreError as error:
        raise account_error(error) from error
    set_session_cookie(response, token)
    return {"ok": True, "user": user}


@app.post("/api/auth/logout", tags=["auth"], summary="Revoke the current browser session")
async def logout(request: Request, response: Response) -> dict[str, bool]:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        get_account_store(settings).revoke_session(token)
    response.delete_cookie(settings.session_cookie_name, path="/")
    return {"ok": True}


@app.get("/api/auth/me", tags=["auth"], summary="Get the current browser user")
async def me(request: Request) -> dict[str, object]:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        return {
            "authenticated": False,
            "user": None,
            "registration_enabled": settings.registration_enabled,
        }
    user = get_account_store(settings).authenticate_session(token)
    if not user:
        return {
            "authenticated": False,
            "user": None,
            "registration_enabled": settings.registration_enabled,
        }
    return {
        "authenticated": True,
        "user": get_account_store(settings).get_user(user["user_id"]),
        "registration_enabled": settings.registration_enabled,
    }


@app.post("/api/account/password", tags=["account"], summary="Change the current password")
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(browser_principal)],
) -> dict[str, bool]:
    settings = get_settings()
    store = get_account_store(settings)
    try:
        store.change_password(principal.user_id or "", payload.current_password, payload.new_password)
        _, token = store.create_session(principal.user_id or "", settings.session_ttl_hours)
    except AccountStoreError as error:
        raise account_error(error) from error
    set_session_cookie(response, token)
    return {"ok": True}


@app.get("/api/account/summary", tags=["account", "usage"], summary="Get daily quota and usage")
async def account_summary(principal: Annotated[Principal, Depends(browser_principal)]) -> dict[str, object]:
    settings = get_settings()
    summary = get_account_store(settings).account_summary(principal.user_id or "", settings.quota_timezone)
    return {
        **summary,
        "timezone": settings.quota_timezone,
    }


@app.get("/api/account/api-keys", tags=["account"], summary="List current user's API keys")
async def list_api_keys(principal: Annotated[Principal, Depends(browser_principal)]) -> dict[str, object]:
    return {"items": get_account_store().list_api_keys(principal.user_id or "")}


@app.post("/api/account/api-keys", tags=["account"], summary="Create an API key")
async def create_api_key(
    payload: ApiKeyCreateRequest,
    principal: Annotated[Principal, Depends(browser_principal)],
) -> dict[str, object]:
    store = get_account_store()
    record, plain_key = store.create_api_key(principal.user_id or "", payload.name)
    return {"item": record, "api_key": plain_key, "message": "API Key 只显示这一次，请立即妥善保存。"}


@app.delete("/api/account/api-keys/{api_key_id}", tags=["account"], summary="Revoke an API key")
async def revoke_api_key(
    api_key_id: str,
    principal: Annotated[Principal, Depends(browser_principal)],
) -> dict[str, bool]:
    try:
        get_account_store().revoke_api_key(principal.user_id or "", api_key_id)
    except AccountStoreError as error:
        raise account_error(error) from error
    return {"ok": True}


@app.get("/api/conversations", tags=["account"], summary="List browser conversation history")
async def conversations(principal: Annotated[Principal, Depends(browser_principal)]) -> dict[str, object]:
    return {"items": get_account_store().list_conversations(principal.user_id or "")}


@app.get("/api/conversations/{conversation_id}", tags=["account"], summary="Get one conversation")
async def conversation_detail(
    conversation_id: str,
    principal: Annotated[Principal, Depends(browser_principal)],
) -> dict[str, object]:
    try:
        return get_account_store().get_conversation(principal.user_id or "", conversation_id)
    except AccountStoreError as error:
        raise account_error(error) from error


@app.delete("/api/conversations/{conversation_id}", tags=["account"], summary="Delete one conversation")
async def delete_conversation(
    conversation_id: str,
    principal: Annotated[Principal, Depends(browser_principal)],
) -> dict[str, bool]:
    try:
        get_account_store().delete_conversation(principal.user_id or "", conversation_id)
    except AccountStoreError as error:
        raise account_error(error) from error
    return {"ok": True}


@app.post(
    "/api/ask",
    response_model=AskResponse | ResearchTaskResponse,
    tags=["qa"],
    summary="Ask a domain-scoped question",
    description=(
        "Answers mineral-resource standards, technical specification, and related policy questions. "
        "Browser sessions are automatically routed to either a direct answer or an asynchronous "
        "research task; API-key calls retain the synchronous answer contract. "
        "Answered and in-scope evidence-gap requests consume daily quota; clarification, out-of-scope, "
        "and system-error results do not."
    ),
)
async def ask(
    payload: AskRequest,
    http_request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> AskResponse | ResearchTaskResponse:
    settings = get_settings()
    store = get_account_store(settings)
    started = perf_counter()
    request_id = "req_" + uuid4().hex
    payload._request_id = request_id
    channel = "web" if principal.auth_type == "session" else "api"
    conversation_id: str | None = None
    quota_reserved = False
    unreserved_quota: dict[str, object] | None = None
    resolution: QuestionResolution | None = None
    conversation_context: tuple[str, ...] = ()
    inherited_plan = None
    resolved_slots: dict[str, str] = {}
    clarification_parent_request_id = request_id
    root_question = payload.question

    await enforce_rate_limit(principal.rate_limit_key)
    if payload.clarification_id and payload.option_id:
        try:
            state, option = clarification_selection(
                store,
                principal,
                payload.clarification_id,
                payload.option_id,
                expected_mode="basic",
            )
        except AccountStoreError as error:
            raise account_error(error) from error
        inherited_plan = query_plan_from_payload(
            str(state.get("canonical_question") or state.get("original_question") or ""),
            state.get("query_plan") if isinstance(state.get("query_plan"), dict) else None,
        )
        resolved_slots = {
            str(key): str(value)
            for key, value in (state.get("resolved_slots") or {}).items()
            if str(key).strip() and str(value).strip()
        }
        resolved_slots.update(
            {
                str(key): str(value)
                for key, value in (option.get("slot_updates") or {}).items()
                if str(key).strip() and str(value).strip()
            }
        )
        payload.question = str(option.get("question") or payload.question).strip()
        payload.session_id = str(state.get("conversation_id") or payload.session_id or "") or None
        clarification_parent_request_id = str(state.get("parent_request_id") or request_id)
        root_question = str(state.get("original_question") or payload.question)

    retrieval_question = payload.question
    if principal.user_id:
        try:
            conversation_id = store.ensure_conversation(principal.user_id, payload.session_id, payload.question)
            payload.session_id = conversation_id
            conversation_context = tuple(
                store.recent_user_questions(principal.user_id, conversation_id, limit=4)
            )
            previous_question = store.latest_user_question(principal.user_id, conversation_id)
            retrieval_question = contextualize_follow_up(payload.question, previous_question)
        except AccountStoreError as error:
            raise account_error(error) from error
    payload._retrieval_question = retrieval_question

    domain_decision = domain_gate.check(payload.retrieval_question)
    if domain_decision.in_scope:
        resolution = await resolve_question(
            settings,
            payload.retrieval_question,
            mode="basic",
            conversation_context=conversation_context,
            inherited_plan=inherited_plan,
            resolved_slots=resolved_slots,
        )
        validate_request_authority_scope(
            payload.retrieval_question,
            payload.filters,
            resolution.plan,
        )
        if resolution_is_out_of_scope(resolution):
            quota_snapshot = None
            if principal.user_id and principal.quota_managed:
                quota_snapshot = store.quota_snapshot(
                    principal.user_id,
                    settings.quota_timezone,
                )
            result = semantic_out_of_scope_response(
                resolution,
                session_id=conversation_id or payload.session_id or str(uuid4()),
                request_id=request_id,
                mode="basic",
                quota=quota_snapshot,
            )
            result.trace_id = record_api_gate_trace(
                settings=settings,
                request_id=request_id,
                question=payload.retrieval_question,
                session_id=result.session_id,
                status_value=result.status,
                domain_decision=domain_decision,
                resolution=resolution,
            )
            usage_logger.write(
                {
                    "user_id": principal.user_id,
                    "credential_id": principal.credential_id,
                    "auth_type": principal.auth_type,
                    "endpoint": "/api/ask",
                    "method": "POST",
                    "client_host": http_request.client.host if http_request.client else None,
                    "request_id": request_id,
                    "trace_id": result.trace_id,
                    "question_chars": len(payload.question),
                    "status": result.status,
                    "quota_consumed": False,
                    "quota_consumed_units": 0,
                    "quota_remaining": result.quota.remaining if result.quota else None,
                    "question_resolution_used": resolution.model_used,
                    "question_resolution_error": resolution.error,
                    "query_classification": result.query_classification,
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                }
            )
            return result
        if resolution.requires_clarification:
            resolution = persist_clarification(
                store,
                principal,
                resolution,
                conversation_id=conversation_id,
                parent_request_id=clarification_parent_request_id,
                mode="basic",
                original_question=root_question,
            )
            quota_snapshot = None
            if principal.user_id and principal.quota_managed:
                quota_snapshot = store.quota_snapshot(
                    principal.user_id,
                    settings.quota_timezone,
                )
            result = clarification_response(
                resolution,
                session_id=conversation_id or payload.session_id or str(uuid4()),
                request_id=request_id,
                mode="basic",
                quota=quota_snapshot,
            )
            result.trace_id = record_api_gate_trace(
                settings=settings,
                request_id=request_id,
                question=payload.retrieval_question,
                session_id=result.session_id,
                status_value=result.status,
                domain_decision=domain_decision,
                resolution=resolution,
            )
            if principal.user_id and conversation_id:
                try:
                    store.save_exchange(
                        principal.user_id,
                        conversation_id,
                        request_id,
                        payload.question,
                        result.answer,
                        {
                            "status": result.status,
                            "mode": "basic",
                            "clarification": result.clarification.model_dump(mode="json")
                            if result.clarification
                            else None,
                            "retrieval_question": payload.retrieval_question,
                            "question_resolution": {
                                "model_used": resolution.model_used,
                                "canonical_question": resolution.canonical_question,
                                "error": resolution.error,
                            },
                            "query_classification": result.query_classification,
                            "quota": result.quota.model_dump(mode="json") if result.quota else None,
                        },
                    )
                except AccountStoreError:
                    logger.exception("Unable to persist clarification for %s", conversation_id)
            usage_logger.write(
                {
                    "user_id": principal.user_id,
                    "credential_id": principal.credential_id,
                    "auth_type": principal.auth_type,
                    "endpoint": "/api/ask",
                    "method": "POST",
                    "client_host": http_request.client.host if http_request.client else None,
                    "request_id": request_id,
                    "trace_id": result.trace_id,
                    "question_chars": len(payload.question),
                    "status": result.status,
                    "quota_consumed": False,
                    "quota_consumed_units": 0,
                    "quota_remaining": result.quota.remaining if result.quota else None,
                    "question_resolution_used": resolution.model_used,
                    "question_resolution_error": resolution.error,
                    "query_classification": result.query_classification,
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                }
            )
            return result
        payload._retrieval_question = primary_retrieval_question(
            payload.retrieval_question,
            resolution.canonical_question,
            resolution.plan,
        )
        payload._query_plan = resolution.plan
        payload._prepared_planner_result = resolution.prepared_planner_result

        if (
            principal.auth_type == "session"
            and principal.user_id
            and principal.quota_managed
            and conversation_id
            and requires_deep_research(resolution.plan, payload.retrieval_question)
        ):
            try:
                task, quota = reserve_and_create_research_task(
                    store,
                    settings,
                    principal,
                    request_id=request_id,
                    conversation_id=conversation_id,
                    channel=channel,
                    question=payload.question,
                    retrieval_question=payload.retrieval_question,
                    filters=payload.filters.model_dump(exclude_none=True),
                    query_plan=resolution.plan.to_payload(),
                )
            except AccountStoreError as error:
                raise account_error(error) from error
            research_runner.schedule(str(task["task_id"]))
            response.status_code = status.HTTP_202_ACCEPTED
            result = research_task_response(task, quota)
            usage_logger.write(
                {
                    "user_id": principal.user_id,
                    "credential_id": principal.credential_id,
                    "auth_type": principal.auth_type,
                    "endpoint": "/api/ask",
                    "method": "POST",
                    "client_host": http_request.client.host if http_request.client else None,
                    "request_id": request_id,
                    "task_id": task["task_id"],
                    "question_chars": len(payload.question),
                    "status": "queued",
                    "automatic_research_routing": True,
                    "quota_reserved_units": int(task["reserved_quota_units"]),
                    "quota_remaining": quota["remaining"],
                    "question_resolution_used": resolution.model_used,
                    "question_resolution_error": resolution.error,
                    "query_classification": (
                        resolution.plan.classification.to_payload()
                        if resolution.plan.classification
                        else None
                    ),
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                }
            )
            return result

    if resolution is None:
        validate_request_authority_scope(
            payload.retrieval_question,
            payload.filters,
        )

    if principal.user_id and principal.quota_managed:
        try:
            if domain_decision.in_scope:
                store.reserve_qa_quota(
                    principal.user_id,
                    request_id,
                    channel,
                    principal.credential_id if principal.auth_type == "api_key" else None,
                    conversation_id,
                    len(payload.question),
                    settings.quota_timezone,
                    quota_units=1,
                    request_mode="basic",
                )
                quota_reserved = True
            else:
                unreserved_quota = store.quota_snapshot(
                    principal.user_id,
                    settings.quota_timezone,
                )
                unreserved_quota["consumed"] = False
                unreserved_quota["consumed_units"] = 0
        except AccountStoreError as error:
            raise account_error(error) from error

    agent = MiningQAAgent(settings)
    try:
        result = await agent.ask(payload)
        result.request_id = request_id
        result.mode = "basic"
        result.quota_cost = (
            0
            if result.status in {"out_of_scope", "clarification_required"}
            else 1
        )
        if result.query_classification is None and resolution and resolution.plan.classification:
            result.query_classification = resolution.plan.classification.to_payload()
        if quota_reserved:
            settlement = store.settle_qa_quota(
                request_id,
                result.status,
                len(result.answer),
                settings.quota_timezone,
            )
            result.quota = QuotaInfo(**settlement)
        elif unreserved_quota is not None:
            result.quota = QuotaInfo(**unreserved_quota)
    except Exception:
        if quota_reserved:
            store.fail_qa_quota(request_id, settings.quota_timezone)
        raise
    finally:
        close_agent = getattr(agent, "aclose", None)
        if close_agent is not None:
            await close_agent()

    if principal.user_id and conversation_id:
        try:
            store.save_exchange(
                principal.user_id,
                conversation_id,
                request_id,
                payload.question,
                result.answer,
                {
                    "status": result.status,
                    "confidence": result.confidence,
                    "sources": [source.model_dump(mode="json") for source in result.sources],
                    "retrieval": result.retrieval.model_dump(mode="json"),
                    "limitations": result.limitations.model_dump(mode="json"),
                    "quota": result.quota.model_dump(mode="json") if result.quota else None,
                    "retrieval_question": payload.retrieval_question
                    if payload.retrieval_question != payload.question
                    else None,
                    "question_resolution": {
                        "model_used": resolution.model_used,
                        "canonical_question": resolution.canonical_question,
                        "error": resolution.error,
                    }
                    if resolution
                    else None,
                    "query_classification": result.query_classification,
                    "mode": "basic",
                    "mode_recommendation": result.mode_recommendation,
                },
            )
        except AccountStoreError:
            logger.exception("Unable to persist conversation %s", conversation_id)

    usage_logger.write(
        {
            "user_id": principal.user_id,
            "credential_id": principal.credential_id,
            "auth_type": principal.auth_type,
            "endpoint": "/api/ask",
            "method": "POST",
            "client_host": http_request.client.host if http_request.client else None,
            "request_id": request_id,
            "trace_id": result.trace_id,
            "question_chars": len(payload.question),
            "status": result.status,
            "confidence": result.confidence,
            "has_clause_level_evidence": result.limitations.has_clause_level_evidence,
            "source_count": len(result.sources),
            "web_hits": result.retrieval.web_hits,
            "knowledge_gap_task_id": result.knowledge_gap_task.task_id if result.knowledge_gap_task else None,
            "quota_consumed": result.quota.consumed if result.quota else False,
            "quota_consumed_units": result.quota.consumed_units if result.quota else 0,
            "quota_remaining": result.quota.remaining if result.quota else None,
            "question_resolution_used": resolution.model_used if resolution else False,
            "question_resolution_error": resolution.error if resolution else None,
            "query_classification": result.query_classification,
            "reason_codes": list(result.reason_codes),
            "knowledge_snapshot": (
                result.knowledge_snapshot.model_dump(mode="json")
                if result.knowledge_snapshot
                else None
            ),
            "duration_ms": round((perf_counter() - started) * 1000, 2),
        }
    )
    # The public answer is complete before this call. submit() only captures a
    # bounded, de-identified evidence locator set and schedules at most one
    # background comparison; it never awaits retrieval on the response path.
    get_fast_path_shadow_service(settings).submit(
        payload.retrieval_question,
        result,
        payload.filters,
    )
    return result


@app.post(
    "/api/evidence",
    response_model=EvidenceBundleResponse,
    tags=["evidence"],
    summary="Generate a governed structured evidence bundle",
    description=(
        "Runs the same question understanding, hybrid retrieval, evidence reranking, and "
        "sufficiency checks used by `/api/ask`, but does not call the final answer model. "
        "The returned quotations, locators, source status, and missing-evidence fields are "
        "intended for downstream agents that perform their own language synthesis."
    ),
)
async def generate_evidence_bundle(
    payload: EvidenceRequest,
    http_request: Request,
    principal: Annotated[Principal, Depends(authenticated_principal)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> EvidenceBundleResponse | JSONResponse:
    settings = get_settings()
    store = get_account_store(settings)
    idempotency_claim, idempotency_replay = begin_api_idempotency(
        request=http_request,
        store=store,
        principal=principal,
        endpoint="/api/evidence",
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if idempotency_replay is not None:
        return idempotency_replay
    started = perf_counter()
    request_id = "req_" + uuid4().hex
    quota_reserved = False
    resolution: QuestionResolution | None = None
    retrieval_question = payload.question.strip()

    await enforce_rate_limit(principal.rate_limit_key)
    if not retrieval_question:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "QUESTION_REQUIRED", "message": "question is required"},
        )

    domain_decision = domain_gate.check(retrieval_question)
    if domain_decision.in_scope:
        resolution = await resolve_question(
            settings,
            retrieval_question,
            mode="basic",
        )
        validate_request_authority_scope(
            retrieval_question,
            payload.filters,
            resolution.plan,
        )
        if resolution_is_out_of_scope(resolution):
            quota = None
            if principal.user_id and principal.quota_managed:
                snapshot = store.quota_snapshot(
                    principal.user_id,
                    settings.quota_timezone,
                )
                snapshot.update({"consumed": False, "consumed_units": 0})
                quota = QuotaInfo(**snapshot)
            gate_trace_id = "trace_" + uuid4().hex
            result = EvidenceBundleResponse(
                request_id=request_id,
                trace_id=gate_trace_id,
                session_id=payload.session_id or str(uuid4()),
                question=payload.question,
                retrieval_question=retrieval_question,
                status="out_of_scope",
                answerable=False,
                limitations={
                    "has_clause_level_evidence": False,
                    "notes": ["问题理解阶段判定为领域外，未执行知识库检索。"],
                },
                confidence="low",
                query_classification=(
                    resolution.plan.classification.to_payload()
                    if resolution.plan.classification
                    else None
                ),
                quota=quota,
                quota_cost=0,
            )
            result.trace_id = record_api_gate_trace(
                settings=settings,
                request_id=request_id,
                question=retrieval_question,
                session_id=result.session_id,
                status_value=result.status,
                domain_decision=domain_decision,
                resolution=resolution,
                trace_id=gate_trace_id,
            )
            complete_api_idempotency(idempotency_claim, result, status.HTTP_200_OK)
            usage_logger.write(
                {
                    "user_id": principal.user_id,
                    "credential_id": principal.credential_id,
                    "auth_type": principal.auth_type,
                    "endpoint": "/api/evidence",
                    "method": "POST",
                    "client_host": http_request.client.host
                    if http_request.client
                    else None,
                    "request_id": request_id,
                    "trace_id": result.trace_id,
                    "question_chars": len(payload.question),
                    "status": result.status,
                    "quota_consumed": False,
                    "quota_consumed_units": 0,
                    "question_resolution_used": resolution.model_used,
                    "question_resolution_error": resolution.error,
                    "query_classification": result.query_classification,
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                }
            )
            return result
        if resolution.requires_clarification:
            clarification_result = clarification_response(
                resolution,
                session_id=payload.session_id or str(uuid4()),
                request_id=request_id,
                mode="basic",
                quota=(
                    store.quota_snapshot(principal.user_id, settings.quota_timezone)
                    if principal.user_id and principal.quota_managed
                    else None
                ),
            )
            gate_trace_id = "trace_" + uuid4().hex
            result = MiningQAAgent._evidence_bundle_from_response(
                clarification_result,
                request_id=request_id,
                trace_id=gate_trace_id,
                original_question=payload.question,
                retrieval_question=retrieval_question,
            )
            result.request_id = request_id
            result.quota_cost = 0
            result.trace_id = record_api_gate_trace(
                settings=settings,
                request_id=request_id,
                question=retrieval_question,
                session_id=result.session_id,
                status_value=result.status,
                domain_decision=domain_decision,
                resolution=resolution,
                trace_id=gate_trace_id,
            )
            complete_api_idempotency(idempotency_claim, result, status.HTTP_200_OK)
            usage_logger.write(
                {
                    "user_id": principal.user_id,
                    "credential_id": principal.credential_id,
                    "auth_type": principal.auth_type,
                    "endpoint": "/api/evidence",
                    "method": "POST",
                    "client_host": http_request.client.host
                    if http_request.client
                    else None,
                    "request_id": request_id,
                    "trace_id": result.trace_id,
                    "question_chars": len(payload.question),
                    "status": result.status,
                    "quota_consumed": False,
                    "quota_consumed_units": 0,
                    "question_resolution_used": resolution.model_used,
                    "question_resolution_error": resolution.error,
                    "query_classification": result.query_classification,
                    "duration_ms": round((perf_counter() - started) * 1000, 2),
                }
            )
            return result

    if resolution is None:
        validate_request_authority_scope(
            retrieval_question,
            payload.filters,
        )

    agent_request = AskRequest(
        question=payload.question,
        session_id=payload.session_id,
        filters=payload.filters,
    )
    agent_request._request_id = request_id
    if resolution is not None:
        agent_request._retrieval_question = primary_retrieval_question(
            retrieval_question,
            resolution.canonical_question,
            resolution.plan,
        )
        agent_request._query_plan = resolution.plan
        agent_request._prepared_planner_result = resolution.prepared_planner_result

    if principal.user_id and principal.quota_managed and domain_decision.in_scope:
        try:
            store.reserve_qa_quota(
                principal.user_id,
                request_id,
                "web" if principal.auth_type == "session" else "api",
                principal.credential_id if principal.auth_type == "api_key" else None,
                None,
                len(payload.question),
                settings.quota_timezone,
                quota_units=1,
                request_mode="basic",
            )
            quota_reserved = True
        except AccountStoreError as error:
            raise account_error(error) from error

    agent = MiningQAAgent(settings)
    try:
        result = await agent.generate_evidence(agent_request)
        result.request_id = request_id
        if result.query_classification is None and resolution and resolution.plan.classification:
            result.query_classification = resolution.plan.classification.to_payload()
        if quota_reserved:
            settlement_status = {
                "ready": "answered",
                "insufficient_evidence": "insufficient_evidence",
                "out_of_scope": "out_of_scope",
                "clarification_required": "out_of_scope",
            }[result.status]
            settlement = store.settle_qa_quota(
                request_id,
                settlement_status,
                sum(len(source.quote or "") for source in result.sources),
                settings.quota_timezone,
            )
            result.quota = QuotaInfo(**settlement)
        elif principal.user_id and principal.quota_managed:
            snapshot = store.quota_snapshot(
                principal.user_id,
                settings.quota_timezone,
            )
            snapshot.update({"consumed": False, "consumed_units": 0})
            result.quota = QuotaInfo(**snapshot)
        complete_api_idempotency(idempotency_claim, result, status.HTTP_200_OK)
    except asyncio.CancelledError:
        if quota_reserved:
            store.fail_qa_quota(request_id, settings.quota_timezone)
        raise
    except Exception:
        if quota_reserved:
            store.fail_qa_quota(request_id, settings.quota_timezone)
        raise
    finally:
        close_agent = getattr(agent, "aclose", None)
        if close_agent is not None:
            await close_agent()

    usage_logger.write(
        {
            "user_id": principal.user_id,
            "credential_id": principal.credential_id,
            "auth_type": principal.auth_type,
            "endpoint": "/api/evidence",
            "method": "POST",
            "client_host": http_request.client.host if http_request.client else None,
            "request_id": request_id,
            "trace_id": result.trace_id,
            "question_chars": len(payload.question),
            "status": result.status,
            "confidence": result.confidence,
            "has_clause_level_evidence": result.limitations.has_clause_level_evidence,
            "source_count": len(result.sources),
            "quota_consumed": result.quota.consumed if result.quota else False,
            "quota_consumed_units": result.quota.consumed_units if result.quota else 0,
            "quota_remaining": result.quota.remaining if result.quota else None,
            "question_resolution_used": resolution.model_used if resolution else False,
            "question_resolution_error": resolution.error if resolution else None,
            "query_classification": result.query_classification,
            "reason_codes": list(result.reason_codes),
            "knowledge_snapshot": (
                result.knowledge_snapshot.model_dump(mode="json")
                if result.knowledge_snapshot
                else None
            ),
            "duration_ms": round((perf_counter() - started) * 1000, 2),
        }
    )
    return result


@app.post(
    "/api/research/tasks",
    response_model=ResearchTaskResponse | AskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["research"],
    summary="Create a persistent deep-research task",
    description=(
        "Deep mode enumerates a governed candidate corpus and reviews documents asynchronously. "
        "A new task costs three quota units; upgrading the same basic answer reserves only two additional units. "
        "Ambiguous questions return clarification before task creation and do not reserve quota."
    ),
)
async def create_research_task(
    payload: ResearchTaskCreateRequest,
    http_request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(authenticated_principal)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ResearchTaskResponse | AskResponse | JSONResponse:
    if not principal.user_id or not principal.quota_managed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_REQUIRED",
                "message": "深度模式需要注册账号及账号级配额，旧版服务密钥不能创建研究任务。",
            },
        )
    settings = get_settings()
    store = get_account_store(settings)
    idempotency_claim, idempotency_replay = begin_api_idempotency(
        request=http_request,
        store=store,
        principal=principal,
        endpoint="/api/research/tasks",
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if idempotency_replay is not None:
        return idempotency_replay
    await enforce_rate_limit(principal.rate_limit_key)
    channel = "web" if principal.auth_type == "session" else "api"
    request_id = "req_" + uuid4().hex
    inherited_plan = None
    resolved_slots: dict[str, str] = {}
    clarification_parent_request_id = request_id
    root_question = payload.question
    try:
        if payload.clarification_id and payload.option_id:
            state, option = clarification_selection(
                store,
                principal,
                payload.clarification_id,
                payload.option_id,
                expected_mode="deep",
            )
            inherited_plan = query_plan_from_payload(
                str(state.get("canonical_question") or state.get("original_question") or ""),
                state.get("query_plan") if isinstance(state.get("query_plan"), dict) else None,
            )
            resolved_slots = {
                str(key): str(value)
                for key, value in (state.get("resolved_slots") or {}).items()
                if str(key).strip() and str(value).strip()
            }
            resolved_slots.update(
                {
                    str(key): str(value)
                    for key, value in (option.get("slot_updates") or {}).items()
                    if str(key).strip() and str(value).strip()
                }
            )
            payload.question = str(option.get("question") or payload.question).strip()
            payload.session_id = str(state.get("conversation_id") or payload.session_id or "") or None
            clarification_parent_request_id = str(state.get("parent_request_id") or request_id)
            root_question = str(state.get("original_question") or payload.question)
        conversation_id = store.ensure_conversation(
            principal.user_id,
            payload.session_id,
            payload.question,
        )
        conversation_context = tuple(
            store.recent_user_questions(principal.user_id, conversation_id, limit=4)
        )
        previous_question = store.latest_user_question(principal.user_id, conversation_id)
        retrieval_question = contextualize_follow_up(payload.question, previous_question)
        if not domain_gate.check(retrieval_question).in_scope:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "OUT_OF_SCOPE",
                    "message": "深度模式仅处理矿产资源、地质标准规范和相关政策技术问题。",
                },
            )
        resolution = await resolve_question(
            settings,
            retrieval_question,
            mode="deep",
            conversation_context=conversation_context,
            inherited_plan=inherited_plan,
            resolved_slots=resolved_slots,
        )
        validate_request_authority_scope(
            retrieval_question,
            payload.filters,
            resolution.plan,
        )
        if resolution_is_out_of_scope(resolution):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "OUT_OF_SCOPE",
                    "message": "深度模式仅处理矿产资源、地质标准规范和相关政策技术问题。",
                },
            )
        if resolution.requires_clarification:
            resolution = persist_clarification(
                store,
                principal,
                resolution,
                conversation_id=conversation_id,
                parent_request_id=clarification_parent_request_id,
                mode="deep",
                original_question=root_question,
            )
            response.status_code = status.HTTP_200_OK
            quota_snapshot = store.quota_snapshot(
                principal.user_id,
                settings.quota_timezone,
            )
            result = clarification_response(
                resolution,
                session_id=conversation_id,
                request_id=request_id,
                mode="deep",
                quota=quota_snapshot,
            )
            store.save_exchange(
                principal.user_id,
                conversation_id,
                request_id,
                payload.question,
                result.answer,
                {
                    "status": result.status,
                    "mode": "deep",
                    "clarification": result.clarification.model_dump(mode="json")
                    if result.clarification
                    else None,
                    "retrieval_question": retrieval_question,
                    "question_resolution": {
                        "model_used": resolution.model_used,
                        "canonical_question": resolution.canonical_question,
                        "error": resolution.error,
                    },
                    "query_classification": result.query_classification,
                    "quota": result.quota.model_dump(mode="json") if result.quota else None,
                },
            )
            complete_api_idempotency(idempotency_claim, result, status.HTTP_200_OK)
            usage_logger.write(
                {
                    "user_id": principal.user_id,
                    "credential_id": principal.credential_id,
                    "auth_type": principal.auth_type,
                    "endpoint": "/api/research/tasks",
                    "method": "POST",
                    "client_host": http_request.client.host if http_request.client else None,
                    "request_id": request_id,
                    "question_chars": len(payload.question),
                    "status": result.status,
                    "quota_reserved_units": 0,
                    "quota_remaining": result.quota.remaining if result.quota else None,
                    "question_resolution_used": resolution.model_used,
                    "question_resolution_error": resolution.error,
                    "query_classification": result.query_classification,
                }
            )
            return result
        retrieval_question = primary_retrieval_question(
            retrieval_question,
            resolution.canonical_question,
            resolution.plan,
        )
        task, quota = reserve_and_create_research_task(
            store,
            settings,
            principal,
            request_id=request_id,
            conversation_id=conversation_id,
            channel=channel,
            question=payload.question,
            retrieval_question=retrieval_question,
            filters=payload.filters.model_dump(exclude_none=True),
            query_plan=resolution.plan.to_payload(),
            source_request_id=payload.source_request_id,
        )
    except HTTPException:
        raise
    except AccountStoreError as error:
        raise account_error(error) from error

    result = research_task_response(task, quota)
    complete_api_idempotency(idempotency_claim, result, status.HTTP_202_ACCEPTED)
    research_runner.schedule(str(task["task_id"]))
    usage_logger.write(
        {
            "user_id": principal.user_id,
            "credential_id": principal.credential_id,
            "auth_type": principal.auth_type,
            "endpoint": "/api/research/tasks",
            "method": "POST",
            "client_host": http_request.client.host if http_request.client else None,
            "request_id": request_id,
            "task_id": task["task_id"],
            "question_chars": len(payload.question),
            "status": "queued",
            "quota_reserved_units": int(task["reserved_quota_units"]),
            "quota_remaining": quota["remaining"],
            "question_resolution_used": resolution.model_used,
            "question_resolution_error": resolution.error,
            "query_classification": (
                resolution.plan.classification.to_payload()
                if resolution.plan.classification
                else None
            ),
        }
    )
    return result


@app.get(
    "/api/research/tasks/{task_id}",
    response_model=ResearchTaskResponse,
    tags=["research"],
    summary="Get deep-research progress",
)
async def research_task_status(
    task_id: str,
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> ResearchTaskResponse:
    if not principal.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account required")
    settings = get_settings()
    try:
        task = get_account_store(settings).get_research_task(principal.user_id, task_id)
        quota = get_account_store(settings).quota_snapshot(principal.user_id, settings.quota_timezone)
    except AccountStoreError as error:
        raise account_error(error) from error
    return research_task_response(task, quota)


@app.get(
    "/api/research/tasks/{task_id}/result",
    response_model=ResearchResult,
    tags=["research"],
    summary="Get a completed deep-research result",
)
async def research_task_result(
    task_id: str,
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> ResearchResult:
    if not principal.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account required")
    try:
        task = get_account_store().get_research_task(principal.user_id, task_id)
    except AccountStoreError as error:
        raise account_error(error) from error
    if not task.get("result"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "RESEARCH_RESULT_NOT_READY",
                "message": "深度研究结果尚未生成。",
                "status": task["status"],
            },
        )
    return ResearchResult.model_validate(task["result"])


@app.post(
    "/api/research/tasks/{task_id}/cancel",
    response_model=ResearchTaskResponse,
    tags=["research"],
    summary="Cancel a queued deep-research task",
)
async def cancel_research_task(
    task_id: str,
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> ResearchTaskResponse:
    if not principal.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account required")
    settings = get_settings()
    store = get_account_store(settings)
    try:
        current = store.get_research_task(principal.user_id, task_id)
        if current["status"] != "queued":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "RESEARCH_TASK_ALREADY_STARTED",
                    "message": "只有仍在排队的深度任务可以取消。",
                    "status": current["status"],
                },
            )
        task = store.cancel_queued_research_task(principal.user_id, task_id)
        store.fail_qa_quota(task["request_id"], settings.quota_timezone)
        quota = store.quota_snapshot(principal.user_id, settings.quota_timezone)
        quota["consumed"] = False
        quota["consumed_units"] = 0
    except HTTPException:
        raise
    except AccountStoreError as error:
        raise account_error(error) from error
    return research_task_response(task, quota)


@app.post(
    "/api/feedback",
    response_model=FeedbackResponse,
    tags=["feedback"],
    summary="Submit answer feedback",
)
async def feedback(
    payload: FeedbackRequest,
    http_request: Request,
    principal: Annotated[Principal, Depends(authenticated_principal)],
) -> FeedbackResponse:
    await enforce_rate_limit(principal.rate_limit_key)
    record = get_account_store().create_feedback(
        user_id=principal.user_id,
        api_key_id=principal.credential_id if principal.auth_type == "api_key" else None,
        conversation_id=payload.session_id,
        request_id=payload.request_id,
        rating=payload.rating,
        reason=payload.reason,
        comment=payload.comment,
        question=payload.question,
    )
    try:
        feedback_logger.write(
            {
                "feedback_id": record["feedback_id"],
                "user_id": principal.user_id,
                "credential_id": principal.credential_id,
                "auth_type": principal.auth_type,
                "endpoint": "/api/feedback",
                "method": "POST",
                "client_host": http_request.client.host if http_request.client else None,
                "session_id": payload.session_id,
                "request_id": payload.request_id,
                "rating": payload.rating,
                "reason": payload.reason,
                "comment": payload.comment,
                "question": payload.question,
                "review_lane": record["review_lane"],
                "status": record["status"],
            }
        )
    except OSError:
        logger.exception("Unable to append feedback audit log for %s", record["feedback_id"])
    return FeedbackResponse(
        feedback_id=record["feedback_id"],
        review_lane=record["review_lane"],
        status=record["status"],
    )


@app.get(
    "/api/standards",
    response_model=StandardsResponse,
    tags=["catalog"],
    summary="Search the standard catalog",
)
async def standards(
    http_request: Request,
    principal: Annotated[Principal, Depends(authenticated_principal)],
    q: Annotated[str | None, Query()] = None,
    standard_no: Annotated[str | None, Query()] = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    text_access: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> StandardsResponse:
    started = perf_counter()
    await enforce_rate_limit(principal.rate_limit_key)
    client = KnowledgeClient(get_settings())
    result = await client.standards(
        {
            "q": q,
            "standard_no": standard_no,
            "status": status_filter,
            "text_access": text_access,
            "page": page,
            "page_size": page_size,
        }
    )
    usage_logger.write(
        {
            "user_id": principal.user_id,
            "credential_id": principal.credential_id,
            "auth_type": principal.auth_type,
            "endpoint": "/api/standards",
            "method": "GET",
            "client_host": http_request.client.host if http_request.client else None,
            "query": q,
            "standard_no": standard_no,
            "result_count": len(result.items),
            "duration_ms": round((perf_counter() - started) * 1000, 2),
        }
    )
    return result


@app.get(
    "/api/usage",
    tags=["usage"],
    summary="Get current account or legacy API-key usage",
)
async def usage(principal: Annotated[Principal, Depends(authenticated_principal)]) -> dict[str, object]:
    await enforce_rate_limit(principal.rate_limit_key)
    settings = get_settings()
    if principal.user_id:
        account_usage = get_account_store(settings).account_summary(
            principal.user_id,
            settings.quota_timezone,
        )
        scope = "account"
    else:
        account_usage = usage_stats.summarize(None)
        scope = "legacy_service"
    return {
        "scope": scope,
        "rate_limit": {
            "enabled": settings.rate_limit_enabled,
            "limit_per_minute": settings.rate_limit_per_minute,
            "backend": rate_limiter.last_backend,
        },
        "quota_policy": {
            "mode": "daily_account_quota_units",
            "timezone": settings.quota_timezone,
            "web_and_api_keys_shared": True,
            "system_errors_refunded": True,
            "out_of_scope_not_consumed": True,
            "basic_cost": 1,
            "deep_cost": 3,
            "basic_to_deep_additional_cost": 2,
        },
        "usage": account_usage,
    }


@app.get("/api/admin/invitations", tags=["admin"], summary="List invitation metadata")
async def admin_invitations(principal: Annotated[Principal, Depends(admin_principal)]) -> dict[str, object]:
    return {"items": get_account_store().list_invitations()}


@app.post("/api/admin/invitations", tags=["admin"], summary="Create an invitation code")
async def admin_create_invitation(
    payload: InvitationCreateRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    record, code = get_account_store().create_invitation(
        principal.user_id,
        payload.label,
        payload.max_uses,
        payload.expires_in_days,
    )
    return {"item": record, "invite_code": code, "message": "邀请码只显示这一次。"}


@app.get("/api/admin/users", tags=["admin"], summary="List users and daily quotas")
async def admin_users(principal: Annotated[Principal, Depends(admin_principal)]) -> dict[str, object]:
    settings = get_settings()
    return {"items": get_account_store(settings).list_users(settings.quota_timezone)}


@app.get("/api/admin/feedback", tags=["admin"], summary="List answer feedback queue")
async def admin_feedback(
    principal: Annotated[Principal, Depends(admin_principal)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    review_lane: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, object]:
    return {
        "items": get_account_store().list_feedback(
            status_filter=status_filter,
            review_lane=review_lane,
            limit=limit,
        )
    }


@app.post("/api/admin/feedback/{feedback_id}/status", tags=["admin"], summary="Update feedback status")
async def admin_feedback_status(
    feedback_id: str,
    payload: FeedbackStatusUpdateRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    try:
        item = get_account_store().update_feedback_status(
            feedback_id,
            payload.status,
            payload.resolution_note,
            principal.user_id or "",
        )
    except AccountStoreError as error:
        raise account_error(error) from error
    return {"ok": True, "item": item}


@app.get("/api/admin/lexicon", tags=["admin"], summary="List governed domain lexicon records")
async def admin_lexicon(
    principal: Annotated[Principal, Depends(admin_principal)],
    entry_status: Annotated[str | None, Query()] = None,
    candidate_status: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
) -> dict[str, object]:
    store = get_lexicon_governance_store()
    return {
        "summary": store.summary(),
        "entries": store.list_entries(status=entry_status, query=q),
        "candidates": store.list_candidates(status=candidate_status),
        "audit": store.list_audit(limit=80),
    }


@app.post("/api/admin/lexicon/candidates", tags=["admin"], summary="Create a lexicon candidate")
async def admin_create_lexicon_candidate(
    payload: LexiconCandidateRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    try:
        item = get_lexicon_governance_store().create_candidate(
            payload.model_dump(mode="json"),
            principal.user_id or "",
        )
    except LexiconGovernanceError as error:
        raise lexicon_error(error) from error
    return {"ok": True, "item": item}


@app.put(
    "/api/admin/lexicon/candidates/{candidate_id}",
    tags=["admin"],
    summary="Update a lexicon candidate",
)
async def admin_update_lexicon_candidate(
    candidate_id: str,
    payload: LexiconCandidateRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    try:
        item = get_lexicon_governance_store().update_candidate(
            candidate_id,
            payload.model_dump(mode="json"),
            principal.user_id or "",
        )
    except LexiconGovernanceError as error:
        raise lexicon_error(error) from error
    return {"ok": True, "item": item}


@app.post("/api/admin/lexicon/preview", tags=["admin"], summary="Preview a lexicon candidate")
async def admin_preview_lexicon_candidate(
    payload: LexiconPreviewRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    try:
        preview = get_lexicon_governance_store().preview_candidate(
            payload.query,
            payload.candidate.model_dump(mode="json"),
            candidate_id=payload.candidate_id,
            actor_user_id=principal.user_id or "",
        )
    except LexiconGovernanceError as error:
        raise lexicon_error(error) from error
    return {"ok": True, **preview}


@app.post(
    "/api/admin/lexicon/candidates/{candidate_id}/review",
    tags=["admin"],
    summary="Approve or reject a lexicon candidate",
)
async def admin_review_lexicon_candidate(
    candidate_id: str,
    payload: LexiconReviewRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    try:
        item = get_lexicon_governance_store().review_candidate(
            candidate_id,
            payload.action,
            payload.note,
            principal.user_id or "",
        )
    except LexiconGovernanceError as error:
        raise lexicon_error(error) from error
    return {"ok": True, "item": item}


@app.post(
    "/api/admin/lexicon/entries/{lexicon_id}/status",
    tags=["admin"],
    summary="Activate or disable a governed lexicon entry",
)
async def admin_set_lexicon_entry_status(
    lexicon_id: str,
    payload: LexiconEntryStatusRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    try:
        item = get_lexicon_governance_store().set_entry_status(
            lexicon_id,
            payload.status,
            payload.note,
            principal.user_id or "",
        )
    except LexiconGovernanceError as error:
        raise lexicon_error(error) from error
    return {"ok": True, "item": item}


@app.post("/api/admin/users/{user_id}/daily-limit", tags=["admin"], summary="Set a user's daily limit")
async def admin_set_daily_limit(
    user_id: str,
    payload: DailyLimitUpdateRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    settings = get_settings()
    try:
        user = get_account_store(settings).set_daily_limit(
            user_id,
            payload.daily_limit,
            payload.reason,
            principal.user_id or "",
            settings.quota_timezone,
        )
    except AccountStoreError as error:
        raise account_error(error) from error
    return {"ok": True, "user": user}


@app.post("/api/admin/users/{user_id}/quota", tags=["admin"], summary="Add daily requests")
async def admin_add_daily_quota(
    user_id: str,
    payload: DailyQuotaAdjustmentRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    settings = get_settings()
    try:
        quota = get_account_store(settings).adjust_daily_quota(
            user_id,
            payload.extra_requests,
            payload.reason,
            principal.user_id or "",
            settings.quota_timezone,
            payload.date,
        )
    except AccountStoreError as error:
        raise account_error(error) from error
    return {"ok": True, "quota": quota}


@app.post("/api/admin/users/{user_id}/status", tags=["admin"], summary="Suspend or restore a user")
async def admin_set_user_status(
    user_id: str,
    payload: UserStatusRequest,
    principal: Annotated[Principal, Depends(admin_principal)],
) -> dict[str, object]:
    if user_id == principal.user_id and payload.status != "active":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "SELF_SUSPEND_FORBIDDEN", "message": "管理员不能停用自己的当前账号。"},
        )
    try:
        user = get_account_store().set_user_status(user_id, payload.status)
    except AccountStoreError as error:
        raise account_error(error) from error
    return {"ok": True, "user": user}
