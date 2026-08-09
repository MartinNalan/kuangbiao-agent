# API Spec

## API Boundary

Cloud deployments should expose only the controlled QA API surface:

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

The same origin also provides browser account routes under `/api/auth/*`, `/api/account/*`, and `/api/conversations/*`. Administrator routes under `/api/admin/*` require an authenticated admin browser session. None of these routes exposes the private knowledge base.

The knowledge service routes under `/knowledge/*` are internal backend-to-backend contracts. They must not be exposed as public internet APIs because they can reveal knowledge-base structure, internal metadata, chunks, candidates, or full-text retrieval behavior. Public clients should receive only the capped evidence snippets, source links, usage data, and task identifiers returned by `/api/*`.

When the API server is running, interactive OpenAPI docs are available at `/docs`, `/redoc`, and `/openapi.json`. Developer-oriented examples are in `docs/OPENAPI_QUICKSTART.md`.

Registered users create API keys from the developer console. User API keys, browser sessions, passwords, invitation codes, and email verification codes are stored only as hashes in the application database. Plaintext API keys and invitation codes are shown only once. Legacy `API_KEYS` and the JSON registry remain an internal compatibility path and should be disabled for public clients.

## Browser Registration and Login

- `POST /api/auth/email-code`: validates the invitation and sends a six-digit code to the supplied email address.
- `POST /api/auth/register`: verified email, display name, password, invitation code, and email code.
- `POST /api/auth/login`: creates an HttpOnly browser session cookie.
- `POST /api/auth/logout`: revokes the current session.
- `GET /api/auth/me`: returns `authenticated=false` when no valid browser session exists.

New invite-only users receive the configured daily request limit, defaulting to 10 requests per day in `Asia/Shanghai`.

Send a code only after the user has supplied a valid invitation:

```json
POST /api/auth/email-code
{
  "email": "user@example.com",
  "invite_code": "KB-XXXX-XXXX-XXXX"
}
```

Complete registration with the same email and invitation:

```json
POST /api/auth/register
{
  "email": "user@example.com",
  "display_name": "测试用户",
  "password": "a-strong-password",
  "invite_code": "KB-XXXX-XXXX-XXXX",
  "email_code": "123456"
}
```

Verification codes expire after 10 minutes by default. Sending is limited by per-email cooldown and a rolling daily cap. Production uses AgentMail with the `geowiki` inbox; API tokens and verification secrets exist only in `.env`.

## POST /api/evidence

This authenticated endpoint is the public evidence boundary for downstream agents. It uses the same question understanding, prepared retrieval plan, hybrid retrieval, evidence reranking, authority guards, and sufficiency checks as `/api/ask`, then stops before final answer synthesis. It never exposes private `/knowledge/*` routes or unrestricted corpus content.

This worktree implements public Evidence **schema version `1.1`**. FastAPI generates `/openapi.json` from the live Pydantic models; this repository does not maintain a second static OpenAPI file. T096 is a locally accepted post-retest candidate (Manifest SHA-256 `60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236`) and has not replaced the cloud service. Callers must inspect the target instance's live OpenAPI, response `schema_version`, and `knowledge_snapshot` before assuming that an endpoint supports this contract. T094 remains the deployed private/cloud production identity, but it is not directly redeployable from this T096 worktree; restoring it requires the verified pre-cutover `BACKUP_ID` or an independently frozen and hash-verified T094 release package.

Deployment OpenAPI inspection is only the first post-restart gate. The guarded
T096 workflow first proves that the actual `POST /api/evidence` request and
HTTP-200 response reference `EvidenceRequest` and `EvidenceBundleResponse`;
unused component schemas cannot satisfy the gate. It then requires Evidence
1.1's minimum `KnowledgeSnapshot` fields and
required `request_id`/`trace_id` fields before recording
`cutover_complete_pending_online_acceptance`. That state is deliberately not
an API acceptance claim: a separately authorized, Git-ignored fixture must
still exercise governed positive/negative questions, quota and bidirectional
request/trace audit. Until that private online suite passes, downstream agents
must not treat a deployment record or application health response as proof
that the live Evidence endpoint is accepted. The external deployment approval
binds the SHA-256 of that private case specification; the deployment record
retains only the digest, not the question or expected-evidence text.
The same external approval also binds a normalized digest of the existing
remote Python environment. That digest is obtained only through a separately
authorized, read-only `inspect-dependencies t096` operation which emits no
package list or host path. Cutover never installs packages; it verifies the
same dependency digest before backup, after code synchronization and before
service enablement. The first remote cutover operation consumes the approval
under a global deployment lock, so a failed retry requires a new approval.

The private online suite uses a production-side, standard-library-only audit
exporter; it does not infer server state from the Evidence response. The
exporter opens an immutable audit window before the suite's only network
execution, then closes that same externally hash-anchored window after the
pending report exists. Trace Audit v2 binds the deployment record, canonical
production bundle, exact exporter bytes, window and usage/retrieval/state
exports. It separately proves the frozen corpus and the aggregate identity of
every artifact in the T096 Runtime Manifest, while correlating each
`request_id`/`trace_id` with the quota ledger. Missing, replaced, truncated or
out-of-window sources fail closed. The production units pin the mutable audit
paths after `EnvironmentFile`, so a private `.env` override cannot make the
service write one state file while the exporter reads another.

Passing the private suite does not rewrite the original pending deployment
record. An offline, zero-network promotion command creates the fixed
`<deployment_id>.accepted.json` sidecar with exclusive `0600` creation. That
sidecar binds the SHA-256 of the pending record, its production-bundle companion,
backup Manifest, external approval, approved case specification, pending and
accepted reports, trace audit, and the request/trace correlation summary.
Downstream agents must verify both the immutable pending record and this
sidecar before treating the Evidence 1.1 endpoint as accepted. The complete
`--promote-deployment-record` command and its required
`--expected-deployment-record-sha256` /
`--expected-accepted-report-sha256` external anchors are documented in
`deploy/README.md`.

### Request

The public request accepts:

