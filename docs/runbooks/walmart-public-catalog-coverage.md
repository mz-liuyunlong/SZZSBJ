# Walmart US shared-only interface catalog: main-side contracts and coverage (#453)

Scope: this document inventories the 298-row catalog and acceptance boundaries
for PR #453. The PR implements the shared transport, file staging, signing,
main-side quota execution and recovery. This catalog does not create business
tasks, migrations, policy publication, production requests, credentials, or
network configuration, and it does not claim live store permission.

## Sources and acceptance boundary

The owner's workbook `Walmart_US_API_接口限流及同步频率总表(3).xlsx` contains
205 API, 46 report, 28 feed and 19 webhook rows. The 279 outbound rows are
discovery capabilities, not unique method/path pairs or authorization grants.
Use the latest individual US reference and the default-rate table:
https://developer.walmart.com/us-marketplace/docs/rate-limiting

The first main-only extension batch added 24 JSON GET contracts. Each contract
includes the individual reference URL, fields, existing family read permission,
and documented quota. The 4 MiB response bound is local, not a provider
guarantee. New keys still require protected-shared execution and a separately
published store-scoped policy. Existing packaged/static modes reject them.

| Workbook API row | Key | Default rate |
| --- | --- | --- |
| 6 | items_groups_count | 100/min |
| 7 | items_count_by_status | 200/min (shared with items_taxonomy) |
| 15 | items_gtin_exemption_status | 100/min |
| 19 | items_assets_list | 50/min |
| 24 | assortment_recommendation_variants | 500/hour |
| 25 | assortment_recommendation_trends | 500/hour |
| 31 | promotional_prices_get | 1000/min |
| 32 | repricer_strategies_list | 50/hour |
| 58 | shipping_shipnodes_coverage | 100/min |
| 59 | shipping_third_party_providers | 10/min |
| 66 | wfs_inbound_shipment_errors | 10/min |
| 89 | mcs_fulfillment_orders_status | 20/min |
| 91 | mcs_return_orders_status | 60/min |
| 110 | shipping_template_activation_status | 10/min |
| 127 | shipping_labels_by_purchase_order | 100/min |
| 132 | seller_response_rate_summary | 1/min |
| 142 | cancellations_summary | 1/min |
| 144 | on_time_delivery_summary | 1/min |
| 148 | valid_tracking_rate_summary | 1/min |
| 150 | sss_on_time_shipment_summary | 1/min |
| 152 | sss_carrier_method_accuracy_summary | 1/min |
| 154 | sss_ship_from_location_accuracy_summary | 1/min |
| 198 | report_schedule_get | 100/min |
| 204 | api_platform_status | 100/min |

## Second catalog batch

The [298-row crosswalk](../../backend/app/integrations/walmart/public_catalog_coverage.csv)
keeps the source sheet, physical row, method and URL, suggested cadence, status,
candidate keys and gaps. Cadence is planning data only. No scheduler reads it.
The 19 inbound event rows are recorded as `inbound_deferred`, with no outbound
operation key. Neither the CSV nor the limits table grants access.

| Sheet | Status at this revision |
| --- | --- |
| API | 37 registered main-only GETs, 71 packaged path candidates, 92 needing review, 5 excluded |
| Reports | 22 packaged v1 parameters, 23 additional parameter-only variants, 1 unresolved fitment entry |
| Feeds | 5 registered submit profiles, 23 quota-only entries |
| Webhook | 19 inbound events tracked separately; no receiver or outbound key |

The registry has 77 packaged and 41 main-side keys. Store approvals and live
provider verification are separate. Each new non-GET remains a write. No
legacy/static factory or read-semantic exception is extended here.

### Main-side rate enforcement

The main project now holds 61 verified packaged-operation rate profiles. Each
profile applies only when the operation key, HTTP method and path template match
exactly; per-store buckets are shared through Redis. The signed SCF path passes
only the allowlisted token-count, replenishment and retry headers back through
the bridge, where they are filtered again before quota observation. Report ZIP
scanning also enforces recursive byte, depth, entry-count and central-directory
bounds before materializing ZIP entries. These are local default ceilings;
seller/app-specific limits and unresolved catalog variants still need live
verification. Unverified limits are not guessed.

