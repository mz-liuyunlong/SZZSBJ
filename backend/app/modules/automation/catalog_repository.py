"""Load exact approved source versions from automation storage, without caching."""

from __future__ import annotations

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.catalog import ApprovalVerifier, CatalogSnapshot, build_catalog_snapshot
from app.modules.automation.contracts import ContractError, config_hash
from app.modules.automation.manifest import SourceManifest

MAX_CATALOG_SOURCES = 500


def load_approved_source_catalog(
    session: Session,
    *,
    adapter_allowlist: frozenset[str],
    verify_approval: ApprovalVerifier | None,
    source_keys: frozenset[str] | None = None,
) -> CatalogSnapshot:
    """Load an uncached, verified snapshot from one database statement.

    The caller must run inside a bounded read transaction. A persisted
    ``approval_ref`` alone is never proof: ``verify_approval`` must consult
    an authoritative approval source in that same trust boundary.
    """
    if verify_approval is None:
        raise ContractError("APPROVAL_VERIFIER_REQUIRED")
    if (
        not isinstance(adapter_allowlist, frozenset)
        or any(not isinstance(key, str) or not key for key in adapter_allowlist)
        or (
            source_keys is not None
            and (
                not isinstance(source_keys, frozenset)
                or not source_keys
                or len(source_keys) > MAX_CATALOG_SOURCES
                or any(not isinstance(key, str) or not key for key in source_keys)
            )
        )
    ):
        raise ContractError("INVALID_CATALOG_REQUEST")
    rows = session.execute(
        text("""
            SELECT source.source_key, source.owner_ref, source.contract_ref,
                   source.active_version_id, version.id AS version_id,
                   version.version, version.manifest, version.authority_ref,
                   version.approval_ref, version.publish_state, version.checksum
            FROM automation_sources AS source
            LEFT JOIN automation_source_versions AS version
              ON version.id = source.active_version_id AND version.source_id = source.id
            WHERE source.state = 'approved'
              AND (:all_sources OR source.source_key = ANY(:source_keys))
            ORDER BY source.source_key
            LIMIT :limit
        """),
        {
            "all_sources": source_keys is None,
            "source_keys": list(source_keys or ()),
            "limit": MAX_CATALOG_SOURCES + 1,
        },
    ).all()
    if len(rows) > MAX_CATALOG_SOURCES:
        raise ContractError("CATALOG_SOURCE_LIMIT_EXCEEDED")
    if source_keys is not None and {row.source_key for row in rows} != source_keys:
        raise ContractError("CAPABILITY_NOT_READY")
    manifests = []
    for row in rows:
        if row.version_id is None or row.publish_state != "approved":
            raise ContractError("SOURCE_NOT_APPROVED")
        if not isinstance(row.manifest, dict):
            raise ContractError("SOURCE_MANIFEST_INVALID")
        try:
            manifest = SourceManifest.model_validate(row.manifest)
            checksum = config_hash(row.manifest)
        except (ValidationError, ContractError, ValueError):
            raise ContractError("SOURCE_MANIFEST_INVALID") from None
        if (
            manifest.lifecycle != "approved"
            or manifest.source_key != row.source_key
            or manifest.version != row.version
            or manifest.owner_ref != row.owner_ref
            or manifest.contract_ref != row.contract_ref
            or manifest.authority_ref != row.authority_ref
            or manifest.approval_ref != row.approval_ref
            or checksum != row.checksum
        ):
            raise ContractError("SOURCE_VERSION_CONTRACT_MISMATCH")
        manifests.append(manifest)
    return build_catalog_snapshot(
        [],
        manifests,
        implementation_allowlist={},
        adapter_allowlist=adapter_allowlist,
        verify_approval=verify_approval,
    )
