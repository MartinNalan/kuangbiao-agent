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
regression. The selectively curated public Git boundary now tracks every T096
closure file and passes local `preflight t096`; excluded private, experimental
and historical files remain untracked. This preflight result does not itself
authorize a commit, push or deployment.
A T096 production cutover requires a separate approval, the exact confirmation
argument and an external approval record bound to the accepted Manifest hash:

```bash
bash scripts/deploy_v4_cloud.sh deploy t096 --confirm-t096-production-cutover \
  --approval-file /absolute/path/to/t096-deployment-approval.json
```

The immutable runtime Manifest keeps its build-time authorization flags false;
it must never be edited in place after acceptance. The external approval uses
schema `geowiki.t096-deployment-approval.v1` and binds `runtime_id`,
`runtime_manifest_sha256`, target environment, approval identity and validity
window. Its `actions` must explicitly authorize deployment, cloud activation
and service restart. The file must not be Git-tracked. The script validates it
before reading `.cloud.env` or opening a network connection and prints only its
SHA-256 into the deployment record. This separates immutable runtime identity
from mutable operational approval and avoids an authorization deadlock.

For an eligible, closure-valid release profile, the workflow preserves remote secrets, account/provider
settings and the live `data/app/application.sqlite`, creates timestamped
consistent SQLite and code rollback snapshots before any upload, and pins the
selected runtime and shared `TechnicalSufficiencyDecision` version as one
fail-closed pair. It transfers only Git-tracked application code plus the
selected Manifest and its explicit hash-pinned private assets. Before upload
and again before remote service start, it recomputes and verifies
`runtime_sources.python_import_closure`: the declared file count, every file
SHA-256, bundle and closure hashes must match; the production closure must
contain zero `scripts/` files and must not reach the T090 or T092 Store. Every
local closure file must already be tracked by Git.

The deploy command additionally requires the Git-tracked production scope
(`src`, `scripts`, `deploy`, `web`, `schemas`, `requirements.txt`, and
`pyproject.toml`) to be clean in both the index and working tree. This prevents
an unrelated tracked edit from being synchronized merely because deployment
uses the current bytes of every tracked path. Local-only untracked experiments
remain outside the transfer set, but a required runtime file must first be
reviewed, tracked and committed before it can pass the closure gate.

The workflow preloads the selected Store, then starts the private KB service
before the public API. It preserves and rechecks the separately hosted
DeepTutor service but never stops or restarts it. It does not upload raw PDFs,
OCR sources, `.cloud.env`, Git metadata, Gold fixtures, evaluation reports or
other private source-evidence directories.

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
the deployment command:

```bash
bash scripts/deploy_v4_cloud.sh rollback BACKUP_ID
```

Rollback restores the saved service environment, code, systemd units and the
previous hash-pinned v4 corpus before restarting the services. It deliberately
does not overwrite the live application or candidate database, because doing
so could discard registrations, account activity or candidate review work
created after the backup; consistent point-in-time copies are retained inside
the rollback directory for explicit disaster recovery.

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
