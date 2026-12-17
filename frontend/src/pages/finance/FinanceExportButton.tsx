/**
 * 财务页面统一的「导出」按钮（Rocky 2026-12-14，features/finance/context/decisions.md 2026-12-14 第 3～5 条）：
 * - 每个页面单独一个导出权限（action:<模块>:<页面>:export）；没有权限不显示按钮（后端也会拒绝）；
 * - 按当前筛选导出全部行，一次最多 5 万行：页面已知总数超过时先提示缩小筛选，不发请求；
 * - 文件由后端生成（Excel），文件名后端给。
 */
import { DownloadOutlined } from "@ant-design/icons";
import { Button, Tooltip, message } from "antd";
import { useState } from "react";
import { hasPermission } from "@/shared/permissions/mockAccess";
import { FINANCE_EXPORT_MAX, financeExportErrorText } from "./financeExport";

export interface FinanceExportButtonProps {
  /** 当前登录账号的权限 */
  permissions: readonly string[] | undefined;
  /** 这一页的导出动作键 */
  permissionKey: string;
  /** 当前筛选下的总行数（不知道时传 undefined：不做前端预判，由后端判） */
  total: number | undefined;
  /** 发导出请求（backendDownload） */
  run: () => Promise<void>;
}

function FinanceExportButton({ permissions, permissionKey, total, run }: FinanceExportButtonProps) {
  const [busy, setBusy] = useState(false);
  const [messageApi, holder] = message.useMessage();
  if (!hasPermission(permissions, permissionKey)) return null;
  const onClick = async () => {
    if (total !== undefined && total > FINANCE_EXPORT_MAX) {
      void messageApi.warning(`符合条件的有 ${total.toLocaleString()} 行，超过 ${FINANCE_EXPORT_MAX / 10000} 万行，请先缩小筛选再导出`);
      return;
    }
    setBusy(true);
    try {
      await run();
      void messageApi.success(total !== undefined ? `已导出 ${total.toLocaleString()} 行` : "已导出");
    } catch (error) {
      void messageApi.error(financeExportErrorText(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      {holder}
      <Tooltip title={`按当前筛选和排序导出全部行（最多 ${FINANCE_EXPORT_MAX / 10000} 万行）`}>
        <Button icon={<DownloadOutlined aria-hidden="true" />} loading={busy} disabled={total === 0} onClick={() => void onClick()}>导出</Button>
      </Tooltip>
    </>
  );
}

export default FinanceExportButton;
