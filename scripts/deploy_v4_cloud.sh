#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
CLOUD_CONFIG="${CLOUD_CONFIG:-${PROJECT_ROOT}/.cloud.env}"
MODE="${1:-}"
RUNTIME_PROFILE=""
ROLLBACK_ID=""
ROLLBACK_RECORD_FLAG="${3:-}"
ROLLBACK_RECORD_SHA256="${4:-}"
DEPLOY_CONFIRMATION="${3:-}"
DEPLOY_APPROVAL_FLAG="${4:-}"
DEPLOY_APPROVAL_FILE="${5:-}"
READ_ONLY_INSPECTION_CONFIRMATION="${3:-}"
EXPECTED_DECISION_VERSION="t092"
FROZEN_T094_MANIFEST_SHA256="a396b105b9695366a7e23036299190624be6df55f77b45787b71e1fe212d81ee"
FROZEN_T094_CLOSURE_SHA256="e4a145a1ad5e92b60b5cec963e2f3818af21f531142404c6bf547b0f3c1bc139"
FROZEN_T094_CORPUS_SHA256="87d103460c9bf885c80d1aedcebceab62110df161a63b8292e7ac3796ece0269"

usage() {
  cat >&2 <<'USAGE'
Usage:
  bash scripts/deploy_v4_cloud.sh preflight t094|t096
  bash scripts/deploy_v4_cloud.sh inspect-dependencies t096 \
    --confirm-read-only-remote-inspection
  bash scripts/deploy_v4_cloud.sh deploy t094
  bash scripts/deploy_v4_cloud.sh deploy t096 --confirm-t096-production-cutover \
    --approval-file /absolute/path/to/t096-deployment-approval.json
  bash scripts/deploy_v4_cloud.sh rollback BACKUP_ID \
    --deployment-record-sha256 SHA256

preflight validates local immutable assets and source closure.  It does not
change the cloud runtime.  T096 remains a local candidate unless the separate
deploy command is explicitly authorized and completes all remote gates.
USAGE
}

if [[ "${MODE}" != "preflight" && "${MODE}" != "inspect-dependencies" \
  && "${MODE}" != "deploy" && "${MODE}" != "rollback" ]]; then
  usage
  exit 2
