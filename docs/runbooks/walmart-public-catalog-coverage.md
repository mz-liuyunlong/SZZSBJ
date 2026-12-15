# Walmart US shared-only interface catalog: reviewed query slice (#453)

Scope: main-side API contracts and offline tests only; no business task,
migration, policy publication, production request, credentials, or network
configuration. Transport, file staging, signing, quota execution and recovery
remain owned by the parallel public-execution-layer developer.

## Sources and acceptance boundary

The owner's workbook `Walmart_US_API_接口限流及同步频率总表(3).xlsx` contains
205 API, 46 report, 28 feed and 19 webhook rows. The 279 outbound rows are
discovery capabilities, not unique method/path pairs or authorization grants.
Use the latest individual US reference and the default-rate table:
https://developer.walmart.com/us-marketplace/docs/rate-limiting

The main-only extension catalog adds 23 JSON GET contracts. Each contract
includes the individual reference URL, fields, existing family read permission,
and documented quota. The 4 MiB response bound is local, not a provider
guarantee. New keys still require protected-shared execution and a separately
published store-scoped policy. Existing packaged/static modes reject them.

| Workbook API row | Key | Default rate |
| --- | --- | --- |
| 6 | items_groups_count | 100/min |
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

## Outstanding (not claimed implemented)

- All remaining discovery rows require schema, identity, permission and quota
  review. A matching path alone does not prove coverage of a report version,
  feed type, or specialized request.
- Item count shares Taxonomy quota; require both existing and new contracts to
  use the same approved group. Repricer list/details share a path; only the
  documented list call is included under its conservative hourly limit.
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
  Reports, Feeds, large files, XML variants and new write permissions need
  further verification; never fabricate definitions or enable unverified rows.
- Webhook receiving, token acquisition and the three no-public-API entries
  are not generic outbound seller operations.

## Verification

26 offline tests passed against the real prior SCF bundle artifact 16909847751
(head 693563dc). This tests contract construction and validation, not real
Walmart calls or the latest complete checkout. Full repository preflight was
not available; exact-head CI and independent safety review remain mandatory.
The old catalog parity test continues to check all packaged keys and explicitly
proves that main-only extensions cannot be loaded in legacy/static modes.
