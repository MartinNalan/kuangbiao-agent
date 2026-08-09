# Cloud Deployment

The current single-server deployment uses:

- Nginx on public port 80.
- QA API and web app on `127.0.0.1:18080`.
- Private KB service on `127.0.0.1:18081`.
- Redis for rate limiting.
- SQLite application and KB databases under `/opt/geowiki/data/`.

The Nginx configuration explicitly returns 404 for `/knowledge/*`.

The application directory is `/opt/geowiki`. The retained Linux service user
`kuangbiao` and systemd unit names `kuangbiao-api.service` /
`kuangbiao-kb.service` are compatibility identifiers, not old application
paths. Do not migrate those identities merely to rename the project.

## Versioned v4 deployment profiles

The deployment script has no implicit runtime. Every validation or deployment
must name one of these profiles:

- `t094`: the currently deployed production identity,
  `v4-hybrid-fixed20-p1fix-t094-v1`. The current T096 worktree is no longer
  compatible with its pinned Python import closure and cannot redeploy it;
- `t096`: the locally accepted post-retest candidate,
  `v4-hybrid-fixed20-structure-t096-v1`, Manifest SHA-256
  `60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236`.
  It is not deployed merely because it is the repository's local default.

Run a local-only preflight before considering a cutover:

```bash
bash scripts/deploy_v4_cloud.sh preflight t096
```

`preflight` validates the selected Manifest, every declared private artifact,
the complete Python import closure and Git tracking. It does not read
`.cloud.env`, create an SSH control socket, connect to the server, upload data
or change any service. Omitting the profile or supplying an unknown profile is
an error; the script never guesses which runtime to deploy.

T094 reuses the seven accepted T092 private retrieval assets byte-for-byte and
keeps `TECHNICAL_SUFFICIENCY_DECISION_VERSION=t092`. Do not run `preflight t094`
or `deploy t094` from this T096 worktree: files inside the T094 import
closure have changed, so the pinned T094 Manifest correctly fails closed. A
fresh T094 deployment is permitted only from a separately frozen T094 release
package whose complete source closure and private assets have been
independently hash-verified.

T096 reuses the accepted T095 corpus, retrieval units, FTS, Qwen vectors, row
mapping and structure assets, and adds the snapshot-bound private reference
registry. The current locally accepted Manifest is byte-stable across repeated
builds; any later runtime-source change requires a fresh Manifest and complete
regression. At the recorded local-acceptance baseline, the selectively curated
public Git boundary tracked every T096 closure file and passed local
`preflight t096`; excluded private, experimental and historical files remained
untracked. Any subsequent release-gate edit requires a fresh preflight after the
release commit is formed. Neither a prior nor a fresh preflight authorizes a
commit, push or deployment.

Before a production-cutover approval is created, an owner may separately
authorize the read-only dependency inspection below. It requires a clean
prospective release,
connects as remote root, performs no installation or file write, verifies that
the existing production tree and virtual environment are safe for the later
read-only-to-root sealing transition, and prints only the normalized dependency
digest. If remote `requirements.txt` differs from the prospective release, or
the current virtual environment contains an unsafe link, special node or
non-sealable mode, inspection fails and remediation must use a separate approved
maintenance workflow:

```bash
bash scripts/deploy_v4_cloud.sh inspect-dependencies t096 \
  --confirm-read-only-remote-inspection
```

A T096 production cutover requires a separate approval, the exact confirmation
argument and an external approval record bound to the accepted Manifest hash:

```bash
bash scripts/deploy_v4_cloud.sh deploy t096 --confirm-t096-production-cutover \
  --approval-file /absolute/path/to/t096-deployment-approval.json
```

