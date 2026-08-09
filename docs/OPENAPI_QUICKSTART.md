# OpenAPI Quickstart

This document is for developers who call the public QA API. It does not describe the private `/knowledge/*` service.

## Public Endpoints

Public deployments should expose only:

- `GET /health`
- `POST /api/ask`
- `POST /api/evidence`
- `POST /api/research/tasks`
- `GET /api/research/tasks/{task_id}`
- `GET /api/research/tasks/{task_id}/result`
- `POST /api/research/tasks/{task_id}/cancel`
- `GET /api/standards`
- `POST /api/feedback`
- `GET /api/usage`

Do not expose `/knowledge/*` to public clients. It is an internal knowledge-base service used by the QA backend.

Browser users register with an invitation plus an email verification code, log in, and create their own API Key from the `/developer` page. Web questions and API calls share the same account daily quota.

## Interactive Docs

When the API server is running, FastAPI provides:

```text
http://127.0.0.1:18080/docs
http://127.0.0.1:18080/redoc
http://127.0.0.1:18080/openapi.json
```

Use these URLs for local development only. Production deployments should decide whether `/docs` and `/redoc` remain public.

`/openapi.json` is generated from the live FastAPI and Pydantic models; there is no separately maintained static OpenAPI file. The application version shown under OpenAPI `info.version` and the Evidence payload's `schema_version` are different version domains. This worktree implements Evidence schema `1.1`; T096 has passed local acceptance at Manifest `60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236`, but the private/cloud production identity remains T094 and T096 has not been deployed. T094 is recoverable through a verified pre-cutover `BACKUP_ID` or an independently frozen, hash-verified release package, not by deploying the current T096 worktree. Always inspect the target instance's live OpenAPI and complete `knowledge_snapshot`: `evidence_runtime_id`, `corpus_snapshot_id`, and `evidence_contract_version` are required producer-owned identities, and a different live value is a different evidence snapshot rather than an interchangeable alias. Do not treat `local_shadow_ready` or the local acceptance hash as deployment evidence.

## Authentication

Use either header form with the API Key shown once by the developer console:

```text
X-API-Key: kb_live_xxx
```

or:

```text
Authorization: Bearer kb_live_xxx
```

The generated key is not stored in plaintext. `API_KEYS` and the older JSON registry remain available only for internal regression and compatibility.

## Ask

Every `SYN/T` identifier and its accompanying document, clause and question
below is a synthetic public-contract placeholder. It neither asserts corpus
coverage nor reproduces a private acceptance case.

```bash
curl -sS -X POST http://127.0.0.1:18080/api/ask \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -d '{"question":"请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。"}'
```

Important response fields:

- `status`: `answered`, `queued_for_enrichment`, `out_of_scope`, `insufficient_evidence`, or `clarification_required`.
- `answer`: final user-facing answer.
- `sources`: capped evidence snippets and source links.
- `retrieval`: full-text, vector, graph, and web hit counts.
- `knowledge_gap_task`: retained for response compatibility; public Ask/Evidence read requests return `null` and never create a task implicitly.
- `request_id`: exact request identifier for quota accounting and feedback.
- `trace_id`: internal retrieval-trace identifier paired with `request_id` for audit lookup.
- `reason_codes`: machine-readable failure classes when evidence is insufficient.
- `knowledge_snapshot`: runtime, corpus, and Evidence-contract identifiers for the evidence used.
- `quota`: whether this request consumed a use and the remaining daily count.

When a bound snapshot proves `snapshot_document_absent` or `snapshot_clause_absent`, the response returns `recommended_action.code=supplement_snapshot`. This is a deterministic, idempotent recommendation only: the public read request does not search the web, write a candidate, or create a persistent gap task. Any later supplement must enter a separately authorized knowledge-governance workflow. Retrieval failure, target-mapping failure, structure anomaly, governance block, and service/integrity errors likewise remain non-mutating read results.

