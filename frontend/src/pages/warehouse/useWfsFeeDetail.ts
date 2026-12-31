import { useState } from "react";
import type { WfsFeeAlertRow } from "./wfsFeeAlertTypes";

export function useWfsFeeDetail(rows: WfsFeeAlertRow[], caseId: string | null, loading: boolean) {
  const [selection, setSelection] = useState<{ caseId: string | null; row?: WfsFeeAlertRow }>();
  // An explicit close or manual selection wins over the current link, even after a refresh.
  const linkedRow = !loading && caseId ? rows.find((row) => row.id === caseId) : undefined;
  const detail = selection?.caseId === caseId ? selection.row : linkedRow;
  const select = (row?: WfsFeeAlertRow) => setSelection({ caseId, row });
  return [detail, select] as const;
}
