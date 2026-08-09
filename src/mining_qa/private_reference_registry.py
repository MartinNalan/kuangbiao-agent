from __future__ import annotations

"""Fail-closed resolver for private, unnumbered evidence references.

Public retrieval code names a semantic evidence objective only.  The private
runtime Manifest pins the ignored registry which maps that alias to the
internal document/clause pair for one exact knowledge snapshot.  Resolution
never searches by title and never falls back to a nearby document.
"""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_SCHEMA_VERSION = "geowiki.private-evidence-reference-registry.v1"
DEFAULT_RUNTIME_MANIFEST = (
    PROJECT_ROOT
    / "data"
    / "knowledge_base_v4"
    / "runtime_private"
    / "hybrid_fixed20_t096_v1"
    / "runtime_manifest.json"
)

RESERVE_FILING_MATERIALS_ALIAS = "reserve_filing_materials_complete_catalog"
RESERVE_STAGE_TECHNICAL_BASIS_ALIAS = "reserve_stage_technical_economic_basis"
REQUIRED_PRIVATE_ALIAS_CARDINALITIES: Mapping[str, int] = {
    RESERVE_FILING_MATERIALS_ALIAS: 3,
    RESERVE_STAGE_TECHNICAL_BASIS_ALIAS: 1,
}

_ALIAS_PATTERN = re.compile(r"[a-z][a-z0-9_]{2,127}\Z")
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class PrivateReferenceRegistryError(RuntimeError):
    """The private reference boundary cannot be proven for this snapshot."""


@dataclass(frozen=True)
class PrivateEvidenceLocator:
    document_id: str
    clause_no: str | None = None
    section_path: str | None = None

    def identity(self) -> tuple[str, str, str]:
        return (
            self.document_id,
            self.clause_no or "",
            self.section_path or "",
        )


@dataclass(frozen=True)
class PrivateReferenceRegistry:
    runtime_manifest_path: Path
    runtime_manifest_sha256: str
    registry_path: Path
    registry_sha256: str
    knowledge_snapshot: Mapping[str, str]
    aliases: Mapping[str, tuple[PrivateEvidenceLocator, ...]]

    def resolve(
        self,
        alias: str,
        *,
        expected_count: int | None = None,
    ) -> tuple[PrivateEvidenceLocator, ...]:
        references = self.aliases.get(alias)
        if references is None:
            raise PrivateReferenceRegistryError(
                f"private_reference_alias_missing:{alias}"
            )
        if expected_count is not None and len(references) != expected_count:
            raise PrivateReferenceRegistryError(
                f"private_reference_alias_cardinality_mismatch:{alias}"
            )
        return references


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _strict_json(value: bytes, *, label: str) -> dict[str, Any]:
    def object_from_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        output: dict[str, Any] = {}
        for key, item in pairs:
            if key in output:
                raise PrivateReferenceRegistryError(
                    f"{label}_duplicate_json_key:{key}"
                )
            output[key] = item
        return output

    try:
        parsed = json.loads(value.decode("utf-8"), object_pairs_hook=object_from_pairs)
    except PrivateReferenceRegistryError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PrivateReferenceRegistryError(f"{label}_invalid_json") from error
    if not isinstance(parsed, dict):
        raise PrivateReferenceRegistryError(f"{label}_must_be_object")
    return parsed