When `status=clarification_required`, the request has not consumed quota and has not searched the private KB. Present `clarification.options` to the user. Each response includes a persistent `clarification_id`; submit it with the selected `option_id` so the original question and resolved slots are retained:

```json
{
  "status": "clarification_required",
  "quota_cost": 0,
  "clarification": {
    "clarification_id": "clarify_xxx",
    "pending_slot": "application_type",
    "interpreted_question": "采空区怎么处理？",
    "reason": "不同处理目标会对应不同标准和条款范围。",
    "allow_free_text": true,
    "options": [
      {
        "option_id": "option_1",
        "label": "稳定性评价",
        "question": "采空区稳定性评价应依据哪些标准？"
      },
      {
        "option_id": "option_2",
        "label": "积水治理",
        "question": "采空区积水治理应依据哪些标准？"
      }
    ]
  },
  "quota": {
    "consumed": false,
    "consumed_units": 0
  }
}
```

```bash
curl -sS -X POST http://127.0.0.1:18080/api/ask \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -d '{"clarification_id":"clarify_xxx","option_id":"option_1"}'
```

Free-text correction remains supported by sending a new complete `question`. The same structured selection fields may be sent to `POST /api/research/tasks` for deep mode.

For registered accounts, `/api/ask` uses `session_id` as the conversation identifier and may contextualize a follow-up with recent questions. The Evidence endpoint below deliberately does not use this conversation behavior.

`/api/ask` accepts the same governed authority filters and rejects the same unknown or conflicting scope, but its user-facing response does not include `applied_filters`. Use `/api/evidence` when another agent must audit the exact applied scope.

## Structured Evidence

Use the evidence endpoint when another agent will organize the final language:

```bash
curl -sS -X POST http://127.0.0.1:18080/api/evidence \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -H 'Idempotency-Key: evidence-client-20260807-0001' \
  -d '{"question":"请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。"}'
```

The response uses Evidence schema `1.1` and has no `answer` field. It includes:

- `request_id` and `trace_id` for bidirectional audit lookup;
- `knowledge_snapshot` with runtime/corpus/contract identity plus runtime-Manifest, application, asset, retrieval, FTS, vector, structure, deterministic-decision, import-closure, and private-reference-registry build identities when applicable;
- `target_coverage`, whose one-based `covered_source_indices` point into the final `sources` array;
- `evidence_relations` for governed `supports`, `limits`, `exception`, and proven two-sided `conflicts` bindings;
- `reason_codes` for machine-readable insufficiency classes;
- `applied_filters` showing the normalized scope that actually reached retrieval;
- a structured `recommended_action` when automatic use must stop and a safe next lane is known;
- `norm_comparison_status` and `manual_review_required` for conservative cross-standard comparison;
- optional `document_structure` for a governed single-document subtree query.

The minimum automatic-use gate is:

```text
status == "ready"
and answerable == true
and manual_review_required == false
```

The first two conditions prove required-target coverage after final filtering; the third prevents an unresolved cross-standard comparison from being automatically adjudicated. Use only facts traceable to the returned `sources`. `ready` can legitimately coexist with `manual_review_required=true`; in that case preserve the evidence package and send it to a human reviewer.

Every Source exposed by a `ready` response must satisfy the direct-evidence audit invariant. Ungoverned background/context candidates can remain internal for diagnostics, but they are removed before public Source indexing and cannot be mixed into a ready package.

`limitations.has_clause_level_evidence=true` means that at least one source is auditable clause-level direct evidence. It does not mean that every required target was covered. A partial response can therefore set it to `true` while returning `status=insufficient_evidence` and `answerable=false`.

Source locator compatibility:

- `unit_id` keeps the schema-1.0 retrieval-leaf meaning;
- `retrieval_unit_id` explicitly identifies that retrieval leaf;
- `content_unit_ids` identifies one or more governed content units behind it;
- `chunk_id` remains optional and is not content provenance.

Do not assume that retrieval and content IDs are equal. Persist `document_id`, all locator fields, clause/path, quote, validation status, effective status, and the complete `knowledge_snapshot` with the downstream decision.