The immutable runtime Manifest keeps its build-time authorization flags false;
it must never be edited in place after acceptance. The external approval uses
schema `geowiki.t096-deployment-approval.v2`. It binds the full Git commit, a
canonical production-bundle SHA-256, Runtime/Manifest/import-closure/corpus
identities, the inspected remote virtual-environment dependency SHA-256, the
approved private online-acceptance suite SHA-256, target
environment, approval identity and validity window. Its
`actions` must explicitly authorize deployment, cloud activation and service
restart. The file and every parent path must be free of symlinks; it must be a
regular file with mode 0600, contain no duplicate JSON keys, and must not
be Git-tracked, and may be valid for
at most 24 hours. Approval identity fields reject control characters and
unbounded values. The script validates it before
reading `.cloud.env` or opening a network connection, requires at least 30
minutes remaining initially, and revalidates the same record/identity with at
least 15 minutes remaining before stop and five minutes before enablement. It
prints only its
SHA-256 into the deployment record. This separates immutable runtime identity
from mutable operational approval and avoids an authorization deadlock.

The production-bundle digest is not a Git tree hash. It is the SHA-256 of
canonical JSON schema `geowiki.git-production-bundle.v2`, whose `files` array
contains every Git-tracked file under `src`, `scripts`, `deploy`, `web`,
`schemas`, `requirements.txt` and `pyproject.toml`, sorted by path, with the
SHA-256 and Git mode (`100644` or `100755`) of the exact bytes that deployment
transfers. Local and remote files must have the corresponding `0644`/`0755`
mode and may never grant group/other write access. The approval must be
created only after that tracked scope is clean and committed. Preflight prints
the resulting commit, bundle, Manifest, closure and corpus identities; the
deploy command recomputes them twice before credentials are read. In deploy
mode every regular-file byte is also checked against its Git index blob while
the index is proven equal to `HEAD`; production-scope symlinks are rejected.

A v2 approval has this exact shape. Placeholder identities and owner names are
not valid approvals:

```json
{
  "schema_version": "geowiki.t096-deployment-approval.v2",
  "approval_id": "<unique-id>",
  "approved_by": "<authorized-owner>",
  "approved_at": "<ISO-8601-with-timezone>",
  "expires_at": "<ISO-8601-with-timezone>",
  "runtime_profile": "t096",
  "target_environment": "geowiki-cloud-production",
  "runtime_id": "v4-hybrid-fixed20-structure-t096-v1",
  "git_commit": "<40-character-full-commit>",
  "production_bundle_sha256": "<64-character-digest>",
  "runtime_manifest_sha256": "<64-character-digest>",
  "runtime_import_closure_sha256": "<64-character-digest>",
  "corpus_sha256": "<64-character-digest>",
  "runtime_dependency_sha256": "<SHA-256-from-authorized-read-only-inspection>",
  "online_acceptance_suite_sha256": "<SHA-256-of-private-approved-case-spec>",
  "actions": {
    "deployment_authorized": true,
    "cloud_activation_authorized": true,
    "service_restart_authorized": true
  }
}
```

The validator proves scope, hashes and time validity; it does not authenticate
the human name in `approved_by`. The code owner must deliver the approval
through an access-controlled external channel. GeoWiki does not fabricate an
approval or treat a locally editable placeholder as an owner signature.

For an eligible, closure-valid release profile, the workflow preserves remote
secrets, account/provider settings and the live application/candidate
databases. Before stopping a service it proves that the live predecessor is
the expected T094 Runtime, checks its Manifest, complete source closure and
every private asset, checks disk capacity, and creates a mode-0700,
self-contained `BACKUP_ID`. That package contains code, `.env`, systemd units,
the complete old Runtime asset set, consistent application/candidate SQLite
snapshots, dependency state and a full virtual-environment archive. Every
file hash, tar member and SQLite database is verified before cutover can
continue. The selected runtime and shared `TechnicalSufficiencyDecision`
version remain one fail-closed pair. Deployment transfers only Git-tracked
application code plus the selected Manifest and its explicit hash-pinned
private assets. The predecessor is not allowed to self-report its identity:
the local and remote T094 Manifest must match the frozen SHA-256
`a396b105b9695366a7e23036299190624be6df55f77b45787b71e1fe212d81ee`,
closure `e4a145a1ad5e92b60b5cec963e2f3818af21f531142404c6bf547b0f3c1bc139`
and corpus `87d103460c9bf885c80d1aedcebceab62110df161a63b8292e7ac3796ece0269`.
Before upload and again before remote service start, it verifies
`runtime_sources.python_import_closure`: the declared file count, every file
SHA-256, bundle and closure hashes must match; the production closure must
contain zero `scripts/` files and must not reach the T090 or T092 Store. Every
local closure file must already be tracked by Git.

