# Walmart public execution decoupling — V3 shared policy

Status: owner requested implementation on 2026-12-15; candidate, not deployed.

## Goal and boundary

Use the existing SSM and verified VPC/NAT/EIP infrastructure. Day-to-day business
logic and registered API definitions belong to the main application. Decouple
approved GET operations from per-function code and environment changes. Central
independent authorization must remain fail-closed and separate from business callers.
Do not use network identity to evade platform account controls or change account scopes.
No new provider routes, real operations, credentials, production config, database
migration, dependencies, automatic approval or business-module migration in this slice.

## Phase 1 implementation

Keep V3 and existing transport. Add opt-in shared contract policy to protected-contracts.
Use existing independent Redis control state, scoped to store and complete contract
shape; no new credentials/keys/tables. Admission check is atomic with existing safety
gate. New GET contracts can be approved without SCF code/env changes; existing non-GET
pins and exact-event approval remain. Legacy modes remain unchanged by default.
Existing cloud owner control and runtime ACL must be separately verified; caller
signing identity must have no policy write, no SSM read and no configuration modification.
Phase 1's raw policy fields are superseded by the versioned release in phase 2.
No authority is granted by this candidate.

## Phase 2 — implementation candidate

The owner-only publication command builds a complete explicit store policy from a
trusted, reviewed project checkout and replaces it atomically by previous digest
and monotonic revision. It does not grant provider scopes. The runtime checks the
versioned policy, not raw per-operation environment variables, and binds non-GET
exact approval to that policy version. Owner-side tooling is excluded from the SCF
artifact. No automatic self-approval.

New non-GET contracts absent from the package can use an independently approved
write channel without new SCF packages only as conservative writes with a strict
JSON contract, independent exact-event grant and durable ledger. Packaged
contracts and read-semantic POST pins remain; alias attempts are denied. The
direct read-only egress is unchanged. Dynamic write responses are acknowledgement
only and remain pending authoritative read-back. Additional media, changed pinned
contracts, new read-semantic exceptions and actual new write routes require a
separate review; they are not enabled by this PR.

Confirm actual stable versions/config, least-privilege owner/runtime ACLs, and
fixed-egress proof before activation. Only after separate owner acceptance may an
isolated test function be upgraded. Business owners migrate their modules
individually after public layer acceptance.

## Verification and release

Local candidate tests: gate argument validation, missing/revoked policy, new GET without
SCF change, parameter and registry-version stability, contract/store scope separation,
replay, legacy/conflict denial, exact existing non-GET approval. Isolated CI Redis test
covers control ACL and real atomic authorization. Run the full applicable project
preflight and the existing CI on exact final SHA. No production verification by this
patch. Do not merge or activate based only on source or local unit tests.

## Final code candidate

Add owner-reviewed atomic batch release, compatible existing non-GET revision
support (same method/path/risk and supported media), and opt-in protected VPC
egress. The existing direct-read-only route remains unchanged; the new mode is
not a network verification or a provider permission grant. Read-semantic POSTs
retain reviewed route/risk with a strict object schema. All non-GET still require
independent exact-event approval. New dynamic/revised write acknowledgements
remain pending authoritative read-back. No automatic self-approval, no actual
write/route activation, and no changes to live infrastructure. Validate denial,
revocation, stale batch CAS, no partial publication, compatible revisions,
cross-store isolation, and fake HTTP transport for all supported methods before
release. Complete CI and independent owner review remain mandatory.

## Release integration and public entrypoint

Complete the public-layer candidate with an offline delta from the last
successfully published store baseline, independently reviewed exact plan digest,
atomic publication of changed stores only, no-change short circuit, and
receipt-bound next baseline. Explicit store selections control new/revoked keys.
Unrelated project changes do not rotate authorization. The owner-side release
gate is deliberately separate from project CI; never grant publisher credentials
to business code.

Reuse the persistent public gateway and an opt-in protected alias. Require the
existing independent approval, durable audit/ledger/outbox, budget and scan
journal. Reject legacy factory/generic entrypoint selection in that mode.
Existing business migrations and cloud activation are not part of this code
release. Full CI, independent review and real cloud acceptance are still required.

## Owner-required production activation (scope clarified)

Activate the public framework in explicit protected-shared-coexist mode.
It selects the same signed V3 protected alias and foundation as strict
cutover without forcing existing business migrations. Strict full cutover
remains a separately accepted migration. No legacy fallback or expanded
legacy permissions. New callers use the public gateway. No live environment
changed; actual cloud acceptance is still required.