`standard_no` can be `null` for governed official material that has no standard or document number. A numbered authority is located by `standard_no + clause_no/section_path`; an unnumbered official document is located by stable `document_id + clause_no/section_path`. In either case, require both a document locator and an internal-position locator. Do not reject an otherwise governed service guide merely because it has no standard number, and do not accept a title or quotation alone as its locator.

The real locators for private unnumbered materials live in a Git-ignored, Manifest-bound reference registry rather than public source code. The registry maps semantic aliases to exact document/position references and fails closed before retrieval on missing data, hash/snapshot drift, duplicate or wrong-cardinality entries, or an unknown alias. Persist and compare both `knowledge_snapshot.runtime_manifest_sha256` and `knowledge_snapshot.private_reference_registry_sha256`; do not try to reconstruct private locators by title search.

For an exact lookup, keep the standard and clause in the standalone question and, when the caller already knows the required scope, send the same constraint as a paired public filter:

```bash
curl -sS -X POST http://127.0.0.1:18080/api/evidence \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -H 'Idempotency-Key: exact-clause-20260807-0001' \
  -d '{
    "question":"请核验 SYN/T 9001-2099 第1.2.3条的合成要求",
    "filters":{
      "standard_numbers":["SYN/T 9001-2099"],
      "authority_refs":[
        {"standard_no":"SYN/T 9001-2099","clause_no":"1.2.3"}
      ]
    }
  }'
```

The service never separates or recombines these pairs. It does not let clause `1.2` satisfy `1.2.3`; an absent exact leaf returns `snapshot_clause_absent`. `filters.standard_numbers` accepts at most eight documents, `authority_refs` at most 50 pairs, and `clause_ranges` at most eight same-parent ascending ranges. Range expansion is capped at 50 effective pairs. Inspect `applied_filters.authority_refs` and `exact_authority_scope` in the response before relying on the constraint.

If a public filter contradicts an explicit standard or clause in the question, the API returns HTTP 409 with `AUTHORITY_SCOPE_CONFLICT`; it never silently chooses one. Unknown top-level or nested fields return HTTP 422. Older speculative fields such as `requirements`, `evidence_slots`, or a loose `filters.clause_no` are rejected.

For a complete, governed document outline, name one standard and one appendix or section in the standalone question:

```bash
curl -sS -X POST http://127.0.0.1:18080/api/evidence \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -d '{"question":"请依据 SYN/T 9002-2099 附录X，完整列出X.1—X.3的合成章节编号和名称"}'
```

Read `document_structure.items` in its returned `order`. Treat the outline as complete only when `document_structure.complete=true`, `anomalies` is empty, and the normal automatic-use gate also passes. A missing, duplicate, out-of-order, unmapped, mismatched-scope, or governance-blocked node returns a non-answerable result; do not fill a missing row from model memory. This protected route is single-document and manifest-bounded, and does not provide bulk corpus export.

`evidence_relations` indices refer to the final `sources` array. `supports` is derived from audited target coverage; `limits` and `exception` require governed target semantics. `conflicts` requires a fully approved proof bound to the current corpus snapshot, a comparison dimension, at least two separately scoped sides, and for each cited Source both normative and immutable-asset locators plus a matching quotation hash. A raw `governed=true` flag, claimed index, wording difference, keyword proximity, or model inference cannot create a conflict edge. Any `conflicts` edge or unresolved comparison requires human review.

When present, `recommended_action` contains a stable `code`, execution `method`, triggering `reason_codes`, message, optional endpoint, and `blocking` flag. For example, a synchronous corpus-wide completeness request can return `exhaustive_research_required` with `method=async_research` and `endpoint=/api/research/tasks`; the Evidence call does not create that task automatically.

`clarification_required`, `out_of_scope`, and `insufficient_evidence` must not be converted into a normative conclusion. Submit a new complete question after clarification; `/api/evidence` does not currently accept `clarification_id` and `option_id`.