The approved production path-and-byte document is streamed to the server
without secrets. While services are still running, the workflow scans the
managed production roots and fails if it finds a regular source, configuration
or static file outside that bundle. Only regular PEP 3147 `.pyc` files directly
inside a `__pycache__` directory are tolerated by the pre-stop inspection;
arbitrary cache files, nested directories, standalone `.pyc`/`.pyo`, symlinks
and special nodes fail. After synchronization the sealing step removes every
production `__pycache__`, makes production directories root-owned `0755`, and
sets each tracked file to its Git `0644`/`0755` mode. The virtual environment is
also root-owned and service-read-only; only its safe interpreter/internal
symlinks are retained. The final full verifier rejects every remaining cache.
Only `/opt/geowiki/data` is writable by the service user. It does not use a broad
`rsync --delete`: an old source file requires explicit owner-reviewed cleanup.
After synchronization it verifies every approved remote byte, and repeats the
same check after dependency verification/preloading immediately before service
enablement. A mode-0600 copy of the non-secret bundle document is retained with
the deployment record as the auditable baseline for later releases.
The streamed standard-library helpers `scripts/verify_production_bundle.py`,
`scripts/v4_cutover_backup.py`, `scripts/verify_deployment_record.py`,
`scripts/deployment_lock.py` and `scripts/verify_runtime_dependencies.py` are
themselves Git-tracked bundle members;
their bytes are checked against the approved digest immediately as they are
emitted, so a post-approval local edit cannot silently redefine either gate.

The virtual-environment archive is a same-host rollback artifact, not a
portable build for another operating system or Python installation. If the
server cannot retain that archive plus the uncompressed old Runtime assets and
the configured free-space reserve, backup creation fails before service stop;
the workflow does not downgrade silently to a `pip freeze`-only recovery plan.

The deploy command additionally requires the Git-tracked production scope
(`src`, `scripts`, `deploy`, `web`, `schemas`, `requirements.txt`, and
`pyproject.toml`) to be clean in both the index and working tree. This prevents
an unrelated tracked edit from being synchronized merely because deployment
uses the current bytes of every tracked path. Local-only untracked experiments
remain outside the transfer set, but a required runtime file must first be
reviewed, tracked and committed before it can pass the closure gate.

The current workflow updates the existing application directory rather than
building an atomic release directory. It never runs `pip install` during
cutover: the approval-bound existing virtual environment is verified before
backup, after synchronization and immediately before enablement. The final
asset checks occur inside the protected cutover window after the
self-contained rollback point has passed verification. This is a bounded
availability risk, not an unverified identity risk: any subsequent failure
invokes the verified rollback path. A future blue/green release layout may
shorten that window without weakening these gates.

The workflow preloads the selected Store, then starts the private KB service
before the public API. It preserves and rechecks the separately hosted
DeepTutor service but never stops or restarts it. It does not upload raw PDFs,
OCR sources, `.cloud.env`, Git metadata, Gold fixtures, evaluation reports or
other private source-evidence directories.

Both live SQLite databases also receive deterministic schema/typed-row logical
snapshots immediately after both GeoWiki services stop and again after the KB
starts but before the public API starts. The allowed-change whitelist is empty;
any logical change fails and rolls back. The record retains both snapshot
digests. The first remote deployment operation atomically acquires a root-owned
global lock and permanently consumes the approval SHA; deploy and explicit
rollback use the same lock, and stale/failed-rollback locks require manual
audit rather than automatic deletion. The deployment record is anchored to the
backup Manifest SHA declared by `backup_manifest.sha256`, not merely a newly
computed untrusted value.

