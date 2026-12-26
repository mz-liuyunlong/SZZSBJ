"""Unified Walmart gateway for SZZSBJ business modules (handover chapter 76).

One entry point for every reviewed Walmart operation:

    gateway.call(store_code, operation_key, params=..., body=..., actor=..., approval_ref=...)
    gateway.pages(store_code, operation_key, contract=PageContract(...), actor=...)
    gateway.call_many(store_codes, operation_key, params=..., actor=...)

Authorization is decided here, on the server, from the operation's business permission
and the actor's store scope; the per-store cloud function re-validates the signed
contract and applies its risk ceiling (protocol v3). Nothing in this module reads or
holds Walmart credentials, and every call (success or failure) is handed to the audit
sink as a ``CallRecord`` without request or response bodies.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from app.integrations.walmart import public_wire
from app.integrations.walmart.auto_approval import ReadRelay, route_approval
from app.integrations.walmart.client import (
    WalmartClient,
    WalmartResult,
    WriteGuard,
    WriteLeaseLost,
    write_options,
)
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    Operation,
    PreparedRequest,
    sha256_hex,
)
from app.integrations.walmart.operations_catalog import PROTECTED_WRITE_KEYS
from app.integrations.walmart.owner_approval import OwnerApprovalError, approval_from_env
from app.integrations.walmart.pagination import PageContract, PaginationRejected, collect_read_pages
from app.integrations.walmart.planner import STORE_ROUTES
from app.integrations.walmart.request_budget import (
    RequestBudgetError,
    SharedRequestBudget,
    budget_from_env,
)
from app.integrations.walmart.request_semantics import WIRE_KEY_PREFIX, is_query_post
from app.integrations.walmart.scan_recovery import FileScanJournal, RedisScanJournal
from app.integrations.walmart.scf_bridge import GatewayNotDispatched, OwnerApproval
from app.integrations.walmart.unified_api import reviewed_registry

logger = logging.getLogger("szzsbj.walmart.gateway")

_APPROVAL = re.compile(r"^[^\x00-\x1f]{1,128}$")
_UID = re.compile(r"^[^\x00-\x1f]{1,128}$")
_IDEMPOTENCY = re.compile(r"^[A-Za-z0-9:._-]{1,160}$")
ALL = "*"

# Environment (main server). The SCF variables already exist in /etc/szzsbj/walmart-scf.env.
ENV_PROTOCOL = "SZZSBJ_WALMART_SCF_PROTOCOL"  # "3" by default, "1" only for explicit legacy
PUBLIC_EXECUTION_MODE_ENV = "SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE"
PROTECTED_FUNCTION_ALIAS = "protected-shared"
ENV_STORE_MAP = "SZZSBJ_WALMART_SCF_STORE_ID_MAP"  # {"<lingxing store_id>": "HK2614", ...}
ENV_CVM_ROLE = "SZZSBJ_WALMART_SCF_CVM_ROLE"
ENV_TARGET_ROLE_ARN = "SZZSBJ_WALMART_SCF_TARGET_ROLE_ARN"
ENV_APPROVED_READ_KEYS = "SZZSBJ_WALMART_SCF_APPROVED_READ_KEYS"  # legacy protocol only
ENV_APPROVED_WRITE_KEYS = "SZZSBJ_WALMART_SCF_APPROVED_WRITE_KEYS"  # legacy protocol only
ENV_SIGNING_KEY_FILE = "SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_FILE"
ENV_SIGNING_KEY_ID = "SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_ID"
DEFAULT_SIGNING_KEY_FILE = "/etc/szzsbj/walmart-contract-signing.pem"


def public_execution_mode(env: Mapping[str, str]) -> str:
    """Owner-selected rollout, never a request parameter.

    Default coexistence sends public calls to signed V3 without switching old callers.
    Strict protected-shared requires separately accepted caller migration.
    """
    mode = env.get(PUBLIC_EXECUTION_MODE_ENV, "protected-shared-coexist").strip()
    if mode not in ("legacy", "protected-shared-coexist", "protected-shared"):
        raise GatewayError("WALMART_PUBLIC_EXECUTION_MODE_INVALID")
    return mode


def require_legacy_execution(env: Mapping[str, str]) -> None:
    # Coexistence grants no new legacy permissions. The protected gateway
    # never invokes the independently configured legacy route.
    if public_execution_mode(env) == "protected-shared":
        raise GatewayError("WALMART_USE_PUBLIC_GATEWAY")


class GatewayError(RuntimeError):
    """Stable code; ``provider_error`` carries Walmart's sanitized body when there is one."""

    def __init__(
        self, code: str, *, status_code: int | None = None, provider_error: Any = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.provider_error = provider_error


@dataclass(frozen=True, slots=True)
class Actor:
    """Who is calling. ``permissions`` and ``store_codes`` come from verified server state.

    ``store_codes=None`` means every configured store (owner / scheduler scope);
    ``permissions={"*"}`` means every permission. System actors (schedulers, workers)
    are built with ``Actor.system`` and carry an explicit operation allowlist instead.
    """

    kind: str
    uid: str
    permissions: frozenset[str]
    store_codes: frozenset[str] | None = None
    operations: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("user", "system") or not _UID.fullmatch(self.uid):
            raise GatewayError("WALMART_ACTOR_INVALID")

    @classmethod
    def from_principal(cls, principal: Any, *, store_codes: Iterable[str] | None) -> Actor:
        """``principal`` is ``app.core.auth.Principal`` (user_id, permissions)."""
        return cls(
            kind="user",
            uid=str(principal.user_id),
            permissions=frozenset(principal.permissions),
            store_codes=None if store_codes is None else frozenset(store_codes),
        )

    @classmethod
    def system(
        cls, uid: str, *, operations: Iterable[str], store_codes: Iterable[str] | None = None
    ) -> Actor:
        """A background process. It may only use the operations listed in its own code."""
        allowed = frozenset(operations)
        if not allowed:
            raise GatewayError("WALMART_ACTOR_INVALID")
        return cls(
            kind="system",
            uid=uid,
            permissions=frozenset({ALL}),
            store_codes=None if store_codes is None else frozenset(store_codes),
            operations=allowed,
        )

    def as_event(self) -> dict[str, str]:
        return {"kind": self.kind, "uid": self.uid}


@dataclass(frozen=True, slots=True)
class CallRecord:
    """Audit line for one gateway call. Never carries params, bodies or responses."""

    store_code: str
    operation_key: str
    risk: str
    actor_kind: str
    actor_uid: str
    approval_ref: str | None
    contract_sha256: str | None
    registry_version: str
    request_sha256: str | None
    status_code: int | None
    outcome: str  # attempt | ok | provider_error | gateway_error | unknown | denied
    error_code: str | None
    duration_ms: int
    idempotency_key: str | None = None


AuditSink = Callable[[CallRecord], None]


def log_audit(record: CallRecord) -> None:
    """Default sink: structured log line (the database sink is
    ``app.modules.walmart_scf.persistence.DbAuditSink``)."""
    logger.info(
        "walmart_call store=%s op=%s risk=%s actor=%s:%s approval=%s status=%s outcome=%s "
        "error=%s ms=%d contract=%s registry=%s idem=%s",
        record.store_code,
        record.operation_key,
        record.risk,
        record.actor_kind,
        record.actor_uid,
        record.approval_ref,
        record.status_code,
        record.outcome,
        record.error_code,
        record.duration_ms,
        record.contract_sha256,
        record.registry_version,
        record.idempotency_key,
    )


def _check_public_admission(
    request: PreparedRequest,
    store: str,
    *,
    budget: SharedRequestBudget | None,
    protected: bool,
) -> None:
    if request.wire is None:
        return
    if not protected or budget is None:
        raise ContractError("WALMART_SHARED_FOUNDATION_REQUIRED")
    try:
        public_wire.validate_store_headers(request.wire, request.headers, store, request.query)
    except public_wire.WireRejected as error:
        raise ContractError(str(error)) from None


class _ActorBoundClient:
    """Carry actor and the selected quota policy through every page, including retries."""

    def __init__(
        self,
        client: WalmartClient,
        actor: Actor,
        budget: SharedRequestBudget | None,
        protected: bool = False,
        shared_rates: bool = False,
    ) -> None:
        self._client = client
        self._actor = actor
        self._budget = budget
        self._protected = protected
        self._shared_rates = shared_rates
        self.registry = client.registry

    def call(self, store_code: str, operation: str, **kwargs: Any) -> WalmartResult:
        request = self.registry.prepare(
            operation, params=kwargs.get("params"), body=kwargs.get("body")
        )
        _check_public_admission(request, store_code, budget=self._budget, protected=self._protected)
        try:
            if self._budget is not None:
                if not self._shared_rates:
                    self._budget.claim()
                self._budget.claim_operation(store_code, request)
            result = self._client.call(
                store_code, operation, actor=self._actor.as_event(), **kwargs
            )
            if self._budget is not None:
                self._budget.observe_operation(store_code, request, result)
            return result
        except RequestBudgetError as error:
            # Pagination propagates contract failures without returning partial rows.
            raise ContractError(str(error)) from None


class WriteLedger(Protocol):
    """Persisted idempotency state for writes (reviewer requirements 1 and 4).

    ``begin`` must refuse a key whose last attempt is still ``attempting`` or ended
    ``unknown`` (``WALMART_WRITE_PENDING_REVIEW``) or already succeeded
    (``WALMART_WRITE_ALREADY_DONE``); ``finish`` stores the outcome; ``resolve`` is the
    reconcile hook that closes an unknown attempt after a read-back. The database-backed
    implementation lives next to the audit table in the PMC WFS module; the in-memory one
    below is for tests and single-process tools only.
    """

    def begin(
        self,
        key: str,
        *,
        store_code: str,
        operation_key: str,
        actor_uid: str,
        approval_ref: str,
        request_sha256: str,
    ) -> None: ...

    def finish(
        self, key: str, *, outcome: str, status_code: int | None, error_code: str | None
    ) -> None: ...

    def status(self, key: str) -> str | None: ...

    def resolve(self, key: str, *, outcome: str, note: str) -> None: ...


class RefusingLedger:
    """Default ledger: no persistence configured, so every write is refused.

    Production wiring must pass a persistent ledger (``walmart_scf.persistence``); the
    in-memory ledger below has to be chosen explicitly and is for tests only.
    """

    def begin(self, key: str, **fields: Any) -> None:
        raise GatewayError("WALMART_LEDGER_REQUIRED")

    def finish(self, key: str, **fields: Any) -> None:  # pragma: no cover - never opened
        raise GatewayError("WALMART_LEDGER_REQUIRED")

    def status(self, key: str) -> str | None:
        return None

    def resolve(self, key: str, **fields: Any) -> None:
        raise GatewayError("WALMART_LEDGER_REQUIRED")


# Ledger state machine (shared by every WriteLedger implementation):
#   begin:   (none) | failed | provider_error  -> attempting      (same store/op/payload)
#   finish:  attempting -> ok | provider_error | unknown | failed
#   resolve: attempting | unknown -> ok | failed | provider_error   (open keys only)
#   ok is terminal: nothing may move it back to a retryable state; a closed retryable
#   key (failed / provider_error) is retried through begin, never rewritten by resolve.
LEDGER_OPEN = frozenset({"attempting", "unknown"})
LEDGER_RETRYABLE = frozenset({"failed", "provider_error"})
LEDGER_FINISH_OUTCOMES = frozenset({"ok", "provider_error", "unknown", "failed"})
LEDGER_RESOLVE_OUTCOMES = frozenset({"ok", "failed", "provider_error"})


def ledger_begin_check(current: Mapping[str, Any] | None, **fields: Any) -> None:
    """Decide whether a key may be (re)claimed; raises the stable refusal code."""
    if current is None:
        return
    if current["outcome"] in LEDGER_OPEN:
        raise GatewayError("WALMART_WRITE_PENDING_REVIEW")
    if current["outcome"] == "ok":
        raise GatewayError("WALMART_WRITE_ALREADY_DONE")
    if (
        current["store_code"] != fields["store_code"]
        or current["operation_key"] != fields["operation_key"]
    ):
        # The business key is being reused for a different write: never silently accept.
        raise GatewayError("WALMART_LEDGER_KEY_REUSED")
    if current["request_sha256"] != fields["request_sha256"]:
        # Same business key, different payload: a retry must be the same request.
        raise GatewayError("WALMART_WRITE_PAYLOAD_CHANGED")


def ledger_transition_check(current_outcome: str, *, to: str, via: str) -> None:
    if via == "finish":
        if to not in LEDGER_FINISH_OUTCOMES or current_outcome != "attempting":
            raise GatewayError("WALMART_LEDGER_TRANSITION_INVALID")
        return
    if to not in LEDGER_RESOLVE_OUTCOMES:
        raise GatewayError("WALMART_LEDGER_RESOLUTION_INVALID")
    if current_outcome not in LEDGER_OPEN:
        # ok is terminal; failed / provider_error are closed and only begin may reopen them.
        raise GatewayError("WALMART_LEDGER_TRANSITION_INVALID")


def _ledger_error_code(error: Exception) -> str:
    """Map a ledger implementation's failure to a stable gateway code."""
    code = getattr(error, "code", None)
    if not isinstance(code, str):
        code = str(error) if isinstance(error, (RuntimeError, ValueError)) else ""
    return code if re.fullmatch(r"[A-Z0-9_]{4,64}", code) else "WALMART_LEDGER_UNAVAILABLE"


def _report_parameter_rejection(result: WalmartResult) -> bool:
    """Only an unambiguous validation failure from the correlated V3 response."""
    if (
        result.status_code != 400
        or result.verification_required
        or result.data is not None
        or result.report_request_id is not None
        or not isinstance(result.request_id, str)
        or not re.fullmatch(r"[0-9a-f]{32}", result.request_id)
    ):
        return False
    error = result.provider_error
    if not isinstance(error, dict):
        return False
    # Accept only a single, structured provider error. Never infer non-execution
    # from free text, partial successes, mixed errors or the HTTP status alone.
    if set(error) == {"errors"}:
        error = error["errors"]
    if isinstance(error, dict) and set(error) == {"error"}:
        error = error["error"]
    if isinstance(error, list):
        if len(error) != 1:
            return False
        error = error[0]
    return (
        isinstance(error, dict)
        and error.get("code") == "MISSING_REQUEST_PARAM"
        and error.keys()
        <= {"code", "description", "info", "severity", "category", "field", "message"}
        and error.get("severity", "ERROR") == "ERROR"
        and all(isinstance(v, str) or v is None for v in error.values())
    )


def write_outcome(status_code: int) -> str:
    """How a provider answer closes a write: 2xx ok; 4xx a definitive rejection
    (retryable with the same payload); 408/429/5xx unknown — the request may have been
    applied, so the key stays open until a read-back resolves it."""
    if 200 <= status_code < 300:
        return "ok"
    if status_code >= 500 or status_code in (408, 429):
        return "unknown"
    return "provider_error"


class InMemoryWriteLedger:
    """Reference implementation of ``WriteLedger`` for tests and single-process tools.

    It is never selected by default and ``from_env`` refuses it: a process restart would
    forget an open write (reviewer requirement P0, persistent idempotency).
    """

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}

    def begin(self, key: str, **fields: Any) -> None:
        current = self.entries.get(key)
        ledger_begin_check(current, **fields)
        self.entries[key] = {
            **fields,
            "outcome": "attempting",
            "attempts": (current or {}).get("attempts", 0) + 1,
        }

    def finish(
        self, key: str, *, outcome: str, status_code: int | None, error_code: str | None
    ) -> None:
        entry = self.entries.get(key)
        if entry is None:
            raise GatewayError("WALMART_LEDGER_ENTRY_MISSING")
        ledger_transition_check(entry["outcome"], to=outcome, via="finish")
        entry.update(outcome=outcome, status_code=status_code, error_code=error_code)

    def status(self, key: str) -> str | None:
        entry = self.entries.get(key)
        return None if entry is None else str(entry["outcome"])

    def resolve(self, key: str, *, outcome: str, note: str) -> None:
        entry = self.entries.get(key)
        if entry is None:
            raise GatewayError("WALMART_LEDGER_ENTRY_MISSING")
        ledger_transition_check(entry["outcome"], to=outcome, via="resolve")
        entry.update(outcome=outcome, note=note)