fi
if [[ "${MODE}" == "rollback" ]]; then
  ROLLBACK_ID="${2:-}"
  if [[ ! "${ROLLBACK_ID}" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
    echo "BACKUP_ID must use the UTC form YYYYMMDDTHHMMSSZ." >&2
    usage
    exit 2
  fi
  if [[ "${ROLLBACK_RECORD_FLAG}" != "--deployment-record-sha256" \
    || ! "${ROLLBACK_RECORD_SHA256}" =~ ^[0-9a-f]{64}$ \
    || -n "${5:-}" ]]; then
    echo "Rollback requires the independently retained deployment-record SHA-256." >&2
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
if [[ "${MODE}" == "inspect-dependencies" \
  && ( "${RUNTIME_PROFILE}" != "t096" \
    || "${READ_ONLY_INSPECTION_CONFIRMATION}" \
      != "--confirm-read-only-remote-inspection" ) ]]; then
  echo "Dependency inspection requires t096 and explicit read-only remote confirmation." >&2
  usage
  exit 2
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
  echo "T096 requires an external release-and-runtime-bound deployment approval file." >&2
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
    PRE_CUTOVER_MANIFEST_REL="${V4_MANIFEST_REL}"
    EXPECTED_PRE_CUTOVER_RUNTIME_ID="${EXPECTED_RUNTIME_ID}"
    EXPECTED_PRE_CUTOVER_MANIFEST_SHA256="${FROZEN_T094_MANIFEST_SHA256}"
    EXPECTED_PRE_CUTOVER_CLOSURE_SHA256="${FROZEN_T094_CLOSURE_SHA256}"
    EXPECTED_PRE_CUTOVER_CORPUS_SHA256="${FROZEN_T094_CORPUS_SHA256}"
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
    PRE_CUTOVER_MANIFEST_REL="data/knowledge_base_v4/runtime_private/hybrid_fixed20_t094_v1/runtime_manifest.json"
    EXPECTED_PRE_CUTOVER_RUNTIME_ID="v4-hybrid-fixed20-p1fix-t094-v1"
    EXPECTED_PRE_CUTOVER_MANIFEST_SHA256="${FROZEN_T094_MANIFEST_SHA256}"
    EXPECTED_PRE_CUTOVER_CLOSURE_SHA256="${FROZEN_T094_CLOSURE_SHA256}"
    EXPECTED_PRE_CUTOVER_CORPUS_SHA256="${FROZEN_T094_CORPUS_SHA256}"
    ;;
esac
V4_MANIFEST="${PROJECT_ROOT}/${V4_MANIFEST_REL:-}"
PRE_CUTOVER_MANIFEST="${PROJECT_ROOT}/${PRE_CUTOVER_MANIFEST_REL:-}"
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
  local expected_binding_json="${2:-}"
  local expected_record_sha256="${3:-}"
  local expected_backup_manifest_sha256="${4:-}"
  if [[ ! "${expected_backup_manifest_sha256}" =~ ^[0-9a-f]{64}$ ]]; then
    echo "Rollback requires the externally retained backup Manifest SHA-256." >&2
    return 1
  fi
  if [[ -n "${expected_binding_json}" ]]; then
    local observed_binding_json
    observed_binding_json="$(inspect_remote_rollback_binding "${backup_id}")"
    if [[ "${observed_binding_json}" != "${expected_binding_json}" ]]; then
      echo "Deployment record changed after rollback lock acquisition." >&2
      return 1
    fi
    echo "rollback_record_post_lock_revalidation=passed"
  fi
  emit_approved_operational_file \
    "${PROJECT_ROOT}/scripts/v4_cutover_backup.py" \
    "${LOCAL_CUTOVER_BACKUP_HELPER_SHA256}" \
    | "${SSH[@]}" "${REMOTE}" python3 - verify \
      "${CLOUD_APP_DIR}" "${backup_id}"
  "${SSH[@]}" "${REMOTE}" bash -s -- \
    "${CLOUD_APP_DIR}" "${backup_id}" "${expected_record_sha256}" \
    "${expected_backup_manifest_sha256}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
backup_id="$2"
expected_record_sha256="$3"
expected_backup_manifest_sha256="$4"
if [[ ! "${backup_id}" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
  echo "Invalid rollback identifier" >&2
  exit 1
fi
backup="${app}/data/backups/v4-cutover-${backup_id}"
if [[ ! -d "${backup}" || ! -f "${backup}/backup_manifest.json" ]]; then
  echo "Rollback point is incomplete: ${backup_id}" >&2
  exit 1
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo "Rollback requires direct remote root." >&2
  exit 1
fi

# Validate the complete rollback package while both services are still up.  A
# corrupt or partial package must never turn a recoverable incident into an
# avoidable outage merely because rollback was requested.
python3 - "${app}" "${backup}" "${backup_id}" \
  "${expected_backup_manifest_sha256}" <<'PY'
import hashlib
import json
import posixpath
import sqlite3
import sys
import tarfile
from pathlib import Path

app = Path(sys.argv[1]).resolve()
backup = Path(sys.argv[2]).resolve()
backup_id = sys.argv[3]
expected_backup_manifest_sha256 = sys.argv[4]
manifest_path = backup / "backup_manifest.json"
manifest_digest_path = backup / "backup_manifest.sha256"
if not manifest_digest_path.is_file():
    raise SystemExit("rollback Manifest digest is missing")

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

digest_tokens = manifest_digest_path.read_text(encoding="utf-8").split()
if (
    len(digest_tokens) != 2
    or digest_tokens[1] != "backup_manifest.json"
    or digest_tokens[0] != sha256(manifest_path)
    or digest_tokens[0] != expected_backup_manifest_sha256
):
    raise SystemExit("rollback Manifest hash changed")
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if not isinstance(manifest, dict):
    raise SystemExit("rollback backup Manifest must be an object")
if manifest.get("schema_version") != "geowiki.v4-cutover-backup.v2":
    raise SystemExit("rollback backup schema changed")
if manifest.get("backup_id") != backup_id:
    raise SystemExit("rollback backup identity changed")

files = manifest.get("files")
if not isinstance(files, dict) or not files:
    raise SystemExit("rollback file manifest is missing")
for relative, expected in files.items():
    raw_path = backup / str(relative)
    path = raw_path.resolve()
    try:
        path.relative_to(backup)
    except ValueError as error:
        raise SystemExit("rollback file escapes backup") from error
    if raw_path.is_symlink() or not path.is_file() or sha256(path) != expected:
        raise SystemExit(f"rollback file hash mismatch: {relative}")

for archive_name, required_root, allowed_roots in (
    (
        "application-code.tar.gz",
        None,
        {"src", "scripts", "deploy", "web", "schemas", "requirements.txt", "pyproject.toml"},
    ),
    ("virtualenv.tar.gz", ".venv", None),
):
    archive = backup / archive_name
    with tarfile.open(archive, "r:gz") as stream:
        names = []
        seen = set()
        symlinks = set()
        for member in stream.getmembers():
            member_path = Path(member.name)
            if (
                not member.name
                or member_path.is_absolute()
                or ".." in member_path.parts
                or member_path.as_posix() != member.name
            ):
                raise SystemExit(f"unsafe rollback archive member: {member.name}")
            if member.name in seen:
                raise SystemExit(f"duplicate rollback archive member: {member.name}")
            seen.add(member.name)
            if not (member.isdir() or member.isreg() or member.issym()):
                raise SystemExit(
                    f"unsupported rollback archive member type: {member.name}"
                )
            if required_root and not (
                member.name == required_root
                or member.name.startswith(required_root + "/")
            ):
                raise SystemExit(
                    f"rollback archive member is outside {required_root}: {member.name}"
                )
            if allowed_roots and member_path.parts[0] not in allowed_roots:
                raise SystemExit(
                    f"rollback archive member is out of scope: {member.name}"
                )
            if member.issym():
                target = Path(member.linkname)
                if not required_root:
                    raise SystemExit(f"unsafe rollback archive symlink: {member.name}")
                if target.is_absolute():
                    raise SystemExit(f"unsafe rollback archive symlink: {member.name}")
                resolved_link = posixpath.normpath(
                    posixpath.join(
                        member_path.parent.as_posix(), member.linkname
                    )
                )
                if resolved_link == ".." or resolved_link.startswith("../"):
                    raise SystemExit(
                        f"unsafe rollback archive symlink: {member.name}"
                    )
                if required_root and not (
                    resolved_link == required_root
                    or resolved_link.startswith(required_root + "/")
                ):
                    raise SystemExit(
                        f"unsafe rollback archive symlink: {member.name}"
                    )
                symlinks.add(member.name)
            names.append(member.name)
        for symlink in symlinks:
            if any(name.startswith(symlink + "/") for name in names):
                raise SystemExit(
                    f"rollback archive member descends through symlink: {symlink}"
                )
        if required_root and not any(
            name == required_root or name.startswith(required_root + "/")
            for name in names
        ):
            raise SystemExit(f"rollback archive is missing {required_root}")

runtime_assets = manifest.get("runtime_assets")
if not isinstance(runtime_assets, list) or not runtime_assets:
    raise SystemExit("rollback runtime assets are missing")
seen_runtime_assets = set()
for item in runtime_assets:
    if not isinstance(item, dict):
        raise SystemExit("rollback runtime asset entry is invalid")
    relative = str(item.get("path") or "")
    if relative in seen_runtime_assets:
        raise SystemExit(f"duplicate rollback runtime asset: {relative}")
    seen_runtime_assets.add(relative)
    expected = str(item.get("sha256") or "")
    raw_source = backup / "runtime-assets" / relative
    source = raw_source.resolve()
    destination = (app / relative).resolve()
    try:
        source.relative_to(backup / "runtime-assets")
        destination.relative_to(app)
    except ValueError as error:
        raise SystemExit("rollback runtime asset escapes root") from error
    if raw_source.is_symlink() or not source.is_file() or sha256(source) != expected:
        raise SystemExit(f"rollback runtime asset hash mismatch: {relative}")
    if source.suffix == ".sqlite":
        connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        try:
            if connection.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise SystemExit(f"rollback SQLite integrity failed: {relative}")
        finally:
            connection.close()

for name in ("application.sqlite", "candidates.sqlite"):
    path = backup / name
    if not path.is_file():
        continue
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if connection.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise SystemExit(f"rollback retained SQLite integrity failed: {name}")
    finally:
        connection.close()
print("rollback_package_pre_stop_validation=passed")
PY

if [[ -n "${expected_record_sha256}" ]]; then
python3 - "${app}" "${backup_id}" "${expected_record_sha256}" <<'PY'
import hashlib
import os
import stat
import sys
from pathlib import Path

app = Path(os.path.abspath(sys.argv[1]))
deployment_id = sys.argv[2]
expected = sys.argv[3]
record = app / "data/deployments" / f"{deployment_id}.json"
current = Path(record.anchor)
for part in record.parts[1:]:
    current /= part
    metadata = current.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise SystemExit("deployment record path contains a symlink")
flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
flags |= getattr(os, "O_NOFOLLOW", 0)
descriptor = os.open(record, flags)
try:
    before = os.fstat(descriptor)
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_uid != 0
        or stat.S_IMODE(before.st_mode) != 0o600
    ):
        raise SystemExit("deployment record metadata changed")
    digest = hashlib.sha256()
    while True:
        block = os.read(descriptor, 64 * 1024)
        if not block:
            break
        digest.update(block)
    after = os.fstat(descriptor)
    named = record.stat(follow_symlinks=False)
finally:
    os.close(descriptor)
fields = (
    "st_dev", "st_ino", "st_mode", "st_nlink", "st_uid", "st_gid",
    "st_size", "st_mtime_ns", "st_ctime_ns",
)
if any(getattr(before, field) != getattr(after, field) for field in fields):
    raise SystemExit("deployment record changed during final rollback check")
if any(getattr(before, field) != getattr(named, field) for field in fields):
    raise SystemExit("deployment record name changed during final rollback check")
if digest.hexdigest() != expected:
    raise SystemExit("deployment record differs immediately before service stop")
print("rollback_record_immediate_pre_stop_revalidation=passed")
PY
fi

# The deployment record transitively binds the rollback package, but the
# package itself must also remain byte-identical at the final stop boundary.
# Automatic rollback has no completed deployment record yet, so it relies on
# the create-time Manifest digest captured by the deployment driver.
python3 - \
  "${backup}/backup_manifest.json" "${backup}/backup_manifest.sha256" \
  "${expected_backup_manifest_sha256}" <<'PY'
import hashlib
import os
import stat
import sys
from pathlib import Path

manifest = Path(os.path.abspath(sys.argv[1]))
digest_path = Path(os.path.abspath(sys.argv[2]))
expected = sys.argv[3]

def identity(metadata):
    return (
        metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_nlink,
        metadata.st_uid, metadata.st_gid, metadata.st_size,
        metadata.st_mtime_ns, metadata.st_ctime_ns,
    )

def stable_read(path, label):
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"{label} path contains a symlink")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != 0
            or stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed")
        blocks = []
        while True:
            block = os.read(descriptor, 64 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = path.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise SystemExit(f"{label} size changed while it was read")
    return payload

manifest_raw = stable_read(manifest, "rollback Manifest")
digest_raw = stable_read(digest_path, "rollback Manifest digest")
observed = hashlib.sha256(manifest_raw).hexdigest()
try:
    tokens = digest_raw.decode("ascii").split()
except UnicodeDecodeError as error:
    raise SystemExit("rollback Manifest digest is not ASCII") from error
if observed != expected or tokens != [expected, "backup_manifest.json"]:
    raise SystemExit("rollback Manifest differs immediately before service stop")
print("rollback_manifest_immediate_pre_stop_revalidation=passed")
PY

systemctl stop kuangbiao-api.service kuangbiao-kb.service
failed_state="${backup}/failed-state-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "${failed_state}"
chmod 0700 "${failed_state}"
for candidate in src scripts deploy web schemas requirements.txt pyproject.toml .venv; do
  if [[ -e "${app}/${candidate}" ]]; then
    mv "${app}/${candidate}" "${failed_state}/${candidate}"
  fi
done
python3 - \
  "${app}" "${backup}" "${failed_state}" \
  "${expected_backup_manifest_sha256}" <<'PY'
import hashlib
import json
import os
import posixpath
import stat
import sys
import tarfile
from pathlib import Path

app = Path(os.path.abspath(sys.argv[1]))
backup = Path(os.path.abspath(sys.argv[2]))
failed_state = Path(os.path.abspath(sys.argv[3]))
expected_manifest_sha256 = sys.argv[4]
stage = failed_state / "verified-rollback-archives"

def identity(metadata):
    return (
        metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_nlink,
        metadata.st_uid, metadata.st_gid, metadata.st_size,
        metadata.st_mtime_ns, metadata.st_ctime_ns,
    )

def no_symlinks(candidate, label):
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"{label} path contains a symlink")

def stable_private_bytes(candidate, label):
    no_symlinks(candidate, label)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(candidate, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != 0
            or stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed")
        blocks = []
        while True:
            block = os.read(descriptor, 64 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = candidate.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise SystemExit(f"{label} size changed while it was read")
    return payload

manifest_raw = stable_private_bytes(
    backup / "backup_manifest.json",
    "rollback archive Manifest",
)
if hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_sha256:
    raise SystemExit("rollback archive Manifest differs from its external anchor")
manifest = json.loads(manifest_raw.decode("utf-8"))
files = manifest.get("files")
if not isinstance(files, dict):
    raise SystemExit("rollback archive file Manifest is missing")
try:
    stage.mkdir(mode=0o700)
except FileExistsError as error:
    raise SystemExit("rollback archive staging directory already exists") from error

def validate_members(stream, *, required_root=None, allowed_roots=None):
    names = []
    seen = set()
    symlinks = set()
    members = stream.getmembers()
    for member in members:
        member_path = Path(member.name)
        if (
            not member.name
            or member_path.is_absolute()
            or ".." in member_path.parts
            or member_path.as_posix() != member.name
        ):
            raise SystemExit(f"unsafe rollback archive member: {member.name}")
        if member.name in seen:
            raise SystemExit(f"duplicate rollback archive member: {member.name}")
        seen.add(member.name)
        if not (member.isdir() or member.isreg() or member.issym()):
            raise SystemExit(
                f"unsupported rollback archive member type: {member.name}"
            )
        if required_root and not (
            member.name == required_root
            or member.name.startswith(required_root + "/")
        ):
            raise SystemExit(
                f"rollback archive member is outside {required_root}: {member.name}"
            )
        if allowed_roots and member_path.parts[0] not in allowed_roots:
            raise SystemExit(f"rollback archive member is out of scope: {member.name}")
        if member.issym():
            if not required_root:
                raise SystemExit(f"unsafe rollback archive symlink: {member.name}")
            target = Path(member.linkname)
            if target.is_absolute():
                raise SystemExit(f"unsafe rollback archive symlink: {member.name}")
            resolved_link = posixpath.normpath(
                posixpath.join(member_path.parent.as_posix(), member.linkname)
            )
            if not (
                resolved_link == required_root
                or resolved_link.startswith(required_root + "/")
            ):
                raise SystemExit(
                    f"unsafe rollback archive symlink: {member.name}"
                )
            symlinks.add(member.name)
        names.append(member.name)
    for symlink in symlinks:
        if any(name.startswith(symlink + "/") for name in names):
            raise SystemExit(
                f"rollback archive member descends through symlink: {symlink}"
            )
    if required_root and not any(
        name == required_root or name.startswith(required_root + "/")
        for name in names
    ):
        raise SystemExit(f"rollback archive is missing {required_root}")
    return members

for archive_name, required_root, allowed_roots in (
    (
        "application-code.tar.gz",
        None,
        {
            "src", "scripts", "deploy", "web", "schemas",
            "requirements.txt", "pyproject.toml",
        },
    ),
    ("virtualenv.tar.gz", ".venv", None),
):
    expected = files.get(archive_name)
    if not isinstance(expected, str) or len(expected) != 64:
        raise SystemExit(f"rollback archive identity is missing: {archive_name}")
    source = backup / archive_name
    no_symlinks(source, f"rollback archive {archive_name}")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(source, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != 0
            or stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise SystemExit(f"rollback archive metadata changed: {archive_name}")
        digest = hashlib.sha256()
        observed_size = 0
        while True:
            block = os.read(descriptor, 1024 * 1024)
            if not block:
                break
            digest.update(block)
            observed_size += len(block)
        if digest.hexdigest() != expected or observed_size != before.st_size:
            raise SystemExit(f"rollback archive hash changed: {archive_name}")
        os.lseek(descriptor, 0, os.SEEK_SET)
        with os.fdopen(os.dup(descriptor), "rb") as archive_file:
            with tarfile.open(fileobj=archive_file, mode="r:gz") as stream:
                members = validate_members(
                    stream,
                    required_root=required_root,
                    allowed_roots=allowed_roots,
                )
                stream.extractall(stage, members=members)
        after = os.fstat(descriptor)
        named = source.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"rollback archive changed while consumed: {archive_name}")

observed_roots = {path.name for path in stage.iterdir()}
allowed_stage_roots = {
    "src", "scripts", "deploy", "web", "schemas", "requirements.txt",
    "pyproject.toml", ".venv",
}
if not {"src", ".venv"} <= observed_roots or not observed_roots <= allowed_stage_roots:
    raise SystemExit("rollback archive staging roots are incomplete or unsafe")
for child in sorted(stage.iterdir(), key=lambda path: path.name):
    destination = app / child.name
    if destination.exists() or destination.is_symlink():
        raise SystemExit(f"rollback destination unexpectedly exists: {child.name}")
    os.replace(child, destination)
stage.rmdir()
print("rollback_archives_hash_bound_at_extraction=passed")
PY
python3 - "${app}" <<'PY'
import os
from pathlib import Path
import shutil
import stat
import sys

app = Path(os.path.abspath(sys.argv[1]))
production_roots = ("src", "scripts", "deploy", "web", "schemas")
top_files = ("requirements.txt", "pyproject.toml")
for name in production_roots:
    root = app / name
    if not root.exists():
        continue
    if root.is_symlink() or not root.is_dir():
        raise SystemExit(f"restored production root is unsafe: {name}")
    for directory, directory_names, file_names in os.walk(
        root,
        topdown=True,
        followlinks=False,
    ):
        directory_path = Path(directory)
        for child_name in list(directory_names):
            child = directory_path / child_name
            metadata = child.lstat()
            if stat.S_ISLNK(metadata.st_mode):
                raise SystemExit(f"restored production code contains a symlink: {child}")
            if not stat.S_ISDIR(metadata.st_mode):
                raise SystemExit(f"restored production code contains a special node: {child}")
            if child_name == "__pycache__":
                shutil.rmtree(child)
                directory_names.remove(child_name)
        os.chown(directory_path, 0, 0)
        os.chmod(directory_path, 0o755)
        for child_name in file_names:
            child = directory_path / child_name
            metadata = child.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                raise SystemExit(f"restored production code contains a special node: {child}")
            mode = 0o755 if stat.S_IMODE(metadata.st_mode) & 0o111 else 0o644
            os.chown(child, 0, 0)
            os.chmod(child, mode)
for name in top_files:
    path = app / name
    if not path.exists():
        continue
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode):
        raise SystemExit(f"restored top-level production file is unsafe: {name}")
    mode = 0o755 if stat.S_IMODE(metadata.st_mode) & 0o111 else 0o644
    os.chown(path, 0, 0)
    os.chmod(path, mode)

venv = app / ".venv"
if venv.is_symlink() or not venv.is_dir():
    raise SystemExit("restored virtual environment is unsafe")
for directory, directory_names, file_names in os.walk(
    venv,
    topdown=True,
    followlinks=False,
):
    directory_path = Path(directory)
    os.chown(directory_path, 0, 0)
    os.chmod(directory_path, 0o755)
    kept = []
    for child_name in directory_names:
        child = directory_path / child_name
        metadata = child.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            resolved = child.resolve(strict=True)
            target_metadata = resolved.stat()
            if not (stat.S_ISDIR(target_metadata.st_mode) or stat.S_ISREG(target_metadata.st_mode)):
                raise SystemExit(f"restored virtual environment symlink is unsafe: {child}")
            if stat.S_IMODE(target_metadata.st_mode) & 0o022:
                raise SystemExit(f"restored virtual environment symlink target is writable: {child}")
            os.chown(child, 0, 0, follow_symlinks=False)
            continue
        if not stat.S_ISDIR(metadata.st_mode):
            raise SystemExit(f"restored virtual environment contains a special node: {child}")
        kept.append(child_name)
    directory_names[:] = kept
    for child_name in file_names:
        child = directory_path / child_name
        metadata = child.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            resolved = child.resolve(strict=True)
            target_metadata = resolved.stat()
            if not stat.S_ISREG(target_metadata.st_mode):
                raise SystemExit(f"restored virtual environment symlink is unsafe: {child}")
            if stat.S_IMODE(target_metadata.st_mode) & 0o022:
                raise SystemExit(f"restored virtual environment symlink target is writable: {child}")
            os.chown(child, 0, 0, follow_symlinks=False)
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise SystemExit(f"restored virtual environment contains a special node: {child}")
        mode = 0o755 if stat.S_IMODE(metadata.st_mode) & 0o111 else 0o644
        os.chown(child, 0, 0)
        os.chmod(child, mode)
print("rollback_code_and_virtualenv_seal=passed")
PY
python3 - \
  "${backup}/runtime.env" "${app}/.env" \
  "${backup}/backup_manifest.json" \
  "${expected_backup_manifest_sha256}" <<'PY'
import grp
import hashlib
import json
import os
import pwd
import secrets
import stat
import sys
from pathlib import Path

source = Path(os.path.abspath(sys.argv[1]))
destination = Path(os.path.abspath(sys.argv[2]))
manifest_path = Path(os.path.abspath(sys.argv[3]))
expected_manifest_sha256 = sys.argv[4]

def identity(metadata):
    return (
        metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_nlink,
        metadata.st_uid, metadata.st_gid, metadata.st_size,
        metadata.st_mtime_ns, metadata.st_ctime_ns,
    )

def stable_read(
    candidate,
    label,
    *,
    expected_uid=None,
    expected_mode=None,
    approved_identities=None,
):
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"{label} path contains a symlink")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(candidate, flags)
    try:
        before = os.fstat(descriptor)
        observed = (
            before.st_uid,
            before.st_gid,
            stat.S_IMODE(before.st_mode),
        )
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or (
                approved_identities is not None
                and observed not in approved_identities
            )
            or (
                approved_identities is None
                and expected_uid is not None
                and before.st_uid != expected_uid
            )
            or (
                approved_identities is None
                and expected_mode is not None
                and stat.S_IMODE(before.st_mode) != expected_mode
            )
        ):
            raise SystemExit(f"{label} metadata changed")
        blocks = []
        while True:
            block = os.read(descriptor, 64 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = candidate.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise SystemExit(f"{label} size changed while it was read")
    return payload, before

manifest_raw, _manifest_metadata = stable_read(
    manifest_path,
    "backup Manifest",
    expected_uid=0,
    expected_mode=0o600,
)
if hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_sha256:
    raise SystemExit("backup Manifest differs from its external anchor")
manifest = json.loads(manifest_raw.decode("utf-8"))
source_uid = manifest.get("source_runtime_env_uid")
source_gid = manifest.get("source_runtime_env_gid")
source_mode = manifest.get("source_runtime_env_mode")
source_sha256 = manifest.get("source_runtime_env_sha256")
if (
    manifest.get("runtime_env_restore_policy")
    != "root_owned_kuangbiao_group_readable_0640_atomic_replace"
):
    raise SystemExit("backup runtime environment restore policy changed")
group_gid = grp.getgrnam("kuangbiao").gr_gid
account = pwd.getpwnam("kuangbiao")
approved_source_identities = {
    (account.pw_uid, group_gid, 0o600),
    (0, group_gid, 0o640),
}
source_identity = (
    source_uid,
    source_gid,
    int(source_mode, 8) if source_mode in {"0600", "0640"} else -1,
)
if (
    source_identity not in approved_source_identities
    or not isinstance(source_sha256, str)
    or len(source_sha256) != 64
):
    raise SystemExit("backup runtime environment contract changed")
payload, _source_metadata = stable_read(
    source,
    "backup runtime environment",
    expected_uid=0,
    expected_mode=0o600,
)
if hashlib.sha256(payload).hexdigest() != source_sha256:
    raise SystemExit("backup runtime environment bytes changed")
activated_identity = (0, group_gid, 0o640)
destination_raw, destination_metadata = stable_read(
    destination,
    "live runtime environment",
    approved_identities={source_identity, activated_identity},
)
if (
    source_identity != activated_identity
    and (
        destination_metadata.st_uid,
        destination_metadata.st_gid,
        stat.S_IMODE(destination_metadata.st_mode),
    ) == source_identity
    and hashlib.sha256(destination_raw).hexdigest() != source_sha256
):
    raise SystemExit("pre-activation runtime environment bytes changed")
group_gid = grp.getgrnam("kuangbiao").gr_gid
temporary = None
descriptor = -1
try:
    for _ in range(8):
        candidate = destination.with_name(
            f".env.rollback.{secrets.token_hex(8)}.tmp"
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(candidate, flags, 0o600)
        except FileExistsError:
            continue
        temporary = candidate
        break
    if temporary is None or descriptor < 0:
        raise SystemExit("cannot reserve rollback environment temporary file")
    offset = 0
    while offset < len(payload):
        offset += os.write(descriptor, payload[offset:])
    os.fchown(descriptor, 0, group_gid)
    os.fchmod(descriptor, 0o640)
    os.fsync(descriptor)
    os.close(descriptor)
    descriptor = -1
    if identity(destination.lstat()) != identity(destination_metadata):
        raise SystemExit("live runtime environment changed before rollback replace")
    os.replace(temporary, destination)
    temporary = None
    parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
finally:
    if descriptor >= 0:
        os.close(descriptor)
    if temporary is not None:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
final_raw, _final_metadata = stable_read(
    destination,
    "restored runtime environment",
    approved_identities={activated_identity},
)
if final_raw != payload:
    raise SystemExit("restored runtime environment bytes changed")
print("rollback_runtime_environment_atomic_restore=passed")
PY
python3 - "${app}" "${backup}" "${expected_backup_manifest_sha256}" <<'PY'
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
from pathlib import Path

app = Path(os.path.abspath(sys.argv[1]))
backup = Path(os.path.abspath(sys.argv[2]))
expected_manifest_sha256 = sys.argv[3]

def identity(metadata):
    return (
        metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_nlink,
        metadata.st_uid, metadata.st_gid, metadata.st_size,
        metadata.st_mtime_ns, metadata.st_ctime_ns,
    )

def no_symlinks(candidate, label):
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"{label} path contains a symlink")

def stable_read(candidate, label):
    no_symlinks(candidate, label)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(candidate, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != 0
            or stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed")
        blocks = []
        while True:
            block = os.read(descriptor, 1024 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = candidate.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise SystemExit(f"{label} size changed while it was read")
    return payload

def stable_digest(candidate, label):
    no_symlinks(candidate, label)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(candidate, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != 0
            or stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed")
        digest = hashlib.sha256()
        observed_size = 0
        while True:
            block = os.read(descriptor, 1024 * 1024)
            if not block:
                break
            digest.update(block)
            observed_size += len(block)
        after = os.fstat(descriptor)
        named = candidate.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"{label} changed while it was hashed")
    if observed_size != before.st_size:
        raise SystemExit(f"{label} size changed while it was hashed")
    return digest.hexdigest()

def copy_atomic(source, destination, label, expected):
    no_symlinks(source, label)
    source_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    source_flags |= getattr(os, "O_NOFOLLOW", 0)
    source_descriptor = os.open(source, source_flags)
    temporary = None
    destination_descriptor = -1
    try:
        source_before = os.fstat(source_descriptor)
        if (
            not stat.S_ISREG(source_before.st_mode)
            or source_before.st_nlink != 1
            or source_before.st_uid != 0
            or stat.S_IMODE(source_before.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed")
        for _ in range(8):
            candidate = destination.with_name(
                f".{destination.name}.rollback.{secrets.token_hex(8)}.tmp"
            )
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                destination_descriptor = os.open(candidate, flags, 0o600)
            except FileExistsError:
                continue
            temporary = candidate
            break
        if temporary is None or destination_descriptor < 0:
            raise SystemExit("cannot reserve Runtime asset temporary file")
        digest = hashlib.sha256()
        copied = 0
        while True:
            block = os.read(source_descriptor, 1024 * 1024)
            if not block:
                break
            digest.update(block)
            copied += len(block)
            offset = 0
            while offset < len(block):
                written = os.write(destination_descriptor, block[offset:])
                if written <= 0:
                    raise SystemExit("Runtime asset temporary write failed")
                offset += written
        os.fchmod(destination_descriptor, 0o600)
        os.fsync(destination_descriptor)
        source_after = os.fstat(source_descriptor)
        source_named = source.stat(follow_symlinks=False)
        if (
            identity(source_before) != identity(source_after)
            or identity(source_before) != identity(source_named)
            or copied != source_before.st_size
        ):
            raise SystemExit(f"{label} changed while it was copied")
        if digest.hexdigest() != expected:
            raise SystemExit(f"{label} hash changed before restore")
        os.close(destination_descriptor)
        destination_descriptor = -1
        os.replace(temporary, destination)
        temporary = None
        parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        os.close(source_descriptor)
        if destination_descriptor >= 0:
            os.close(destination_descriptor)
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

manifest_raw = stable_read(backup / "backup_manifest.json", "backup Manifest")
if hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_sha256:
    raise SystemExit("backup Manifest differs before Runtime asset restore")
manifest = json.loads(manifest_raw.decode("utf-8"))
for item in manifest["runtime_assets"]:
    relative_raw = str(item.get("path") or "")
    relative = Path(relative_raw)
    expected = str(item.get("sha256") or "")
    if (
        not relative_raw
        or relative.is_absolute()
        or relative.as_posix() != relative_raw
        or ".." in relative.parts
        or re.fullmatch(r"[0-9a-f]{64}", expected) is None
    ):
        raise SystemExit("rollback Runtime asset entry is unsafe")
    source = backup / "runtime-assets" / relative
    destination = app / relative
    source.relative_to(backup / "runtime-assets")
    destination.relative_to(app)
    no_symlinks(destination.parent, "rollback Runtime asset destination")
    if not destination.parent.is_dir():
        raise SystemExit("rollback Runtime asset destination parent is missing")
    try:
        destination_metadata = destination.lstat()
    except FileNotFoundError:
        destination_metadata = None
    if destination_metadata is not None and (
        not stat.S_ISREG(destination_metadata.st_mode)
        or stat.S_ISLNK(destination_metadata.st_mode)
        or destination_metadata.st_nlink != 1
    ):
        raise SystemExit("rollback Runtime asset destination is unsafe")
    copy_atomic(
        source,
        destination,
        f"rollback Runtime asset {relative_raw}",
        expected,
    )
    if stable_digest(
        destination,
        f"restored Runtime asset {relative_raw}",
    ) != expected:
        raise SystemExit(f"restored Runtime asset hash changed: {relative_raw}")
    if destination.suffix == ".sqlite":
        connection = sqlite3.connect(f"file:{destination}?mode=ro", uri=True)
        try:
            if connection.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise SystemExit(f"restored SQLite integrity failed: {relative_raw}")
        finally:
            connection.close()
PY
if [[ -f "${backup}/kuangbiao-api.service" ]]; then
  install -m 0644 "${backup}/kuangbiao-api.service" /etc/systemd/system/kuangbiao-api.service
fi
if [[ -f "${backup}/kuangbiao-kb.service" ]]; then
  install -m 0644 "${backup}/kuangbiao-kb.service" /etc/systemd/system/kuangbiao-kb.service
fi
chown -R kuangbiao:kuangbiao "${app}/data/knowledge_base_v4"
systemctl daemon-reload
systemctl restart kuangbiao-kb.service
for _ in $(seq 1 30); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18081/knowledge/health >/dev/null; then break; fi
  sleep 2
done
python3 - "${backup}/backup_manifest.json" <<'PY'
import json
import sys
import urllib.request
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
with urllib.request.urlopen(
    "http://127.0.0.1:18081/knowledge/health", timeout=5
) as response:
    health = json.load(response)
if health.get("status") != "ok":
    raise SystemExit("rollback knowledge health failed")
if health.get("runtime_id") != manifest.get("source_runtime_id"):
    raise SystemExit("rollback runtime identity mismatch")
PY
systemctl restart kuangbiao-api.service
for _ in $(seq 1 30); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18080/health >/dev/null; then break; fi
  sleep 2
done
curl --fail --silent --max-time 5 http://127.0.0.1:18080/health >/dev/null
if [[ -f "${backup}/deeptutor-was-active" ]]; then
  systemctl is-active --quiet deeptutor-cloud.service
  [[ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)" == "200" ]]
fi
echo "rollback_status=complete"
echo "rollback_id=${backup_id}"
echo "application_and_candidate_databases=preserved_live"
REMOTE
}

emit_approved_operational_file() {
  local path="$1"
  local expected_sha256="$2"
  "${PYTHON_BIN}" - "${path}" "${expected_sha256}" <<'PY'
import hashlib
import os
import stat
import sys
from pathlib import Path

path = Path(os.path.abspath(sys.argv[1]))
expected = sys.argv[2]
current = Path(path.anchor)
for part in path.parts[1:]:
    current /= part
    metadata = current.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise SystemExit(f"approved operational helper path is a symlink: {current}")
payload = path.read_bytes()
if not path.is_file() or hashlib.sha256(payload).hexdigest() != expected:
    raise SystemExit(f"approved operational helper changed: {path}")
sys.stdout.buffer.write(payload)
PY
}

inspect_remote_rollback_binding() {
  local deployment_id="$1"
  emit_approved_operational_file \
    "${PROJECT_ROOT}/scripts/verify_deployment_record.py" \
    "${LOCAL_DEPLOYMENT_RECORD_HELPER_SHA256}" \
    | "${SSH[@]}" "${REMOTE}" python3 - inspect-rollback \
      "${CLOUD_APP_DIR}" "${deployment_id}" \
      --expected-record-sha256 "${ROLLBACK_RECORD_SHA256}"
}

assert_remote_root_configuration() {
  if [[ "${CLOUD_USER}" != "root" ]]; then
    echo "Deployment and rollback require direct remote root; sudo fallback is forbidden." >&2
    return 1
  fi
}

run_remote_lock_helper() {
  local mode="$1"
  local deployment_id="$2"
  local authorization_sha256="$3"
  local purpose="$4"
  local token="${5:-}"
  local arguments=(
    "${mode}" "${CLOUD_APP_DIR}" "${deployment_id}"
    "${authorization_sha256}" "${purpose}"
  )
  if [[ -n "${token}" ]]; then arguments+=("${token}"); fi
  emit_approved_operational_file \
    "${PROJECT_ROOT}/scripts/deployment_lock.py" \
    "${LOCAL_DEPLOYMENT_LOCK_HELPER_SHA256}" \
    | "${SSH[@]}" "${REMOTE}" python3 - "${arguments[@]}"
}

if [[ "${MODE}" == "rollback" ]]; then
  if [[ ! -x "${PYTHON_BIN}" ]]; then
    echo "Missing local project Python: ${PYTHON_BIN}" >&2
    exit 1
  fi
  ROLLBACK_HELPER_IDENTITY="$(PYTHONPATH="${PROJECT_ROOT}/src" "${PYTHON_BIN}" - \
    "${PROJECT_ROOT}" <<'PY'
import sys
from pathlib import Path
from mining_qa.deployment_approval import compute_git_production_identity

identity = compute_git_production_identity(Path(sys.argv[1]), require_clean=True)
print(identity.git_commit)
print(identity.production_bundle_sha256)
files = dict(identity.files)
for required in (
    "scripts/deploy_v4_cloud.sh",
    "scripts/deployment_lock.py",
    "scripts/v4_cutover_backup.py",
    "scripts/verify_deployment_record.py",
    "scripts/verify_production_bundle.py",
):
    if required not in files:
        raise SystemExit(f"rollback helper must be Git-tracked: {required}")
    print(files[required])
PY
  )"
  ROLLBACK_LOCAL_GIT_COMMIT="$(sed -n '1p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  ROLLBACK_LOCAL_PRODUCTION_BUNDLE_SHA256="$(sed -n '2p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  LOCAL_DEPLOY_SCRIPT_SHA256="$(sed -n '3p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  LOCAL_DEPLOYMENT_LOCK_HELPER_SHA256="$(sed -n '4p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  LOCAL_CUTOVER_BACKUP_HELPER_SHA256="$(sed -n '5p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  LOCAL_DEPLOYMENT_RECORD_HELPER_SHA256="$(sed -n '6p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  LOCAL_BUNDLE_VERIFIER_SHA256="$(sed -n '7p' <<<"${ROLLBACK_HELPER_IDENTITY}")"
  load_cloud_config
  assert_remote_root_configuration
  ROLLBACK_BINDING_JSON="$(inspect_remote_rollback_binding "${ROLLBACK_ID}")"
  ROLLBACK_BINDING_VALUES="$("${PYTHON_BIN}" - \
    "${ROLLBACK_BINDING_JSON}" "${ROLLBACK_ID}" \
    "${ROLLBACK_RECORD_SHA256}" "${ROLLBACK_LOCAL_GIT_COMMIT}" \
    "${ROLLBACK_LOCAL_PRODUCTION_BUNDLE_SHA256}" \
    "${LOCAL_DEPLOY_SCRIPT_SHA256}" \
    "${LOCAL_DEPLOYMENT_LOCK_HELPER_SHA256}" \
    "${LOCAL_CUTOVER_BACKUP_HELPER_SHA256}" \
    "${LOCAL_DEPLOYMENT_RECORD_HELPER_SHA256}" \
    "${LOCAL_BUNDLE_VERIFIER_SHA256}" <<'PY'
import json
import re
import sys

body = json.loads(sys.argv[1])
expected_fields = {
    "schema_version",
    "deployment_id",
    "release_record_sha256",
    "git_commit",
    "production_bundle_sha256",
    "production_bundle_file_sha256",
    "deployment_approval_sha256",
    "backup_manifest_sha256",
    "operational_file_sha256",
}
if not isinstance(body, dict) or set(body) != expected_fields:
    raise SystemExit("remote rollback binding fields changed")
if body.get("schema_version") != "geowiki.rollback-release-binding.v1":
    raise SystemExit("remote rollback binding schema changed")
if body.get("deployment_id") != sys.argv[2]:
    raise SystemExit("remote rollback deployment identity changed")
for field in (
    "release_record_sha256",
    "production_bundle_sha256",
    "production_bundle_file_sha256",
    "deployment_approval_sha256",
    "backup_manifest_sha256",
):
    if not isinstance(body.get(field), str) or re.fullmatch(
        r"[0-9a-f]{64}", body[field]
    ) is None:
        raise SystemExit(f"remote rollback {field} is invalid")
if body["release_record_sha256"] != sys.argv[3]:
    raise SystemExit("deployment record differs from the independent external anchor")
if body.get("git_commit") != sys.argv[4]:
    raise SystemExit(
        "rollback requires a clean checkout of the original deployment commit"
    )
if body["production_bundle_sha256"] != sys.argv[5]:
    raise SystemExit(
        "rollback requires the original deployment production bundle"
    )
expected_helpers = {
    "scripts/deploy_v4_cloud.sh": sys.argv[6],
    "scripts/deployment_lock.py": sys.argv[7],
    "scripts/v4_cutover_backup.py": sys.argv[8],
    "scripts/verify_deployment_record.py": sys.argv[9],
    "scripts/verify_production_bundle.py": sys.argv[10],
}
if body.get("operational_file_sha256") != expected_helpers:
    raise SystemExit("rollback operational helpers differ from the original release")
print(body["release_record_sha256"])
print(body["deployment_approval_sha256"])
print(body["backup_manifest_sha256"])
PY
  )"
  ANCHORED_ROLLBACK_RECORD_SHA256="$(sed -n '1p' <<<"${ROLLBACK_BINDING_VALUES}")"
  ANCHORED_ROLLBACK_APPROVAL_SHA256="$(sed -n '2p' <<<"${ROLLBACK_BINDING_VALUES}")"
  ANCHORED_ROLLBACK_BACKUP_MANIFEST_SHA256="$(sed -n '3p' <<<"${ROLLBACK_BINDING_VALUES}")"
  ROLLBACK_LOCK_ID="rollback-${ROLLBACK_ID}"
  ROLLBACK_AUTHORIZATION_SHA256="$("${PYTHON_BIN}" - \
    "${ROLLBACK_ID}" "${ANCHORED_ROLLBACK_RECORD_SHA256}" \
    "${ANCHORED_ROLLBACK_APPROVAL_SHA256}" \
    "${ANCHORED_ROLLBACK_BACKUP_MANIFEST_SHA256}" <<'PY'
import hashlib
import json
import sys

authorization = {
    "purpose": "rollback",
    "deployment_id": sys.argv[1],
    "deployment_record_sha256": sys.argv[2],
    "deployment_approval_sha256": sys.argv[3],
    "backup_manifest_sha256": sys.argv[4],
}
payload = json.dumps(
    authorization,
    ensure_ascii=False,
    sort_keys=True,
    separators=(",", ":"),
).encode("utf-8")
print(hashlib.sha256(payload).hexdigest())
PY
  )"
  ROLLBACK_LOCK_OUTPUT="$(run_remote_lock_helper acquire \
    "${ROLLBACK_LOCK_ID}" "${ROLLBACK_AUTHORIZATION_SHA256}" rollback)"
  ROLLBACK_LOCK_TOKEN="$(awk -F= '$1 == "deployment_lock_token" {print $2}' \
    <<<"${ROLLBACK_LOCK_OUTPUT}")"
  if [[ ! "${ROLLBACK_LOCK_TOKEN}" =~ ^[0-9a-f]{64}$ ]]; then
    echo "Remote rollback lock acquisition failed." >&2
    exit 1
  fi
  rollback_exit_handler() {
    local rc=$?
    trap - ERR INT TERM HUP EXIT
    echo "rollback_lock_retained=manual_audit_required" >&2
    cleanup
    exit "${rc}"
  }
  trap rollback_exit_handler EXIT
  trap 'exit $?' ERR
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  run_remote_lock_helper assert-held \
    "${ROLLBACK_LOCK_ID}" "${ROLLBACK_AUTHORIZATION_SHA256}" rollback \
    "${ROLLBACK_LOCK_TOKEN}" >/dev/null
  remote_rollback \
    "${ROLLBACK_ID}" "${ROLLBACK_BINDING_JSON}" \
    "${ANCHORED_ROLLBACK_RECORD_SHA256}" \
    "${ANCHORED_ROLLBACK_BACKUP_MANIFEST_SHA256}"
  run_remote_lock_helper release \
    "${ROLLBACK_LOCK_ID}" "${ROLLBACK_AUTHORIZATION_SHA256}" rollback \
    "${ROLLBACK_LOCK_TOKEN}" >/dev/null
  ROLLBACK_LOCK_TOKEN=""
  trap - ERR INT TERM HUP EXIT
  cleanup
  exit 0
fi

for relative_path in "${V4_ASSETS[@]}"; do
  if [[ ! -f "${PROJECT_ROOT}/${relative_path}" ]]; then
    echo "Missing v4 runtime asset: ${relative_path}" >&2
    exit 1
  fi
done
if [[ "${MODE}" == "deploy" && ! -f "${PRE_CUTOVER_MANIFEST}" ]]; then
  echo "Missing pre-cutover runtime Manifest: ${PRE_CUTOVER_MANIFEST_REL}" >&2
  exit 1
fi

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "Missing local project Python: ${PYTHON_BIN}" >&2
  exit 1
fi

LOCAL_VALIDATION_OUTPUT="$("${PYTHON_BIN}" - \
  "${PROJECT_ROOT}" "${V4_MANIFEST}" "${EXPECTED_RUNTIME_ID}" \
  "${RUNTIME_PROFILE}" "${MODE}" "${V4_MANIFEST_REL}" \
  "${DEPLOY_APPROVAL_FILE}" "${V4_ASSETS[@]}" <<'PY'
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

root = Path(os.path.abspath(sys.argv[1]))
current = Path(root.anchor)
for part in root.parts[1:]:
    current /= part
    metadata = current.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise SystemExit(f"Project root or ancestor is a symlink: {current}")
if not root.is_dir():
    raise SystemExit("Project root is not a directory")

def safe_project_file(raw_relative: str) -> Path:
    relative = Path(raw_relative)
    if (
        not raw_relative
        or relative.is_absolute()
        or relative.as_posix() != raw_relative
        or ".." in relative.parts
    ):
        raise SystemExit(f"Unsafe project asset path: {raw_relative}")
    path = root / relative
    current = root
    for part in relative.parts:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"Project asset or ancestor is a symlink: {raw_relative}")
    if not path.is_file():
        raise SystemExit(f"Project asset is not a regular file: {raw_relative}")
    return path

manifest_path = safe_project_file(sys.argv[6])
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
    path = safe_project_file(str(item["path"]))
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
    path = safe_project_file(relative)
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

from mining_qa.deployment_approval import (
    DeploymentApprovalError,
    PRODUCTION_TRACKED_SCOPE,
    compute_git_production_identity,
)

try:
    production_identity = compute_git_production_identity(
        root,
        require_clean=(mode in {"deploy", "inspect-dependencies"}),
    )
except DeploymentApprovalError as error:
    raise SystemExit(str(error)) from error
operational_files = (
    "scripts/deploy_v4_cloud.sh",
    "scripts/v4_cutover_backup.py",
    "scripts/verify_deployment_record.py",
    "scripts/verify_production_bundle.py",
    "scripts/deployment_lock.py",
    "scripts/verify_runtime_dependencies.py",
    "scripts/validate_t096_online_acceptance.py",
    "scripts/export_t096_production_audit.py",
    "src/mining_qa/deployment_approval.py",
)
operational_files_tracked = all(
    subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", operational_file],
        cwd=root,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    for operational_file in operational_files
)
production_scope_clean = all(
    subprocess.run(
        command,
        cwd=root,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    for command in (
        ["git", "diff", "--quiet", "--", *PRODUCTION_TRACKED_SCOPE],
        ["git", "diff", "--cached", "--quiet", "--", *PRODUCTION_TRACKED_SCOPE],
    )
)
if mode == "deploy" and not operational_files_tracked:
    for operational_file in operational_files:
        if subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", operational_file],
            cwd=root,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode != 0:
            raise SystemExit(
                f"deployment operational file must be Git-tracked: {operational_file}"
            )

if mode == "deploy" and runtime_profile == "t096":
    from datetime import timedelta
    from mining_qa.deployment_approval import (
        validate_t096_deployment_approval,
    )

    approval_path = Path(approval_path_raw).expanduser()
    if not approval_path.is_absolute():
        raise SystemExit("T096 deployment approval path must be absolute")
    approval_path = Path(os.path.abspath(approval_path))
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
            git_commit=production_identity.git_commit,
            production_bundle_sha256=(
                production_identity.production_bundle_sha256
            ),
            minimum_remaining=timedelta(minutes=30),
        )
    except DeploymentApprovalError as error:
        raise SystemExit(str(error)) from error
    print(f"t096_deployment_approval_sha256={approval.record_sha256}")
    print(
        "t096_online_acceptance_suite_sha256="
        + approval.online_acceptance_suite_sha256
    )
    print(
        "t096_runtime_dependency_sha256="
        + approval.runtime_dependency_sha256
    )
print(f"git_commit={production_identity.git_commit}")
print(f"production_bundle_sha256={production_identity.production_bundle_sha256}")
print(f"production_bundle_file_count={production_identity.file_count}")
print(
    "production_bundle_approvable="
    + (
        "true"
        if production_scope_clean and operational_files_tracked
        else "false"
    )
)
print(f"runtime_manifest_sha256={hashlib.sha256(manifest_path.read_bytes()).hexdigest()}")
print(f"runtime_import_closure_sha256={closure.get('closure_sha256')}")
print(f"corpus_sha256={artifacts['corpus']['sha256']}")
print(f"local_{runtime_profile}_assets_import_closure_and_git_tracking=verified")
PY
)"
printf '%s\n' "${LOCAL_VALIDATION_OUTPUT}"
LOCAL_GIT_COMMIT="$(awk -F= '$1 == "git_commit" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
LOCAL_PRODUCTION_BUNDLE_SHA256="$(awk -F= '$1 == "production_bundle_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
LOCAL_RUNTIME_MANIFEST_SHA256="$(awk -F= '$1 == "runtime_manifest_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
LOCAL_RUNTIME_IMPORT_CLOSURE_SHA256="$(awk -F= '$1 == "runtime_import_closure_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
LOCAL_CORPUS_SHA256="$(awk -F= '$1 == "corpus_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
VALIDATED_DEPLOY_APPROVAL_SHA256="$(awk -F= '$1 == "t096_deployment_approval_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
VALIDATED_ONLINE_ACCEPTANCE_SUITE_SHA256="$(awk -F= '$1 == "t096_online_acceptance_suite_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"
VALIDATED_RUNTIME_DEPENDENCY_SHA256="$(awk -F= '$1 == "t096_runtime_dependency_sha256" {print $2}' <<<"${LOCAL_VALIDATION_OUTPUT}")"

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
ONLINE_ACCEPTANCE_SUITE_SHA256=""
RUNTIME_DEPENDENCY_SHA256=""
if [[ "${MODE}" == "deploy" && "${RUNTIME_PROFILE}" == "t096" ]]; then
  DEPLOY_APPROVAL_SHA256="${VALIDATED_DEPLOY_APPROVAL_SHA256}"
  ONLINE_ACCEPTANCE_SUITE_SHA256="${VALIDATED_ONLINE_ACCEPTANCE_SUITE_SHA256}"
  RUNTIME_DEPENDENCY_SHA256="${VALIDATED_RUNTIME_DEPENDENCY_SHA256}"
  if [[ -z "${DEPLOY_APPROVAL_SHA256}" \
    || -z "${ONLINE_ACCEPTANCE_SUITE_SHA256}" \
    || ! "${RUNTIME_DEPENDENCY_SHA256}" =~ ^[0-9a-f]{64}$ \
    || "$(sha256sum -- "${DEPLOY_APPROVAL_FILE}" | awk '{print $1}')" \
      != "${DEPLOY_APPROVAL_SHA256}" ]]; then
    echo "T096 deployment approval changed after validation." >&2
    exit 1
  fi
fi

# Recompute the complete non-secret release identity immediately before cloud
# configuration is read. This closes the approval-to-network TOCTOU window for
# Git-tracked production bytes.
RECHECK_IDENTITY="$(PYTHONPATH="${PROJECT_ROOT}/src" "${PYTHON_BIN}" - \
  "${PROJECT_ROOT}" <<'PY'
import base64
import json
import sys
from pathlib import Path
from mining_qa.deployment_approval import (
    compute_git_production_identity,
    production_bundle_document,
)

identity = compute_git_production_identity(Path(sys.argv[1]), require_clean=True)
print(identity.git_commit)
print(identity.production_bundle_sha256)
document = production_bundle_document(
    dict(identity.files),
    dict(identity.git_modes),
)
encoded = json.dumps(
    document,
    ensure_ascii=False,
    sort_keys=True,
    separators=(",", ":"),
).encode("utf-8")
print(base64.b64encode(encoded).decode("ascii"))
approved_files = dict(identity.files)
for required in (
    "scripts/verify_production_bundle.py",
    "scripts/v4_cutover_backup.py",
    "scripts/deployment_lock.py",
    "scripts/verify_runtime_dependencies.py",
    "scripts/verify_deployment_record.py",
    "scripts/validate_t096_online_acceptance.py",
    "scripts/export_t096_production_audit.py",
):
    digest = approved_files.get(required)
    if digest is None:
        raise SystemExit(f"approved operational helper is missing: {required}")
    print(digest)
requirements_digest = approved_files.get("requirements.txt")
if requirements_digest is None:
    raise SystemExit("approved requirements.txt is missing")
print(requirements_digest)
PY
)"
if [[ "$(sed -n '1p' <<<"${RECHECK_IDENTITY}")" != "${LOCAL_GIT_COMMIT}" \
  || "$(sed -n '2p' <<<"${RECHECK_IDENTITY}")" \
    != "${LOCAL_PRODUCTION_BUNDLE_SHA256}" ]]; then
  echo "Git production identity changed after approval validation." >&2
  exit 1
fi
LOCAL_PRODUCTION_BUNDLE_B64="$(sed -n '3p' <<<"${RECHECK_IDENTITY}")"
LOCAL_BUNDLE_VERIFIER_SHA256="$(sed -n '4p' <<<"${RECHECK_IDENTITY}")"
LOCAL_CUTOVER_BACKUP_HELPER_SHA256="$(sed -n '5p' <<<"${RECHECK_IDENTITY}")"
LOCAL_DEPLOYMENT_LOCK_HELPER_SHA256="$(sed -n '6p' <<<"${RECHECK_IDENTITY}")"
LOCAL_DEPENDENCY_HELPER_SHA256="$(sed -n '7p' <<<"${RECHECK_IDENTITY}")"
LOCAL_DEPLOYMENT_RECORD_HELPER_SHA256="$(sed -n '8p' <<<"${RECHECK_IDENTITY}")"
LOCAL_ACCEPTANCE_RUNNER_SHA256="$(sed -n '9p' <<<"${RECHECK_IDENTITY}")"
LOCAL_AUDIT_EXPORTER_SHA256="$(sed -n '10p' <<<"${RECHECK_IDENTITY}")"
LOCAL_REQUIREMENTS_SHA256="$(sed -n '11p' <<<"${RECHECK_IDENTITY}")"
if [[ -z "${LOCAL_PRODUCTION_BUNDLE_B64}" ]]; then
  echo "Git production bundle document is missing." >&2
  exit 1
fi

if [[ "${MODE}" == "inspect-dependencies" ]]; then
  load_cloud_config
  assert_remote_root_configuration
  "${SSH[@]}" "${REMOTE}" bash -s -- \
    "${CLOUD_APP_DIR}" "${LOCAL_REQUIREMENTS_SHA256}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
expected_requirements_sha256="$2"
if [[ "$(id -u)" -ne 0 ]]; then
  echo "Dependency inspection requires direct remote root." >&2
  exit 1
fi
python3 -B - "${app}" "${expected_requirements_sha256}" <<'PY'
import hashlib
import os
import stat
import sys
from pathlib import Path

app = Path(os.path.abspath(sys.argv[1]))
expected = sys.argv[2]
for path in (app, app / ".venv", app / ".venv/bin/python", app / "requirements.txt"):
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode) and current != app / ".venv/bin/python":
            raise SystemExit(f"dependency inspection path contains symlink: {current}")
requirements = app / "requirements.txt"
if not requirements.is_file():
    raise SystemExit("remote requirements.txt is missing")
if hashlib.sha256(requirements.read_bytes()).hexdigest() != expected:
    raise SystemExit(
        "remote requirements.txt differs from the prospective release; "
        "use a separately approved dependency-provisioning workflow"
    )
PY
REMOTE
  # A dependency digest is approvable only when the existing virtual
  # environment can also be sealed by the later cutover without mutation or a
  # surprise outage. Run the exact approved verifier in read-only preseal mode
  # here; deploy repeats the check under the global cutover lock.
  emit_approved_operational_file \
    "${PROJECT_ROOT}/scripts/verify_production_bundle.py" \
    "${LOCAL_BUNDLE_VERIFIER_SHA256}" \
    | "${SSH[@]}" "${REMOTE}" python3 -B - preseal \
      "${CLOUD_APP_DIR}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
      "${LOCAL_PRODUCTION_BUNDLE_B64}"
  DEPENDENCY_INSPECTION_OUTPUT="$(emit_approved_operational_file \
    "${PROJECT_ROOT}/scripts/verify_runtime_dependencies.py" \
    "${LOCAL_DEPENDENCY_HELPER_SHA256}" \
    | "${SSH[@]}" "${REMOTE}" "${CLOUD_APP_DIR}/.venv/bin/python" -I -S -B - \
      generate --python "${CLOUD_APP_DIR}/.venv/bin/python" \
      --project-root "${CLOUD_APP_DIR}" --venv-root "${CLOUD_APP_DIR}/.venv" \
      --requirements "${CLOUD_APP_DIR}/requirements.txt" --digest-only)"
  "${PYTHON_BIN}" - "${DEPENDENCY_INSPECTION_OUTPUT}" <<'PY'
import json
import re
import sys

body = json.loads(sys.argv[1])
digest = body.get("runtime_dependency_sha256") if isinstance(body, dict) else None
if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
    raise SystemExit("remote dependency inspection returned an invalid digest")
if set(body) != {"schema_version", "status", "runtime_dependency_sha256"}:
    raise SystemExit("remote dependency inspection output fields changed")
print(f"runtime_dependency_sha256={digest}")
print("dependency_inspection=read_only_complete")
PY
  trap - EXIT
  cleanup
  exit 0
fi

revalidate_deployment_approval() {
  local phase="$1"
  local minimum_remaining_seconds="$2"
  if [[ "${RUNTIME_PROFILE}" != "t096" ]]; then return 0; fi
  local output
  output="$(PYTHONPATH="${PROJECT_ROOT}/src" "${PYTHON_BIN}" - \
    "${DEPLOY_APPROVAL_FILE}" "${V4_MANIFEST}" "${EXPECTED_RUNTIME_ID}" \
    "${LOCAL_GIT_COMMIT}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
    "${RUNTIME_DEPENDENCY_SHA256}" "${DEPLOY_APPROVAL_SHA256}" \
    "${minimum_remaining_seconds}" <<'PY'
from datetime import timedelta
import sys
from pathlib import Path

from mining_qa.deployment_approval import validate_t096_deployment_approval

approval = validate_t096_deployment_approval(
    Path(sys.argv[1]),
    runtime_id=sys.argv[3],
    runtime_manifest_path=Path(sys.argv[2]),
    git_commit=sys.argv[4],
    production_bundle_sha256=sys.argv[5],
    runtime_dependency_sha256=sys.argv[6],
    approval_record_sha256=sys.argv[7],
    minimum_remaining=timedelta(seconds=int(sys.argv[8])),
)
print(approval.record_sha256)
print(approval.runtime_dependency_sha256)
print(approval.online_acceptance_suite_sha256)
PY
  )"
  if [[ "$(sed -n '1p' <<<"${output}")" != "${DEPLOY_APPROVAL_SHA256}" \
    || "$(sed -n '2p' <<<"${output}")" != "${RUNTIME_DEPENDENCY_SHA256}" \
    || "$(sed -n '3p' <<<"${output}")" != "${ONLINE_ACCEPTANCE_SUITE_SHA256}" ]]; then
    echo "T096 deployment approval identity changed during ${phase}." >&2
    return 1
  fi
  echo "deployment_approval_revalidation_${phase}=passed"
}

