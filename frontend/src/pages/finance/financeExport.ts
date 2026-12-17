/** 财务导出共用的常量和错误文案（按钮在 FinanceExportButton.tsx；Rocky 2026-12-14）。 */
import { BackendRequestError, backendDownloadErrorMessage } from "@/api/backendApi";

/** 一次最多导出的行数（同后端 finance_export.common.EXPORT_MAX_ROWS） */
export const FINANCE_EXPORT_MAX = 50_000;

export function financeExportErrorText(error: unknown): string {
  if (error instanceof BackendRequestError && error.code === "EXPORT_TOO_LARGE") {
    return `超过 ${FINANCE_EXPORT_MAX / 10000} 万行，请先缩小筛选再导出`;
  }
  return backendDownloadErrorMessage(error);
}