### Binary downloads and schedules

- API rows 133, 143, 145, 149, 151, 153 and 155 return performance workbooks
  as octet-stream, one call per minute per endpoint. Only OTD and VTR take
  shippingMethod. Row 52 downloads WFS health at five per minute. Row 54
  requires monthYear (MM-YYYY) and WM_GLOBAL_VERSION 3.1 at one per hour.
- Rows 128 and 131 cover carrier/tracking PDF and manifestId scan form,
  100 per minute each. Row 191 accepts only FITMENT_ACES or FITMENT_PIES
  error ZIPs, 60 per hour. These are direct files, with no URL input.
  All use existing protected staging and its local 64 MiB transfer ceiling.
  File contents and empty responses still require downstream validation.
- Row 197 lists schedules for ITEM, INVENTORY or BUYBOX, at 100 per minute.
  See https://developer.walmart.com/us-marketplace/docs/get-all-report-schedules

### Uploads

Each POST /v3/feeds profile pins one case-sensitive feedType and uses
the existing domain write permission plus separate store policy, ledger,
replay controls and exact-event approval. Preserve the feedId for subsequent
verification. A receipt does not confirm an item-level update.

| Sheet row | Wire value | Accepted envelope | US default |
| --- | --- | --- | --- |
| 13 | PRICE_AND_PROMOTION | JSON, US header and price records, local 2 MB | shared 10/hour |
| 14 | price | multipart XML, 10 MB | shared 10/hour |
| 15 | promo | multipart XML, 10 MB | shared 10/hour and 6/day |
| 20 | MP_INVENTORY | multipart JSON, 1 MB | 50/hour |
| 21 | inventory | multipart JSON or XML, 10 MB | 10/hour |

File parts require filename, content_type and data_base64. Decimal file limits
exclude the encoder's fixed overhead for one part. The envelope checks do not
certify a file against a seller-specific Walmart specification. Other feed
limits are planning metadata. In particular, neither item deletion nor WFS
item uploads inherit single-item retirement or shipment permissions.

- https://developer.walmart.com/us-marketplace/reference/post_v3-feeds
- https://developer.walmart.com/us-marketplace/docs/update-bulk-prices
- https://developer.walmart.com/us-marketplace/docs/update-promotional-pricing-for-multiple-items-in-bulk

### On-request reports

The parameter helper enforces ITEM v1–v6, ITEM_PERFORMANCE v1–v3 and v1
for other known types. Performance v3 requires UTC timestamps, an ordered
range up to 730 days and a supported date granularity. This offline check
does not register a second create route. Existing approval is for a restricted
v1 POST. Further versions require an independently approved contract revision
and a confirmed shared create budget. The three GET rate defaults are
metadata for the packaged operations, which do not consume wire rules.
The fitment guide uses conflicting names. Return overrides and promotions
also have guide/reference differences. Do not rewrite those automatically.

- https://developer.walmart.com/us-marketplace/reference/generatereport
- https://developer.walmart.com/global-marketplace/reference/generatereport
- https://developer.walmart.com/us-marketplace/docs/request-aces-coverage-and-fitment-attributes-gap-reports

## Outstanding

- All remaining discovery rows require schema, identity, permission and quota
  review. A matching path alone does not prove coverage of a report version,
  feed type, or specialized request.
- Item count and Taxonomy now use the same main-project rate group
  `items_taxonomy` at the official 200/minute limit. Repricer list/details
  share a path; only the documented list call is included under its
  conservative hourly limit.
- The new carrier quote US reference
  https://developer.walmart.com/us-marketplace/reference/getcarrierratequotes
  uses v3 with required query fields and WM_GLOBAL_VERSION, whereas the rate
  table and workbook describe a v4 path. Resolve before registration; existing
  quote contract needs review. Legacy carrier quote is scheduled for removal
  on 2027-02-09; legacy refund performance on 2027-03-27.
