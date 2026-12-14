# Walmart Mac scheduler -> SZZSBJ cloud credential migration (draft)

Status: **code foundation only; production disabled. No live Walmart calls performed.**

## Accepted architecture

1. SZZSBJ owns the scheduler, queue, approved store_id mapping and remote task lifecycle.
2. The *existing* eight (now nine requested) per-store servers execute Walmart business APIs with independent exit IPs. They must never receive a Client Secret.
3. Account B Tencent SSM stores one Walmart Client ID and Client Secret per store.
4. An owner-deployed SCF Token Broker obtains a short-lived access token for its bound store and returns it to a **strictly trusted internal scheduler process**.
5. The scheduler passes the token to the pre-existing per-store worker over a protected SSH stdin channel. Do not place tokens into a Celery task payload, result backend, DB, HTTP response, command-line flag or log.
6. CN2502 is **enabled in the planned nine-store scope**. Its actual server identity / IP is NOT verified in the 2026-10-23 handoff and must be explicitly registered before live dispatch; never guess or fail over.

## Source alignment

The 2026-10-23 handoff describes `features/tools/walmart_remote_pull/scheduler.py`,
`run_worker.py`, `batch_state.py` and `convert.py`. Their **full sources are
supplied separately by the user but not committed to the SZZSBJ repository** and must be obtained before
a faithful SSH scheduler/data-conversion port can be completed.

The existing `scf_runtime.py` / `https_transport.py` perform the *wrong*
deployment responsibility (SCF calls Walmart business APIs). They are
**intentionally unchanged** and the existing server-side SCF read feature gate
must stay off. Use the separate `token_broker.scf_token_handler` under an
owner-controlled deployed entrypoint only after IAM and invocation review.

## Security / prerequisites (must block activation)

- The main server role may only Invoke allowlisted per-store SCFs; it must
  never read Tencent SSM or modify cloud functions, roles, policies or aliases.
- Each SCF execution role must only GetSecretValue for its own store. Static
  role attachment was NOT validated by the earlier audit because role names
  were not parsed. Audit effective policies and permission boundaries.
- Developers must not have the ability to deploy arbitrary production SCF
  code, assume the security owner role or obtain root/production code execution
  on the protected scheduler/child workers; otherwise short-lived tokens can be
  intercepted. The main server token-bearing process must be owner controlled.
- No SCF public triggers or Function URLs, no token-bearing logs, no shared
  store credential fallback. Store-bound SCF names and stable versions only.
- Do not publish or invoke Token Broker until its Walmart `/v3/token` request
  origin has been verified against the store's Walmart IP allowlist. The
  SCF public network is not equivalent to the existing child server's IP.
  If the SCF source IP is not allowed, use an owner-controlled token exchange
  path over that store's fixed egress without transmitting the Client Secret
  to a developer-controlled host. This needs separate implementation/review.
- Token duration is capped at 900 seconds; expire in memory earlier than the
  provider expiry. One token does not imply operation-level authorization.
- Start with an authorized read-only store, verify end to end, then roll out.

## Files added in this branch

- `token_broker.py`: SCF-only, store-bound, opt-in token issuance, no long-term secret return.
- `token_client.py`: main-server typed response validation and isolated SCF invocation.
- `test_token_broker_migration.py`: offline cross-store, forged result, sensitive repr tests.


## Original 2026-10-26 code package (confirmed available)

The user has supplied `walmart-remote-pull-it-pack-20261026.tar(3).gz`.
It contains original `features/tools/walmart_remote_pull/scheduler.py`
(v1.3.0), `run_worker.py` (v1.3.2), `batch_state.py`, 2 mock test
modules, and `features/tools/walmart_to_daily/convert.py`. This supersedes
earlier statements that the original source was unavailable.

The original worker expects `--collect --store-id --run-id
--remote-tmp-dir --endpoints --date --window-days --output-mode
--min-interval-ms`, with optional `--gtin-file`; short-lived token on
stdin only. The legacy scheduler also creates an atomic remote
`.runs/<run_id>` lock **before token acquisition**, uploads
`run_worker.py` to `<remote_tmp_dir>/<run_id>/run_worker.py`,
transfers/hash-checks optional GTIN input, recovers ambiguous SSH
outcomes by inspecting remote status (never blindly retries), retrieves
artifacts, validates manifest and hashes, and cleans the remote run only
after verified success. It does not place credentials on workers.