- `question`: required, 1 to 4,000 characters;
- `session_id`: optional correlation value; see the session semantics below;
- `filters.domain`: optional domain hint;
- `filters.document_types`: optional document-type hints;
- `filters.standard_numbers`: at most eight governed document numbers;
- `filters.authority_refs`: at most 50 explicit `{standard_no, clause_no}` pairs;
- `filters.clause_ranges`: at most eight `{standard_no, start_clause, end_clause}` ranges. Each range must be ascending, stay under one direct parent, and contain no more than 50 leaves; the complete expanded request is also capped at 50 paired references.

Document numbers and clause numbers are normalized before retrieval, but independent standard and clause lists are never combined as a Cartesian product. `authority_refs` is the canonical exact form. A clause range expands only into paired leaves under its own standard. The exact leaf must exist in the bound snapshot; a parent such as `1.2` is not accepted as a substitute for `1.2.3`.

Public filters are hard scope, not ranking hints. If they contradict a standard or clause explicitly written in `question`, the service returns HTTP 409 with `detail.code=AUTHORITY_SCOPE_CONFLICT`; it does not silently replace either scope. `applied_filters` reports the normalized scope that actually reached preflight and retrieval, including whether exact authority routing was active. Unknown top-level or nested fields return HTTP 422. Proposed fields from older guides, including `requirements`, `evidence_slots`, and a loose `clause_no` filter, are not implemented and are therefore rejected.

Every `SYN/T` identifier and its accompanying document, clause, question and
quotation in this specification is a synthetic public-contract placeholder. It
does not assert corpus coverage and does not reproduce a private acceptance case.

Request:

```json
{
  "question": "请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。",
  "session_id": "optional-correlation-id",
  "filters": {
    "domain": "mineral_resources",
    "document_types": ["standard"],
    "standard_numbers": ["SYN/T 9001-2099"],
    "authority_refs": [
      {
        "standard_no": "SYN/T 9001-2099",
        "clause_no": "1.2.3"
      }
    ]
  }
}
```

Ready response:

```json
{
  "schema_version": "1.1",
  "request_id": "req_xxx",
  "trace_id": "trace_xxx",
  "session_id": "session-id",
  "question": "请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。",
  "retrieval_question": "请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。",
  "status": "ready",
  "answerable": true,
  "sources": [
    {
      "document_id": "stable-document-id",
      "unit_id": "stable-retrieval-unit-id",
      "retrieval_unit_id": "stable-retrieval-unit-id",
      "content_unit_ids": ["stable-content-unit-id"],
      "chunk_id": null,
      "title": "合成规范甲",
      "standard_no": "SYN/T 9001-2099",
      "chapter": "1.2.3",
      "page": 1,
      "page_end": 1,
      "section_path": "第1章/1.2.3",
      "quote": "1.2.3 合成直接证据，仅用于公开合同示例。",
      "retrieval_routes": ["full_text", "vector"],
      "source_type": "local_kb",
      "text_access": "ocr_text",
      "validation_status": "approved_for_service",
      "effective_status": "current"
    }
  ],
  "evidence_targets": ["核心结论"],
  "missing_evidence": [],
  "target_coverage": [
    {
      "target_id": "target-01-0123456789ab",
      "label": "核心结论",
      "required": true,
      "status": "covered",
      "required_refs": [
        {
          "standard_no": "SYN/T 9001-2099",
          "clause_no": "1.2.3"
        }
      ],
      "covered_source_indices": [1],
      "missing_refs": []
    }
  ],
  "evidence_relations": [
    {
      "relation": "supports",
      "target_id": "target-01-0123456789ab",
      "source_indices": [1],
      "comparison_dimension": null,
      "applicability_scope": null,
      "condition": null,
      "sides": [],
      "governed": true
    }
  ],
  "reason_codes": [],
  "knowledge_snapshot": {
    "evidence_runtime_id": "opaque-runtime-id",
    "corpus_snapshot_id": "opaque-corpus-snapshot-id",
    "evidence_contract_version": "1.1",
    "runtime_manifest_sha256": "opaque-runtime-manifest-digest",
    "application_version": "3.2.0",
    "asset_snapshot_id": "opaque-asset-snapshot-id",
    "algorithm_snapshot_id": "opaque-algorithm-snapshot-id",
    "retrieval_build_id": "retrieval-units-sha256:opaque-digest",
    "retrieval_units_sha256": "opaque-retrieval-digest",
    "fts_build_id": "fts-sha256:opaque-digest",
    "fts_index_sha256": "opaque-fts-digest",
    "vector_build_id": "vectors-sha256:opaque-digest",
    "vector_index_sha256": "opaque-vector-digest",
    "structure_build_id": "structure-sha256:opaque-digest",
    "structure_index_sha256": "opaque-structure-digest",
    "decision_version": "t092",
    "decision_sha256": "opaque-decision-digest",
    "runtime_import_closure_sha256": "opaque-import-closure-digest",
    "private_reference_registry_sha256": "opaque-private-reference-registry-digest"
  },
  "applied_filters": {
    "domain": "mineral_resources",
    "document_types": ["standard"],
    "standard_numbers": ["SYN/T9001-2099"],
    "authority_refs": [
      {
        "standard_no": "SYN/T9001-2099",
        "clause_no": "1.2.3"
      }
    ],
    "clause_ranges": [],
    "scope_origin": "merged",
    "exact_authority_scope": true
  },
  "document_structure": null,
  "norm_comparison_status": "not_applicable",
  "manual_review_required": false,
  "recommended_action": null,
  "retrieval": {
    "full_text_hits": 5,
    "vector_hits": 8,
    "direct_evidence_hits": 1,
    "retrieval_rounds": 1,
    "planner_used": true,
    "reranker_used": false,
    "total_ms": 1200.0
  },
  "limitations": {
    "has_clause_level_evidence": true,
    "notes": []
  },
  "confidence": "medium",
  "quota_cost": 1,
  "quota": {
    "date": "2026-08-07",
    "daily_limit": 10,
    "bonus": 0,
    "effective_limit": 10,
    "used": 1,
    "reserved": 0,
    "remaining": 9,
    "consumed": true,
    "consumed_units": 1
  }
}
```