For `/api/evidence`, `session_id` is correlation-only: it is echoed but does not load conversation history or resolve follow-up pronouns. Always send a standalone question. `ready` and in-scope `insufficient_evidence` consume one quota unit; clarification and out-of-scope results consume zero. A system exception refunds an existing reservation.

Use `Idempotency-Key` for timeout-safe retries of `POST /api/evidence` and `POST /api/research/tasks`. It must be 1–128 visible ASCII characters without whitespace and is scoped to the authenticated identity plus endpoint. For 24 hours, the same key and same validated body return the original status and JSON with `Idempotency-Replayed: true`, without another model call, quota charge/reservation, task creation, or schedule operation. A different body under the same key returns HTTP 409 `IDEMPOTENCY_KEY_REUSED`; a duplicate while the first call is running returns HTTP 409 `IDEMPOTENCY_REQUEST_IN_PROGRESS` and `Retry-After: 2`. `request_id` and `trace_id` are audit identifiers, not idempotency keys.

## Deep Research

Create an asynchronous cross-document task. A new task costs 3 quota units:

```bash
curl -sS -X POST http://127.0.0.1:18080/api/research/tasks \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -H 'Idempotency-Key: research-client-20260807-0001' \
  -d '{
    "question":"请比较SYN/T 9001-2099与SYN/T 9002-2099对合成审查步骤的示例差异。"
  }'
```

If the deep question still requires clarification, task creation returns HTTP 200 with `status=clarification_required`; no task ID is created and no quota is reserved. A confirmed deep question returns HTTP 202 and starts the normal research workflow. Retrying either completed response with the same idempotency key and body replays the original HTTP status and payload.

Poll progress:

```bash
curl -sS http://127.0.0.1:18080/api/research/tasks/research_xxx \
  -H 'X-API-Key: kb_live_xxx'
```

Read the final comparison matrix, evidence, coverage, and quota settlement:

```bash
curl -sS http://127.0.0.1:18080/api/research/tasks/research_xxx/result \
  -H 'X-API-Key: kb_live_xxx'
```

To upgrade the same basic answer, pass its `request_id` as `source_request_id` together with the same `session_id` and question. The server validates ownership and reserves only 2 additional units, so the question costs 3 units in total.

## Standards Catalog

```bash
curl -sS 'http://127.0.0.1:18080/api/standards?standard_no=SYN/T%209001-2099&page_size=5' \
  -H 'X-API-Key: kb_live_xxx'
```

Use this endpoint to check whether a standard is already available to the QA service. It does not expose the raw knowledge base.

## Feedback

Clients should store the `session_id` returned by `/api/ask` and submit feedback:

```bash
curl -sS -X POST http://127.0.0.1:18080/api/feedback \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -d '{
    "session_id":"session-id-from-ask",
    "request_id":"request-id-from-ask",
    "rating":"unsatisfied",
    "question":"请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。",
    "reason":"wrong_clause",
    "comment":"合成示例的引用条款需要复核"
  }'
```

## Usage

```bash
curl -sS http://127.0.0.1:18080/api/usage \
  -H 'X-API-Key: kb_live_xxx'
```

The response is scoped to the owning account. All API keys created by that account share its daily quota with browser questions.

## Error Patterns

Missing or invalid API key:

```json
{
  "detail": {
    "code": "UNAUTHORIZED",
    "message": "Missing or invalid API key."
  }
}
```

Rate limited:

```json
{
  "detail": {
    "code": "RATE_LIMITED",
    "message": "API rate limit exceeded.",
    "limit_per_minute": 30,
    "current_count": 31,
    "backend": "redis",
    "retry_after_seconds": 20
  }
}
```

Out-of-scope questions return HTTP 200 with `status=out_of_scope`; they are rejected before KB retrieval or model reasoning and do not consume the daily quota. Rate limiting and audit logging still apply.

An exhausted daily quota returns HTTP 429 with `detail.code=DAILY_QUOTA_EXCEEDED`. The response includes the current quota snapshot.
