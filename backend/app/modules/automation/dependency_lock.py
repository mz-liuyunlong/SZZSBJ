"""Explicit version identity for configuration references, without publication authority."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Annotated, Literal

from pydantic import Field

from app.modules.automation.contracts import ContractError, ContractModel, StableKey, Version
from app.modules.automation.expressions import (
    AggregateExpr,
    CompareExpr,
    Expr,
    FieldExpr,
    FunctionExpr,
    LogicExpr,
    MetricExpr,
    RelationExpr,
)
from app.modules.automation.rule_spec import Recipient, RuleSpec

DependencyKind = Literal[
    "source",
    "field_projection",
    "relation",
    "metric",
    "function",
    "trigger",
    "recipient_resolver",
    "action",
    "channel",
    "template_component",
    "template",
]


class DependencyRef(ContractModel):
    kind: DependencyKind
    key: StableKey
    version: Version


class LockedDependency(DependencyRef):
    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ResolvedDependency(ContractModel):
    """Immutable registry result; evidence and approval must be checked by its caller."""

    content_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    requires: tuple[DependencyRef, ...] = Field(default=(), max_length=100)


def expression_nodes(root: Expr) -> Iterable[Expr]:
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (LogicExpr, FunctionExpr)):
            pending.extend(node.args)
        elif isinstance(node, CompareExpr):
            pending.append(node.left)
            if node.right is not None:
                pending.append(node.right)
            pending.extend(node.bounds or [])
        elif isinstance(node, AggregateExpr):
            pending.append(node.input)
            if node.filter is not None:
                pending.append(node.filter)
        elif isinstance(node, RelationExpr):
            pending.append(node.expr)


def recipient_nodes(root: Recipient) -> Iterable[Recipient]:
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        if node.base is not None:
            pending.append(node.base)
        pending.extend(node.items or [])


def collect_dependencies(rule: RuleSpec) -> tuple[DependencyRef, ...]:
    """Reject ambiguous/unpinned executable references; never resolve implicit latest."""
    versions: dict[tuple[str, str], DependencyRef] = {}

    def add(kind: DependencyKind, key: str, version: int | None = None) -> None:
        previous = versions.get((kind, key))
        if version is None:
            if previous is None:
                raise ContractError(f"UNPINNED_DEPENDENCY:{kind}:{key}")
            return
        if previous is not None and previous.version != version:
            raise ContractError(f"CONFLICTING_DEPENDENCY_VERSION:{kind}:{key}")
        versions[(kind, key)] = DependencyRef(kind=kind, key=key, version=version)

    for ref in rule.extension_refs:
        add(ref.kind, ref.key, ref.version)
    add("source", rule.root_source.key, rule.root_source.version)
    for trigger in rule.triggers:
        add("trigger", trigger.type)
        if trigger.source_ref is not None:
            add("source", trigger.source_ref.key, trigger.source_ref.version)
    roots = [rule.scope.filter, rule.condition]
    if rule.recovery_condition is not None:
        roots.append(rule.recovery_condition)
    for branch in rule.branches:
        roots.append(branch.when)
        for action in branch.actions:
            add("action", action.type)
            add("template", action.template.key, action.template.version)
            for channel in action.channels:
                add("channel", channel)
            for recipient in recipient_nodes(action.recipient):
                add("recipient_resolver", recipient.kind)
                if recipient.source_ref is not None:
                    add("source", recipient.source_ref.key, recipient.source_ref.version)
                for group in recipient.group_refs or []:
                    add("channel", group.channel_key)
    for root in roots:
        for node in expression_nodes(root):
            if isinstance(node, FunctionExpr):
                add("function", node.name, node.version)
            elif isinstance(node, MetricExpr):
                add("metric", node.key, node.version)
            elif isinstance(node, FieldExpr):
                if node.source_ref is not None:
                    add("source", node.source_ref.key, node.source_ref.version)
                for relation_key in node.relation_path:
                    add("relation", relation_key)
            elif isinstance(node, RelationExpr):
                add("relation", node.relation_key)
            elif isinstance(node, AggregateExpr):
                for relation_key in node.relation_path:
                    add("relation", relation_key)
    return tuple(versions[key] for key in sorted(versions))


def lock_dependencies(
    rule: RuleSpec,
    resolved: Mapping[tuple[str, str, int], str],
) -> tuple[LockedDependency, ...]:
    """Bind exact content hashes from a trusted caller; does not verify caller authority.

    The registry/compiler must first resolve approved, transitive source, relation,
    template, metric and resolver dependencies. This helper only locks the direct
    structural references and the explicit extension_refs supplied in this rule.
    """
    locked = []
    for ref in collect_dependencies(rule):
        key = (ref.kind, ref.key, ref.version)
        digest = resolved.get(key)
        if digest is None:
            raise ContractError(f"UNRESOLVED_DEPENDENCY:{ref.kind}:{ref.key}:{ref.version}")
        locked.append(
            LockedDependency(kind=ref.kind, key=ref.key, version=ref.version, content_hash=digest)
        )
    return tuple(locked)


def lock_dependency_closure(
    rule: RuleSpec,
    resolved: Mapping[tuple[str, str, int], ResolvedDependency],
) -> tuple[LockedDependency, ...]:
    """Lock direct and transitive references supplied by a vetted registry snapshot.

    This checks closure integrity, not provider approval, permissions or execution safety.
    The caller must validate the registry snapshot and persist it with the rule version.
    """
    versions: dict[tuple[str, str], int] = {}
    locked: dict[tuple[str, str, int], LockedDependency] = {}
    visiting: set[tuple[str, str, int]] = set()

    def visit(ref: DependencyRef, depth: int) -> None:
        if depth > 16:
            raise ContractError("DEPENDENCY_COMPLEXITY_LIMIT")
        identity = (ref.kind, ref.key, ref.version)
        name = (ref.kind, ref.key)
        previous = versions.setdefault(name, ref.version)
        if previous != ref.version:
            raise ContractError(f"CONFLICTING_DEPENDENCY_VERSION:{ref.kind}:{ref.key}")
        if identity in visiting:
            raise ContractError(f"CYCLIC_DEPENDENCY:{ref.kind}:{ref.key}")
        if identity in locked:
            return
        if len(locked) + len(visiting) >= 500:
            raise ContractError("DEPENDENCY_COMPLEXITY_LIMIT")
        descriptor = resolved.get(identity)
        if descriptor is None:
            raise ContractError(f"UNRESOLVED_DEPENDENCY:{ref.kind}:{ref.key}:{ref.version}")
        visiting.add(identity)
        for required in descriptor.requires:
            visit(required, depth + 1)
        visiting.remove(identity)
        locked[identity] = LockedDependency(
            kind=ref.kind,
            key=ref.key,
            version=ref.version,
            content_hash=descriptor.content_hash,
        )

    for ref in collect_dependencies(rule):
        visit(ref, 1)
    return tuple(locked[key] for key in sorted(locked))