### Decision gate and status semantics

`status` is `ready`, `insufficient_evidence`, `out_of_scope`, or `clarification_required`. The endpoint has no `answer` field and does not invoke the final answer model.

`status=ready && answerable=true` is the necessary evidence-completeness gate. It means every required target has been covered after final source filtering and governance; it does not mean a cross-document normative difference has been automatically adjudicated. For unattended normative synthesis, the caller must additionally require `manual_review_required=false`. A response may therefore be `ready` and `answerable=true` while still requiring human review.

| Status | `answerable` | Caller action |
| --- | --- | --- |
| `ready` | `true` | Use only the returned sources; if `manual_review_required=true`, stop automatic adjudication and send the package to a reviewer. |
| `insufficient_evidence` | `false` | Do not form a normative conclusion; inspect `reason_codes`, `target_coverage`, and `missing_evidence`. |
| `out_of_scope` | `false` | Stop; no KB retrieval or quota consumption occurs. |
| `clarification_required` | `false` | Ask for a complete clarified question and resubmit; no KB retrieval or quota consumption occurs. |

`limitations.has_clause_level_evidence` is deliberately narrower than overall sufficiency. It is `true` when at least one returned source satisfies the clause-level direct-evidence audit invariant. A partially covered request can therefore have `has_clause_level_evidence=true` while `status=insufficient_evidence` and `answerable=false`.

### Evidence targets and reason codes

`target_coverage` is the machine-readable coverage result after final source filtering. `target_id` is the stable request-local identifier; `label` is display text and may change without changing target identity. `covered_source_indices` uses one-based indices into the final `sources` array. `status` is `covered`, `partial`, `missing`, or `optional`. `required_refs` and `missing_refs` preserve each governed `standard_no + clause_no` pair rather than combining independent arrays. `missing_evidence` remains the compact display-label list for compatibility; new clients should use `target_coverage` for decisions.

For insufficient results, `reason_codes` can contain:

| Code | Meaning |
| --- | --- |
| `snapshot_document_absent` | The requested document is verified as absent from the bound corpus snapshot. |
| `snapshot_clause_absent` | The requested exact clause is absent from the bound snapshot; a parent clause is not substituted. |
| `retrieval_miss` | A required paired reference never entered the merged candidate pool; for semantic-only targets, no candidate could cover the target. |
| `target_mapping_failure` | A required reference reached the merged candidate pool but did not bind to a final auditable Source; semantic-only targets use the same conservative mapping class when candidates exist. |
| `structure_incomplete` | A requested document subtree has an unresolved missing, duplicate, ordering, or parent/child anomaly. |
| `governance_blocked` | Candidate text exists but fails authority, validation, effective-status, or direct-text requirements. |
| `planner_or_reranker_error` | Planning or evidence review failed and required targets remain uncovered. |
| `knowledge_service_unavailable` | The private knowledge service did not return a usable response within the safe boundary. |
| `decision_integrity_error` | A mandatory snapshot/handshake is missing, or a hash- or runtime-bound deterministic decision failed its integrity check. |
| `exhaustive_research_required` | The question asks for corpus-wide completeness that the synchronous Evidence pool cannot prove; use the structured research recommendation. |

Only `snapshot_document_absent` is an ordinary document-ingestion gap. Retrieval, mapping, structure, governance, service, and decision-integrity failures must not be reported or queued as if the document were simply missing.

### Evidence relations and recommended action

`evidence_relations` uses one-based indices into the final public `sources` array, after trimming and governance. It never exposes or trusts a stale retrieval-candidate index.

- `supports` is derived from audited `target_coverage` and binds a target to its final Sources;
- `limits` and `exception` are emitted only from a governed target role or an explicitly governed relation payload;
- `conflicts` requires a complete approved proof bound to the current corpus snapshot, with a proof ID, conflict/review status, a comparison dimension, and at least two `sides`. Each side separately preserves its `source_indices`, `applicability_scope`, and optional `condition`. Every proof reference must uniquely resolve to one final auditable Source through both a normative locator and an immutable asset locator, with a matching `quote_sha256`.

The raw `governed=true` property is only a transport marker and is never sufficient approval. Claimed candidate/final indices, keyword proximity, wording differences, model inference, or an incomplete payload cannot create a `conflicts` edge. An unresolved comparison remains `conflict_or_uncertain`; a proven `conflicts` relation also forces `manual_review_required=true`. GeoWiki preserves both sides and does not choose a rule for the downstream reviewer.

When automatic use must stop and the next safe step is known, `recommended_action` is an object:

| Field | Meaning |
| --- | --- |
| `code` | Stable action family: `supplement_snapshot`, `repair_retrieval_or_mapping`, `repair_document_structure`, `resolve_governance`, `retry_planning_or_reranking`, `async_research`, or `manual_review`. |
| `method` | Execution lane: `knowledge_governance`, `deterministic_structure_lookup`, `retry_current_request`, `async_research`, or `manual_review`. |
| `reason_codes` | Public reason codes that caused the recommendation. |
| `message` | Human-readable explanation; not a substitute for the stable fields. |
| `endpoint` | Currently `/api/research/tasks` only when asynchronous research is recommended; otherwise `null`. |
| `blocking` | `true` means the caller must not form an automatic normative conclusion before completing the action. |

A synchronous request for a corpus-wide exhaustive list safely returns `exhaustive_research_required` and an `async_research` recommendation unless a governed deterministic structure result already proves completeness. The Evidence endpoint does not create the research task automatically.

### Governed document structure

A question that explicitly identifies one governed standard and one appendix or section can enter the protected `document_structure_lookup` route through the same `POST /api/evidence` endpoint. For example:

```json
{
  "question": "请依据 SYN/T 9002-2099 附录X，完整列出X.1—X.3的合成章节编号和名称"
}
```