**Important safety boundary:** The current `remote_dispatch.py` now uses
the original worker argv, and `remote_pipeline.py` passes the persisted
`store_id`, but the full original scheduler/worker source has **NOT**
been committed into this repository and the protected worker upload /
lock / GTIN handshake is not complete. Do not enable remote collection
until these source-level steps are ported and tested, or the process may
fail after receiving a short-lived token. CN2502's dedicated route is
still unverified. Do not copy any `.secrets/` values or SSH private
keys into Git.

## Implemented in branch (requires integration acceptance)

- Cloud-bound Token Broker and typed STS/SCF client.
- Nine-store strict SSH route parsing (CN2502 required) and token-only-in-stdin process adapter.
- SCP retrieval with SHA256SUMS and manifest verification; server cleanup is intentionally not automatic.
- Durable PostgreSQL job model, Alembic migration (NOT APPLIED), gated Celery dispatch and scoped FastAPI endpoints.
- A data-center Walmart collection page for manual read-only task creation and job status refresh.

## Not yet implemented or enabled

- Faithful port of colleague Mac scheduler and remote worker: their full original source
  and exact worker CLI/output schema were not supplied. The new adapter assumes
  a documented run-id/operations CLI and fixed run directory; it requires
  validation against the real installed worker before dispatch is safe.
- CN2502 child server address and its Walmart allowlist verification.
- Original Worker file-only archive validation and multi-store end-to-end acceptance; no business-table ingestion is in scope.
- Backfill and cleanup behavior pending original scheduler source and owner approval.
- Migration must be reviewed against the production DB revision graph before applying.
- Production CAM permission checks and safe SCF deployment.
- End-to-end tests and production cutover.

Do **not** turn on `SZZSBJ_WALMART_SCF_READ_ENABLED` or
`SZZSBJ_WALMART_SCF_TASKS_ENABLED` for this migration.


## Token-free recovery and optional cleanup (2026-10-29)

Implemented `remote_recovery.py` and `walmart_remote.recover`, callable only for
a persisted `needs_review` run through the RBAC-scoped
`POST /api/integrations/walmart-remote/jobs/{job_id}/recover` endpoint.
This path does **not** request Token Broker credentials, generate a new run ID
or start the worker; it must find an existing manifest v2 with exact store,
run ID, and endpoints. An incomplete prior local download is moved to a
unique `.partial-*` location for inspection, then the same remote run is
downloaded and checksum-verified. Existing converted output is checked by
SHA256 instead of overwritten. The frontend exposes **只回收** on
`needs_review` rows.

Successful output conversion invokes `cleanup_verified_run` only when
`SZZSBJ_WALMART_REMOTE_CLEANUP_ENABLED=1`; disabled by default. It
verifies the archived manifest hash against the remote before deleting
the particular run directory and **never** deletes `.runs/<run_id>`
state/lock evidence. Enable only after owner approval and real host tests.

**Not yet production-accepted:** multi-store concurrency, recovery after
Celery worker process death, nine-store end-to-end mocks and real API
runs, and verified file-only archives. No writes into product/inventory business tables. No changes to
production credentials, live jobs, or database were performed.


## 2026-10-29 owner decision: file-only persistence (Scheme B)

- Preserve Alembic 0068 `walmart_remote_jobs` for job status, scoped store identity, run ID, timestamps, verified-file count and error code.
- Remove proposed Alembic 0069 and its four collection business tables plus separate ingestion batch table. No CSV/JSONL rows are inserted into PostgreSQL.
- Preserve immutable per-run original JSONL, `manifest.json`, `SHA256SUMS`, converted UTF-8-BOM CSV and `_convert_manifest.json` on the configured archive filesystem. Run-scoped paths prevent same-day overwrite.
- Initial collection and token-free recovery require verified original run and full converted CSV manifest/file hashes/row counts before marking the job successful. If verification fails, keep the task as failed/needs_review and preserve artifacts for review.
- Optional remote cleanup remains off by default and must not run before original+converted files are verified and safely archived. Production migration and collection stay disabled pending separate authorization.


## Dedicated Token Broker deployment artifact (2026-12-14)

