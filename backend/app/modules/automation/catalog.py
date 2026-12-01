"""Fail-closed, in-memory catalog snapshot validation; no plugin execution or IO."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from app.modules.automation.contracts import (
    ContractError,
    ExtensionDescriptor,
    ExtensionKind,
    config_hash,
)
from app.modules.automation.manifest import SourceManifest

ApprovedEntry = ExtensionDescriptor | SourceManifest
ApprovalVerifier = Callable[[ApprovedEntry], bool]


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    extensions: Mapping[tuple[str, str, int], ExtensionDescriptor]
    sources: Mapping[tuple[str, int], SourceManifest]
    hashes: Mapping[tuple[str, str, int], str]

    def extension(self, kind: str, key: str, version: int) -> ExtensionDescriptor:
        try:
            identity = (kind, key, version)
            entry = self.extensions[identity]
        except KeyError as exc:
            raise ContractError("CAPABILITY_NOT_READY") from exc
        if config_hash(entry.model_dump(mode="json")) != self.hashes[identity]:
            raise ContractError("CATALOG_SNAPSHOT_MUTATED")
        return entry

    def source(self, key: str, version: int) -> SourceManifest:
        try:
            identity = (key, version)
            entry = self.sources[identity]
        except KeyError as exc:
            raise ContractError("CAPABILITY_NOT_READY") from exc
        if config_hash(entry.model_dump(mode="json")) != self.hashes[("source", *identity)]:
            raise ContractError("CATALOG_SNAPSHOT_MUTATED")
        return entry


def build_catalog_snapshot(
    descriptors: Iterable[ExtensionDescriptor],
    manifests: Iterable[SourceManifest],
    *,
    implementation_allowlist: Mapping[ExtensionKind, frozenset[str]],
    adapter_allowlist: frozenset[str],
    verify_approval: ApprovalVerifier | None,
) -> CatalogSnapshot:
    """Admit only explicitly approved, deployed implementations and exact versions.

    The verifier must consult an authoritative approval store at the composition
    boundary. A nonempty approval_ref string alone is never proof of approval.
    This helper does not grant field permissions or execute providers.
    """
    if verify_approval is None:
        raise ContractError("APPROVAL_VERIFIER_REQUIRED")
    extensions: dict[tuple[str, str, int], ExtensionDescriptor] = {}
    sources: dict[tuple[str, int], SourceManifest] = {}
    hashes: dict[tuple[str, str, int], str] = {}

    def verified(entry: ApprovedEntry) -> bool:
        try:
            return verify_approval(entry) is True
        except Exception:
            raise ContractError("APPROVAL_VERIFICATION_FAILED") from None

    for descriptor in descriptors:
        identity = (descriptor.kind, descriptor.key, descriptor.version)
        if identity in extensions:
            raise ContractError("DUPLICATE_EXTENSION_VERSION")
        if descriptor.lifecycle != "approved" or not verified(descriptor):
            raise ContractError("CAPABILITY_NOT_APPROVED")
        if descriptor.implementation_ref not in implementation_allowlist.get(
            descriptor.kind, frozenset()
        ):
            raise ContractError("IMPLEMENTATION_NOT_ALLOWLISTED")
        extensions[identity] = descriptor
        hashes[identity] = config_hash(descriptor.model_dump(mode="json"))

    for manifest in manifests:
        identity = (manifest.source_key, manifest.version)
        if identity in sources or ("source", *identity) in hashes:
            raise ContractError("DUPLICATE_SOURCE_VERSION")
        if manifest.lifecycle != "approved" or not verified(manifest):
            raise ContractError("SOURCE_NOT_APPROVED")
        if manifest.adapter_key not in adapter_allowlist:
            raise ContractError("ADAPTER_NOT_ALLOWLISTED")
        sources[identity] = manifest
        hashes[("source", *identity)] = config_hash(manifest.model_dump(mode="json"))

    return CatalogSnapshot(
        extensions=MappingProxyType(extensions),
        sources=MappingProxyType(sources),
        hashes=MappingProxyType(hashes),
    )