The route remains subject to the normal domain gate, authority validation, account rate limit, one-unit Evidence quota, trace, and governance checks. After the document and parent are resolved, it reads one manifest-bound subtree in source order. It does not use Embedding, FTS ranking, fixed-20 truncation, or model reranking to decide which children survive.

For a structure request, `document_structure` contains:

| Field | Contract |
| --- | --- |
| `document_id` | The single governed document from which the subtree was enumerated. |
| `standard_no` | The verified standard number for that document. |
| `parent` | The requested appendix or section parent, such as `附录X`. |
| `expected_range` | The manifest-declared direct-child range, such as `X.1—X.3`. |
| `complete` | `true` only when every expected heading is present exactly once, in source order, mapped to a source unit, and no unresolved structure anomaly remains. |
| `items` | Direct children in source order. Each item has `node_id`, structure `unit_id`, `content_unit_ids`, `clause_no`, `title`, `parent_clause_no`, `level`, one-based `order`, nullable positive `page`, and `node_role`. |
| `anomalies` | Structured missing, duplicate, ordering, scope, mapping, or governance anomalies. Empty when `complete=true`. |

The `unit_id` inside a structure item is the source content-unit locator for that structure node, not the schema-1.0 `Source.unit_id` compatibility field. The parallel `sources` array continues to use the normal schema-1.1 retrieval/content locator split and provides the auditable quotations for those nodes.

A complete structure package can be `ready` only when `complete=true`, every returned structure source passes the direct-evidence invariant, and the normal Evidence target/snapshot gates also pass. `complete=false` returns `answerable=false` with `structure_incomplete`, or `governance_blocked` when document governance is the cause. A mismatched standard or parent never falls back to a known outline.

The local T096 candidate reuses one verified T095 single-document structure asset while binding the repaired Evidence boundary to a new complete import closure. The real standard, parent and expected child range live only in the private Manifest and acceptance suite; `SYN/T 9002-2099` and `X.1—X.3` above are public contract examples, not corpus identities. The authoritative local-acceptance identity is the final Git-ignored T096 Manifest `60086652...c015236` and acceptance record; a changing worktree must not reuse that identity after any bound source changes. The first selectively curated public Git boundary passed `preflight t096`; the current release-gate worktree must form a new clean commit and pass it again before it can be approved. Neither result means T096 has replaced the deployed T094 runtime or authorizes a push/deployment. The contract is intentionally not a bulk corpus-export interface: callers cannot enumerate arbitrary documents, cross-document trees, raw pages, or unrestricted full text through this field.

### Source locator compatibility and auditability

Schema 1.1 makes retrieval and provenance locators explicit:

- `unit_id` retains its schema-1.0 compatibility meaning as the retrieval-leaf locator;
- `retrieval_unit_id` is the explicit retrieval-leaf identifier and should be used for retrieval diagnostics;
- `content_unit_ids` contains the governed source content unit or units behind the retrieval leaf; a cross-page or composed retrieval leaf can map to more than one content unit;
- `chunk_id` remains optional and does not replace content-unit provenance.

Do not assume that `retrieval_unit_id` and a member of `content_unit_ids` are equal. New audit integrations should store all three compatibility fields they receive and use `content_unit_ids` to trace source provenance.

`standard_no` is nullable because some governed official materials, such as service guides, have no standard or document number. Locator requirements depend on the source:

- a numbered standard or official document uses `standard_no` plus `clause_no` or `section_path`;
- an unnumbered official document uses stable `document_id` plus `clause_no` or `section_path`.

Both forms require one document locator and one internal-position locator. A title, URL, or quotation alone is not an auditable reference. Public `authority_refs` remain restricted to numbered `standard_no + clause_no` pairs; callers constrain an unnumbered source through the standalone question and other supported document filters rather than inventing a number.

Every Source exposed by a `ready` response, including optional context, has:

- a non-empty `document_id`;
- a stable retrieval locator and at least one `content_unit_ids` entry;
- a non-empty `chapter` or `section_path`;
- a non-empty direct `quote`;
- direct-text access (`html_text`, `pdf_text`, or governed `ocr_text`);
- an approved service-validation status;
- a current/effective governance status.

Metadata-only, unavailable, unapproved, historical, unlocatable, or otherwise ungoverned background material may remain in internal discovery/diagnostic candidates, but it is removed before the public `ready` boundary. It cannot cover a required target or be mixed into a ready response's `sources`.

Stable locators for private unnumbered materials are not embedded in public source code. A Git-ignored private reference registry maps semantic aliases to snapshot-specific document/position locators. The local T096 candidate contains two governed aliases and four references. Its exact digest is pinned by the selected runtime Manifest and returned knowledge snapshot rather than duplicated as a mutable documentation constant. Missing files, unknown aliases, duplicates, cardinality drift, hash drift, or snapshot mismatch fail closed before retrieval; title search and nearby-document fallback are not used.

### Knowledge snapshot, comparison, and tracing

`knowledge_snapshot` binds the response to an opaque `evidence_runtime_id`, `corpus_snapshot_id`, and `evidence_contract_version`. Those three fields are required, non-empty producer declarations and the minimum ready gate; the Agent does not infer, insert, or repair a missing version. Schema 1.1 also exposes `runtime_manifest_sha256`, `application_version`, asset and algorithm snapshot IDs, retrieval/FTS/vector/structure build IDs and SHA-256 values, the deterministic decision version and SHA-256, the runtime import-closure SHA-256, and `private_reference_registry_sha256`. A field can be `null` when that asset does not participate in the selected runtime; for the T096 structure runtime, all participating fields, including the Manifest and private-reference digests, are expected to be populated. Clients must persist the complete object and compare fields as opaque identities rather than parse build meaning from their strings. Missing/unknown contract versions or any cross-round runtime, corpus, or contract-version conflict fail closed with no `ready` result.

Every retrieval result participating in one bundle must report the same complete snapshot payload. A missing or inconsistent snapshot safely becomes `insufficient_evidence` with `decision_integrity_error`. Pre-retrieval stops such as clarification or out-of-scope classification, a catalog preflight rejection, and a total knowledge-service outage can return the snapshot as `null`. A normal insufficient result retains the snapshot when the knowledge service supplied a consistent identity.

