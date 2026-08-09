#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLOUD_CONFIG="${CLOUD_CONFIG:-${PROJECT_ROOT}/.cloud.env}"
MODE="${1:-}"
RUNTIME_PROFILE=""
ROLLBACK_ID=""
DEPLOY_CONFIRMATION="${3:-}"
DEPLOY_APPROVAL_FLAG="${4:-}"
DEPLOY_APPROVAL_FILE="${5:-}"
EXPECTED_DECISION_VERSION="t092"

usage() {
  cat >&2 <<'USAGE'
Usage:
  bash scripts/deploy_v4_cloud.sh preflight t094|t096
  bash scripts/deploy_v4_cloud.sh deploy t094
  bash scripts/deploy_v4_cloud.sh deploy t096 --confirm-t096-production-cutover \
    --approval-file /absolute/path/to/t096-deployment-approval.json
  bash scripts/deploy_v4_cloud.sh rollback BACKUP_ID

preflight validates local immutable assets and source closure.  It does not
change the cloud runtime.  T096 remains a local candidate unless the separate
deploy command is explicitly authorized and completes all remote gates.
USAGE
}

if [[ "${MODE}" != "preflight" && "${MODE}" != "deploy" && "${MODE}" != "rollback" ]]; then
  usage
  exit 2
fi
if [[ "${MODE}" == "rollback" ]]; then
  ROLLBACK_ID="${2:-}"
  if [[ -z "${ROLLBACK_ID}" ]]; then
    usage
    exit 2
  fi
else
  RUNTIME_PROFILE="${2:-}"
  if [[ "${RUNTIME_PROFILE}" != "t094" && "${RUNTIME_PROFILE}" != "t096" ]]; then
    usage
    exit 2
  fi
fi
if [[ "${MODE}" == "deploy" && "${RUNTIME_PROFILE}" == "t096" \
  && "${DEPLOY_CONFIRMATION}" != "--confirm-t096-production-cutover" ]]; then
  echo "T096 is a local candidate; explicit production-cutover confirmation is required." >&2
  usage
  exit 2
fi
if [[ "${MODE}" == "deploy" && "${RUNTIME_PROFILE}" == "t096" \
  && ( "${DEPLOY_APPROVAL_FLAG}" != "--approval-file" \
    || -z "${DEPLOY_APPROVAL_FILE}" ) ]]; then
  echo "T096 requires an external runtime-hash-bound deployment approval file." >&2
  usage
  exit 2
fi

case "${RUNTIME_PROFILE}" in
  t094)
    V4_MANIFEST_REL="data/knowledge_base_v4/runtime_private/hybrid_fixed20_t094_v1/runtime_manifest.json"
    EXPECTED_RUNTIME_ID="v4-hybrid-fixed20-p1fix-t094-v1"
    EXPECTED_DOCUMENT_COUNT=156
    EXPECTED_RETRIEVAL_LEAF_COUNT=23250
    V4_ASSETS=(
      "data/knowledge_base_v4/db/corpus.sqlite"
      "data/knowledge_base_v4/retrieval_preprocessing_t088_v1/retrieval_units_v1.jsonl"
      "data/knowledge_base_v4/runtime_private/hybrid_fixed20_t088_v1/fts.sqlite"
      "${V4_MANIFEST_REL}"
      "data/knowledge_base_v4/embedding_artifacts_private/qwen37_text_embedding_1024_t088_v1/manifest.json"
      "data/knowledge_base_v4/embedding_artifacts_private/qwen37_text_embedding_1024_t088_v1/document_embeddings.npy"
      "data/knowledge_base_v4/embedding_artifacts_private/qwen37_text_embedding_1024_t088_v1/row_mapping.jsonl"
      "schemas/v4_governed_concept_families_v1.json"
    )
    ;;
  t096)
    V4_MANIFEST_REL="data/knowledge_base_v4/runtime_private/hybrid_fixed20_t096_v1/runtime_manifest.json"
    EXPECTED_RUNTIME_ID="v4-hybrid-fixed20-structure-t096-v1"
    EXPECTED_DOCUMENT_COUNT=156
    EXPECTED_RETRIEVAL_LEAF_COUNT=23256
    V4_ASSETS=(
      "data/knowledge_base_v4/snapshots_private/t095_structure_v1/corpus.sqlite"
      "data/knowledge_base_v4/retrieval_preprocessing_t095_v1/retrieval_units_v1.jsonl"
      "data/knowledge_base_v4/runtime_private/hybrid_fixed20_t095_v1/fts.sqlite"
      "${V4_MANIFEST_REL}"
      "data/knowledge_base_v4/runtime_private/hybrid_fixed20_t096_v1/private_reference_registry.json"
      "data/knowledge_base_v4/embedding_artifacts_private/qwen37_text_embedding_1024_t095_v1/manifest.json"
      "data/knowledge_base_v4/embedding_artifacts_private/qwen37_text_embedding_1024_t095_v1/document_embeddings.npy"
      "data/knowledge_base_v4/embedding_artifacts_private/qwen37_text_embedding_1024_t095_v1/row_mapping.jsonl"
      "data/knowledge_base_v4/snapshots_private/t095_structure_v1/structure_nodes.jsonl"
      "data/knowledge_base_v4/snapshots_private/t095_structure_v1/migration_manifest.json"
      "schemas/v4_governed_concept_families_v1.json"
    )
    ;;