After restart, the deployment gate checks public health and application DB
integrity, rechecks the live candidate SQLite integrity, and fails if any
pre-cutover candidate table disappears or loses rows. Candidate per-table
counts and their stable digest enter only the private deployment record; the
rollback path still never overwrites the live candidate DB. It confirms
`/knowledge/*` remains private and inspects live OpenAPI
by following the actual `POST /api/evidence` request and HTTP-200 response
references to `EvidenceRequest` and `EvidenceBundleResponse`; merely finding
unused schemas with those names is insufficient. It then checks Evidence 1.1's
required KnowledgeSnapshot and request/trace fields and
writes a mode-0600, content-free record under `data/deployments/`, bound to the
Git/bundle/Runtime/Manifest/closure/corpus/backup/approval identities. Success
is reported as `cutover_complete_pending_online_acceptance`, never as a fully
accepted production release. The separately authorized private-fixture online
suite must still validate questions, quota and request/trace audit before the
record can be promoted to accepted.

### Post-cutover online acceptance

Online acceptance is a one-network-execution workflow. All case, approval,
pending, trace and accepted-report files must remain outside Git as mode-`0600`
regular files in owner-controlled mode-`0700` directories without symlinks or
hard links. The examples below use placeholders only. The following six steps
are mandatory and ordered; none may be inferred from a previous step.

**Step 1 — validate only.** Validate the private case specification and output
contract without calling the API or consuming quota:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  .venv/bin/python scripts/validate_t096_online_acceptance.py \
  --base-url https://<approved-geowiki-origin> \
  --case-spec /private/path/t096-online-cases.json \
  --report /private/path/<run_id>.validate-only.json
```

**Step 2 — open the production audit window.** Immediately before the one
network execution, an authorized production operator must run the deployed
exporter from its bundle-pinned path. The deployment record is fixed at
`/opt/geowiki/data/deployments/<deployment_id>.json`; retain that file's
SHA-256 outside the server before continuing. The output directory must already
be a root-owned, non-symlink mode-`0700` directory and every output name must be
new:

```bash
sudo install -d -o root -g root -m 0700 \
  /opt/geowiki/data/deployments/audit/<run_id>
cd /opt/geowiki
sudo python3 scripts/export_t096_production_audit.py begin \
  /opt/geowiki <deployment_id> <run_id> \
  --expected-deployment-record-sha256 \
  <externally-retained-deployment-record-sha256> \
  --window \
  /opt/geowiki/data/deployments/audit/<run_id>/window.json
```

`begin` writes the immutable window as mode `0600` with no replacement and
prints `window_sha256`. Retain that digest outside the server before sending
any question. The exporter refuses a changed or already accepted deployment,
a moved record or bundle companion, a bundle that omits the exporter, an
exporter not running as `/opt/geowiki/scripts/export_t096_production_audit.py`,
or any Manifest artifact whose bytes no longer match the frozen release.

**Step 3 — execute exactly once.** After Step 2 succeeds and online execution
is separately authorized, provide the dedicated test credential only through
the `GEOWIKI_ACCEPTANCE_API_KEY` environment variable and execute once:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  .venv/bin/python scripts/validate_t096_online_acceptance.py \
  --base-url https://<approved-geowiki-origin> \
  --case-spec /private/path/t096-online-cases.json \
  --approval-file /private/path/t096-deployment-approval.json \
  --report /private/path/<run_id>.pending.json \
  --run-id <run_id> \
  --execute
```