For explicit cross-standard comparison questions:

- `not_applicable`: the request is not a normative comparison;
- `equivalent`: equivalence has deterministic evidence under the same comparison dimension, scope, and conditions;
- `conflict_or_uncertain`: a material conflict exists or equivalence cannot be proved from the governed evidence.

Automatic `equivalent` requires an approved proof bound to the same corpus snapshot, with a comparison dimension, applicability scope, conditions, normalized effect, paired source references, and matching quote hashes. Literal quote equality alone is insufficient because identical wording can operate under different scopes. `conflict_or_uncertain` always sets `manual_review_required=true`. GeoWiki does not compress an unresolved difference into a merged rule. The relation graph described above provides source bindings, but it does not weaken this independent comparison gate.

`request_id` identifies the original public API call and quota/audit record. `trace_id` identifies its internal retrieval trace. Both are returned and written together so operators can trace in either direction. Neither value is an idempotency key; a successful idempotent replay returns the original values unchanged.

### Session and quota semantics

For `/api/evidence`, `session_id` is a caller correlation value only. The endpoint does not read conversation history, does not resolve follow-up pronouns from earlier turns, and does not persist a selectable clarification state. Always send a complete, standalone question. If a clarification is returned, submit a new complete question; `/api/evidence` does not accept `clarification_id` and `option_id`.

A ready or in-scope insufficient-evidence result consumes one basic quota unit. Clarification and out-of-scope results do not consume quota. A clarification response must be shown to the caller or replaced by a new, complete question; the current evidence request contract does not accept a stored clarification selection.

### POST idempotency

`POST /api/evidence` and `POST /api/research/tasks` accept an optional `Idempotency-Key` header. The key must contain 1 to 128 visible ASCII characters with no whitespace. Its scope is the authenticated identity plus the exact endpoint; only its SHA-256 digest is stored in the application SQLite database.

For 24 hours after completion:

- the same key and the same validated request body replay the original HTTP status and original JSON, with `Idempotency-Replayed: true`;
- replay does not invoke the model, consume or reserve quota again, create another task, or schedule a task again;
- the same key with a different request body returns HTTP 409 and `detail.code=IDEMPOTENCY_KEY_REUSED`;
- a retry while the first matching request is still running returns HTTP 409 and `detail.code=IDEMPOTENCY_REQUEST_IN_PROGRESS`, with `Retry-After: 2`;
- an invalid key returns HTTP 400 and `detail.code=INVALID_IDEMPOTENCY_KEY`;
- a system exception refunds any quota reservation and releases the unfinished idempotency claim so the caller can safely retry.

After the 24-hour record expires, the key can start a new request. Omitting the header preserves the previous non-idempotent behavior. Semantically similar but byte-different questions are not assumed to be the same request; reuse the same validated body when retrying a timeout.

### Schema 1.0 to 1.1 compatibility

The route, legacy core request fields, four status values, lack of an `answer` field, and legacy `unit_id` behavior remain compatible. Schema 1.1 changes the literal `schema_version`, adds audit fields and governed filters, and now rejects unknown request fields that schema 1.0 silently ignored. Clients that send speculative fields, reject unknown response properties, or pin `schema_version="1.0"` must be upgraded before deployment. Recommended migration:

1. Continue reading `unit_id`, but also persist `retrieval_unit_id` and `content_unit_ids`.
2. Replace a `has_clause_level_evidence`-only gate with the full `ready + answerable + !manual_review_required` gate.
3. Use `target_coverage` and `reason_codes` for machine decisions; keep `missing_evidence` only as display compatibility.
4. Persist `knowledge_snapshot`, `request_id`, and `trace_id` with the downstream review record.
5. Treat absent optional fields as an older/error/pre-retrieval response, but never accept a `ready` response without its required snapshot and auditable covered sources.
6. Use only documented paired filters, inspect `applied_filters`, and treat HTTP 422/409 as a contract or scope error rather than retrying with a wider query.
7. Generate and persist an `Idempotency-Key` before the first Evidence or research-create attempt; reuse it only with the same validated request body.

## POST /api/ask

The browser has one question entry point and always calls this endpoint. The
server automatically returns either a synchronous `AskResponse` for direct
verification or a `ResearchTaskResponse` for asynchronous comprehensive
research. Clients must branch on the presence of `task_id`; users do not need
to choose a basic/deep mode before asking. API-key callers retain the
synchronous answer contract for compatibility, while the explicit research
endpoints remain available below.

Authentication:

```text
X-API-Key: your-api-key
```

or:

```text
Authorization: Bearer your-api-key
```

### Request

```json
{
  "question": "请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。",
  "session_id": "optional-session-id",
  "filters": {
    "domain": "mineral_resources",
    "document_types": ["standard", "specification"]
  }
}
```

`/api/ask` accepts the same governed `AskFilters` object and strict unknown-field validation as Evidence. Explicit question/filter authority conflicts return the same HTTP 409 `AUTHORITY_SCOPE_CONFLICT`. Because `AskResponse` does not expose `applied_filters`, downstream automated reviewers that require a machine-auditable filter acknowledgement should use `/api/evidence`.

### Response