esac
V4_MANIFEST="${PROJECT_ROOT}/${V4_MANIFEST_REL:-}"
load_cloud_config() {
  if [[ ! -f "${CLOUD_CONFIG}" ]]; then
    echo "Missing cloud configuration: ${CLOUD_CONFIG}" >&2
    return 1
  fi

  set -a
  source "${CLOUD_CONFIG}"
  set +a

  : "${CLOUD_HOST:?CLOUD_HOST is required}"
  : "${CLOUD_USER:?CLOUD_USER is required}"
  : "${CLOUD_SSH_PASSWORD:?CLOUD_SSH_PASSWORD is required}"
  : "${CLOUD_SSH_PORT:=22}"
  : "${CLOUD_APP_DIR:=/opt/geowiki}"

  if [[ "${CLOUD_APP_DIR}" != "/opt/geowiki" ]]; then
    echo "Current systemd units require CLOUD_APP_DIR=/opt/geowiki." >&2
    exit 1
  fi

  export SSHPASS="${CLOUD_SSH_PASSWORD}"
  CONTROL_DIR="$(mktemp -d)"
  CONTROL_PATH="${CONTROL_DIR}/ssh-control"
  SSH=(
    sshpass -e ssh
    -p "${CLOUD_SSH_PORT}"
    -o LogLevel=ERROR
    -o StrictHostKeyChecking=accept-new
    -o ControlMaster=auto
    -o ControlPersist=10m
    -o "ControlPath=${CONTROL_PATH}"
  )
  RSYNC_SSH="ssh -p ${CLOUD_SSH_PORT} -o LogLevel=ERROR -o StrictHostKeyChecking=accept-new -o ControlMaster=auto -o ControlPersist=10m -o ControlPath=${CONTROL_PATH}"
  REMOTE="${CLOUD_USER}@${CLOUD_HOST}"

  cleanup() {
    ssh -p "${CLOUD_SSH_PORT}" -o LogLevel=ERROR -o "ControlPath=${CONTROL_PATH}" \
      -O exit "${REMOTE}" >/dev/null 2>&1 || true
    rm -rf "${CONTROL_DIR}"
  }
  trap cleanup EXIT
}

