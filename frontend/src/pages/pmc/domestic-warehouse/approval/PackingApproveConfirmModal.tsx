/** Confirm an existing candidate. Who may approve is decided by the login's permissions (no passcode). */
import { Modal, Typography } from "antd";
import type { ApprovalCandidate } from "./packingApprovalApi";

import { approveConfirmTitle, approveConfirmSummary } from "./packingApproveConfirm";

interface Props {
  row: ApprovalCandidate | null;
  /** Batch approval: one confirmation for several candidates. */
  rows?: ApprovalCandidate[];
  progress?: string;
  busy: boolean;
  onCancel: () => void;
  onSubmit: () => Promise<void>;
}

export default function PackingApproveConfirmModal({ row, rows, progress, busy, onCancel, onSubmit }: Props) {
  const batch = !row && !!rows?.length;
  const title = row ? approveConfirmTitle(row) : batch ? `批量审批 · ${rows!.length} 张` : "审批通过";
  return <Modal title={title} open={!!row || batch} okText={progress ?? "提交"} cancelText="取消" confirmLoading={busy}
    cancelButtonProps={{ disabled: busy }} closable={!busy} maskClosable={!busy} destroyOnHidden
    onCancel={onCancel} onOk={() => { void onSubmit(); }}>
    {row && <Typography.Paragraph className="domestic-approval__confirm-copy" type="secondary">{approveConfirmSummary(row)}</Typography.Paragraph>}
    {batch && <Typography.Paragraph className="domestic-approval__confirm-copy" type="secondary">将按每张已保存的修改逐张审批（数量、报关、拆单都按保存的内容）；待补资料或未填数量的会跳过。拆单的每行各生成一张打包单。</Typography.Paragraph>}
  </Modal>;
}