A successful network pass deliberately returns exit code `3`, writes status
`pending_internal_trace_audit`, and is not yet an accepted result. Preserve that
file byte-for-byte. The runner does not promote it and its status output is not
an external digest anchor. Compute and retain the pending report's SHA-256
independently. The pending report is permanent input evidence and must never be
rewritten, replaced or promoted in place. Do not replay the questions merely
because the shell saw a nonzero code, and do not use `--replace-report` to
conceal an earlier run. Transfer the exact mode-`0600` bytes through an
owner-approved private channel to
`/opt/geowiki/data/deployments/audit/<run_id>/pending.json`; the production copy
must be root-owned and the digest must be unchanged after transfer.

**Step 4 — close the window with authoritative production exports.** Run the
same deployed exporter from `/opt/geowiki`. Supply the independently retained
window and pending-report digests, never values inferred from the client
response:

```bash
cd /opt/geowiki
sudo python3 scripts/export_t096_production_audit.py finish \
  /opt/geowiki \
  --window \
  /opt/geowiki/data/deployments/audit/<run_id>/window.json \
  --expected-window-sha256 <externally-retained-window-sha256> \
  --pending-report \
  /opt/geowiki/data/deployments/audit/<run_id>/pending.json \
  --expected-pending-report-sha256 \
  <externally-retained-pending-report-sha256> \
  --usage-export \
  /opt/geowiki/data/deployments/audit/<run_id>/usage.json \
  --retrieval-export \
  /opt/geowiki/data/deployments/audit/<run_id>/retrieval.json \
  --state-export \
  /opt/geowiki/data/deployments/audit/<run_id>/state.json \
  --trace-audit \
  /opt/geowiki/data/deployments/audit/<run_id>/trace-audit.json
```

`finish` is read-only with respect to the application database, candidate
database, knowledge assets and source logs. It writes four new mode-`0600`
audit artifacts and prints their SHA-256 values. Retain all four digests
externally. Trace Audit v2 binds the pending report to the immutable deployment
record, canonical production bundle file, deployed exporter, audit window,
usage/retrieval records, quota ledger and state export. Its formal-KB identity
is an aggregate over **every** artifact declared by the frozen Runtime Manifest;
the corpus SHA is also checked separately. It therefore does not equate an
unchanged corpus file with an unchanged complete knowledge runtime.

The older `--prepare-trace-audit` template mode is not an alternative
production acceptance path. Manual filling, client-side reconstruction or a
trace document generated without this deployed exporter cannot establish the
required provenance. If the exporter, authoritative logs, fixed deployment
paths or complete Manifest assets are unavailable, acceptance is blocked and
the question suite must not be replayed to work around the failure.

**Step 5 — finalize offline.** Finalize the already executed run entirely
offline from the exact deployed release checkout; this command has no
`--base-url` and must not be combined with `--execute`. Because the governed
outputs live in root-owned private directories, Steps 5 and 6 run as root; the
case specification and approval supplied through `/private/path` must likewise
be root-owned mode-`0600` files in non-symlink mode-`0700` directories:

```bash
cd /opt/geowiki
sudo env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  .venv/bin/python scripts/validate_t096_online_acceptance.py \
  --case-spec /private/path/t096-online-cases.json \
  --approval-file /private/path/t096-deployment-approval.json \
  --finalize-report \
  /opt/geowiki/data/deployments/audit/<run_id>/pending.json \
  --trace-audit \
  /opt/geowiki/data/deployments/audit/<run_id>/trace-audit.json \
  --report \
  /opt/geowiki/data/deployments/audit/<run_id>/accepted-report.json
```

Only after that accepted report has been independently hashed and the digest
retained outside the server may Step 6 create the immutable deployment sidecar
below. Steps 2, 4, 5 and 6 make no API question call and consume no quota.

### Step 6 — offline acceptance promotion

The original `<deployment_id>.json` remains an immutable pending deployment
fact. After the separately authorized online runner has produced the pending
report, an independently completed request/trace audit has been used to create
the accepted report, and all files are stored in owner-controlled private
directories, create the final acceptance state entirely offline:

```bash
cd /opt/geowiki
sudo env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  .venv/bin/python scripts/validate_t096_online_acceptance.py \
  --promote-deployment-record \
  /opt/geowiki/data/deployments/<deployment_id>.json \
  --case-spec /private/path/t096-online-cases.json \
  --pending-report \
  /opt/geowiki/data/deployments/audit/<run_id>/pending.json \
  --accepted-report \
  /opt/geowiki/data/deployments/audit/<run_id>/accepted-report.json \
  --trace-audit \
  /opt/geowiki/data/deployments/audit/<run_id>/trace-audit.json \
  --approval-file /private/path/t096-deployment-approval.json \
  --promotion-record \
  /opt/geowiki/data/deployments/<deployment_id>.accepted.json \
  --expected-deployment-record-sha256 <retained-record-sha256> \
  --expected-accepted-report-sha256 <retained-accepted-report-sha256>
```

The two `--expected-*` values are independent external SHA-256 anchors, not
digests copied from files reread during promotion. This mode accepts no
`--base-url` and opens no network connection. It never rewrites the pending
deployment record. The fixed `<deployment_id>.accepted.json` sidecar is
published once with an atomic no-replace operation and mode `0600`; an existing
path, symlink, hardlink, permission mismatch or any changed deployment record,
production bundle,
backup Manifest, approval, private-suite, pending/accepted report, trace audit,
exporter provenance, export hash, complete Runtime-artifact state,
or request/trace binding fails closed. Downstream automation may call the
deployment accepted only after independently verifying both the immutable
pending record and this sidecar. The accepted report alone, an edited pending
record, or the deployment command's success message is never the final accepted
production state.

The GeoWiki cloud virtual environment currently uses Python 3.10. The tracked
`src/sitecustomize.py` supplies only the standard-library `enum.StrEnum`
behavior missing before Python 3.11; it is a no-op on newer interpreters. Both
systemd units set `PYTHONPATH=/opt/geowiki/src`, so this compatibility hook is
loaded before the hash-pinned application modules without changing retrieval
or Decision semantics.

The mutable candidate-staging endpoint uses its own v4-only SQLite file. The
old v3 database is retained on disk solely for disaster recovery and is not
opened by the active KB process.

To restore a recorded pre-cutover state, use the exact backup ID printed by
the deployment command and the deployment-record SHA-256 retained outside the
server:

```bash
bash scripts/deploy_v4_cloud.sh rollback BACKUP_ID \
  --deployment-record-sha256 SHA256
```

The rollback command uses the bundled read-only verifier before service stop.
For an operator audit of the same binding, the underlying command is:

```bash
python3 scripts/verify_deployment_record.py inspect-rollback \
  /opt/geowiki BACKUP_ID --expected-record-sha256 SHA256
```

It verifies the externally anchored pending deployment record, its retained
production-bundle companion and the backup Manifest plus
`backup_manifest.sha256`; it does not mutate services or convert the pending
record into an accepted state. Operational rollback must still use the guarded
`deploy_v4_cloud.sh rollback` command above.

Explicit rollback must run from a clean checkout of the exact original
deployment commit. The locally recomputed production bundle and five rollback
helpers must match the immutable bundle companion. Before taking the global
lock, after taking it, and immediately before stopping services, the script
rechecks the externally anchored deployment-record bytes; the lock authorization
also binds that record, its approval and its backup Manifest. Rollback then
validates the package Manifest, digest, archives, complete Runtime
assets and every SQLite snapshot while services are still running. Only then
does it stop the API/KB services and restore the saved code, virtual
environment, service environment, systemd units and complete old Runtime asset
set. It deliberately does not overwrite the live application or candidate
database, because doing so could discard registrations, account activity or
candidate review work created after the backup; consistent point-in-time
copies are retained inside the rollback directory for explicit disaster
recovery. `BACKUP_ID` accepts only `YYYYMMDDTHHMMSSZ`, preventing path-like or
ambiguous rollback targets.

