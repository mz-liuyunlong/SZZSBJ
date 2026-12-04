# WooCommerce product price edit

## Authorization

The independent-store product page currently allows every authenticated user.
The product catalog GET and price PUT use the same authenticated principal
dependency. No role names, employee IDs, separate action grant, or super-admin
requirement are used for this edit. Anonymous requests return 401. The separate
WooCommerce store credential configuration remains super-admin-only.

## API and operator procedure

- `PUT /api/woocommerce/products/{store_id}/{product_id}/price`
- Body: `price`, `expected_price`, `currency` (USD).
- Open Products -> Independent Store Products, select the price edit icon,
  enter the new price, and save.
- Price validation, stale-price checks, promotion restrictions, store verification,
  synchronization lock, upstream readback, and audit attribution are unchanged.
- If the response indicates a stale or unverified price, refresh and verify the
  current price before another submission.

The existing catalog is not scoped by employee or store; price edit follows that
same access boundary. If the catalog page is later restricted by IAM, its read and
price-write dependencies must be updated together.