```json
{
  "answer": "根据当前知识库检索结果，...",
  "session_id": "session-id",
  "request_id": "req_xxx",
  "trace_id": "trace_xxx",
  "status": "answered",
  "mode": "basic",
  "quota_cost": 1,
  "sources": [
    {
      "document_id": "stable-document-id",
      "unit_id": "stable-retrieval-unit-id",
      "retrieval_unit_id": "stable-retrieval-unit-id",
      "content_unit_ids": ["stable-content-unit-id"],
      "title": "合成规范甲",
      "standard_no": "SYN/T 9001-2099",
      "chapter": "1.2.3",
      "section_path": "第1章/1.2.3",
      "page": 1,
      "quote": "1.2.3 合成直接证据，仅用于公开合同示例。",
      "score": 0.92,
      "source_type": "official_fulltext",
      "text_access": "pdf_text",
      "validation_status": "approved_for_service",
      "effective_status": "current",
      "url": "https://example.invalid/synthetic-source"
    }
  ],
  "retrieval": {
    "full_text_hits": 5,
    "vector_hits": 8,
    "graph_hits": 0,
    "web_hits": 1,
    "direct_evidence_hits": 3,
    "retrieval_rounds": 1,
    "planner_used": true,
    "reranker_used": true,
    "ann_used": false,
    "planner_ms": 4200.0,
    "knowledge_ms": 800.0,
    "reranker_ms": 9200.0,
    "synthesis_ms": 0.0,
    "total_ms": 14200.0
  },
  "limitations": {
    "has_clause_level_evidence": true,
    "notes": []
  },
  "reason_codes": [],
  "knowledge_snapshot": {
    "evidence_runtime_id": "opaque-runtime-id",
    "corpus_snapshot_id": "opaque-corpus-snapshot-id",
    "evidence_contract_version": "1.1",
    "runtime_manifest_sha256": "opaque-runtime-manifest-digest",
    "runtime_import_closure_sha256": "opaque-import-closure-digest",
    "private_reference_registry_sha256": "opaque-private-reference-registry-digest"
  },
  "knowledge_gap_task": null,
  "confidence": "medium",
  "query_classification": {
    "version": "1.0",
    "primary_intent": "clause_lookup",
    "output_shape": "clause_answer"
  },
  "quota": {
    "date": "2026-07-11",
    "daily_limit": 10,
    "bonus": 0,
    "effective_limit": 10,
    "used": 1,
    "reserved": 0,
    "remaining": 9,
    "consumed": true,
    "consumed_units": 1
  }
}
```

The basic endpoint atomically reserves one quota unit before in-scope processing. `answered`, `insufficient_evidence`, and `queued_for_enrichment` consume it. `out_of_scope` and `clarification_required` stop before reservation; an unhandled system error releases an existing reservation. Browser sessions and every API Key owned by the same user share one account quota.

`/api/ask` and `/api/evidence` use the same schema-1.1 `Source`, `reason_codes`, `knowledge_snapshot`, `request_id`, and `trace_id` semantics. `/api/ask` does not return `target_coverage`, `document_structure`, or normative-comparison fields; downstream agents that require a machine-readable evidence decision should call `/api/evidence`.

For a registered account, `/api/ask` treats `session_id` as a conversation identifier and can use up to four recent user questions to contextualize a follow-up. It also persists structured clarification state. This behavior is intentionally different from `/api/evidence`, where `session_id` is correlation-only and every question must be standalone. A legacy service credential without an owning account does not receive account conversation history or account quota state.

If the question has materially different professional interpretations, the service responds before quota reservation and KB retrieval:

```json
{
  "answer": "我目前理解为：采空区怎么处理？\n\n当前问题存在多个会影响检索范围的专业方向。",
  "session_id": "session-id",
  "request_id": "req_xxx",
  "status": "clarification_required",
  "mode": "basic",
  "quota_cost": 0,
  "clarification": {
    "clarification_id": "clarify_xxx",
    "parent_request_id": "req_xxx",
    "pending_slot": "application_type",
    "resolved_slots": {},
    "interpreted_question": "采空区怎么处理？",
    "reason": "不同处理目标会对应不同标准和条款范围。",
    "allow_free_text": true,
    "options": [
      {
        "option_id": "option_1",
        "label": "稳定性评价",
        "question": "采空区稳定性评价应依据哪些标准？",
        "description": "关注稳定性评价与监测。"
      },
      {
        "option_id": "option_2",
        "label": "积水治理",
        "question": "采空区积水治理应依据哪些标准？",
        "description": "关注积水调查与治理。"
      }
    ]
  },
  "quota": {
    "date": "2026-07-13",
    "daily_limit": 10,
    "bonus": 0,
    "effective_limit": 10,
    "used": 0,
    "reserved": 0,
    "consumed": false,
    "consumed_units": 0,
    "remaining": 10
  }
}
```

Clients should present `clarification.options`, let the user choose or provide free text, then submit the structured selection. Preferred request contract:

```json
{
  "clarification_id": "clarify_xxx",
  "option_id": "option_1"
}
```

The service persists the original question and previously resolved slots, so multi-level clarification such as `办理类型 -> 变更子类型` does not lose context. Free-text clarification remains backward compatible: submit a new complete `question`. The confirmation response does not call KB retrieval, enqueue enrichment, create a deep-research task, or consume quota. `POST /api/research/tasks` accepts the same `clarification_id` and `option_id` fields and may return HTTP 200 with another clarification response instead of HTTP 202.

`status` suggested values:

- `answered`: 已根据证据回答。
- `insufficient_evidence`: 问题属于服务范围，但没有条款级证据。
- `out_of_scope`: 问题不属于矿产资源标准规范相关服务范围。
- `queued_for_enrichment`: 旧版兼容枚举；Evidence 1.1公共读主链不再产生该状态或隐式创建补库任务。
- `clarification_required`: 问题存在会改变检索范围或结论的歧义，等待用户确认；本次不扣次数。

When `status=out_of_scope`, the service must not call KB retrieval, web supplement, OCR, multimodal parsing, or long LLM reasoning. It returns a fixed refusal message, does not create a knowledge-gap task, and does not consume the daily quota. Account/IP/API-Key rate limiting and audit logging still apply.

`source_type` allowed values:

- `local_kb`
- `official_metadata`
- `official_fulltext`
- `official_visual`
- `third_party_candidate`
- `unavailable`

`text_access` allowed values:

- `metadata_only`
- `html_text`
- `pdf_text`
- `image_ocr_required`
- `ocr_text`
- `unavailable`

When `has_clause_level_evidence` is `false`, the answer must not present a normative conclusion as if it came from standard正文. As in the Evidence contract, a `true` value only confirms the presence of at least one auditable clause-level source; it does not by itself prove that every required target is covered.

The Evidence 1.1 public Ask/Evidence read path does not call the web supplement module when local evidence is insufficient. A separately authorized knowledge-governance workflow may later:

1. Use the LLM only to extract likely standard numbers/names for search.
2. Verify candidates against official platforms such as `std.samr.gov.cn` and `nrsis.org.cn`.
3. Return official metadata or reader links in `sources`.
4. Keep `has_clause_level_evidence=false` unless retrievable正文 evidence is available.
5. If OCR or page parsing is triggered, store the result as a candidate record first; do not add it to the service-visible KB scope until admin approval.

MVP public-read behavior is non-mutating. `ENABLE_SYNC_WEB_SUPPLEMENT` is retained as a legacy configuration field but does not authorize `/api/ask` or `/api/evidence` to perform synchronous web search, candidate writes, OCR, or task creation. A verified `snapshot_document_absent` or `snapshot_clause_absent` returns `recommended_action.code=supplement_snapshot`; retrieval miss, target-mapping failure, structure anomaly, governance block, service outage, and decision-integrity error receive their own action lanes.

For compatibility, the response schema still contains `knowledge_gap_task`, but public Ask/Evidence requests return:

```json
{
  "knowledge_gap_task": null,
  "reason_codes": ["snapshot_document_absent"],
  "recommended_action": {
    "code": "supplement_snapshot",
    "method": "knowledge_governance",
    "blocking": true
  }
}
```

Persistent knowledge-gap tasks or candidate records may be created only through a separately defined, authenticated governance workflow with its own idempotency rules. They are never a side effect of a public read request. Out-of-scope questions and non-ingestion failures must not be collected as ordinary document-demand signals.

## Deep Research Tasks

Comprehensive research is a persistent asynchronous workflow for cross-document review, completeness checks, differences, and complex condition analysis. The browser normally enters it automatically through `/api/ask`; these explicit task routes remain a compatibility contract for API clients. The workflow does not expose private knowledge endpoints or raw KB assets.

### Create

```text
POST /api/research/tasks
Idempotency-Key: client-generated-visible-ascii-key
Content-Type: application/json
```

```json
{
  "question": "请比较SYN/T 9001-2099与SYN/T 9002-2099对合成审查步骤的示例差异。",
  "session_id": "optional-conversation-id",
  "source_request_id": "optional-basic-request-id"
}
```

A new task reserves three quota units. When `source_request_id` identifies the same user's same basic question in the same conversation and that basic request consumed one unit, the server reserves only two additional units. Clients cannot grant this adjustment themselves. The request also accepts the governed `filters` contract described for Evidence and rejects unknown fields with HTTP 422.

The optional `Idempotency-Key` uses the common 24-hour contract above. Replaying a completed create request returns the original HTTP 202 task response and does not reserve quota, create a second task, or schedule the task again. A clarification response is stored and replayed with its original HTTP 200 status.

HTTP 202 response:

```json
{
  "task_id": "research_xxx",
  "request_id": "req_xxx",
  "status": "queued",
  "mode": "deep",
  "quota_cost": 3,
  "reserved_quota_units": 3,
  "progress": {
    "stage": "queued",
    "percent": 0,
    "message": "任务已进入队列。",
    "examined_documents": 0,
    "total_documents": 0,
    "evidence_documents": 0
  },
  "result_available": false,
  "quota": {
    "used": 0,
    "reserved": 3,
    "remaining": 7,
    "consumed": false,
    "consumed_units": 0
  }
}
```

### Poll And Read Result

Poll `GET /api/research/tasks/{task_id}`. Active stages are `queued`, `planning`, `retrieving`, and `analyzing`. Terminal states are `completed`, `partial`, `insufficient_evidence`, `failed`, and `cancelled`.

When `result_available=true`, request `GET /api/research/tasks/{task_id}/result`. The result contains:

- A Markdown conclusion and comparison matrix without a repeated quote list after the table.
- Direct evidence snippets and official links in the structured `sources` array.
- `examined_documents`, `total_documents`, `evidence_documents`, candidate truncation, and KB snapshot.
- Final quota settlement with `consumed_units`.

The browser exposes `sources` under the collapsed citation panel. API clients should render that structured field separately instead of concatenating the same quotes after the Markdown table. Normative-reference inventory chunks are excluded from substantive comparison unless the question explicitly asks which standards are cited.

`completed`, `partial`, and `insufficient_evidence` consume the reserved deep-mode units. A system `failed` task is refunded. `POST /api/research/tasks/{task_id}/cancel` is allowed only while the task remains `queued`; queued cancellation refunds the reservation.

Only one active deep task is allowed per user. An additional creation request returns HTTP 409 with `ACTIVE_RESEARCH_TASK_EXISTS`.

## POST /api/feedback

### Request

```json
{
  "session_id": "session-id",
  "rating": "unsatisfied",
  "question": "请比较SYN/T 9001-2099与SYN/T 9002-2099对合成审查步骤的示例差异。",
  "reason": "answer_too_vague",
  "comment": "需要明确列出两份合成文件的示例差异"
}
```

`rating` values:

- `satisfied`
- `unsatisfied`

`reason` suggested values:

- `wrong_standard`
- `wrong_clause`
- `missing_evidence`
- `quote_too_long`
- `answer_too_vague`
- `format_issue`
- `other`

API clients should store the `session_id` returned by `/api/ask` and submit feedback against that ID. This lets the service collect blind spots for later targeted retrieval, chunking, and prompt/rule improvements.

Clients should also send the returned `request_id` so feedback can be tied to the exact answer within a multi-message conversation.

### Response

```json
{
  "ok": true,
  "feedback_id": "fb_xxx",
  "review_lane": "kb_review",
  "status": "open"
}
```

Unsatisfied feedback is classified into `product`, `kb_review`, or `manual_review`. Administrators can list it with `GET /api/admin/feedback` and update workflow state through `POST /api/admin/feedback/{feedback_id}/status`. Knowledge-content changes require KB/admin review; the feedback endpoint never writes directly into the private KB.

## GET /api/standards

查询知识库中是否已有某个标准。

Authentication is the same as `/api/ask`.

### Request Query