- Tax forms require store-bound partner and tenant identities plus version
  header. Entity Match is documented for payout service providers; do not
  assume ordinary seller access.
- Latest US rate table lists Rich Media feed 10/hour and 25 MB, differing from
  the workbook. Report creation quota is not established by that table.
  Unregistered report and feed variants and new permissions need
  further verification; never fabricate definitions or enable unverified rows.
- Webhook receiving, token acquisition and the three no-public-API entries
  are not generic outbound seller operations.

## Verification

Run the public catalog, bulk catalog, wire, file stage, unified API, protocol
and gateway tests under backend. The crosswalk test pins the source sheet,
physical row, capability, request and suggested cadence. It also compares
registered keys, paths, feed types and report pairs with the main registry.
These tests use local fixtures. No real credentials or store traffic are needed.
Full CI and independent authorization review remain separate acceptance gates.

## Final acceptance record (2026-12-16)

- The complete 298-row register matches the source workbook. The inbound
  events remain out of executable scope.
- Offline regression checks cover the catalog, large-file transfers and
  decoded JSON response handling. Tests use synthetic fixtures, not live stores.
- The backend workflow on `a2de89e0` passed its formatting and lint checks
  and reported 5,636 passed and 768 skipped tests. Its result is historical
  evidence, not a replacement for CI on the final commit.
- Merge readiness requires an up-to-date branch, successful exact-HEAD CI
  and an independent security review. Live store acceptance and prior
  business migrations remain separate. Detailed internal review materials
  are retained in the private handover, not in this public summary.

## Security review of the shared execution path, 2026-12-16

This is the implementation author's source and offline test review. Independent
review and the live deployment checks below remain open. It covers the changes
from the architecture correction through the latest catalog and handover tests.

| Boundary | Evidence checked | Remaining obligation |
| --- | --- | --- |
| Contract and store | V3 signed contract, actor, fixed store/function, replay, independent scope and policy revision checks in contract_signing, cloud_safety and owner_approval | Verify separate publisher and runtime identities and ACLs in the target environment |
| Non-GET | scf_bridge requires the exact signed event approval, including protected report creation. The owner resolves staged bytes against a trusted registry before the Redis grant | No unattended approval service is assumed. Verify the actual independent channel before enabling scheduled calls |
| Large files | test_public_file_stage exercises signed 25 and 50 MiB uploads and downloads, real owner validation on uploads, denied replay, wrong store, missing chunks, altered bytes and unavailable staging | In-memory Redis and mock HTTP in these round trips. Validate staging isolation, memory, TTL and transfer timing in the target environment |
| Provider download | https_transport checks fixed HTTPS origin and path, disallows redirects and omits access headers on follow-up. Added rejection of contradictory requestId metadata and raw or decoded credential values in the follow-up URL | Where a provider omits requestId, matching still depends on downstream evidence. Confirm per-operation content and identity before import |
| Quota and recovery | test_gateway covers budget denial and pending receipts. Unknown writes stay blocked until verified. Redis controls and PostgreSQL concurrency have dedicated CI jobs | Most pre-existing packaged contracts still have no per-operation wire quota in the new V3 path; do not treat them as dynamically rate-limited until their profiles and caller migrations are separately verified. The newly registered item-status count and the packaged Taxonomy contract now share the `items_taxonomy` group at 200/minute. Acknowledgement alone cannot close asynchronous business work |
| Release | test_strict_cutover keeps known legacy lanes closed under strict mode and the readiness check negative | No production acceptance or legacy retirement in this PR |

The 298 rows establish traceability only. Do not use the row count to approve
an operation or to assert live availability. Re-run the CI jobs on the final
commit and retain independent review before merge. Roll back changes by
reverting the specific PR commit on a branch and retesting. Never reset a
published policy revision or enable a legacy fallback during rollback.