verify_remote_runtime_dependencies() {
  local phase="$1"
  if [[ "${RUNTIME_PROFILE}" != "t096" ]]; then return 0; fi
  "${SSH[@]}" "${REMOTE}" python3 - \
    "${CLOUD_APP_DIR}" "${LOCAL_REQUIREMENTS_SHA256}" <<'PY'
import hashlib
import os
import stat
import sys
from pathlib import Path

app = Path(os.path.abspath(sys.argv[1]))
expected = sys.argv[2]
requirements = app / "requirements.txt"
for path in (app, requirements, app / ".venv", app / ".venv/bin/python"):
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode) and current != app / ".venv/bin/python":
            raise SystemExit(f"dependency verification path contains symlink: {current}")
if not requirements.is_file():
    raise SystemExit("remote requirements.txt is missing")
if hashlib.sha256(requirements.read_bytes()).hexdigest() != expected:
    raise SystemExit("remote requirements.txt differs from approved release")
PY
  emit_approved_operational_file \
    "${PROJECT_ROOT}/scripts/verify_runtime_dependencies.py" \
    "${LOCAL_DEPENDENCY_HELPER_SHA256}" \
    | "${SSH[@]}" "${REMOTE}" "${CLOUD_APP_DIR}/.venv/bin/python" -I -S - \
      verify --python "${CLOUD_APP_DIR}/.venv/bin/python" \
      --project-root "${CLOUD_APP_DIR}" --venv-root "${CLOUD_APP_DIR}/.venv" \
      --requirements "${CLOUD_APP_DIR}/requirements.txt" \
      --expected-sha256 "${RUNTIME_DEPENDENCY_SHA256}" >/dev/null
  echo "runtime_dependency_revalidation_${phase}=passed"
}

