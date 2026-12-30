import type { ClearanceApplication } from "./clearanceApi";

export function applicationOwner(row: Pick<ClearanceApplication, "display_owner_name" | "owner_ref">) {
  return row.display_owner_name?.trim() || row.owner_ref?.trim() || "未分配";
}

/** Only persisted system-owned forced-exit events belong to the system tab. */
type SourceEvidence = { applicant_ref: string; note: string; reason: string };
const labels: Record<string, string> = {
  testing_fail: "测评失败",
  promotion_fail: "打品失败",
  infringement: "侵权产品",
};
export function systemClearanceReason(row: SourceEvidence): string | null {
  if (row.applicant_ref !== "system") return null;
  const marker = /^LISTING_V3_FORCED:(testing_fail|promotion_fail|infringement):[0-9a-f]{64}$/.exec(row.note);
  return marker ? labels[marker[1]] : null;
}
export const isSystemClearance = (row: SourceEvidence): boolean => systemClearanceReason(row) !== null;
export function splitClearanceApplications<T extends SourceEvidence>(rows: readonly T[]) {
  const system: T[] = [];
  const manual: T[] = [];
  for (const row of rows) (isSystemClearance(row) ? system : manual).push(row);
  return { system, manual };
}