```text
q=合成规范
standard_no=SYN/T 9001-2099
status=current
text_access=ocr_text
page=1
page_size=20
```

### Response

```json
{
  "items": [
    {
      "document_id": "doc-001",
      "title": "合成规范甲",
      "standard_no": "SYN/T 9001-2099",
      "document_type": "industry_standard",
      "status": "current",
      "source_type": "official_visual",
      "text_access": "ocr_text",
      "validation_status": "parsed",
      "can_answer": true,
      "publish_date": "2099-01-01",
      "implementation_date": "2099-02-01",
      "ingestion_time": "2026-07-08T00:00:00+08:00"
    }
  ],
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total": 1
  }
}
```

## GET /api/usage

查询当前账号的每日配额、调整记录、调用量和限流配置。网页会话和该账号创建的全部 API Key 共用同一配额。

Authentication is the same as `/api/ask`.

### Response

```json
{
  "scope": "account",
  "rate_limit": {
    "enabled": true,
    "limit_per_minute": 30,
    "backend": "redis"
  },
  "quota_policy": {
    "mode": "daily_account_quota_units",
    "timezone": "Asia/Shanghai",
    "web_and_api_keys_shared": true,
    "system_errors_refunded": true,
    "out_of_scope_not_consumed": true,
    "basic_cost": 1,
    "deep_cost": 3,
    "basic_to_deep_additional_cost": 2
  },
  "usage": {
    "quota": {"daily_limit": 10, "bonus": 0, "effective_limit": 10, "used": 2, "remaining": 8},
    "total_calls": 2,
    "consumed_calls": 2,
    "consumed_units": 2,
    "adjustments": []
  }
}
```

An exhausted daily quota returns HTTP 429 with code `DAILY_QUOTA_EXCEEDED` and the current quota snapshot.

When the per-key rate limit is exceeded, API endpoints return:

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

## Administrator Endpoints

Administrator routes require an authenticated admin browser session.

Set the persistent daily limit:

```json
POST /api/admin/users/{user_id}/daily-limit
{
  "daily_limit": 20,
  "reason": "扩大专项测试范围"
}
```

Add requests for today, or pass an optional `date` in `YYYY-MM-DD` form:

```json
POST /api/admin/users/{user_id}/quota
{
  "extra_requests": 5,
  "reason": "增加本轮测试次数"
}
```

Both operations append an immutable quota-adjustment record containing the operator, target user, date, reason, and count change.

Feedback triage:

```text
GET  /api/admin/feedback?status=open&review_lane=kb_review
POST /api/admin/feedback/{feedback_id}/status
```

The status update body accepts `open`, `in_progress`, `kb_review`, `resolved`, `dismissed`, or `closed`, plus an optional `resolution_note`.

Domain lexicon governance:

```text
GET  /api/admin/lexicon
POST /api/admin/lexicon/candidates
PUT  /api/admin/lexicon/candidates/{candidate_id}
POST /api/admin/lexicon/preview
POST /api/admin/lexicon/candidates/{candidate_id}/review
POST /api/admin/lexicon/entries/{lexicon_id}/status
```

Candidate creation and update accept the governed expression, canonical term, intent/domain labels, aliases, positive expansions, negative terms, evidence-required patterns, required/forbidden context, positive/hard-negative examples, independent domain-gate and intent switches, priority, risk, source, and `draft`/`pending` status.

Preview requests include the saved `candidate_id`, a test query, and the current candidate payload. The response compares current and proposed domain-gate, intent, retrieval-expansion, and evidence-pattern behavior, then reports every positive/negative example check. A preview is approval-ready only when the submitted payload matches the saved candidate and all examples pass.

Approval requires `status=pending`, positive examples, hard-negative examples, a current successful preview, and a non-empty review note. Any behavior-changing update invalidates the previous preview. Approval atomically publishes the governed runtime lexicon; entry disable/activate operations also require a reason and are audited. These administrator APIs never expose the private knowledge base.

## POST /api/uploads

> Planned contract — not implemented in the current FastAPI application.
> Clients must not call the upload or review routes in this section.

用户上传资料。上传资料默认进入上传用户的私有库。

### Response

```json
{
  "upload_id": "upload-001",
  "status": "uploaded",
  "visibility": "private"
}
```

## POST /api/uploads/{upload_id}/submit-review

> Planned contract — not implemented in the current FastAPI application.

用户申请将上传资料提交管理员审核。审核通过后才能进入受控服务可检索范围；知识库本体不对外公开。

### Response

```json
{
  "review_id": "review-001",
  "status": "review_pending"
}
```

## POST /api/admin/reviews/{review_id}/decision

> Planned contract — not implemented in the current FastAPI application.

管理员审核用户上传资料。

### Request

```json
{
  "decision": "approved_for_service",
  "comment": "来源和版本已核验"
}
```

### Response

```json
{
  "ok": true,
  "status": "approved_for_service"
}
```

## Candidate Staging

联网补充、官方阅读器 OCR、网页解析或用户问题触发的新材料，默认进入候选暂存区。

当前知识库服务提供：

```text
POST /knowledge/candidates
GET /knowledge/candidates
```

当前 v4 服务只实现候选创建和列表。候选暂存库不属于答案检索语料，当前也没有通过该接口自动晋级、修改正式知识库或重建索引的能力。任何候选治理和正式入库都必须经过独立、受审计的 KB 流程。

## Internal Knowledge Service Contract

后端调用知识库服务时，建议先约定统一接口。These routes are internal only and should be bound to localhost, private network, service mesh, or a firewall-protected backend segment:

```text
GET  /knowledge/health
POST /knowledge/search
POST /knowledge/research/corpus
GET  /knowledge/standards
GET  /knowledge/documents/{document_id}
GET  /knowledge/chunks/{chunk_id}
POST /knowledge/candidates
GET  /knowledge/candidates
```

返回候选证据，不直接返回最终自然语言答案。

本仓库提供 `mining_qa.mock_kb:app` 用于模拟上述接口，便于真实知识库接入前进行 API 回归测试。