## SEM lease closure candidate

Bind the protected SEM adapter to the task-center heartbeat. Renew before and
after every dispatch and before polling waits. Use a SEM-only ten-minute lease
and reject expired or missing lease rows; other task families retain their
existing durations. Fence each business/work-item commit under the same row lock
without committing through the independent heartbeat session. Preserve report
submission's no-retry and pending-ledger behavior on ambiguous dispatch or lease
loss. Add synthetic dispatch, lease renewal and PostgreSQL rollback regression
cases. Full CI and owner-run cloud acceptance remain required; no production
configuration or migration is introduced by this slice.


## Strict cutover and remaining release blockers

Owner requires the final production target to be strict protected-shared, not
coexistence or automatic fallback. Earlier coexistence discussion is historical.
The Walmart TC3 client now rejects unrecognized legacy SCF targets in strict
mode; token broker calls have separate bounded timeouts and store binding.
The WFS fee step timeout candidate includes the full SSH/token/SSH sequence,
and a durable unknown-submit marker blocks resubmission after an ambiguous POST.
Retain the previously approved physical store-server route. Do not infer that
its current unsigned worker protocol or the older remote collection worker is
equivalent to the independent V3 cloud security gate. Their migration, operation
inventory, and live cloud acceptance remain explicit release blockers.


## Strict legacy entrypoint closure (interim fail-closed candidate)

The raw V1 token broker and unsigned store-server/remote execution paths are
explicitly refused if strict mode is selected, before new token/SSH dispatch.
The existing installation/rollback modes preserve approved physical routes.
This is defensive rejection, **not** a replacement V3 child executor or
permission to stop existing production services. An offline cutover audit
records remaining PMC, WFS fee and remote collection migration blockers.
No production config, migrations, credentials or network topology changed.


## Scheduling fence and delivery evidence

The strict guard also runs before remote collection job creation, scheduled
queueing and worker claims. Existing queued jobs remain intact; artifact
recovery is not a new provider request. WFS fee task-center planning reports
the migration blocker before creating or dispatching report steps.
The previous finance CI on 8633e57b reported 1188 passed, 12 skipped and the
separate SEM PostgreSQL suite 56 passed, zero skipped. The 13th batch
format check passed but lint found a long docstring line and import ordering.
This slice fixes those exact findings. Final exact-SHA CI remains required.

### Physical-route migration boundary

The original PRP excludes new credentials and infrastructure changes, and
the approved physical route is main server -> SCF token broker -> SSH ->
store-specific child executor. A raw token issued to the main server is
not an independently authorized V3 operation. Moving to an SCF direct
route, treating an unsigned SSH payload as V3, or merely whitelisting the
old broker would not meet the strict cutover requirement. A reviewed child
executor design must bind the store, operation, request digest and expiry
to independent admission, prevent replay before provider execution, and
preserve the durable outcome/reconciliation contract. Independent control
of token delivery, worker identity and access to the existing control
state must be verified against the actual deployment. Until then all three
unmigrated lanes remain explicit blockers, not completed migrations.


## Approval refusal and SEM unresolved-submission fence

An independently rejected exact-event approval that fails locally before the
invoker runs now raises a typed pre-dispatch refusal. Only that proven boundary
closes the attempted ledger entry as retryable failed. Identical remote error
strings and any uncertain invocation still leave the ledger open. SEM report
submissions check unresolved ledger attempts by store, operation and system actor
before generating a new request. Changing the time-derived business key cannot
bypass an unresolved previous attempt. No migration or production ledger mutation.


## Store-server V3 grant execution candidate (offline)

Reuse the reviewed V3 verifier, shared independent CloudSafetyGate and pinned
store-worker operation checks. The broker admits the exact signed event before
obtaining a token and returns an authenticated encrypted grant; the main relay
does not hold its decryption key. A separately trusted child checks event digest,
store, expiry, and durable single-use claim before calling the existing provider
transport. The same V3 result envelope is validated by ProtectedScfBridge.
The candidate uses the existing cryptography dependency (Fernet), with a distinct
owner-controlled key per store, shared only by its broker and trusted child.
No real key is generated or configured by this patch. Grant lifetime is at most
30 seconds; already-issued grants may be consumed within that lifetime.
No live broker/SSH entrypoint, key delivery, IAM/ACL, or business wiring is
authorized by this offline component. These remain separate release blockers;
remote inventory collection needs its own reviewed execution integration.
The previous persistence formatting error is corrected in this commit.


