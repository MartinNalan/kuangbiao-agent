# T096 Public Release Boundary

This document defines the Git boundary for the locally accepted T096 runtime.
It does not authorize a cloud deployment or a GitHub push.

## Included

The public release commit may contain:

- the production Python files bound by the T096 import closure;
- the T095/T096 Store and import-closure contracts required to load that
  runtime;
- the private-reference registry loader, but not the ignored registry data;
- the deployment-approval validator and the guarded deployment workflow;
- the standard-library-only cutover backup verifier, which contains no cloud
  address, credential, knowledge text or private expected answer;
- standard-library-only production-bundle, runtime-dependency and remote
  cutover-lock verifiers, including the read-only
  `scripts/verify_deployment_record.py` rollback-binding verifier;
- the standard-library-only, network-free
  `scripts/export_t096_production_audit.py` two-phase production audit
  exporter; it reads only the fixed deployed application paths and emits
  de-identified, no-replace audit artifacts;
- a private-suite bundle builder, Git-boundary inventory tool and inert-by-
  default online acceptance runner; none of these tools contains the private
  suite itself;
- generic structure parsing and v4 build compatibility code;
- `.env.example`, public API/architecture/runbook documentation and this
  boundary record;
- synthetic structure, deployment-approval, activation and timeout-resilience
  tests that contain no private corpus text, observed questions or stable
  private evidence IDs.

The newly tracked production modules are:

```text
src/mining_qa/deployment_approval.py
src/mining_qa/document_structure.py
src/mining_qa/evidence_contract.py
src/mining_qa/private_reference_registry.py
src/mining_qa/structure_parsing.py
src/mining_qa/v4_retrieval_store_t095.py
src/mining_qa/v4_retrieval_store_t096.py
src/mining_qa/v4_runtime_t095_contract.py
src/mining_qa/v4_runtime_t096_contract.py
```

The runtime Manifest itself remains private and Git-ignored. Its SHA-256 can
be published as an opaque release identity; it does not expose the Manifest or
the bound private assets.

## Excluded

The following remain outside the public release commit:

- `.env`, `.cloud.env`, approval records, passwords, tokens and keys;
- every file under `data/`, including corpus databases, runtime Manifests,
  private registries, FTS databases, vectors, reports, OCR and source files;
- original standards, PDFs, page images, OCR output and knowledge-base body;
- Gold/QA answer contracts, real evidence mappings, observed user questions,
  sealed holdouts, real-candidate reports and historical A/B fixtures;
- tests derived from admissibility-review or other observed business questions,
  even when their evidence payloads use synthetic placeholder text;
- KB repair, official-source recovery, OCR and corpus-mutation scripts;
- historical T090/T092 Stores and experimental retrieval runners;
- private T095/T096 structure, runtime, vector and quantitative acceptance
  tests that require ignored knowledge assets;
- coordination prompts/status/questions and unrelated project documents.

Excluded local files are preserved in the worktree. They are not deleted,
staged or silently rewritten by this boundary operation.

## Deployment rule

Preflight requires every file in the T096 production import closure to be
Git-tracked and hash-identical to the accepted private Manifest. Deployment is
stricter: the tracked production scope (`src`, `scripts`, `deploy`, `web`,
`schemas`, `requirements.txt`, and `pyproject.toml`) must be clean in both the
index and working tree before cloud configuration is read. This prevents an
unrelated tracked edit from riding along with a release.

Only files returned by `git ls-files` in the public production scope are
eligible for code synchronization. Private runtime assets are transferred
separately from the explicit hash-pinned Manifest asset list after independent
deployment authorization.

