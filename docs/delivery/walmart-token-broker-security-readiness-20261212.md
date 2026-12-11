# Walmart Token Broker security readiness — 2026-12-12

Status: **offline security review only; production activation blocked.**

## Observed configuration

- Owner-provided console evidence: Guangzhou/default contains ten existing executor functions and no dedicated Token Broker. This observation is scoped to that region and namespace.
- The current SCF execution role shown for the reviewed store has one secret-read policy scoped to its own secret. The cross-account invocation role has one Invoke policy with wildcard resources and no permission boundary.
- The existing executor is configured for an owner-approved read-only public-network exception. That exception does not authorize a new credential-issuing service, external write operations, or circumvention of provider account/linkage controls.
- The existing production code includes the broker and client modules; their independent cloud runtime packaging and live behavior have not been accepted.

## Security work in this change

Reject noninteger request protocol versions and malformed whitespace-bearing tokens, sanitize secret-resolver failures, and extend synthetic offline regression tests. Preserve the existing private-egress requirement, default-off gate, store authorization, and credential handling restrictions.

## Required gates before any production activation

- Verify the intended API use and network origin are permitted by the provider. Do not treat IP or credential separation as proof of permission or as a means of circumventing platform account enforcement.
- Review effective invocation authorization, including the wildcard resource policy, trusted caller scope, and permission to deploy code under the credential-reading role. Existing production permissions must not be modified by this change.
- Review runtime isolation and secret handling, including preventing credential material from reaching logs, persistent storage, public interfaces, or untrusted processes.
- Independently verify authorized operation scope, audit, revocation, fail-closed behavior, and rollback before any live acceptance.
- No public trigger, no removal of the existing network gate, no live credential issuance, no production deployment or configuration changes in this change.

## Verification and rollback

Only synthetic test inputs are in scope. No real cloud, provider, database, or SSH calls are needed for this change. Revert this isolated change if needed; no database migration or deployment artifact is included. The existing executor, business modules, schedules, and cloud settings remain unchanged.