remote_rollback() {
  local backup_id="$1"
  "${SSH[@]}" "${REMOTE}" bash -s -- "${CLOUD_APP_DIR}" "${backup_id}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
backup_id="$2"
backup="${app}/data/backups/v4-cutover-${backup_id}"
if [[ ! -d "${backup}" || ! -f "${backup}/application-code.tar.gz" || ! -f "${backup}/runtime.env" ]]; then
  echo "Rollback point is incomplete: ${backup_id}" >&2
  exit 1
fi
if [[ "$(id -u)" -eq 0 ]]; then sudo_cmd=(); else sudo_cmd=(sudo); fi
"${sudo_cmd[@]}" systemctl stop kuangbiao-api.service kuangbiao-kb.service
tar -tzf "${backup}/application-code.tar.gz" >/dev/null
failed_state="${backup}/failed-state-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "${failed_state}"
for candidate in src scripts deploy web schemas requirements.txt pyproject.toml; do
  if [[ -e "${app}/${candidate}" ]]; then
    mv "${app}/${candidate}" "${failed_state}/${candidate}"
  fi
done
tar -xzf "${backup}/application-code.tar.gz" -C "${app}"
install -m 0600 "${backup}/runtime.env" "${app}/.env"
if [[ -f "${backup}/corpus.sqlite" ]]; then
  install -m 0600 "${backup}/corpus.sqlite" \
    "${app}/data/knowledge_base_v4/db/corpus.sqlite"
  chown kuangbiao:kuangbiao \
    "${app}/data/knowledge_base_v4/db/corpus.sqlite"
fi
if [[ -f "${backup}/kuangbiao-api.service" ]]; then
  install -m 0644 "${backup}/kuangbiao-api.service" /etc/systemd/system/kuangbiao-api.service
fi
if [[ -f "${backup}/kuangbiao-kb.service" ]]; then
  install -m 0644 "${backup}/kuangbiao-kb.service" /etc/systemd/system/kuangbiao-kb.service
fi
chown kuangbiao:kuangbiao "${app}/.env"
"${sudo_cmd[@]}" systemctl daemon-reload
"${sudo_cmd[@]}" systemctl restart kuangbiao-kb.service
for _ in $(seq 1 30); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18081/knowledge/health >/dev/null; then break; fi
  sleep 2
done
curl --fail --silent --max-time 5 http://127.0.0.1:18081/knowledge/health >/dev/null
"${sudo_cmd[@]}" systemctl restart kuangbiao-api.service
for _ in $(seq 1 30); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18080/health >/dev/null; then break; fi
  sleep 2
done
curl --fail --silent --max-time 5 http://127.0.0.1:18080/health >/dev/null
if [[ -f "${backup}/deeptutor-was-active" ]]; then
  "${sudo_cmd[@]}" systemctl is-active --quiet deeptutor-cloud.service
  [[ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)" == "200" ]]
fi
echo "rollback_status=complete"
echo "rollback_id=${backup_id}"
REMOTE
}

if [[ "${MODE}" == "rollback" ]]; then
  load_cloud_config
  remote_rollback "${ROLLBACK_ID}"
  exit 0
fi

for relative_path in "${V4_ASSETS[@]}"; do
  if [[ ! -f "${PROJECT_ROOT}/${relative_path}" ]]; then
    echo "Missing v4 runtime asset: ${relative_path}" >&2
    exit 1
  fi
done

PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "Missing local project Python: ${PYTHON_BIN}" >&2
  exit 1
fi

"${PYTHON_BIN}" - \
  "${PROJECT_ROOT}" "${V4_MANIFEST}" "${EXPECTED_RUNTIME_ID}" \
  "${RUNTIME_PROFILE}" "${MODE}" "${V4_MANIFEST_REL}" \
  "${DEPLOY_APPROVAL_FILE}" "${V4_ASSETS[@]}" <<'PY'
import hashlib
import json
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
manifest_path = Path(sys.argv[2])
expected_runtime_id = sys.argv[3]
runtime_profile = sys.argv[4]
mode = sys.argv[5]
manifest_relative = sys.argv[6]
approval_path_raw = sys.argv[7]
declared_transfer_paths = set(sys.argv[8:])
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if manifest.get("runtime_id") != expected_runtime_id:
    raise SystemExit("Unexpected v4 runtime_id")

expected_artifact_paths = declared_transfer_paths - {manifest_relative}
artifacts = manifest.get("artifacts")
if not isinstance(artifacts, dict) or not artifacts:
    raise SystemExit(f"{runtime_profile} must bind explicit private assets")
artifact_paths = {str(item.get("path")) for item in artifacts.values()}
if artifact_paths != expected_artifact_paths:
    raise SystemExit(f"{runtime_profile} private asset set changed")
for label, item in artifacts.items():
    path = root / str(item["path"])
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != item.get("sha256"):
        raise SystemExit(f"Local v4 hash mismatch: {label}")

runtime_sources = manifest.get("runtime_sources") or {}
if runtime_sources.get("selection") != "repository_static_python_import_closure":
    raise SystemExit(f"{runtime_profile} runtime-source selection policy changed")
if runtime_sources.get("gold_or_report_used_for_selection") is not False:
    raise SystemExit(f"{runtime_profile} runtime-source selection must not use Gold or reports")
closure = runtime_sources.get("python_import_closure")
if not isinstance(closure, dict):
    raise SystemExit(f"{runtime_profile} python_import_closure is missing")
files = closure.get("files")
if not isinstance(files, dict) or not files:
    raise SystemExit(f"{runtime_profile} python_import_closure.files is missing")
if closure.get("file_count") != len(files):
    raise SystemExit(f"{runtime_profile} python_import_closure file_count mismatch")
if any(str(relative).startswith("scripts/") for relative in files):
    raise SystemExit(f"{runtime_profile} production closure must contain scripts=0")
forbidden_stores = {
    "src/mining_qa/v4_retrieval_store_t090.py",
    "src/mining_qa/v4_retrieval_store_t092.py",
}
reached_forbidden = forbidden_stores.intersection(files)
if reached_forbidden:
    raise SystemExit(
        f"{runtime_profile} production closure reached a T090/T092 Store: "
        + ", ".join(sorted(reached_forbidden))
    )
for relative, expected_sha256 in files.items():
    relative = str(relative)
    relative_path = Path(relative)
    if relative_path.is_absolute() or relative_path.as_posix() != relative:
        raise SystemExit(f"Invalid {runtime_profile} closure path: {relative}")
    path = (root / relative_path).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise SystemExit(f"{runtime_profile} closure path escapes project: {relative}") from exc
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != expected_sha256:
        raise SystemExit(f"Local {runtime_profile} closure hash mismatch: {relative}")
    subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", relative],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

def canonical_sha256(value):
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

if closure.get("bundle_sha256") != canonical_sha256(files):
    raise SystemExit(f"{runtime_profile} python_import_closure bundle_sha256 mismatch")
closure_body = dict(closure)
declared_closure_sha256 = closure_body.pop("closure_sha256", None)
if declared_closure_sha256 != canonical_sha256(closure_body):
    raise SystemExit(f"{runtime_profile} python_import_closure closure_sha256 mismatch")

sys.path.insert(0, str(root / "src"))
if runtime_profile == "t094":
    from mining_qa.v4_runtime_t094_contract import validate_t094_runtime_import_closure

    validated = validate_t094_runtime_import_closure(closure, root)
elif runtime_profile == "t096":
    from mining_qa.v4_runtime_t096_contract import validate_t096_runtime_import_closure

    validated = validate_t096_runtime_import_closure(closure, root)
else:  # pragma: no cover - guarded by the shell profile parser
    raise SystemExit("unsupported runtime profile")
if validated != closure:
    raise SystemExit(f"{runtime_profile} import closure recomputation mismatch")

if mode == "deploy" and runtime_profile == "t096":
    from mining_qa.deployment_approval import (
        DeploymentApprovalError,
        validate_t096_deployment_approval,
    )

    approval_path = Path(approval_path_raw).expanduser().resolve()
    try:
        approval_relative = approval_path.relative_to(root.resolve())
    except ValueError:
        approval_relative = None
    if approval_relative is not None:
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", approval_relative.as_posix()],
            cwd=root,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if tracked.returncode == 0:
            raise SystemExit("T096 deployment approval must not be Git-tracked")
    try:
        approval = validate_t096_deployment_approval(
            approval_path,
            runtime_id=expected_runtime_id,
            runtime_manifest_path=manifest_path,
        )
    except DeploymentApprovalError as error:
        raise SystemExit(str(error)) from error
    print(f"t096_deployment_approval_sha256={approval.record_sha256}")
print(f"local_{runtime_profile}_assets_import_closure_and_git_tracking=verified")
PY

if [[ "${MODE}" == "preflight" ]]; then
  echo "deployment_preflight=passed"
  echo "runtime_id=${EXPECTED_RUNTIME_ID}"
  exit 0
fi

# Deployment transfers the current bytes of every Git-tracked production
# path, not the bytes from HEAD. Refuse a cutover when a tracked production
# file is staged or modified so an unrelated local edit cannot ride along
# merely because its path already exists in Git. Untracked files remain
# outside the transfer set; the runtime-closure gate above has already proved
# that every required runtime file is tracked.
DEPLOY_TRACKED_SCOPE=(
  src scripts deploy web schemas requirements.txt pyproject.toml
)
if ! git -C "${PROJECT_ROOT}" diff --quiet -- "${DEPLOY_TRACKED_SCOPE[@]}" \
  || ! git -C "${PROJECT_ROOT}" diff --cached --quiet -- "${DEPLOY_TRACKED_SCOPE[@]}"; then
  echo "Deployment requires a clean Git-tracked production scope." >&2
  git -C "${PROJECT_ROOT}" status --short -- "${DEPLOY_TRACKED_SCOPE[@]}" >&2
  exit 1
fi

DEPLOY_APPROVAL_SHA256=""
if [[ "${RUNTIME_PROFILE}" == "t096" ]]; then
  DEPLOY_APPROVAL_SHA256="$(sha256sum -- "${DEPLOY_APPROVAL_FILE}" | awk '{print $1}')"
fi

# Credentials and network state are needed only after the complete local
# profile, asset, authorization and import-closure gate has passed.
load_cloud_config

DEPLOY_ID="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_CREATED=false
DEPLOY_COMPLETE=false

rollback_on_error() {
  local rc=$?
  trap - ERR
  if [[ "${BACKUP_CREATED}" == "true" && "${DEPLOY_COMPLETE}" != "true" ]]; then
    echo "deployment_status=failed_rolling_back" >&2
    remote_rollback "${DEPLOY_ID}" || echo "automatic_rollback_status=failed" >&2
  fi
  exit "${rc}"
}
trap rollback_on_error ERR

"${SSH[@]}" "${REMOTE}" bash -s -- "${CLOUD_APP_DIR}" "${DEPLOY_ID}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
deploy_id="$2"
backup="${app}/data/backups/v4-cutover-${deploy_id}"
if [[ "$(id -u)" -eq 0 ]]; then sudo_cmd=(); else sudo_cmd=(sudo); fi
"${sudo_cmd[@]}" systemctl is-active --quiet kuangbiao-api.service
"${sudo_cmd[@]}" systemctl is-active --quiet kuangbiao-kb.service
"${sudo_cmd[@]}" systemctl is-active --quiet deeptutor-cloud.service
[[ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)" == "200" ]]
mkdir -p "${backup}"
install -m 0600 "${app}/.env" "${backup}/runtime.env"
python3 - "${app}" "${backup}" <<'PY'
import json
import sqlite3
import sys
from pathlib import Path

app = Path(sys.argv[1])
backup = Path(sys.argv[2])
sources = {
    "application": app / "data/app/application.sqlite",
    "candidates": app / "data/knowledge_base_v4/runtime_private/candidates.sqlite",
}
counts = {}
for label, source in sources.items():
    if not source.is_file():
        continue
    destination = backup / f"{label}.sqlite"
    source_connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    destination_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(destination_connection)
        integrity = destination_connection.execute("pragma integrity_check").fetchone()[0]
        if integrity != "ok":
            raise SystemExit(f"{label} backup integrity failed")
        if label == "application":
            counts["users"] = int(
                destination_connection.execute("select count(*) from users").fetchone()[0]
            )
    finally:
        destination_connection.close()
        source_connection.close()
(backup / "pre_cutover_counts.json").write_text(
    json.dumps(counts, sort_keys=True) + "\n", encoding="utf-8"
)
PY
install -m 0600 "${app}/data/knowledge_base_v4/db/corpus.sqlite" \
  "${backup}/corpus.sqlite"
touch "${backup}/deeptutor-was-active"
for unit in kuangbiao-api.service kuangbiao-kb.service; do
  if [[ -f "/etc/systemd/system/${unit}" ]]; then
    cp -a "/etc/systemd/system/${unit}" "${backup}/${unit}"
  fi
done
if [[ -f /etc/nginx/sites-available/kuangbiao.conf ]]; then
  cp -a /etc/nginx/sites-available/kuangbiao.conf "${backup}/nginx-kuangbiao.conf"
fi
paths=()
for candidate in src scripts deploy web schemas requirements.txt pyproject.toml; do
  [[ -e "${app}/${candidate}" ]] && paths+=("${candidate}")
done
tar -czf "${backup}/application-code.tar.gz" -C "${app}" "${paths[@]}"
{
  sha256sum "${backup}/application.sqlite"
  [[ -f "${backup}/candidates.sqlite" ]] && sha256sum "${backup}/candidates.sqlite"
  sha256sum "${backup}/corpus.sqlite"
  [[ -f "${app}/data/knowledge_base/db/knowledge_base.sqlite" ]] && sha256sum "${app}/data/knowledge_base/db/knowledge_base.sqlite"
  [[ -f "${app}/data/knowledge_base/indexes/dense.usearch" ]] && sha256sum "${app}/data/knowledge_base/indexes/dense.usearch"
  [[ -f "${app}/data/knowledge_base/indexes/dense_manifest.json" ]] && sha256sum "${app}/data/knowledge_base/indexes/dense_manifest.json"
} > "${backup}/pre_cutover_hashes.sha256"
chmod 700 "${backup}"
chmod 600 "${backup}"/*
echo "backup_status=complete"
echo "backup_id=${deploy_id}"
REMOTE
BACKUP_CREATED=true

"${SSH[@]}" "${REMOTE}" bash -s <<'REMOTE'
set -Eeuo pipefail
if [[ "$(id -u)" -eq 0 ]]; then sudo_cmd=(); else sudo_cmd=(sudo); fi
"${sudo_cmd[@]}" systemctl stop kuangbiao-api.service kuangbiao-kb.service
"${sudo_cmd[@]}" systemctl is-active --quiet deeptutor-cloud.service
[[ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)" == "200" ]]
REMOTE

# Deploy only files recorded by Git.  This prevents local KB governance,
# experimental, or unrelated untracked scripts from leaking onto production.
(
  cd "${PROJECT_ROOT}"
  git ls-files -z -- src scripts deploy web schemas requirements.txt pyproject.toml \
    | sshpass -e rsync -az --from0 --files-from=- --info=stats2 \
        -e "${RSYNC_SSH}" ./ "${REMOTE}:${CLOUD_APP_DIR}/"
)

(
  cd "${PROJECT_ROOT}"
  relative_assets=()
  for item in "${V4_ASSETS[@]}"; do relative_assets+=("./${item}"); done
  sshpass -e rsync -azR --partial-dir=.rsync-partial --info=progress2 \
    -e "${RSYNC_SSH}" "${relative_assets[@]}" "${REMOTE}:${CLOUD_APP_DIR}/"
)

"${SSH[@]}" "${REMOTE}" bash -s -- \
  "${CLOUD_APP_DIR}" "${V4_MANIFEST_REL}" \
  "${EXPECTED_RUNTIME_ID}" "${EXPECTED_DECISION_VERSION}" \
  "${RUNTIME_PROFILE}" "${EXPECTED_DOCUMENT_COUNT}" \
  "${EXPECTED_RETRIEVAL_LEAF_COUNT}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
manifest_rel="$2"
expected_runtime_id="$3"
expected_decision_version="$4"
runtime_profile="$5"
expected_document_count="$6"
expected_retrieval_leaf_count="$7"
if [[ "$(id -u)" -eq 0 ]]; then sudo_cmd=(); else sudo_cmd=(sudo); fi
"${app}/.venv/bin/pip" install --disable-pip-version-check --timeout 60 --retries 5 -r "${app}/requirements.txt" >/dev/null
chown -R kuangbiao:kuangbiao "${app}/src" "${app}/scripts" "${app}/deploy" "${app}/web" "${app}/schemas" "${app}/data/knowledge_base_v4"
find "${app}/data/knowledge_base_v4" -type d -exec chmod 700 {} +
find "${app}/data/knowledge_base_v4" -type f -exec chmod 600 {} +
python3 - "${app}" "${manifest_rel}" "${expected_runtime_id}" "${runtime_profile}" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
manifest_path = root / sys.argv[2]
expected_runtime_id = sys.argv[3]
runtime_profile = sys.argv[4]
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if manifest.get("runtime_id") != expected_runtime_id:
    raise SystemExit("Unexpected remote v4 runtime_id")

artifacts = manifest.get("artifacts")
if not isinstance(artifacts, dict) or not artifacts:
    raise SystemExit(f"Remote {runtime_profile} private assets are missing")
for label, item in artifacts.items():
    path = root / str(item["path"])
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != item.get("sha256"):
        raise SystemExit(f"Remote v4 hash mismatch: {label}")

runtime_sources = manifest.get("runtime_sources") or {}
if runtime_sources.get("selection") != "repository_static_python_import_closure":
    raise SystemExit(f"Remote {runtime_profile} runtime-source selection policy changed")
if runtime_sources.get("gold_or_report_used_for_selection") is not False:
    raise SystemExit(f"Remote {runtime_profile} runtime-source selection must not use Gold or reports")
closure = runtime_sources.get("python_import_closure")
if not isinstance(closure, dict):
    raise SystemExit(f"Remote {runtime_profile} python_import_closure is missing")
files = closure.get("files")
if not isinstance(files, dict) or not files:
    raise SystemExit(f"Remote {runtime_profile} python_import_closure.files is missing")
if closure.get("file_count") != len(files):
    raise SystemExit(f"Remote {runtime_profile} python_import_closure file_count mismatch")
if any(str(relative).startswith("scripts/") for relative in files):
    raise SystemExit(f"Remote {runtime_profile} production closure must contain scripts=0")
forbidden_stores = {
    "src/mining_qa/v4_retrieval_store_t090.py",
    "src/mining_qa/v4_retrieval_store_t092.py",
}
reached_forbidden = forbidden_stores.intersection(files)
if reached_forbidden:
    raise SystemExit(
        f"Remote {runtime_profile} closure reached a T090/T092 Store: "
        + ", ".join(sorted(reached_forbidden))
    )
for relative, expected_sha256 in files.items():
    relative = str(relative)
    relative_path = Path(relative)
    if relative_path.is_absolute() or relative_path.as_posix() != relative:
        raise SystemExit(f"Invalid remote {runtime_profile} closure path: {relative}")
    path = (root / relative_path).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise SystemExit(f"Remote {runtime_profile} closure path escapes project: {relative}") from exc
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != expected_sha256:
        raise SystemExit(f"Remote {runtime_profile} closure hash mismatch: {relative}")

def canonical_sha256(value):
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

if closure.get("bundle_sha256") != canonical_sha256(files):
    raise SystemExit(f"Remote {runtime_profile} python_import_closure bundle_sha256 mismatch")
closure_body = dict(closure)
declared_closure_sha256 = closure_body.pop("closure_sha256", None)
if declared_closure_sha256 != canonical_sha256(closure_body):
    raise SystemExit(f"Remote {runtime_profile} python_import_closure closure_sha256 mismatch")

sys.path.insert(0, str(root / "src"))
if runtime_profile == "t094":
    from mining_qa.v4_runtime_t094_contract import validate_t094_runtime_import_closure

    validated = validate_t094_runtime_import_closure(closure, root)
elif runtime_profile == "t096":
    from mining_qa.v4_runtime_t096_contract import validate_t096_runtime_import_closure

    validated = validate_t096_runtime_import_closure(closure, root)
else:  # pragma: no cover - guarded by the shell profile parser
    raise SystemExit("unsupported runtime profile")
if validated != closure:
    raise SystemExit(f"Remote {runtime_profile} import closure recomputation mismatch")
print(f"remote_{runtime_profile}_assets_and_import_closure=verified")
PY
sudo -u kuangbiao env \
  PYTHONPATH="${app}/src" \
  KNOWLEDGE_RUNTIME_VERSION=v4 \
  V4_RUNTIME_MANIFEST="${app}/${manifest_rel}" \
  V4_CANDIDATE_DB_PATH="${app}/data/knowledge_base_v4/runtime_private/candidates.sqlite" \
  TECHNICAL_SUFFICIENCY_DECISION_VERSION="${expected_decision_version}" \
  "${app}/.venv/bin/python" - \
    "${expected_runtime_id}" "${expected_decision_version}" \
    "${expected_document_count}" "${expected_retrieval_leaf_count}" \
    "${runtime_profile}" <<'PY'
import sys

from mining_qa.config import get_settings
from mining_qa import knowledge_service

expected_runtime_id = sys.argv[1]
expected_decision_version = sys.argv[2]
expected_document_count = int(sys.argv[3])
expected_retrieval_leaf_count = int(sys.argv[4])
runtime_profile = sys.argv[5]
health = knowledge_service.store.health()
expected = {
    "runtime_version": "v4",
    "runtime_id": expected_runtime_id,
    "document_count": expected_document_count,
    "retrieval_leaf_count": expected_retrieval_leaf_count,
    "vector_count": expected_retrieval_leaf_count,
    "ann_available": False,
    "kg_entity_count": 0,
    "kg_relation_count": 0,
}
for key, value in expected.items():
    if health.get(key) != value:
        raise SystemExit(f"v4 preflight mismatch: {key}")
if not health.get("query_embedding_ready"):
    raise SystemExit("v4 query embedding is not configured")
if get_settings().technical_sufficiency_decision_version != expected_decision_version:
    raise SystemExit("technical-sufficiency Decision version mismatch")
print(f"remote_{runtime_profile}_store_preflight=passed")
PY
REMOTE

"${SSH[@]}" "${REMOTE}" bash -s -- \
  "${CLOUD_APP_DIR}" "${V4_MANIFEST_REL}" \
  "${EXPECTED_RUNTIME_ID}" "${EXPECTED_DECISION_VERSION}" "${DEPLOY_ID}" \
  "${RUNTIME_PROFILE}" "${EXPECTED_DOCUMENT_COUNT}" \
  "${EXPECTED_RETRIEVAL_LEAF_COUNT}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
manifest_rel="$2"
expected_runtime_id="$3"
expected_decision_version="$4"
deploy_id="$5"
runtime_profile="$6"
expected_document_count="$7"
expected_retrieval_leaf_count="$8"
if [[ "$(id -u)" -eq 0 ]]; then sudo_cmd=(); else sudo_cmd=(sudo); fi
python3 - "${app}/.env" "${app}/${manifest_rel}" "${expected_decision_version}" <<'PY'
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
updates = {
    "KNOWLEDGE_RUNTIME_VERSION": "v4",
    "V4_RUNTIME_MANIFEST": sys.argv[2],
    "TECHNICAL_SUFFICIENCY_DECISION_VERSION": sys.argv[3],
    "V4_CANDIDATE_DB_PATH": str(Path(sys.argv[2]).parent.parent / "candidates.sqlite"),
    "V4_EMBEDDING_MODEL": "qwen3.7-text-embedding",
    "V4_EMBEDDING_DIMENSIONS": "1024",
    "V4_EMBEDDING_TIMEOUT_SECONDS": "3",
    "V4_EMBEDDING_MAX_RETRIES": "1",
    "V4_QUERY_EMBEDDING_CACHE_SIZE": "256",
    "UNIFIED_QUERY_PLANNING_ENABLED": "true",
    "PROMPT_LAYOUT_VARIANT": "schema_prefix",
    "LLM_USAGE_LEDGER_ENABLED": "false",
    "LLM_USAGE_LEDGER_PATH": str(Path(sys.argv[2]).parents[3] / "app" / "llm_stage_usage.jsonl"),
    "LLM_USAGE_LEDGER_MAX_BYTES": "2097152",
    "LLM_USAGE_LEDGER_BACKUP_COUNT": "2",
    "FAST_PATH_SHADOW_ENABLED": "true",
    "FAST_PATH_SHADOW_SAMPLE_RATE": "0.2",
    "FAST_PATH_SHADOW_LOG_PATH": str(Path(sys.argv[2]).parents[3] / "app" / "fast_path_shadow.jsonl"),
    "FAST_PATH_SHADOW_MAX_BYTES": "2097152",
    "FAST_PATH_SHADOW_BACKUP_COUNT": "2",
    "FAST_PATH_SHADOW_DEDUP_TTL_SECONDS": "86400",
    "FAST_PATH_SHADOW_DEDUP_MAX_ENTRIES": "4096",
    "FAST_PATH_SHADOW_MAX_CONCURRENCY": "1",
}
obsolete = {"KNOWLEDGE_LEGACY_DB_PATH"}
lines = path.read_text(encoding="utf-8").splitlines()
seen = set()
result = []
for line in lines:
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in line:
        key = line.split("=", 1)[0].strip()
        if key in obsolete:
            continue
        if key in updates:
            if key not in seen:
                result.append(f"{key}={updates[key]}")
                seen.add(key)
            continue
    result.append(line)
for key, value in updates.items():
    if key not in seen:
        result.append(f"{key}={value}")
temporary = path.with_name(".env.v4-cutover.tmp")
temporary.write_text("\n".join(result) + "\n", encoding="utf-8")
os.chmod(temporary, 0o600)
temporary.replace(path)
PY
python3 - "${app}/.env" "${expected_decision_version}" <<'PY'
import sys
from pathlib import Path

values = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
expected = {
    "KNOWLEDGE_RUNTIME_VERSION": "v4",
    "TECHNICAL_SUFFICIENCY_DECISION_VERSION": sys.argv[2],
    "UNIFIED_QUERY_PLANNING_ENABLED": "true",
    "PROMPT_LAYOUT_VARIANT": "schema_prefix",
    "LLM_USAGE_LEDGER_ENABLED": "false",
}
for key, value in expected.items():
    if values.get(key) != value:
        raise SystemExit(f"runtime setting mismatch: {key}")
print("v4_runtime_switches=passed")
PY
chown kuangbiao:kuangbiao "${app}/.env"
install -m 0644 "${app}/deploy/systemd/kuangbiao-kb.service" /etc/systemd/system/kuangbiao-kb.service
install -m 0644 "${app}/deploy/systemd/kuangbiao-api.service" /etc/systemd/system/kuangbiao-api.service
"${sudo_cmd[@]}" systemctl daemon-reload
"${sudo_cmd[@]}" systemctl restart kuangbiao-kb.service
for _ in $(seq 1 45); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18081/knowledge/health >/dev/null; then break; fi
  sleep 2
done
python3 - \
  "${expected_runtime_id}" "${expected_document_count}" \
  "${expected_retrieval_leaf_count}" "${runtime_profile}" <<'PY'
import json
import sys
import urllib.request

expected_runtime_id = sys.argv[1]
expected_document_count = int(sys.argv[2])
expected_retrieval_leaf_count = int(sys.argv[3])
runtime_profile = sys.argv[4]
with urllib.request.urlopen("http://127.0.0.1:18081/knowledge/health", timeout=5) as response:
    health = json.load(response)
expected = {
    "status": "ok",
    "runtime_version": "v4",
    "runtime_id": expected_runtime_id,
    "document_count": expected_document_count,
    "retrieval_leaf_count": expected_retrieval_leaf_count,
    "vector_count": expected_retrieval_leaf_count,
    "ann_available": False,
    "ann_count": 0,
    "kg_entity_count": 0,
    "kg_relation_count": 0,
}
for key, value in expected.items():
    if health.get(key) != value:
        raise SystemExit(f"v4 KB health mismatch: {key}")
if not health.get("query_embedding_ready"):
    raise SystemExit("v4 query embedding is not ready")
print(f"v4_kb_health_{runtime_profile}=passed")
PY
"${sudo_cmd[@]}" systemctl restart kuangbiao-api.service
for _ in $(seq 1 45); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18080/health >/dev/null; then break; fi
  sleep 2
done
python3 - "${app}" "${deploy_id}" <<'PY'
import json
import sqlite3
import sys
import urllib.request
from pathlib import Path

app = Path(sys.argv[1])
deploy_id = sys.argv[2]
with urllib.request.urlopen("http://127.0.0.1:18080/health", timeout=5) as response:
    health = json.load(response)
if not health.get("ok") or not health.get("knowledge_base_enabled"):
    raise SystemExit("public API health failed")
if not health.get("auth_required") or not health.get("registration_enabled"):
    raise SystemExit("account or registration architecture changed")
if not health.get("email_verification_ready"):
    raise SystemExit("registration email architecture is not ready")
db = app / "data/app/application.sqlite"
connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
integrity = connection.execute("pragma integrity_check").fetchone()[0]
users = connection.execute("select count(*) from users").fetchone()[0]
connection.close()
if integrity != "ok":
    raise SystemExit("application database integrity failed")
counts_path = app / f"data/backups/v4-cutover-{deploy_id}/pre_cutover_counts.json"
baseline_users = int(json.loads(counts_path.read_text(encoding="utf-8"))["users"])
if users < baseline_users:
    raise SystemExit("application user records disappeared")
print("platform_health=passed")
print(f"registered_users={users}")
PY
public_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1/knowledge/health)"
if [[ "${public_code}" != "404" ]]; then
  echo "Private KB route exposure changed: ${public_code}" >&2
  exit 1
fi
echo "public_private_kb_boundary=passed"
"${sudo_cmd[@]}" systemctl is-active --quiet deeptutor-cloud.service
deeptutor_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)"
if [[ "${deeptutor_code}" != "200" ]]; then
  echo "DeepTutor health changed: ${deeptutor_code}" >&2
  exit 1
fi
echo "deeptutor_boundary=passed"
REMOTE

DEPLOY_COMPLETE=true
trap - ERR
echo "deployment_status=complete"
echo "backup_id=${DEPLOY_ID}"
echo "runtime_id=${EXPECTED_RUNTIME_ID}"
if [[ -n "${DEPLOY_APPROVAL_SHA256}" ]]; then
  echo "deployment_approval_sha256=${DEPLOY_APPROVAL_SHA256}"
fi
