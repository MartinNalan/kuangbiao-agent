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
