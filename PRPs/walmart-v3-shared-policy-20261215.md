# Walmart public execution decoupling — V3 shared policy (phase 1)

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
The approval control plane is not delivered by this slice. No authority is granted by it.

## Phase 2 — not implemented

Design and review independent, versioned approval publication for approved APIs,
with auditable change/revocation, and independent non-GET contract validation and
approval automation that does not let callers approve their own requests. Keep
method-based risk classification, provider scopes, write idempotency, and all existing
transport restrictions. Confirm actual stable versions/config and fixed-egress proof.
Only after separate owner acceptance may a test function be upgraded. Business owners
migrate their modules individually after public layer acceptance.

## Verification and release

Local candidate tests: gate argument validation, missing/revoked policy, new GET without
SCF change, parameter and registry-version stability, contract/store scope separation,
replay, legacy/conflict denial, exact existing non-GET approval. Isolated CI Redis test
covers control ACL and real atomic authorization. Run the full applicable project
preflight and the existing CI on exact final SHA. No production verification by this
patch. Do not merge or activate based only on source or local unit tests.
