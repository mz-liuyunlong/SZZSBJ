# Listing V3 forced-clearance reversal and completion isolation

Base: 15a382bc09897832a8d4a7e3ad99e9337b10983d. Extends the exact Phase 9 DEV worktree only.

- A V3 system-owned forced clearance is not a normal operator clearance. Existing cancel/review/complete/reconcile write paths cannot bypass the V3 workflow (both single-DB and split read/write paths). Existing operator-created requests remain unchanged. V3 submit/review with `commit=False` still uses the isolated-DB guard.
- A confirmed promotion-result reversal from failure to success may withdraw only a matching system-owned, unapproved pending clearance with zero progress and its submitted, unreviewed approval. Both rows and existing audit events update in one transaction. The existing pass adapter is re-evaluated after withdrawal; no unrelated override is removed.
- Running, approved, completed or archived work is NOT unwound automatically. Infringement tags, manual stage overrides, conflicting facts and missing quantity evidence block withdrawal. There is no marketplace mutation.
- An unverified new-product decision blocks a competing lifecycle/grade publication. Existing V2 operation is otherwise unchanged.
- The existing V3 approved-quantity completion adapter is still the only path to finish/auto-archive a forced application. The production scheduler, receipt source, and compliant positive-stock infringement disposition are still unconnected; real PostgreSQL and full CI remain unverified. Do not deploy as production-ready.
