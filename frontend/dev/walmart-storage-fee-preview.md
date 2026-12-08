# Walmart storage fee local preview V2

Owner scope: correct the V1 launch/config coupling only. This is not production source approval.

- Original startup scripts, package.json, Vite proxy, and ports unchanged. V1 Vite plugin removed.
- `--load-preview` is an explicit one-time local acquisition of the verified monthly standardized read model. It uses the previously verified report archives and comparison evidence; no report requests, server writes, or DB calls. The resulting JSON is private (0600), outside Git, under `~/.szzsbj/walmart-storage-fee/`. It is not a new authoritative finance table.
- The frontend uses the existing `backendRequest` client, `/api/warehouse/walmart-storage-fee/snapshot`, and the existing shared components. No runtime SSH, new environment variables, or alternate Vite middleware. DEV menu uses Vite's built-in DEV flag only.
- Backend GET uses the existing auth guard and requires a real super-admin, local/dev APP_ENV and loopback. In production/staging the route is denied. No grants or data scopes are changed; formal independent page/role access needs the production data-source decision. No authentication bypass if the local backend lacks usable credentials.
- All twenty official fields, source units, exact decimal strings, coverage and reconciliation preserved. No changes to finance models, WFS fees, migrations, settlement/profit, task scheduling or existing endpoints. Full production DB/API/sync, permissions and multi-store integration remain out of scope.