External T096 approval uses schema `geowiki.t096-deployment-approval.v2` and
binds the full Git commit plus the canonical path/mode/byte-hash production
bundle. The bundle covers every tracked file in the production scope, including
`scripts/deploy_v4_cloud.sh`, `scripts/v4_cutover_backup.py`,
`scripts/verify_production_bundle.py`, `scripts/deployment_lock.py`,
`scripts/verify_runtime_dependencies.py`,
`scripts/verify_deployment_record.py`,
`scripts/export_t096_production_audit.py`,
`scripts/validate_t096_online_acceptance.py`, and
`src/mining_qa/deployment_approval.py`; these operational files are not part of
the 63-file knowledge Runtime import closure, but they may not sit outside the
approved release identity. The ignored approval contains a real owner name and
time window supplied externally. Public code validates the record but does not
embed an owner, signature, approval file or cloud target secret.
The approval and all its parent paths reject symlinks; the file is a mode-0600
external record with duplicate JSON keys forbidden and a validity window of no
more than 24 hours. It binds the SHA-256 of the private online acceptance case
specification and the digest obtained by a separately authorized read-only
remote dependency inspection. Deployment performs no `pip install`, repeats
approval/dependency verification at the cutover boundaries, and permanently
consumes the approval when it atomically obtains the root-owned global lock.
The real cases and expected evidence stay outside Git.

The remote target receives the approved non-secret path-and-byte manifest. A
pre-stop scan rejects stale source/config/static files outside that manifest;
only canonical PEP 3147 `.pyc` files directly below `__pycache__` are ignored.
Arbitrary cache entries and unapproved empty directories fail. Two full remote byte
checks run before service enablement. No recursive `--delete` is used: an
unexpected remote source fails closed for explicit owner-reviewed cleanup, and
the accepted bundle manifest is retained as a later audit baseline.

The cutover backup contains private Runtime bytes only on the target server,
under a mode-0700 backup directory. The public helper contains validation and
copy logic, not those bytes. Persistent cutover records contain only opaque
digests, Runtime IDs, the backup Manifest's declared anchor, dependency and
stopped/pre-public SQLite logical snapshot identities, and acceptance state;
real online test questions and expected evidence remain in a separately
controlled private fixture and never enter this public boundary.

`scripts/validate_t096_online_acceptance.py` is network-inert unless
`--execute` is explicitly supplied. Validate-only does not consume quota. An
authorized first execution writes a mode-0600
`pending_internal_trace_audit` report and exits with code 3; it must not be
replayed merely to finish acceptance. Operators use the deployed, bundle-pinned
production exporter to open the audit window before that execution and to emit
authoritative read-only usage/retrieval/state exports plus Trace Audit v2
afterward; an offline template is not a substitute. `--finalize-report` then
produces the final report without another API call. The Git-ignored case
specification, pending report, exports, trace audit and final report remain
private; public release records retain only their SHA-256 identities and
aggregate outcomes.

Online acceptance has six ordered stages: validate-only, production-side
`begin`, one authorized network execution, production-side `finish`, offline
report finalization, and offline promotion. `begin` must run immediately before
the network execution; it binds an externally anchored pending deployment
record, its fixed bundle companion, the deployed exporter and the state/log
prefixes. `finish` accepts only the independently retained window and pending-
report SHA-256 values and emits usage, retrieval and state exports plus Trace
Audit v2. That audit binds the deployment record, canonical bundle file,
exporter, window, quota ledger and request/trace records. Its formal-KB state is
an aggregate over every artifact declared by the frozen Runtime Manifest, with
the corpus checked separately. If the deployed exporter, fixed paths,
authoritative logs or any Manifest artifact are unavailable, promotion is
blocked; client-side inference, a manually filled template or replaying the
question suite is not an audit substitute. The original
`<deployment_id>.json` record remains permanently pending and is never rewritten.
Only a separately created, atomic no-replace
`<deployment_id>.accepted.json` sidecar represents final production acceptance.
Promotion requires two independently retained external SHA-256 anchors: the
pending deployment-record digest and the accepted-report digest. It also binds
the retained production bundle, backup Manifest, approval, approved private
suite, pending report, trace audit and request/trace correlation. An accepted
report without that sidecar is not an accepted deployment. The complete command
sequence is in `deploy/README.md`.

Explicit rollback uses the guarded syntax:

```bash
bash scripts/deploy_v4_cloud.sh rollback BACKUP_ID \
  --deployment-record-sha256 SHA256
```

Before stopping services, that workflow invokes
`scripts/verify_deployment_record.py` to bind the independently anchored pending
record to its production-bundle companion and the backup Manifest plus its
retained digest. The verifier is read-only and does not grant deployment
acceptance; the accepted sidecar remains the only final acceptance state.