PRE_CUTOVER_MANIFEST_SHA256="$(sha256sum -- "${PRE_CUTOVER_MANIFEST}" | awk '{print $1}')"
if [[ "${PRE_CUTOVER_MANIFEST_SHA256}" != "${EXPECTED_PRE_CUTOVER_MANIFEST_SHA256}" ]]; then
  echo "Frozen T094 pre-cutover Manifest identity changed." >&2
  exit 1
fi
"${PYTHON_BIN}" - \
  "${PRE_CUTOVER_MANIFEST}" "${EXPECTED_PRE_CUTOVER_RUNTIME_ID}" \
  "${EXPECTED_PRE_CUTOVER_CLOSURE_SHA256}" \
  "${EXPECTED_PRE_CUTOVER_CORPUS_SHA256}" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if manifest.get("runtime_id") != sys.argv[2]:
    raise SystemExit("Frozen T094 pre-cutover Runtime identity changed")
closure = (manifest.get("runtime_sources") or {}).get("python_import_closure") or {}
if closure.get("closure_sha256") != sys.argv[3]:
    raise SystemExit("Frozen T094 pre-cutover closure identity changed")
corpus = (manifest.get("artifacts") or {}).get("corpus") or {}
if corpus.get("sha256") != sys.argv[4]:
    raise SystemExit("Frozen T094 pre-cutover corpus identity changed")