## Child V3 runtime and release artifacts (candidate, not activated)

Add a separate protected-child broker alias, an independent SCF grant handler,
the fixed-path child worker entrypoint and a main-server SSH transport adapter.
The grant handler is disabled by default and does not expose the raw-token
operation. The child accepts bounded stdin, validates its private owner-controlled
config and durable replay directory, and returns the existing V3 response envelope.
Health checks inspect configuration only, not successful live admission or egress.
Build separate Python 3.10 child-grant and child-worker ZIPs in CI with isolated
smoke checks; neither contains actual secrets. Existing production routes are
unchanged. The new adapter is not yet selected by PMC/WFS/remote jobs.

Owner acceptance must establish a trusted forced-command SSH account with no
arbitrary shell, sudo, forwarding, access to child secrets, or modification of
the child package/replay state. The child key and replay paths are fixed; the
owner must independently provision a different grant key for each store, protect
their parent directories and verify deployment identity, cloud policy/replay ACLs,
and actual fixed egress. Raw-token SCF versions and old privileged SSH access
must be disabled as part of cutover; main-server client restrictions alone cannot
establish that security boundary. The artifact smoke checks are not production
acceptance. No live credentials, production configuration, migration or networking
changes are part of this commit.


## PMC and WFS business route selection

The strict public mode now has an explicit child deployment acceptance switch
(`SZZSBJ_WALMART_CHILD_V3_ENABLED=1`, protocol 3) and a separate owner-pinned
`SZZSBJ_WALMART_CHILD_V3_HOSTS` forced-command alias map. The aliases must be
installed on the already approved physical store servers, not alternative
egress hosts. PMC and WFS route factories choose the sealed-grant transport
only under this selection; otherwise strict mode refuses, never downgrades.
The shared persistent audit, idempotency ledger, rate budget and scan journal
are mandatory. PMC treats uncertain protected write outcomes conservatively.
WFS report creation uses a job/attempt-specific durable key, requires exact
approval and persists the receipt before status read-back closes that attempt.
Review POST calls also have exact approval and independent audit keys.
No existing environment, database schema, secrets or service is modified.
Remote collection artifact compatibility remains a separate unfinished lane.


## Remote collection V3 business wiring and delivery boundary

Strict mode selects the per-store child aliases for the existing four collection
GETs and does not require or invoke legacy shell routes. A V3-only reader
preserves the legacy executor source/hash unchanged. The main worker retains
the approved 90-day window, inventory/shipments/items/GTIN dependencies and
legacy-compatible page JSONL, manifest v2, checksums and CSV conversion.
Each page is independently admitted; bounds, duplicate pages, inconsistent
totals and unknown response shapes fail the run, never publish partial data.
Missing GTINs can use the current inventory lookup; unresolved/invalid entries
are explicitly recorded in the existing item mapping artifact. A V3 run ID is
consumed before collection, with a 40-minute bound below the existing 45-minute
job recovery cutoff. Recovery validates existing local archives and never
restarts collection or invokes legacy SSH in strict mode. Existing legacy
archives can still be verified locally; old remote-only recovery requires an
owner-approved separate recovery lane before retiring privileged SSH.
The read-only audit distinguishes wired code from live acceptance. All three
business callers now have candidate V3 paths, but no claim of live migration or
complete CI is made until exact-SHA tests and independent deployment acceptance.
No production change or schema migration. Full local checkout remains unavailable.


## Final-candidate cleanup and CI evidence

At 8321a9d3 the dedicated Python 3.10 SCF/child artifact job and gateway
PostgreSQL concurrency job passed; the backend preflight stopped at six
Ruff formatting findings. Listing evaluation PostgreSQL and WooCommerce
auto-publish PostgreSQL passed. Prior finance PostgreSQL at 012a447f
passed. This cleanup addresses the exact six format findings and pins
a reserved remote run ID to its selected route, rechecks store approval
during collection, and accepts the existing alternate shipment ID field.
Add synthetic tests for route change and approval revocation. No full
backend test pass is inferred from the earlier format failure; exact-head
CI and independent security review are still required. Production rollout,
key/host installation, real per-store response compatibility, fixed egress
and remote-only legacy recovery remain owner acceptance tasks.