The existing read executor is not a Token Broker. Do not replace its handler,
alias, permission policy or network route. The CI job for SCF Python 3.10
publishes a separate artifact `walmart-token-broker-py310`, containing
`walmart-token-broker-py310.zip`. The ZIP uses `index.main_handler`, packages
only the approved token handler and its dependencies, and is tested offline
from the extracted ZIP. The existing executor artifact is unchanged.

### HK2612 first, with owner approval

1. Download the artifact from a successful CI run of the approved commit.
   Verify the commit and artifact identity. Do not upload the executor ZIP.
2. In account B, Guangzhou, default namespace, provision the separate
   event function `szzsbj-walmart-hk2612-token-broker`, Python 3.10,
   with entrypoint `index.main_handler`. No public trigger or function URL.
3. Attach a reviewed store-scoped execution role that may read only the
   existing SSM secret for HK2612. Verify the secret version without
   displaying its value. The main server remains Invoke-only.
4. Configure the variables below in the owner-controlled cloud console.
   Provision a private CONNECT proxy on the approved store-specific fixed
   egress, with private network admission and a destination restriction to
   marketplace.walmartapis.com:443. Verify connectivity from the function
   VPC and the actual public egress against the Walmart store allowlist.
   Do not substitute a public proxy, shared egress or arbitrary proxy.
5. Validate disabled and wrong-store requests without obtaining a token.
   After authorization enable the broker, publish an immutable version and
   point its `stable` alias at that version. Restrict the caller CAM policy
   to the intended store-specific function and approved alias.
6. From the main server use the existing token client under the production
   service identity. Print only PASS/FAIL, never the response or token.
   Confirm the store-server SSH alias, script fingerprint and self-test.
   Only then configure business allowlists and register the disabled
   report task using its existing runbook. A real report request requires
   separate approval.

| Variable | Owner-controlled value |
| --- | --- |
| `SZZSBJ_WALMART_BOUND_STORE` | HK2612 |
| `SZZSBJ_WALMART_TOKEN_BROKER_ENABLED` | 0 until authorized |
| `SZZSBJ_WALMART_SECRET_VERSION` | Verified existing version |
| `SZZSBJ_WALMART_PRIVATE_PROXIES` | One-entry JSON map, store to its approved private HTTP CONNECT proxy |

The function returns a short-lived token only to a restricted internal caller.
Do not use the cloud console to display a successful token response. Do not
enable automatic report or PMC tasks as part of cloud deployment.

### Batch rollout and rollback

Reuse the same ZIP across approved stores only after the first store passes.
Each store must have a separate function, execution role scope, SSM reference,
private proxy, verified fixed egress and caller authorization. Do not reuse
HK2612 configuration across stores. Missing private networking, CAM rights or
cloud functions remain explicit deployment blockers, not reasons to bypass
the existing safety gates.

Rollback: remove the store from the business allowlist and disable its business
task, then disable the broker or restore the previous approved version/alias.
Leave existing executor functions and other stores untouched. This change
adds no migration or production task and does not modify cloud resources.


### Owner-local configuration and acceptance tools

Use `backend/scripts/prepare_walmart_token_broker.py` with an owner-local JSON
file outside the repository. Its keys are the actual store codes, with exactly
four string fields per store: `execution_role`, `secret_version`,
`private_proxy`, and `expected_egress_ipv4`. Use verified actual values;
never include any credentials or tokens. The tool rejects duplicate role
names, private proxy endpoints and expected public IPs across the supplied
inventory, requires explicit store selection, and produces a disabled plan
without touching the cloud. The operator must supply the complete relevant
inventory and verify actual IAM scopes, VPC routing and egress independently.

From the backend directory:

```bash
python scripts/prepare_walmart_token_broker.py \
  --config /secure-local-path/store-inventory.json \
  --stores HK2612 --output /secure-local-path/hk2612-plan.json
```

The plan is created with restrictive permissions and must not be committed.
After the owner deploys and approves token issuance, run the acceptance
command from the backend directory using the existing production service
identity and its environment (not copied credentials):

```bash
python -m scripts.check_walmart_token_broker \
  --store HK2612 --confirm-token-request
```

This explicitly requests a live short-lived token via the existing STS/SCF
client. It does not call business APIs, print the token, alter cloud resources,
enable a task or use a fallback. A successful token probe is necessary but
does not alone establish the fixed egress, business API readiness or
authorization to run the finance/PMC workflow. Use their respective runbooks
for SSH/script and business acceptance.