class AuditOutbox(Protocol):
    """Where audit records wait when the sink is unavailable (transactional-outbox style).

    Production uses ``FileOutbox`` (survives a process restart; drained on start and before
    every call); ``MemoryOutbox`` is for tests and is refused by ``from_env``.
    """

    def append(self, record: CallRecord) -> None: ...

    def pending(self) -> int: ...

    def drain(self, sink: AuditSink) -> bool: ...


class MemoryOutbox:
    def __init__(self) -> None:
        self.records: list[CallRecord] = []

    def append(self, record: CallRecord) -> None:
        self.records.append(record)

    def pending(self) -> int:
        return len(self.records)

    def drain(self, sink: AuditSink) -> bool:
        while self.records:
            try:
                sink(self.records[0])
            except Exception:
                return False
            self.records.pop(0)
        return True


class FileOutbox:
    """One JSON file per pending record in a local directory (oldest first on drain).

    The directory is on the server's own disk, so it is available exactly when the
    database is not. ``append`` writes a temp file, fsyncs it and renames it into place.
    ``drain`` first *claims* a record by renaming ``<name>.json`` to ``<name>.claimed``
    (atomic on one filesystem), so several workers draining the same directory never
    hand the same record to the sink twice; a claim that fails was won by another
    worker and is skipped. A claimed file is deleted only after the sink accepted the
    record; on sink failure it is renamed back to ``.json``. A claim left behind by a
    crashed worker is reclaimed after ``STALE_CLAIM_SECONDS``.

    An unreadable file is renamed back and left in place: ``drain`` returns False, so
    every write is refused (``WALMART_AUDIT_UNAVAILABLE``) until an operator moves the
    file out of the directory and records it by hand (see INTEGRATION.md).
    """

    STALE_CLAIM_SECONDS = 300

    def __init__(self, directory: str | Path) -> None:
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        # Unique probe name: two processes may start against the same directory at once.
        probe = self._dir / f".write-test-{uuid4().hex}"
        probe.write_text("ok")
        probe.unlink(missing_ok=True)

    def append(self, record: CallRecord) -> None:
        name = f"{time.time_ns():020d}-{uuid4().hex}.json"
        tmp = self._dir / (name + ".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(record), ensure_ascii=False, sort_keys=True))
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(self._dir / name)

    def _files(self) -> list[Path]:
        return sorted(p for p in self._dir.glob("*.json") if p.is_file())

    def _stale_claims(self) -> list[Path]:
        cutoff = time.time() - self.STALE_CLAIM_SECONDS
        stale = []
        for path in self._dir.glob("*.claimed"):
            try:
                if path.stat().st_mtime < cutoff:
                    stale.append(path)
            except OSError:
                continue
        return stale

    def pending(self) -> int:
        return len(self._files()) + len(list(self._dir.glob("*.claimed")))

    def _claim(self, path: Path) -> Path | None:
        claimed = path.with_suffix(".claimed")
        try:
            path.rename(claimed)  # atomic; loses cleanly to a concurrent worker
        except OSError:
            return None
        try:
            os.utime(claimed, None)  # claim time, for stale-claim recovery
        except OSError:
            pass
        return claimed

    @staticmethod
    def _release(claimed: Path) -> None:
        try:
            claimed.rename(claimed.with_suffix(".json"))
        except OSError:
            logger.error("walmart audit outbox: could not release %s", claimed.name)

    def drain(self, sink: AuditSink) -> bool:
        for stale in self._stale_claims():
            self._release(stale)
        for path in self._files():
            claimed = self._claim(path)
            if claimed is None:
                continue  # another worker has it
            try:
                record = CallRecord(**json.loads(claimed.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                logger.error(
                    "walmart audit outbox: unreadable record %s left in place; move it out of"
                    " the directory and record it by hand",
                    path.name,
                )
                self._release(claimed)
                return False
            try:
                sink(record)
            except Exception:
                self._release(claimed)
                return False
            claimed.unlink(missing_ok=True)
        # Files another worker holds a live claim on are being persisted by that worker;
        # from this side nothing unclaimed is left, so writes may proceed.
        return not self._files()


class WalmartGateway:
    def __init__(
        self,
        client: WalmartClient,
        *,
        audit: AuditSink | None = None,
        ledger: WriteLedger | None = None,
        outbox: AuditOutbox | None = None,
        budget: SharedRequestBudget | None = None,
        clock: Callable[[], float] = time.monotonic,
        protected_non_get: bool = False,
        shared_rates: bool = False,
        delegated_stores: frozenset[str] = frozenset(),
        scan_journal: RedisScanJournal | None = None,
    ) -> None:
        self._client = client
        self._registry: ContractRegistry = client.registry
        self._audit = audit or log_audit
        self._ledger: WriteLedger = ledger or RefusingLedger()
        self._clock = clock
        self._budget = budget
        self._protected_non_get = protected_non_get
        self._shared_rates = protected_non_get and shared_rates
        self._delegated_stores = delegated_stores if protected_non_get else frozenset()
        self._scan_journal = scan_journal
        # Records the audit sink could not persist yet: drained on start and before every
        # call; a write is refused while anything is pending.
        self._outbox: AuditOutbox = outbox or MemoryOutbox()
        self._flush_outbox()

    @property
    def pending_audit(self) -> int:
        return self._outbox.pending()

    @property
    def ledger(self) -> WriteLedger:
        return self._ledger

    @property
    def registry(self) -> ContractRegistry:
        return self._registry

    @property
    def delegated_stores(self) -> frozenset[str]:
        return self._delegated_stores

    @property
    def stores(self) -> frozenset[str]:
        return self._client.allowed_stores

    # ----- authorization ------------------------------------------------------------

    def authorize(
        self, *, actor: Actor, store_code: str, operation_key: str, approval_ref: str | None
    ) -> Operation:
        """Server-side business authorization; raises ``GatewayError`` with a stable code."""
        try:
            operation = self._registry.get(operation_key)
        except ContractError as error:
            raise GatewayError(str(error)) from None
        if store_code not in STORE_ROUTES or store_code not in self._client.allowed_stores:
            raise GatewayError("WALMART_STORE_NOT_AUTHORIZED")
        if actor.store_codes is not None and store_code not in actor.store_codes:
            raise GatewayError("WALMART_STORE_NOT_AUTHORIZED")
        if actor.operations is not None and operation_key not in actor.operations:
            raise GatewayError("WALMART_PERMISSION_DENIED")
        permission = operation.permission
        if permission is None:
            raise GatewayError("WALMART_PERMISSION_DENIED")
        if ALL not in actor.permissions and permission not in actor.permissions:
            raise GatewayError("WALMART_PERMISSION_DENIED")
        if approval_ref is not None and not _APPROVAL.fullmatch(approval_ref):
            raise GatewayError("WALMART_APPROVAL_INVALID")
        if operation.is_write and approval_ref is None and store_code not in self._delegated_stores:
            raise GatewayError("WALMART_WRITE_APPROVAL_REQUIRED")
        return operation

    # ----- calls --------------------------------------------------------------------

    def call(
        self,
        store_code: str,
        operation_key: str,
        *,
        actor: Actor,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        approval_ref: str | None = None,
        idempotency_key: str | None = None,
        write_guard: WriteGuard | None = None,
    ) -> WalmartResult:
        """Execute one operation. Non-2xx answers are returned (``provider_error`` set);
        anything that prevents a trustworthy answer raises ``GatewayError``.

        Outside delegated mode a write needs ``approval_ref`` (audit reference) and an
        ``idempotency_key`` (business identity of the write, e.g. ``create:<inboundOrderId>``).
        The ledger records the attempt before the cloud call and the outcome after it; a
        key whose last attempt is still open or unknown is refused until a reconcile step
        resolves it, so an uncertain write is never repeated blindly.
        """
        started = self._clock()
        contract_hash: str | None = None
        request_hash: str | None = None
        operation: Operation | None = None
        ledger_open = False
        query_post = False
        try:
            operation = self.authorize(
                actor=actor,
                store_code=store_code,
                operation_key=operation_key,
                approval_ref=approval_ref,
            )
            write_options(actor.as_event(), operation.method, write_guard)
            prepared = self._registry.prepare(
                operation_key, params=params, body=body, allow_writes=True
            )
            if actor.uid == "pmc-wfs-creation" and operation_key == "wfs_inbound_shipment_create":
                # Pin the validated order across ledger/audit waits. Delegated key
                # generation must never give a second identity to this inbound order.
                body = deepcopy(prepared.body)
                order = body.get("inboundOrderId") if isinstance(body, dict) else None
                if (
                    type(order) is not str
                    or not order.strip()
                    or type(idempotency_key) is not str
                    or idempotency_key != "create:" + order
                ):
                    idempotency_key = None  # Keep untrusted keys out of the denial audit.
                    raise GatewayError("WALMART_WRITE_IDEMPOTENCY_MISMATCH")
                prepared = replace(prepared, body=body)
            _check_public_admission(
                prepared, store_code, budget=self._budget, protected=self._protected_non_get
            )
            contract_hash = sha256_hex(prepared.contract) if prepared.contract else None
            query_post = is_query_post(operation)
            # Sign and audit the full contract separately. Registry versions,
            # quotas and transfer settings are not part of a business retry.
            request_hash = sha256_hex(
                {
                    "method": prepared.method,
                    "path": prepared.path,
                    "params": dict(prepared.params or {}),
                    "body": prepared.body,
                }
            )
            if store_code in self._delegated_stores and operation.method != "GET":
                # A retry of a side effect must never get a random ledger key.
                # Distinct repeated business actions supply distinct stable IDs.
                if idempotency_key is None:
                    if not query_post:
                        identity = [store_code, operation_key, request_hash]
                        prefix = WIRE_KEY_PREFIX if prepared.wire is not None else "gw:"
                        idempotency_key = prefix + sha256_hex(identity)
                    else:
                        idempotency_key = "query:" + uuid4().hex
                if approval_ref is None:
                    approval_ref = "gw:" + sha256_hex([store_code, operation_key, idempotency_key])
            # A rejected admission must never leave an open write ledger entry.
            if self._budget is not None:
                try:
                    if not self._shared_rates:
                        self._budget.claim()
                    self._budget.claim_operation(store_code, prepared)
                except RequestBudgetError as error:
                    raise GatewayError(str(error)) from None
            if operation.is_write or (self._protected_non_get and operation.method != "GET"):
                if not approval_ref:
                    raise GatewayError("WALMART_WRITE_APPROVAL_REQUIRED")
                if idempotency_key is None or not _IDEMPOTENCY.fullmatch(idempotency_key):
                    raise GatewayError("WALMART_IDEMPOTENCY_KEY_REQUIRED")
                if not self._flush_outbox():
                    # Earlier evidence is still unpersisted: no new write until it is.
                    raise GatewayError("WALMART_AUDIT_UNAVAILABLE")
                write_options(actor.as_event(), operation.method, write_guard)
                try:
                    self._ledger.begin(
                        idempotency_key,
                        store_code=store_code,
                        operation_key=operation_key,
                        actor_uid=actor.uid,
                        approval_ref=approval_ref or "",
                        request_sha256=request_hash,
                    )
                except GatewayError:
                    raise
                except Exception as error:  # a persistent ledger's own stable codes
                    raise GatewayError(_ledger_error_code(error)) from None
                ledger_open = True
                write_options(actor.as_event(), operation.method, write_guard)
                # The intent must be on record before anything leaves the server.
                persisted = self._record(
                    store_code,
                    operation_key,
                    operation,
                    actor,
                    approval_ref,
                    contract_hash,
                    request_hash,
                    None,
                    "attempt",
                    None,
                    started,
                    idempotency_key,
                )
                if not persisted:
                    write_options(actor.as_event(), operation.method, write_guard)
                    self._ledger.finish(
                        idempotency_key,
                        outcome="failed",
                        status_code=None,
                        error_code="WALMART_AUDIT_UNAVAILABLE",
                    )
                    ledger_open = False
                    raise GatewayError("WALMART_AUDIT_UNAVAILABLE")
            else:
                self._flush_outbox()
            result = self._client.call(
                store_code,
                operation_key,
                params=params,
                body=body,
                allow_writes=True,
                approval_ref=approval_ref,
                actor=actor.as_event(),
                **write_options(actor.as_event(), operation.method, write_guard),
            )
            if prepared.wire is not None:
                if result.verification_required != (prepared.is_write and result.http_ok):
                    raise GatewayError("WALMART_GATEWAY_RESPONSE_INVALID")
                if query_post:
                    # Validate the signed write receipt first. There is no
                    # mutation to reconcile for these exact retrieval routes.
                    result = replace(result, verification_required=False)
            if self._budget is not None:
                self._budget.observe_operation(store_code, prepared, result)
        except WriteLeaseLost:
            # A separately committed attempt stays open for reconciliation.
            # A stale worker cannot finish it or record a business outcome.
            raise
        except GatewayNotDispatched as error:
            if ledger_open:
                write_options(actor.as_event(), operation.method, write_guard)
            # Only the bridge's typed local pre-dispatch refusal carries this
            # guarantee. An identical string from an invoked endpoint does not.
            code = str(error)
            outcome = "denied"
            if ledger_open and idempotency_key is not None:
                try:
                    self._ledger.finish(
                        idempotency_key, outcome="failed", status_code=None, error_code=code
                    )
                    outcome = "failed"
                except Exception as ledger_error:
                    code = _ledger_error_code(ledger_error)
                    outcome = "unknown"
            self._record(
                store_code,
                operation_key,
                operation,
                actor,
                approval_ref,
                contract_hash,
                request_hash,
                None,
                outcome,
                code,
                started,
                idempotency_key,
            )
            raise GatewayError(code) from None
        except (GatewayError, ContractError) as error:
            if ledger_open:
                write_options(actor.as_event(), operation.method, write_guard)
            code = error.code if isinstance(error, GatewayError) else str(error)
            outcome = "denied" if isinstance(error, GatewayError) else "gateway_error"
            if (
                ledger_open
                and idempotency_key is not None
                and (self._protected_non_get or operation_key in PROTECTED_WRITE_KEYS)
            ):
                outcome = "failed" if query_post else "unknown"
                try:
                    self._ledger.finish(
                        idempotency_key, outcome=outcome, status_code=None, error_code=code
                    )
                except Exception as ledger_error:
                    outcome = "unknown"
                    code = _ledger_error_code(ledger_error)
            self._record(
                store_code,
                operation_key,
                operation,
                actor,
                approval_ref,
                contract_hash,
                request_hash,
                None,
                outcome,
                code,
                started,
                idempotency_key,
            )
            if isinstance(error, GatewayError) and code == error.code:
                raise
            raise GatewayError(code) from None
        except Exception as error:  # transport, STS, SCF: the outcome is unknown
            if ledger_open:
                write_options(actor.as_event(), operation.method, write_guard)
            code = str(error) if isinstance(error, (RuntimeError, ValueError)) else ""
            code = code if re.fullmatch(r"[A-Z0-9_]{4,64}", code) else "WALMART_GATEWAY_UNAVAILABLE"
            outcome = "failed" if query_post else "unknown"
            if ledger_open and idempotency_key is not None:
                try:
                    self._ledger.finish(
                        idempotency_key, outcome=outcome, status_code=None, error_code=code
                    )
                except Exception as ledger_error:
                    # Transport failed *and* the ledger could not record it: the key stays
                    # attempting (still refuses a retry), the audit row carries the ledger
                    # failure, and the caller gets that stable code.
                    outcome = "unknown"
                    code = _ledger_error_code(ledger_error)
                    logger.error(
                        "walmart ledger finish failed after a transport error: key=%s code=%s",
                        idempotency_key,
                        code,
                    )
            self._record(
                store_code,
                operation_key,
                operation,
                actor,
                approval_ref,
                contract_hash,
                request_hash,
                None,
                outcome,
                code,
                started,
                idempotency_key,
            )
            raise GatewayError(code) from None
        if ledger_open:
            write_options(actor.as_event(), operation.method, write_guard)
        rejection_audit = None
        verification_required = False
        if ledger_open and idempotency_key is not None:
            # 5xx / 408 / 429 may have been applied upstream: the key stays open
            # ("unknown") until a read-back resolves it; a second POST is refused meanwhile.
            outcome = write_outcome(result.status_code)
            if (self._protected_non_get or operation_key in PROTECTED_WRITE_KEYS) and not result.ok:
                # A batch or asynchronous endpoint may have acted even on an
                # error response. Require authoritative read-back in this mode.
                outcome = "unknown"
            if query_post:
                outcome = "ok" if result.ok else "provider_error"
            verification_required = result.verification_required or (
                not query_post
                and operation is not None
                and operation.is_write
                and result.ok
                and (
                    result.data == {"accepted": True, "verification_required": True}
                    or (self._protected_non_get and result.status_code == 202)
                )
            )
            if verification_required:
                # An HTTP acknowledgement is not authoritative mutation finality.
                outcome = "unknown"
            error_code = None if outcome != "unknown" else f"WALMART_HTTP_{result.status_code}"
            if (
                self._protected_non_get
                and operation_key == "report_request_create"
                and _report_parameter_rejection(result)
            ):
                outcome = "provider_error"
                error_code = "MISSING_REQUEST_PARAM"
                # Keep the exact error in the ledger and bind each durable audit
                # row to its SCF request, even if this business key is reused.
                rejection_audit = f"{error_code}:{result.request_id}"
            if verification_required:
                error_code = "WALMART_WRITE_VERIFICATION_REQUIRED"
            if self._protected_non_get and operation_key == "report_request_create" and result.ok:
                # A report may have been created even if the business process
                # dies before saving its request ID. Keep the claim open until
                # the workflow persists the ID and verifies it by read-back.
                outcome = "unknown"
                error_code = "WALMART_REPORT_RECEIPT_PENDING"
            ledger_failure: str | None = None
            try:
                finish = self._ledger.finish
                throttle = getattr(self._ledger, "finish_report_throttle", None)
                if (
                    store_code in self._delegated_stores
                    and operation_key == "report_request_create"
                    and result.status_code == 429
                    and outcome == "unknown"
                    and not verification_required
                    and result.data is None
                    and result.report_request_id is None
                    and isinstance(result.request_id, str)
                    and re.fullmatch("[0-9a-f]{32}", result.request_id)
                    and callable(throttle)
                ):
                    throttle(
                        idempotency_key,
                        report_type=prepared.query["reportType"],
                        request_id=result.request_id,
                        provider_error=result.provider_error,
                    )
                else:
                    finish(
                        idempotency_key,
                        outcome=outcome,
                        status_code=result.status_code,
                        error_code=error_code,
                    )
            except Exception as error:
                # Walmart already answered; the ledger could not record it. The audit row
                # still goes out (with the ledger failure), the key stays "attempting" so
                # the next attempt is refused until reconciliation, and the caller gets a
                # stable code instead of a half-truth success.
                ledger_failure = _ledger_error_code(error)
                logger.error(
                    "walmart ledger finish failed after the call: key=%s code=%s",
                    idempotency_key,
                    ledger_failure,
                )
        else:
            outcome = "ok" if result.ok else "provider_error"
            error_code = None
            ledger_failure = None
        self._record(
            store_code,
            operation_key,
            operation,
            actor,
            approval_ref,
            contract_hash,
            request_hash,
            result.status_code,
            outcome,
            rejection_audit or ledger_failure or error_code,
            started,
            idempotency_key,
        )
        if ledger_failure is not None:
            raise GatewayError(ledger_failure)
        if verification_required and not result.verification_required:
            # Preserve existing legacy error behavior. New typed public receipts
            # expose HTTP acceptance (ok=False) for the trusted reconciler.
            raise GatewayError("WALMART_WRITE_VERIFICATION_REQUIRED")
        return result

    def pages(
        self,
        store_code: str,
        *,
        actor: Actor,
        contract: PageContract,
        params: Mapping[str, Any] | None = None,
        page_size: int = 50,
        max_pages: int = 50,
        max_items: int = 2500,
        retry_attempts: int = 1,
        journal: FileScanJournal | RedisScanJournal | None = None,
        run_id: str | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """All pages of a read operation or nothing (bounded; never a silently short list)."""
        started = self._clock()
        operation: Operation | None = None
        try:
            operation = self.authorize(
                actor=actor,
                store_code=store_code,
                operation_key=contract.operation,
                approval_ref=None,
            )
            if operation.is_write or (operation.wire is not None and operation.method != "GET"):
                raise GatewayError("WALMART_PAGE_WRITE_FORBIDDEN")
        except GatewayError as error:
            self._record(
                store_code,
                contract.operation,
                operation,
                actor,
                None,
                None,
                None,
                None,
                "denied",
                error.code,
                started,
            )
            raise
        try:

            def scan(
                progress: Callable[[int, int], None] | None = None,
            ) -> tuple[dict[str, Any], ...]:
                return collect_read_pages(
                    _ActorBoundClient(  # type: ignore[arg-type]
                        self._client,
                        actor,
                        self._budget,
                        self._protected_non_get,
                        self._shared_rates,
                    ),
                    store_code=store_code,
                    contract=contract,
                    params=params,
                    page_size=page_size,
                    max_pages=max_pages,
                    max_items=max_items,
                    retry_attempts=retry_attempts,
                    progress=progress,
                )

            if self._scan_journal is not None:
                if journal is not None and journal is not self._scan_journal:
                    raise PaginationRejected("WALMART_SCAN_JOURNAL_OVERRIDE_FORBIDDEN")
                journal = self._scan_journal
            if (journal is None) != (run_id is None):
                raise PaginationRejected("WALMART_SCAN_SCOPE_INVALID")
            if journal is None:
                rows = scan()
            else:
                assert run_id is not None
                scope = sha256_hex(
                    {
                        "store": store_code,
                        "actor": actor.as_event(),
                        "contract": self._registry.contract_for(contract.operation),
                        "page_contract": asdict(contract),
                        "params": dict(params or {}),
                        "page_size": page_size,
                        "max_pages": max_pages,
                        "max_items": max_items,
                    }
                )
                # Serialize the whole store/operation session, including different run IDs.
                # For one-use cursors, changing filters must not create a second session.
                session_scope = sha256_hex({"store": store_code, "operation": contract.operation})
                with journal.scan(run_id, scope, session_scope=session_scope) as progress:
                    rows = scan(progress)
        except (PaginationRejected, ContractError) as error:
            self._record(
                store_code,
                contract.operation,
                operation,
                actor,
                None,
                None,
                None,
                None,
                "gateway_error",
                str(error),
                started,
            )
            raise GatewayError(str(error)) from None
        self._record(
            store_code,
            contract.operation,
            operation,
            actor,
            None,
            None,
            None,
            200,
            "ok",
            None,
            started,
        )
        return rows

    def call_many(
        self,
        store_codes: Iterable[str],
        operation_key: str,
        *,
        actor: Actor,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, WalmartResult | GatewayError]:
        """Same read on several stores; one store's failure never hides another's result."""
        results: dict[str, WalmartResult | GatewayError] = {}
        for store_code in dict.fromkeys(store_codes):
            try:
                results[store_code] = self.call(
                    store_code, operation_key, actor=actor, params=params
                )
            except GatewayError as error:
                results[store_code] = error
        return results

    # ----- audit --------------------------------------------------------------------

    def _record(
        self,
        store_code: str,
        operation_key: str,
        operation: Operation | None,
        actor: Actor,
        approval_ref: str | None,
        contract_hash: str | None,
        request_hash: str | None,
        status_code: int | None,
        outcome: str,
        error_code: str | None,
        started: float,
        idempotency_key: str | None = None,
    ) -> bool:
        record = CallRecord(
            store_code=store_code,
            operation_key=operation_key,
            risk=operation.risk if operation else "unknown",
            actor_kind=actor.kind,
            actor_uid=actor.uid,
            approval_ref=approval_ref,
            contract_sha256=contract_hash,
            registry_version=self._registry.version(),
            request_sha256=request_hash,
            status_code=status_code,
            outcome=outcome,
            error_code=error_code,
            duration_ms=max(0, int((self._clock() - started) * 1000)),
            idempotency_key=idempotency_key,
        )
        return self._persist(record)

    def _persist(self, record: CallRecord) -> bool:
        """Hand a record to the sink; on failure keep it in the outbox (and in the log)."""
        try:
            self._audit(record)
            return True
        except Exception:
            logger.error("walmart audit sink failed; record kept in outbox")
            log_audit(record)
            self._outbox.append(record)
            return False

    def _flush_outbox(self) -> bool:
        """Retry pending records in order; True when nothing is pending afterwards."""
        try:
            drained = self._outbox.drain(self._audit)
        except Exception:
            logger.error("walmart audit outbox drain failed")
            return False
        if not drained:
            logger.warning(
                "walmart audit outbox still pending (%d records)", self._outbox.pending()
            )
        return drained

    # ----- construction -------------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        *,
        audit: AuditSink | None = None,
        ledger: WriteLedger | None = None,
        outbox: AuditOutbox | None = None,
        identity_provider: Any = None,
        environ: Mapping[str, str] | None = None,
        owner_approval: OwnerApproval | None = None,
    ) -> WalmartGateway:
        """Build the production gateway from the server's ``SZZSBJ_WALMART_SCF_*`` variables.

        Protocol 3 needs the signing key file; protocol 1 keeps the legacy per-key
        approvals so a server can switch before or after the cloud functions are upgraded.
        """
        if ledger is None or audit is None or isinstance(ledger, InMemoryWriteLedger):
            # Production composition must supply the persistent ledger and the database
            # audit sink (``app.modules.walmart_scf.persistence.build_production_gateway``).
            raise GatewayError("WALMART_LEDGER_REQUIRED")
        if outbox is None or isinstance(outbox, MemoryOutbox):
            # ...and a durable outbox so unpersisted audit results survive a restart.
            raise GatewayError("WALMART_AUDIT_OUTBOX_REQUIRED")
        env = os.environ if environ is None else environ
        protected_shared = public_execution_mode(env) != "legacy"
        try:
            configured_approval = approval_from_env(env)
            if configured_approval is not None and owner_approval is not None:
                raise OwnerApprovalError("WALMART_APPROVAL_CONFIG_INVALID")
            owner_approval = configured_approval or owner_approval
            scan_journal = RedisScanJournal.from_env(env)
        except (OwnerApprovalError, PaginationRejected) as error:
            raise GatewayError(str(error)) from None
        try:
            budget = budget_from_env(env)
        except RequestBudgetError as error:
            raise GatewayError(str(error)) from None
        store_map = reviewed_store_id_map(env)
        stores = frozenset(store_map.values())
        try:
            owner_approval = route_approval(
                env, shared=protected_shared, stores=stores, manual=owner_approval
            )
        except OwnerApprovalError as error:
            raise GatewayError(str(error)) from None
        role = env.get(ENV_CVM_ROLE, "").strip()
        arn = env.get(ENV_TARGET_ROLE_ARN, "").strip()
        if not stores or not role or not arn:
            raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
        protocol = env.get(ENV_PROTOCOL, "3" if protected_shared else "1").strip()
        if protected_shared:
            if protocol != "3" or owner_approval is None:
                raise GatewayError("WALMART_SHARED_APPROVAL_REQUIRED")
            if budget is None or scan_journal is None:
                raise GatewayError("WALMART_SHARED_FOUNDATION_REQUIRED")
        if owner_approval is not None and protocol != "3":
            raise GatewayError("WALMART_OWNER_APPROVAL_PROTOCOL_REQUIRED")
        if protocol not in ("1", "3"):
            raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
        function_by_store = {s: f"szzsbj-walmart-{s.lower()}-executor" for s in stores}
        from app.integrations.walmart.routed_scf import create_scoped_client
        from app.integrations.walmart.scf_read_factory import RefreshingScfApi
        from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
        from app.integrations.walmart.tencent_api import (
            DEFAULT_TC_TIMEOUT_SECONDS,
            MAX_BYTES,
            MAX_SCF_RESPONSE_BYTES,
            PROTECTED_SCF_READ_TIMEOUT_SECONDS,
        )

        provider = identity_provider or CachedScfAssumeRoleIdentity(
            cvm_role=role, target_role_arn=arn
        )
        if protocol == "3":
            key_file = env.get(ENV_SIGNING_KEY_FILE, DEFAULT_SIGNING_KEY_FILE).strip()
            kid = env.get(ENV_SIGNING_KEY_ID, "").strip()
            if not kid:
                raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
            registry = reviewed_registry()
            try:
                signer = ContractSigner.from_pem_file(key_file, kid=kid, registry=registry)
            except ContractError as error:
                raise GatewayError(str(error)) from None
            client = create_scoped_client(
                registry,
                allowed_stores=stores,
                function_by_store=function_by_store,
                cloud_api=RefreshingScfApi(
                    provider,
                    scf_response_limit=MAX_SCF_RESPONSE_BYTES if protected_shared else MAX_BYTES,
                    scf_read_timeout=(
                        PROTECTED_SCF_READ_TIMEOUT_SECONDS
                        if protected_shared
                        else DEFAULT_TC_TIMEOUT_SECONDS
                    ),
                ),
                function_qualifier=PROTECTED_FUNCTION_ALIAS if protected_shared else "stable",
                bridge_version=3,
                result_limit=6 * 1024 * 1024 if protected_shared else MAX_BYTES,
                signer=signer,
                owner_approval=owner_approval,
            )
            return cls(
                client,
                audit=audit,
                ledger=ledger,
                outbox=outbox,
                budget=budget,
                protected_non_get=owner_approval is not None,
                shared_rates=protected_shared,
                delegated_stores=(
                    owner_approval.stores
                    if isinstance(owner_approval, ReadRelay) and owner_approval.delegated
                    else frozenset()
                ),
                scan_journal=scan_journal,
            )
        # Legacy protocol: the registry only enables what the cloud allowlists enable.
        from app.integrations.walmart.unified_api import load_unified_registry

        read_keys = _csv(env.get(ENV_APPROVED_READ_KEYS, ""))
        write_keys = _csv(env.get(ENV_APPROVED_WRITE_KEYS, ""))
        if not read_keys and not write_keys:
            raise GatewayError("WALMART_GATEWAY_CONFIG_INVALID")
        try:
            legacy = load_unified_registry(read_keys, approved_write_keys=write_keys)
        except ValueError as error:
            raise GatewayError(str(error)) from None
        # Carry the business permissions over so authorization works the same way.
        reviewed = reviewed_registry()
        enabled = tuple(
            _with_permission(legacy.get(key), reviewed)
            for key in legacy.keys()
            if legacy.get(key).enabled
        )
        client = create_scoped_client(
            ContractRegistry(enabled),
            allowed_stores=stores,
            function_by_store=function_by_store,
            cloud_api=RefreshingScfApi(provider),
            bridge_version=2 if write_keys else 1,
        )
        return cls(
            client,
            audit=audit,
            ledger=ledger,
            outbox=outbox,
            budget=budget,
            scan_journal=scan_journal,
        )


def _with_permission(operation: Operation, reviewed: ContractRegistry) -> Operation:
    from dataclasses import replace

    try:
        source = reviewed.get(operation.key)
    except ContractError:
        return operation
    return replace(operation, family=source.family, permission=source.permission)


def _csv(raw: str) -> frozenset[str]:
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def reviewed_store_id_map(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """``SZZSBJ_WALMART_SCF_STORE_ID_MAP``: Lingxing store_id -> Walmart store code."""
    import json

    env = os.environ if environ is None else environ
    try:
        raw = json.loads(env.get(ENV_STORE_MAP, "{}"))
    except ValueError:
        raise GatewayError("WALMART_SCF_MAPPING_INVALID") from None
    if (
        not isinstance(raw, dict)
        or any(
            not isinstance(k, str) or not k or not isinstance(v, str) or v not in STORE_ROUTES
            for k, v in raw.items()
        )
        or len(set(raw.values())) != len(raw)
    ):
        raise GatewayError("WALMART_SCF_MAPPING_INVALID")
    return dict(raw)