def _required_string(value: object, *, reason: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PrivateReferenceRegistryError(reason)
    return value.strip()


def _optional_string(value: object, *, reason: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PrivateReferenceRegistryError(reason)
    return value.strip()


def _resolve_artifact_path(manifest_path: Path, raw_path: object) -> Path:
    path_text = _required_string(
        raw_path,
        reason="private_reference_registry_artifact_path_missing",
    )
    path = Path(path_text)
    # Runtime manifests use repository-relative paths.  Absolute paths remain
    # valid for isolated synthetic tests and explicitly private deployments.
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _expected_snapshot(manifest: Mapping[str, Any]) -> dict[str, str]:
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise PrivateReferenceRegistryError("runtime_manifest_artifacts_missing")
    corpus = artifacts.get("corpus")
    retrieval = artifacts.get("retrieval_units")
    if not isinstance(corpus, Mapping) or not isinstance(retrieval, Mapping):
        raise PrivateReferenceRegistryError(
            "runtime_manifest_knowledge_snapshot_missing"
        )
    snapshot = {
        "evidence_runtime_id": _required_string(
            manifest.get("runtime_id"), reason="runtime_manifest_id_missing"
        ),
        "asset_snapshot_id": _required_string(
            manifest.get("asset_snapshot_id"),
            reason="runtime_manifest_asset_snapshot_missing",
        ),
        "corpus_snapshot_id": _required_string(
            corpus.get("sha256"), reason="runtime_manifest_corpus_hash_missing"
        ),
        "retrieval_units_sha256": _required_string(
            retrieval.get("sha256"),
            reason="runtime_manifest_retrieval_hash_missing",
        ),
    }
    for field, digest in snapshot.items():
        if field.endswith("sha256") or field == "corpus_snapshot_id":
            if _SHA256_PATTERN.fullmatch(digest) is None:
                raise PrivateReferenceRegistryError(
                    f"runtime_manifest_snapshot_hash_invalid:{field}"
                )
    return snapshot


def load_private_reference_registry(
    manifest_path: Path | str | None = None,
) -> PrivateReferenceRegistry:
    """Load and validate the registry pinned by one runtime Manifest.

    The caller may inject a synthetic Manifest path for public tests.  Normal
    runtime selection follows ``V4_RUNTIME_MANIFEST`` and otherwise uses the
    private T095 candidate Manifest.  A missing registry, an unknown alias,
    any duplicate, hash drift or knowledge-snapshot mismatch is an error.
    """

    selected = Path(
        manifest_path
        or os.getenv("V4_RUNTIME_MANIFEST")
        or DEFAULT_RUNTIME_MANIFEST
    ).resolve()
    if not selected.is_file():
        raise PrivateReferenceRegistryError("runtime_manifest_missing")
    manifest_bytes = selected.read_bytes()
    manifest = _strict_json(manifest_bytes, label="runtime_manifest")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise PrivateReferenceRegistryError("runtime_manifest_artifacts_missing")
    artifact = artifacts.get("private_reference_registry")
    if not isinstance(artifact, Mapping):
        raise PrivateReferenceRegistryError(
            "private_reference_registry_artifact_missing"
        )
    declared_schema = artifact.get("schema_version")
    if declared_schema != REGISTRY_SCHEMA_VERSION:
        raise PrivateReferenceRegistryError(
            "private_reference_registry_artifact_schema_mismatch"
        )
    declared_hash = _required_string(
        artifact.get("sha256"),
        reason="private_reference_registry_artifact_hash_missing",
    )
    if _SHA256_PATTERN.fullmatch(declared_hash) is None:
        raise PrivateReferenceRegistryError(
            "private_reference_registry_artifact_hash_invalid"
        )
    registry_path = _resolve_artifact_path(selected, artifact.get("path"))
    if not registry_path.is_file():
        raise PrivateReferenceRegistryError("private_reference_registry_missing")
    registry_bytes = registry_path.read_bytes()
    observed_hash = sha256_bytes(registry_bytes)
    if observed_hash != declared_hash:
        raise PrivateReferenceRegistryError(
            "private_reference_registry_hash_mismatch"
        )
    payload = _strict_json(registry_bytes, label="private_reference_registry")
    if payload.get("schema_version") != REGISTRY_SCHEMA_VERSION:
        raise PrivateReferenceRegistryError(
            "private_reference_registry_schema_mismatch"
        )

    expected_snapshot = _expected_snapshot(manifest)
    raw_snapshot = payload.get("knowledge_snapshot")
    if not isinstance(raw_snapshot, Mapping):
        raise PrivateReferenceRegistryError(
            "private_reference_registry_snapshot_missing"
        )
    observed_snapshot = {
        key: _required_string(
            raw_snapshot.get(key),
            reason=f"private_reference_registry_snapshot_field_missing:{key}",
        )
        for key in expected_snapshot
    }
    if observed_snapshot != expected_snapshot:
        raise PrivateReferenceRegistryError(
            "private_reference_registry_snapshot_mismatch"
        )

    raw_aliases = payload.get("aliases")
    if not isinstance(raw_aliases, list):
        raise PrivateReferenceRegistryError(
            "private_reference_registry_aliases_must_be_list"
        )
    aliases: dict[str, tuple[PrivateEvidenceLocator, ...]] = {}
    global_identities: set[tuple[str, str, str]] = set()
    for raw_alias in raw_aliases:
        if not isinstance(raw_alias, Mapping):
            raise PrivateReferenceRegistryError(
                "private_reference_registry_alias_must_be_object"
            )
        alias = _required_string(
            raw_alias.get("alias"),
            reason="private_reference_registry_alias_missing",
        )
        if _ALIAS_PATTERN.fullmatch(alias) is None:
            raise PrivateReferenceRegistryError(
                f"private_reference_registry_alias_invalid:{alias}"
            )
        if alias in aliases:
            raise PrivateReferenceRegistryError(
                f"private_reference_registry_alias_duplicate:{alias}"
            )
        raw_references = raw_alias.get("references")
        if not isinstance(raw_references, list) or not raw_references:
            raise PrivateReferenceRegistryError(
                f"private_reference_registry_references_missing:{alias}"
            )
        references: list[PrivateEvidenceLocator] = []
        local_identities: set[tuple[str, str, str]] = set()
        for raw_reference in raw_references:
            if not isinstance(raw_reference, Mapping):
                raise PrivateReferenceRegistryError(
                    f"private_reference_registry_reference_invalid:{alias}"
                )
            unexpected = set(raw_reference) - {
                "document_id",
                "clause_no",
                "section_path",
            }
            if unexpected:
                raise PrivateReferenceRegistryError(
                    f"private_reference_registry_reference_fields_invalid:{alias}"
                )
            locator = PrivateEvidenceLocator(
                document_id=_required_string(
                    raw_reference.get("document_id"),
                    reason=f"private_reference_document_id_missing:{alias}",
                ),
                clause_no=_optional_string(
                    raw_reference.get("clause_no"),
                    reason=f"private_reference_clause_invalid:{alias}",
                ),
                section_path=_optional_string(
                    raw_reference.get("section_path"),
                    reason=f"private_reference_section_invalid:{alias}",
                ),
            )
            if locator.clause_no is None and locator.section_path is None:
                raise PrivateReferenceRegistryError(
                    f"private_reference_position_missing:{alias}"
                )
            identity = locator.identity()
            if identity in local_identities or identity in global_identities:
                raise PrivateReferenceRegistryError(
                    f"private_reference_duplicate:{alias}"
                )
            local_identities.add(identity)
            global_identities.add(identity)
            references.append(locator)
        aliases[alias] = tuple(references)

    registry = PrivateReferenceRegistry(
        runtime_manifest_path=selected,
        runtime_manifest_sha256=sha256_bytes(manifest_bytes),
        registry_path=registry_path,
        registry_sha256=observed_hash,
        knowledge_snapshot=observed_snapshot,
        aliases=aliases,
    )
    for alias, expected_count in REQUIRED_PRIVATE_ALIAS_CARDINALITIES.items():
        registry.resolve(alias, expected_count=expected_count)
    return registry


__all__ = [
    "DEFAULT_RUNTIME_MANIFEST",
    "PrivateEvidenceLocator",
    "PrivateReferenceRegistry",
    "PrivateReferenceRegistryError",
    "REGISTRY_SCHEMA_VERSION",
    "REQUIRED_PRIVATE_ALIAS_CARDINALITIES",
    "RESERVE_FILING_MATERIALS_ALIAS",
    "RESERVE_STAGE_TECHNICAL_BASIS_ALIAS",
    "load_private_reference_registry",
    "sha256_bytes",
]
