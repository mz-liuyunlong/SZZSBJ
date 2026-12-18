# Listing formal route preparation and isolated CI acceptance

- No new feature toggle. The existing five default-enabled flags and exact configured production database identify the formal evaluation route; the local production tunnel cannot select that route.
- Legacy rule versions lacking the added options use the existing defaults. Persisted JSON keys and historical markers are not rewritten. Unconfigured clearance methods and unconfirmed data/policy evidence remain pending, not invented.
- Existing integration task/lease identity is retained. Both advisory locks and the existing before-commit fence still apply. No marketplace call is added. Production is not operated by the installer.
- Mandatory separate PostgreSQL CI runs the repository's migration head, real E/slow-stage publication, actual audit insert, rollback/retry, duplicate-cycle protection, and manual slow-stage write. Evidence is synthetic for these tests. No local PostgreSQL or Docker is required.
- This is route preparation, not production acceptance. Before merging or deploying, require the real PostgreSQL CI job and the full project CI; verify any migration constraint failures, existing lifecycle/grade history consumer compatibility, source proof and stock inference restrictions, configured clearance methods, full clearance/approval/reversal integration, and real worker lease/performance. The added CI tests cover only the specified cases; they do not establish these remaining conditions.

## Durable batch execution amendment

- The formal task uses batches of at most 50 Listings and one savepoint per
  Listing in each diagnosis/publication pass. A completed batch commits business
  writes, failure records and the durable cursor together under the task lease.
- Revision 0116 also adds one nullable JSONB checkpoint to the existing evaluation
  run. It freezes sorted Listing IDs, source scope, schedule and aggregate ad
  totals, records counters and isolated failures. Legacy diagnostics must not
  reset or delete a checkpointed run.
- On same-cycle interruption, retry resumes only the uncommitted suffix; already
  published Listings and historical records are not replayed. A changed rule,
  cutoff, shared financial aggregate or lost lease stops the remaining work.
  Previously committed batches are not rolled back. Isolated failed items remain
  recorded; same-day reprocessing of those committed failures is not provided
  by this suffix-resume mechanism.
- The final run status and task event commit together. No new tables are needed.
  Real PostgreSQL acceptance covers independent commits, resume and preservation
  of prior commits if the shared financial aggregate changes.