print("frozen_t094_pre_cutover_identity=verified")
PY

# Credentials and network state are needed only after the complete local
# profile, asset, authorization and import-closure gate has passed.
load_cloud_config
assert_remote_root_configuration

DEPLOY_ID="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_CREATED=false
BACKUP_MANIFEST_SHA256=""
DEPLOY_COMPLETE=false
ROLLBACK_IN_PROGRESS=false
ROLLBACK_FAILED=false
DEPLOY_LOCK_ACQUIRED=false
if [[ "${RUNTIME_PROFILE}" == "t096" ]]; then
  DEPLOY_LOCK_AUTHORIZATION_SHA256="${DEPLOY_APPROVAL_SHA256}"
else
  DEPLOY_LOCK_AUTHORIZATION_SHA256="$(printf '%s:%s:%s' \
    "${RUNTIME_PROFILE}" "${DEPLOY_ID}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
    | sha256sum | awk '{print $1}')"
fi

# The first remote contact atomically acquires the global cutover lock and
# permanently consumes the T096 approval. A failed attempt requires a new
# approval; stale locks are retained for manual audit.
DEPLOY_LOCK_OUTPUT="$(run_remote_lock_helper acquire \
  "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy)"
DEPLOY_LOCK_TOKEN="$(awk -F= '$1 == "deployment_lock_token" {print $2}' \
  <<<"${DEPLOY_LOCK_OUTPUT}")"
