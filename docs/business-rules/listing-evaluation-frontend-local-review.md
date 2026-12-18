# Listing V3 frontend local review

Base: 15a382bc09897832a8d4a7e3ad99e9337b10983d. Phase 6 is additive, not production activation. Reuses the existing Ant Design Drawer, Tabs, Form, InputNumber, Alert, table status palette and icons. No new routes, external dependencies, permissions, database migrations, or shared-component changes.

The V3 tab saves only versioned `v3` options via the existing scoped rule-config endpoint and optimistic version. It exposes the confirmed startup duration and turnover threshold. Existing 7/14 windows, weights and stock parameters remain in their original groups. The undecided inference horizon, startup recovery and mixed profit policies are preserved, not automatically selected. The old rules remain active; saving V3 options is not enabling V3. Existing V2 controls remain intact.

E and slow-turnover are rendered in the current table and explanation surface. Slow-turnover is read-only in the inline editor until manual transition contract is approved. The legacy diagnostic is not passed off as V3 evidence. Grade candidates never replace official current grades. Existing backend facet queries group/filter by persisted values, so E and slow-turnover appear as real data becomes available; no fake counts. Backend source: `data_pages/repository.py` (grouping and grade/lifecycle filtering), `data_pages/schemas.py` (manual stage enum). No change to upstream sales, ads, clearance, or other modules in this phase.

Validation: isolated helper assertions and syntax transpilation, plus the existing 195 Python tests. Actual frontend typecheck/build/Vitest/E2E in the full local checkout remain required. No live database or workflow testing. No claim of readiness for publication, automatic task activation or deployment.