The pre-cutover T094 `.env` is accepted for backup only as a stable,
non-symlink `kuangbiao:kuangbiao 0600` file. The backup copy remains root-only
`0600`; activation and rollback replace the live path atomically using
no-follow reads and exclusive temporary files, with final mode
`root:kuangbiao 0640` so systemd and the application can read but cannot modify
it.

For a T096 cutover, this complete pre-cutover `BACKUP_ID` is the primary
operational rollback path to T094. It must be created and verified before the
cutover. If that backup is unavailable, T094 may be reinstalled only from the
separately frozen and hash-verified T094 release package described above; the
current T096 source tree is not a substitute for either rollback artifact.

## Legacy v3 bootstrap

`scripts/sync_cloud.sh` is the legacy v3 bootstrap/synchronization workflow. It
copies the old v3 database and ANN files and replaces the remote `.env`; using
it against the current v4 production instance can reactivate v3. Do not use it
for routine v4 deployment.

For a deliberately authorized legacy v3 bootstrap only, fill `.cloud.env`,
keep it outside Git, then run:

```bash
bash scripts/sync_cloud.sh
```

The legacy script synchronizes code, the v3 private knowledge database, and the local runtime `.env`, then installs system dependencies and systemd services. It also uses the configured AgentMail token on the server to create or reuse the `geowiki` registration inbox. It does not upload `.git`, `.venv`, logs, PDFs, Office files, or other `data/` content.

When deploying code while the KB specialist is rebuilding the local private database, skip only the DB transfer:

```bash
SYNC_KB_DB=false bash scripts/sync_cloud.sh
```

This still synchronizes application code and runtime configuration and restarts the services, while preserving the current cloud KB file.

If the server cannot reach AgentMail, deployment still completes but sets `REGISTRATION_ENABLED=false`. Existing users can continue to log in and use API Keys; new registration remains closed until the email provider is reachable. Verification codes are never exposed as a production fallback.

When AgentMail requires a dedicated overseas egress path, set `CLOUD_AGENTMAIL_PROXY_URL=socks5://127.0.0.1:19090` in the ignored `.cloud.env`. The API passes only AgentMail requests to this proxy through `AGENTMAIL_PROXY_URL`; model, embedding, knowledge-base, and other HTTP clients continue to connect directly. A hardened reusable unit is provided at `deploy/systemd/geowiki-agentmail-tunnel.service`; its SSH key and `/etc/geowiki-agentmail-tunnel/tunnel.env` remain server-local and must never be committed.

Before deployment, set `AGENTMAIL_API_KEY` in the ignored local `.env` and prepare the remaining verification settings without contacting AgentMail:

```bash
PYTHONPATH=src .venv/bin/python scripts/setup_agentmail.py --defer-inbox
```

After deployment, allow TCP port 80 in the cloud security group and visit the server IP.

## Initial Admin

Create the first administrator directly on the server:

```bash
cd /opt/geowiki
sudo -u kuangbiao env PYTHONPATH=src .venv/bin/python scripts/manage_accounts.py create-admin \
  --account admin --display-name 管理员
```

For automated bootstrap, append `--generate-password`; the temporary password is displayed only in that command output and should be changed after the first login.

Then create an invitation:

```bash
sudo -u kuangbiao env PYTHONPATH=src .venv/bin/python scripts/manage_accounts.py create-invite \
  --label "第一轮内测" --admin-account admin
```

Plaintext invitation codes and API keys are displayed only once.

## Add a Domain and HTTPS

Replace `server_name _;` with the domain, install Certbot, and issue a certificate. After HTTPS works, set:

```text
PUBLIC_BASE_URL=https://your-domain.example
SESSION_COOKIE_SECURE=true
```

Restart the API after environment changes:

```bash
sudo systemctl restart kuangbiao-api
```

Do not expose ports 18080 or 18081 in the cloud security group. Only 80/443 and restricted SSH access should be public.