if [[ ! "${DEPLOY_LOCK_TOKEN}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Remote deployment lock acquisition failed." >&2
  exit 1
fi
DEPLOY_LOCK_ACQUIRED=true

deployment_exit_handler() {
  local rc=$?
  # Prevent ERR/INT/TERM recursion while rollback and SSH cleanup run. EXIT is
  # the single owner of both operations, so ControlMaster cleanup is never
  # lost when the deployment safety trap replaces load_cloud_config's trap.
  trap - ERR INT TERM HUP EXIT
  if [[ "${BACKUP_CREATED}" == "true" \
    && "${DEPLOY_COMPLETE}" != "true" \
    && "${ROLLBACK_IN_PROGRESS}" != "true" ]]; then
    ROLLBACK_IN_PROGRESS=true
    echo "deployment_status=failed_rolling_back" >&2
    if ! run_remote_lock_helper assert-held \
      "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy \
      "${DEPLOY_LOCK_TOKEN}" >/dev/null \
      || ! remote_rollback \
        "${DEPLOY_ID}" "" "" "${BACKUP_MANIFEST_SHA256}"; then
      ROLLBACK_FAILED=true
      echo "automatic_rollback_status=failed_lock_retained" >&2
    fi
  fi
  if [[ "${DEPLOY_LOCK_ACQUIRED:-false}" == "true" \
    && "${ROLLBACK_FAILED:-false}" != "true" ]]; then
    run_remote_lock_helper release \
      "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy \
      "${DEPLOY_LOCK_TOKEN}" >/dev/null \
      || echo "deployment_lock_release=failed_manual_audit_required" >&2
  fi
  cleanup
  exit "${rc}"
}
trap deployment_exit_handler EXIT
trap 'exit $?' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

run_remote_lock_helper assert-held \
  "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy \
  "${DEPLOY_LOCK_TOKEN}" >/dev/null
"${SSH[@]}" "${REMOTE}" bash -s <<'REMOTE'
set -Eeuo pipefail
if [[ "$(id -u)" -ne 0 ]]; then exit 1; fi
systemctl is-active --quiet kuangbiao-api.service
systemctl is-active --quiet kuangbiao-kb.service
systemctl is-active --quiet deeptutor-cloud.service
[[ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)" == "200" ]]
REMOTE
verify_remote_runtime_dependencies pre_backup
emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/verify_production_bundle.py" \
  "${LOCAL_BUNDLE_VERIFIER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - precheck \
      "${CLOUD_APP_DIR}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
      "${LOCAL_PRODUCTION_BUNDLE_B64}"
emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/verify_production_bundle.py" \
  "${LOCAL_BUNDLE_VERIFIER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - preseal \
      "${CLOUD_APP_DIR}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
      "${LOCAL_PRODUCTION_BUNDLE_B64}"
BACKUP_CREATION_OUTPUT="$(emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/v4_cutover_backup.py" \
  "${LOCAL_CUTOVER_BACKUP_HELPER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - create \
    "${CLOUD_APP_DIR}" "${DEPLOY_ID}" "${PRE_CUTOVER_MANIFEST_REL}" \
    "${EXPECTED_PRE_CUTOVER_RUNTIME_ID}" \
    "${EXPECTED_PRE_CUTOVER_MANIFEST_SHA256}" \
    "${EXPECTED_PRE_CUTOVER_CLOSURE_SHA256}" \
    "${EXPECTED_PRE_CUTOVER_CORPUS_SHA256}" "kuangbiao")"
printf '%s\n' "${BACKUP_CREATION_OUTPUT}"
BACKUP_MANIFEST_SHA256="$(awk -F= \
  '$1 == "backup_manifest_sha256" {print $2}' \
  <<<"${BACKUP_CREATION_OUTPUT}")"
if [[ ! "${BACKUP_MANIFEST_SHA256}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Cutover backup did not return a valid Manifest identity." >&2
  exit 1
fi
BACKUP_CREATED=true
revalidate_deployment_approval pre_stop 900
run_remote_lock_helper assert-held \
  "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy \
  "${DEPLOY_LOCK_TOKEN}" >/dev/null

"${SSH[@]}" "${REMOTE}" bash -s <<'REMOTE'
set -Eeuo pipefail
if [[ "$(id -u)" -ne 0 ]]; then exit 1; fi
systemctl stop kuangbiao-api.service kuangbiao-kb.service
systemctl is-active --quiet deeptutor-cloud.service
[[ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)" == "200" ]]
REMOTE
LOGICAL_DB_STOPPED_REL="data/deployments/.${DEPLOY_ID}.logical-db-stopped.json"
LOGICAL_DB_PRE_PUBLIC_REL="data/deployments/.${DEPLOY_ID}.logical-db-pre-public.json"
emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/v4_cutover_backup.py" \
  "${LOCAL_CUTOVER_BACKUP_HELPER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - snapshot-databases \
    "${CLOUD_APP_DIR}" "${LOGICAL_DB_STOPPED_REL}"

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

emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/verify_production_bundle.py" \
  "${LOCAL_BUNDLE_VERIFIER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - seal \
      "${CLOUD_APP_DIR}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
      "${LOCAL_PRODUCTION_BUNDLE_B64}"
emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/verify_production_bundle.py" \
  "${LOCAL_BUNDLE_VERIFIER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - full \
      "${CLOUD_APP_DIR}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
      "${LOCAL_PRODUCTION_BUNDLE_B64}"
verify_remote_runtime_dependencies post_seal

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
if [[ "$(id -u)" -ne 0 ]]; then
  echo "Cutover requires direct remote root." >&2
  exit 1
fi
chown -R kuangbiao:kuangbiao "${app}/data/knowledge_base_v4"
find "${app}/data/knowledge_base_v4" -type d -exec chmod 700 {} +
find "${app}/data/knowledge_base_v4" -type f -exec chmod 600 {} +
PYTHONDONTWRITEBYTECODE=1 python3 - \
  "${app}" "${manifest_rel}" "${expected_runtime_id}" "${runtime_profile}" <<'PY'
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

root = Path(os.path.abspath(sys.argv[1]))

def safe_remote_file(raw_relative: str) -> Path:
    relative = Path(raw_relative)
    if (
        not raw_relative
        or relative.is_absolute()
        or relative.as_posix() != raw_relative
        or ".." in relative.parts
    ):
        raise SystemExit(f"Unsafe remote Runtime path: {raw_relative}")
    current = root
    for part in relative.parts:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(
                f"Remote Runtime asset or ancestor is a symlink: {raw_relative}"
            )
    if not current.is_file():
        raise SystemExit(f"Remote Runtime asset is not a regular file: {raw_relative}")
    return current

manifest_path = safe_remote_file(sys.argv[2])
expected_runtime_id = sys.argv[3]
runtime_profile = sys.argv[4]
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if manifest.get("runtime_id") != expected_runtime_id:
    raise SystemExit("Unexpected remote v4 runtime_id")

artifacts = manifest.get("artifacts")
if not isinstance(artifacts, dict) or not artifacts:
    raise SystemExit(f"Remote {runtime_profile} private assets are missing")
for label, item in artifacts.items():
    path = safe_remote_file(str(item["path"]))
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
    path = safe_remote_file(relative)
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
  PYTHONDONTWRITEBYTECODE=1 \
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

# Recheck after dependency verification, ownership changes and Runtime
# preloading.  No service is enabled until the approved path+byte bundle is
# still exact.
emit_approved_operational_file \
  "${PROJECT_ROOT}/scripts/verify_production_bundle.py" \
  "${LOCAL_BUNDLE_VERIFIER_SHA256}" \
  | "${SSH[@]}" "${REMOTE}" python3 - full \
      "${CLOUD_APP_DIR}" "${LOCAL_PRODUCTION_BUNDLE_SHA256}" \
      "${LOCAL_PRODUCTION_BUNDLE_B64}"
verify_remote_runtime_dependencies pre_enable
revalidate_deployment_approval pre_enable 300
run_remote_lock_helper assert-held \
  "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy \
  "${DEPLOY_LOCK_TOKEN}" >/dev/null

"${SSH[@]}" "${REMOTE}" bash -s -- \
  "${CLOUD_APP_DIR}" "${V4_MANIFEST_REL}" \
  "${EXPECTED_RUNTIME_ID}" "${EXPECTED_DECISION_VERSION}" "${DEPLOY_ID}" \
  "${RUNTIME_PROFILE}" "${EXPECTED_DOCUMENT_COUNT}" \
  "${EXPECTED_RETRIEVAL_LEAF_COUNT}" "${LOCAL_GIT_COMMIT}" \
  "${LOCAL_PRODUCTION_BUNDLE_SHA256}" "${LOCAL_RUNTIME_MANIFEST_SHA256}" \
  "${LOCAL_RUNTIME_IMPORT_CLOSURE_SHA256}" "${LOCAL_CORPUS_SHA256}" \
  "${DEPLOY_APPROVAL_SHA256}" "${ONLINE_ACCEPTANCE_SUITE_SHA256}" \
  "${LOCAL_PRODUCTION_BUNDLE_B64}" "${RUNTIME_DEPENDENCY_SHA256}" \
  "${LOGICAL_DB_STOPPED_REL}" "${LOGICAL_DB_PRE_PUBLIC_REL}" \
  "${BACKUP_MANIFEST_SHA256}" <<'REMOTE'
set -Eeuo pipefail
app="$1"
manifest_rel="$2"
expected_runtime_id="$3"
expected_decision_version="$4"
deploy_id="$5"
runtime_profile="$6"
expected_document_count="$7"
expected_retrieval_leaf_count="$8"
git_commit="$9"
production_bundle_sha256="${10}"
runtime_manifest_sha256="${11}"
runtime_import_closure_sha256="${12}"
corpus_sha256="${13}"
deployment_approval_sha256="${14}"
online_acceptance_suite_sha256="${15}"
production_bundle_b64="${16}"
runtime_dependency_sha256="${17}"
logical_db_stopped_rel="${18}"
logical_db_pre_public_rel="${19}"
backup_manifest_sha256="${20}"
if [[ "$(id -u)" -ne 0 ]]; then
  echo "Cutover activation requires direct remote root." >&2
  exit 1
fi
python3 - \
  "${app}/.env" "${app}/${manifest_rel}" "${expected_decision_version}" \
  "${app}/data/backups/v4-cutover-${deploy_id}/backup_manifest.json" \
  "${deploy_id}" "${backup_manifest_sha256}" <<'PY'
import grp
import hashlib
import json
import os
import pwd
import secrets
import stat
import sys
from pathlib import Path

path = Path(os.path.abspath(sys.argv[1]))
backup_manifest_path = Path(os.path.abspath(sys.argv[4]))
deploy_id = sys.argv[5]
expected_backup_manifest_sha256 = sys.argv[6]

def identity(metadata):
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )

def no_symlinks(candidate, label):
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"{label} path contains a symlink")

def stable_read(candidate, label, *, uid, gid=None, mode):
    no_symlinks(candidate, label)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(candidate, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != uid
            or (gid is not None and before.st_gid != gid)
            or stat.S_IMODE(before.st_mode) != mode
        ):
            raise SystemExit(f"{label} metadata changed")
        blocks = []
        while True:
            block = os.read(descriptor, 64 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = candidate.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    if identity(before) != identity(after) or identity(before) != identity(named):
        raise SystemExit(f"{label} changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise SystemExit(f"{label} size changed while it was read")
    return payload, before

manifest_raw, _manifest_metadata = stable_read(
    backup_manifest_path,
    "backup Manifest",
    uid=0,
    mode=0o600,
)
if hashlib.sha256(manifest_raw).hexdigest() != expected_backup_manifest_sha256:
    raise SystemExit("backup Manifest differs from its create-time anchor")
backup_manifest = json.loads(manifest_raw.decode("utf-8"))
if backup_manifest.get("backup_id") != deploy_id:
    raise SystemExit("backup Manifest identity changed")
source_uid = backup_manifest.get("source_runtime_env_uid")
source_gid = backup_manifest.get("source_runtime_env_gid")
source_mode = backup_manifest.get("source_runtime_env_mode")
source_sha256 = backup_manifest.get("source_runtime_env_sha256")
restore_policy = backup_manifest.get("runtime_env_restore_policy")
group_gid = grp.getgrnam("kuangbiao").gr_gid
account = pwd.getpwnam("kuangbiao")
approved_source_identities = {
    (account.pw_uid, group_gid, "0600"),
    (0, group_gid, "0640"),
}
if (
    not isinstance(source_uid, int)
    or not isinstance(source_gid, int)
    or (source_uid, source_gid, source_mode) not in approved_source_identities
    or not isinstance(source_sha256, str)
    or len(source_sha256) != 64
    or restore_policy
    != "root_owned_kuangbiao_group_readable_0640_atomic_replace"
):
    raise SystemExit("backup runtime environment metadata is incomplete")
original_raw, original_metadata = stable_read(
    path,
    "live runtime environment",
    uid=source_uid,
    gid=source_gid,
    mode=int(source_mode, 8),
)
if hashlib.sha256(original_raw).hexdigest() != source_sha256:
    raise SystemExit("live runtime environment changed after backup")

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
lines = original_raw.decode("utf-8").splitlines()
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
payload = ("\n".join(result) + "\n").encode("utf-8")
temporary = None
descriptor = -1
try:
    for _ in range(8):
        candidate = path.with_name(
            f".env.v4-cutover.{deploy_id}.{secrets.token_hex(8)}.tmp"
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(candidate, flags, 0o600)
        except FileExistsError:
            continue
        temporary = candidate
        break
    if temporary is None or descriptor < 0:
        raise SystemExit("cannot reserve runtime environment temporary file")
    offset = 0
    while offset < len(payload):
        offset += os.write(descriptor, payload[offset:])
    os.fchown(descriptor, 0, group_gid)
    os.fchmod(descriptor, 0o640)
    os.fsync(descriptor)
    os.close(descriptor)
    descriptor = -1
    if identity(path.stat(follow_symlinks=False)) != identity(original_metadata):
        raise SystemExit("live runtime environment changed before activation")
    os.replace(temporary, path)
    temporary = None
    parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
finally:
    if descriptor >= 0:
        os.close(descriptor)
    if temporary is not None:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
final_raw, _final_metadata = stable_read(
    path,
    "activated runtime environment",
    uid=0,
    gid=group_gid,
    mode=0o640,
)
if final_raw != payload:
    raise SystemExit("activated runtime environment bytes changed")
PY
python3 - \
  "${app}/.env" "${expected_decision_version}" "${app}/${manifest_rel}" \
  "${app}/data/knowledge_base_v4/runtime_private/candidates.sqlite" <<'PY'
import sys
import grp
import os
import stat
from pathlib import Path

path = Path(os.path.abspath(sys.argv[1]))
metadata = path.lstat()
if (
    stat.S_ISLNK(metadata.st_mode)
    or not stat.S_ISREG(metadata.st_mode)
    or metadata.st_nlink != 1
    or metadata.st_uid != 0
    or metadata.st_gid != grp.getgrnam("kuangbiao").gr_gid
    or stat.S_IMODE(metadata.st_mode) != 0o640
):
    raise SystemExit("activated runtime environment permissions changed")
flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
flags |= getattr(os, "O_NOFOLLOW", 0)
descriptor = os.open(path, flags)
try:
    payload = b""
    while True:
        block = os.read(descriptor, 64 * 1024)
        if not block:
            break
        payload += block
finally:
    os.close(descriptor)
values = {}
for line in payload.decode("utf-8").splitlines():
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
expected = {
    "KNOWLEDGE_RUNTIME_VERSION": "v4",
    "TECHNICAL_SUFFICIENCY_DECISION_VERSION": sys.argv[2],
    "V4_RUNTIME_MANIFEST": sys.argv[3],
    "V4_CANDIDATE_DB_PATH": sys.argv[4],
    "UNIFIED_QUERY_PLANNING_ENABLED": "true",
    "PROMPT_LAYOUT_VARIANT": "schema_prefix",
    "LLM_USAGE_LEDGER_ENABLED": "false",
}
for key, value in expected.items():
    if values.get(key) != value:
        raise SystemExit(f"runtime setting mismatch: {key}")
print("v4_runtime_switches=passed")
PY
install -m 0644 "${app}/deploy/systemd/kuangbiao-kb.service" /etc/systemd/system/kuangbiao-kb.service
install -m 0644 "${app}/deploy/systemd/kuangbiao-api.service" /etc/systemd/system/kuangbiao-api.service
systemctl daemon-reload
systemctl restart kuangbiao-kb.service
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
python3 "${app}/scripts/v4_cutover_backup.py" snapshot-databases \
  "${app}" "${logical_db_pre_public_rel}"
python3 "${app}/scripts/v4_cutover_backup.py" compare-databases \
  "${app}" "${logical_db_stopped_rel}" "${logical_db_pre_public_rel}"
systemctl restart kuangbiao-api.service
for _ in $(seq 1 45); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:18080/health >/dev/null; then break; fi
  sleep 2
done
python3 - \
  "${app}" "${deploy_id}" "${expected_runtime_id}" "${git_commit}" \
  "${production_bundle_sha256}" "${runtime_manifest_sha256}" \
  "${runtime_import_closure_sha256}" "${corpus_sha256}" \
  "${deployment_approval_sha256}" <<'PY'
import json
import sqlite3
import sys
import urllib.request
from pathlib import Path

app = Path(sys.argv[1])
deploy_id = sys.argv[2]
expected_runtime_id = sys.argv[3]
git_commit = sys.argv[4]
production_bundle_sha256 = sys.argv[5]
runtime_manifest_sha256 = sys.argv[6]
runtime_import_closure_sha256 = sys.argv[7]
corpus_sha256 = sys.argv[8]
deployment_approval_sha256 = sys.argv[9] or None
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
baseline_counts = json.loads(counts_path.read_text(encoding="utf-8"))
baseline_users = int(baseline_counts["users"])
if users < baseline_users:
    raise SystemExit("application user records disappeared")

candidate_db = app / "data/knowledge_base_v4/runtime_private/candidates.sqlite"
if not candidate_db.is_file():
    raise SystemExit("candidate database disappeared")
candidate_connection = sqlite3.connect(f"file:{candidate_db}?mode=ro", uri=True)
try:
    candidate_integrity = candidate_connection.execute(
        "pragma integrity_check"
    ).fetchone()[0]
    candidate_tables = [
        str(row[0])
        for row in candidate_connection.execute(
            "select name from sqlite_master "
            "where type='table' and name not like 'sqlite_%' order by name"
        )
    ]
    candidate_counts = {
        table: int(
            candidate_connection.execute(
                f'SELECT count(*) FROM "{table.replace(chr(34), chr(34) * 2)}"'
            ).fetchone()[0]
        )
        for table in candidate_tables
    }
finally:
    candidate_connection.close()
if candidate_integrity != "ok":
    raise SystemExit("candidate database integrity failed")
baseline_candidate_counts = baseline_counts.get("candidate_tables")
if not isinstance(baseline_candidate_counts, dict):
    raise SystemExit("pre-cutover candidate table counts are missing")
for table, baseline_count in baseline_candidate_counts.items():
    if table not in candidate_counts or candidate_counts[table] < int(baseline_count):
        raise SystemExit(f"candidate records disappeared: {table}")

with urllib.request.urlopen(
    "http://127.0.0.1:18080/openapi.json", timeout=5
) as response:
    openapi = json.load(response)
paths = openapi.get("paths")
if not isinstance(paths, dict):
    raise SystemExit("public OpenAPI paths are missing")
evidence_path = paths.get("/api/evidence")
evidence_post = evidence_path.get("post") if isinstance(evidence_path, dict) else None
if not isinstance(evidence_post, dict):
    raise SystemExit("public /api/evidence POST operation is missing")
request_body = evidence_post.get("requestBody")
request_content = request_body.get("content") if isinstance(request_body, dict) else None
request_json = request_content.get("application/json") if isinstance(request_content, dict) else None
request_schema = request_json.get("schema") if isinstance(request_json, dict) else None
if not isinstance(request_schema, dict) or request_schema.get("$ref") != (
    "#/components/schemas/EvidenceRequest"
):
    raise SystemExit("public /api/evidence request is not routed to EvidenceRequest")
responses = evidence_post.get("responses")
success = responses.get("200") if isinstance(responses, dict) else None
success_content = success.get("content") if isinstance(success, dict) else None
success_json = success_content.get("application/json") if isinstance(success_content, dict) else None
success_schema = success_json.get("schema") if isinstance(success_json, dict) else None
if not isinstance(success_schema, dict) or success_schema.get("$ref") != (
    "#/components/schemas/EvidenceBundleResponse"
):
    raise SystemExit(
        "public /api/evidence response is not routed to EvidenceBundleResponse"
    )
schemas = (openapi.get("components") or {}).get("schemas") or {}
snapshot = schemas.get("KnowledgeSnapshot") or {}
snapshot_required_raw = snapshot.get("required")
if not isinstance(snapshot_required_raw, list) or not all(
    isinstance(item, str) for item in snapshot_required_raw
):
    raise SystemExit("Evidence 1.1 KnowledgeSnapshot required is invalid")
snapshot_required = set(snapshot_required_raw)
minimum_snapshot = {
    "evidence_runtime_id",
    "corpus_snapshot_id",
    "evidence_contract_version",
}
if not minimum_snapshot <= snapshot_required:
    raise SystemExit("Evidence 1.1 KnowledgeSnapshot required fields are missing")
evidence = schemas.get("EvidenceBundleResponse") or {}
evidence_required_raw = evidence.get("required")
if not isinstance(evidence_required_raw, list) or not all(
    isinstance(item, str) for item in evidence_required_raw
):
    raise SystemExit("Evidence 1.1 response required is invalid")
evidence_required = set(evidence_required_raw)
if not {"request_id", "trace_id"} <= evidence_required:
    raise SystemExit("Evidence 1.1 request/trace fields are missing")
schema_version = (evidence.get("properties") or {}).get("schema_version") or {}
declared_versions = set(schema_version.get("enum") or [])
for key in ("const", "default"):
    if schema_version.get(key):
        declared_versions.add(schema_version[key])
if "1.1" not in declared_versions:
    raise SystemExit("public Evidence contract is not schema 1.1")

print("platform_health=passed")
print("public_evidence_openapi_1_1=passed")
print(f"registered_users={users}")
print("candidate_database_integrity_and_counts=passed")
PY
public_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1/knowledge/health)"
if [[ "${public_code}" != "404" ]]; then
  echo "Private KB route exposure changed: ${public_code}" >&2
  exit 1
fi
echo "public_private_kb_boundary=passed"
systemctl is-active --quiet deeptutor-cloud.service
deeptutor_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8001/)"
if [[ "${deeptutor_code}" != "200" ]]; then
  echo "DeepTutor health changed: ${deeptutor_code}" >&2
  exit 1
fi
echo "deeptutor_boundary=passed"
python3 "${app}/scripts/v4_cutover_backup.py" verify "${app}" "${deploy_id}"
python3 - \
  "${app}" "${deploy_id}" "${expected_runtime_id}" "${git_commit}" \
  "${production_bundle_sha256}" "${runtime_manifest_sha256}" \
  "${runtime_import_closure_sha256}" "${corpus_sha256}" \
  "${deployment_approval_sha256}" "${online_acceptance_suite_sha256}" \
  "${production_bundle_b64}" "${runtime_dependency_sha256}" \
  "${logical_db_stopped_rel}" "${logical_db_pre_public_rel}" \
  "${backup_manifest_sha256}" <<'PY'
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

app = Path(sys.argv[1])
deploy_id = sys.argv[2]
approval_sha256 = sys.argv[9] or None
online_acceptance_suite_sha256 = sys.argv[10] or None
production_bundle_raw = base64.b64decode(sys.argv[11].encode("ascii"), validate=True)
runtime_dependency_sha256 = sys.argv[12] or None
logical_db_stopped_rel = sys.argv[13]
logical_db_pre_public_rel = sys.argv[14]
expected_backup_manifest_sha256 = sys.argv[15]

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

backup_manifest_path = (
    app / f"data/backups/v4-cutover-{deploy_id}/backup_manifest.json"
)
backup_manifest_digest_path = backup_manifest_path.with_name(
    "backup_manifest.sha256"
)

def stable_private_read(path: Path, label: str) -> bytes:
    path = Path(os.path.abspath(path))
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        metadata = current.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise SystemExit(f"{label} path contains a symlink")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != 0
            or stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed")
        blocks = []
        while True:
            block = os.read(descriptor, 64 * 1024)
            if not block:
                break
            blocks.append(block)
        after = os.fstat(descriptor)
        named = path.stat(follow_symlinks=False)
    finally:
        os.close(descriptor)
    fields = (
        "st_dev", "st_ino", "st_mode", "st_nlink", "st_uid", "st_gid",
        "st_size", "st_mtime_ns", "st_ctime_ns",
    )
    if any(getattr(before, key) != getattr(after, key) for key in fields):
        raise SystemExit(f"{label} changed while it was read")
    if any(getattr(before, key) != getattr(named, key) for key in fields):
        raise SystemExit(f"{label} name changed while it was read")
    payload = b"".join(blocks)
    if len(payload) != before.st_size:
        raise SystemExit(f"{label} size changed while it was read")
    return payload

backup_manifest_raw = stable_private_read(
    backup_manifest_path,
    "release record backup Manifest",
)
backup_manifest_digest_raw = stable_private_read(
    backup_manifest_digest_path,
    "release record backup Manifest digest",
)
try:
    digest_tokens = backup_manifest_digest_raw.decode("ascii").split()
except UnicodeDecodeError as error:
    raise SystemExit("release record backup Manifest digest is invalid") from error
anchored_backup_manifest_sha256 = hashlib.sha256(backup_manifest_raw).hexdigest()
if (
    len(digest_tokens) != 2
    or digest_tokens[1] != "backup_manifest.json"
    or digest_tokens[0] != anchored_backup_manifest_sha256
    or anchored_backup_manifest_sha256 != expected_backup_manifest_sha256
):
    raise SystemExit("release record backup Manifest anchor changed")
backup_manifest = json.loads(backup_manifest_raw.decode("utf-8"))
if backup_manifest.get("backup_id") != deploy_id:
    raise SystemExit("release record backup identity changed")
db = app / "data/app/application.sqlite"
connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
try:
    users = int(connection.execute("select count(*) from users").fetchone()[0])
finally:
    connection.close()
candidate_db = app / "data/knowledge_base_v4/runtime_private/candidates.sqlite"
candidate_connection = sqlite3.connect(f"file:{candidate_db}?mode=ro", uri=True)
try:
    candidate_tables = [
        str(row[0])
        for row in candidate_connection.execute(
            "select name from sqlite_master "
            "where type='table' and name not like 'sqlite_%' order by name"
        )
    ]
    candidate_counts = {
        table: int(
            candidate_connection.execute(
                f'SELECT count(*) FROM "{table.replace(chr(34), chr(34) * 2)}"'
            ).fetchone()[0]
        )
        for table in candidate_tables
    }
finally:
    candidate_connection.close()
candidate_counts_sha256 = hashlib.sha256(
    json.dumps(
        candidate_counts,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
record = {
    "schema_version": "geowiki.production-cutover-record.v1",
    "deployment_id": deploy_id,
    "created_at": datetime.now(timezone.utc).isoformat(),
    "status": "cutover_complete_pending_online_acceptance",
    "runtime_id": sys.argv[3],
    "git_commit": sys.argv[4],
    "production_bundle_sha256": sys.argv[5],
    "runtime_manifest_sha256": sys.argv[6],
    "runtime_import_closure_sha256": sys.argv[7],
    "corpus_sha256": sys.argv[8],
    "runtime_dependency_sha256": runtime_dependency_sha256,
    "backup_id": deploy_id,
    "backup_manifest_sha256": anchored_backup_manifest_sha256,
    "pre_cutover_runtime_id": backup_manifest.get("source_runtime_id"),
    "pre_cutover_runtime_manifest_sha256": backup_manifest.get(
        "source_runtime_manifest_sha256"
    ),
    "deployment_approval_sha256": approval_sha256,
    "online_acceptance": {
        "status": "pending",
        "runner": "separately_authorized_private_fixture",
        "completed_at": None,
    },
    "database_policy": {
        "application": "preserved_live",
        "candidates": "preserved_live",
        "registered_users_after_cutover": users,
        "candidate_table_counts_after_cutover": candidate_counts,
        "candidate_table_counts_sha256": candidate_counts_sha256,
        "logical_content_whitelist": [],
        "stopped_snapshot": {
            "path": logical_db_stopped_rel,
            "sha256": sha256(app / logical_db_stopped_rel),
        },
        "pre_public_snapshot": {
            "path": logical_db_pre_public_rel,
            "sha256": sha256(app / logical_db_pre_public_rel),
        },
    },
}
records = app / "data/deployments"
current = Path(records.anchor)
for part in records.parts[1:]:
    current /= part
    metadata = current.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise SystemExit("deployment records path contains a symlink")
records_metadata = records.lstat()
if (
    not stat.S_ISDIR(records_metadata.st_mode)
    or stat.S_IMODE(records_metadata.st_mode) != 0o700
    or records_metadata.st_uid != 0
):
    raise SystemExit("deployment records directory identity changed")
record_path = records / f"{deploy_id}.json"
bundle_path = records / f"{deploy_id}.production_bundle.json"
bundle = json.loads(production_bundle_raw.decode("utf-8"))
canonical_bundle = json.dumps(
    bundle,
    ensure_ascii=False,
    sort_keys=True,
    separators=(",", ":"),
).encode("utf-8")
if hashlib.sha256(canonical_bundle).hexdigest() != sys.argv[5]:
    raise SystemExit("release record production bundle identity changed")

def write_exclusive(path: Path, payload: bytes, label: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError as error:
        raise SystemExit(f"{label} already exists") from error
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fchown(descriptor, 0, 0)
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_uid != 0
            or stat.S_IMODE(metadata.st_mode) != 0o600
        ):
            raise SystemExit(f"{label} metadata changed during creation")
    finally:
        os.close(descriptor)

write_exclusive(
    bundle_path,
    canonical_bundle + b"\n",
    "deployment production bundle companion",
)
record["production_bundle_manifest"] = {
    "path": bundle_path.relative_to(app).as_posix(),
    "sha256": sha256(bundle_path),
    "extra_file_policy": "fail_closed_owner_review_no_recursive_delete",
}
record["online_acceptance"]["approved_case_spec_sha256"] = (
    online_acceptance_suite_sha256
)
write_exclusive(
    record_path,
    (
        json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    ).encode("utf-8"),
    "deployment record",
)
records_fd = os.open(records, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(records_fd)
finally:
    os.close(records_fd)
print(f"release_record_sha256={sha256(record_path)}")
PY
REMOTE

DEPLOY_COMPLETE=true
run_remote_lock_helper release \
  "${DEPLOY_ID}" "${DEPLOY_LOCK_AUTHORIZATION_SHA256}" deploy \
  "${DEPLOY_LOCK_TOKEN}" >/dev/null
DEPLOY_LOCK_ACQUIRED=false
trap - ERR INT TERM HUP EXIT
cleanup
echo "deployment_status=cutover_complete_pending_online_acceptance"
echo "backup_id=${DEPLOY_ID}"
echo "runtime_id=${EXPECTED_RUNTIME_ID}"
echo "git_commit=${LOCAL_GIT_COMMIT}"
echo "production_bundle_sha256=${LOCAL_PRODUCTION_BUNDLE_SHA256}"
echo "runtime_manifest_sha256=${LOCAL_RUNTIME_MANIFEST_SHA256}"
echo "runtime_import_closure_sha256=${LOCAL_RUNTIME_IMPORT_CLOSURE_SHA256}"
echo "corpus_sha256=${LOCAL_CORPUS_SHA256}"
if [[ -n "${DEPLOY_APPROVAL_SHA256}" ]]; then
  echo "deployment_approval_sha256=${DEPLOY_APPROVAL_SHA256}"
  echo "runtime_dependency_sha256=${RUNTIME_DEPENDENCY_SHA256}"
  echo "online_acceptance_suite_sha256=${ONLINE_ACCEPTANCE_SUITE_SHA256}"
fi
