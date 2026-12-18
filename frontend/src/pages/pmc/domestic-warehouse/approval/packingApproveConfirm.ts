/** Shared approval confirmation copy. Authority and audit identity come from the login. */
import type { ApprovalCandidate } from "./packingApprovalApi";

function dash(value: string | number | null | undefined) {
  if (value === null || value === undefined || value === "") return "—";
  return String(value);
}

export function approveConfirmTitle(row: ApprovalCandidate) {
  const pk = row.pk?.trim();
  return pk ? `审批通过 · ${pk} · ${row.sku}` : `审批通过 · ${row.sku}`;
}

export function approveConfirmSummary(row: ApprovalCandidate) {
  return `入库单 ${row.inbound_order_sn} · ItemID ${dash(row.item_id)} · GTIN ${dash(row.gtin)} · MSKU ${dash(row.msku)}`;
}
