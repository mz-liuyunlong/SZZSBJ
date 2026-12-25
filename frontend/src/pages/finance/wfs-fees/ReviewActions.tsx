import { requestId } from "./requestId";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Dropdown, Input, Modal, Space, Table, Tag, Tooltip, message } from "antd";
import { backendRequest } from "@/api/backendApi";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import { hasPermission } from "@/shared/permissions/mockAccess";
import { FinMoney } from "../FinanceBoardFrame";
import { num, ROOT_KEY, useWfsRefresh, wfsErrorText } from "./wfsFeesApi";
import type { Period } from "./PeriodBoard";

const states: Record<string, string> = {
  disabled: "未启用",
  pending: "待初审",
  auto_first: "历史自动初审（已失效）",
  first_passed: "人工初审",
  final_passed: "已终审",
  rejected: "已退回",
};
const reasons: Record<string, string> = {
  REVIEW_DISABLED: "审批尚未启用",
  MONTH_CLOSED: "已月结",
  CHANGED_AFTER_REVIEW: "审核后数据有变，请撤审",
  CONFIRMATION_REQUIRED: "请先确认本期金额差异，再由财务初审",
  SOURCE_INCOMPLETE: "报表或账期数据未齐",
  ALLOCATION_PENDING: "商品归属待处理",
  EDITOR_CANNOT_FINALIZE: "编辑人不能终审",
  SAME_REVIEWER: "初审人不能终审",
  STALE_VERSION: "数据已变化，请刷新",
  STAGE_ORDER: "审批阶段已变化",
  FORBIDDEN: "无权限",
  IDEMPOTENCY_KEY_REUSED: "请求已变更，请重新确认",
};
const tolerance = "整期差额绝对值小于 0.015 美元且报表齐全时自动确认，按未舍入金额判断。确认后仍需财务初审和终审。";
const confirmAction = { key: "confirm:pass", label: "确认差异" };
const actions = [
  { key: "first:pass", label: "初审通过" },
  { key: "first:reject", label: "退回（初审）" },
  { key: "first:revert", label: "撤销初审" },
  { key: "final:pass", label: "终审通过" },
  { key: "final:reject", label: "退回（终审）" },
  { key: "final:revert", label: "撤销终审" },
];
const path = "/api/finance/wfs-fees/periods";
type Event = {
  version: number;
  actor: string;
  status: string;
  created_at: string;
  stage: string;
  decision: string;
  comment: string;
  delta: string | null;
};
type Result = { store_id: string; report_key: string; error: string | null };

function allowed(p: Period, key: string) {
  if (!p.rule_version || p.closed) return false;
  const pending = ["pending", "rejected"].includes(p.review_status);
  if (key === confirmAction.key) return pending && p.blocker === "CONFIRMATION_REQUIRED";
  const first = p.review_status === "first_passed";
  switch (key) {
    case "first:pass":
      return pending && !p.blocker;
    case "first:reject":
      return pending;
    case "first:revert":
      return first;
    case "final:pass":
      return p.can_finalize;
    case "final:reject":
      return first;
    case "final:revert":
      return p.review_status === "final_passed";
    default:
      return false;
  }
}

function blockReason(p: Period, key: string) {
  if (!p.report_key) return "费用尚未归期，请先核对账期";
  if (!p.rule_version) return "该账期未启用人工审核，暂不能提交";
  if (p.closed) return "该账期已月结";
  if (key.endsWith(":pass")) {
    const reason = p.blocker || (key === "final:pass" && p.final_blocker);
    if (reason && reasons[reason]) return reasons[reason];
  }
  return "当前状态为「" + (states[p.review_status] ?? "未启用") + "」，无法执行此操作";
}

export function ReviewLabel({ p }: { p: Period }) {
  const reason = !p.rule_version ? "REVIEW_DISABLED" : p.blocker || p.final_blocker;
  return (
    <Tooltip
      title={[
        reason && reasons[reason],
        p.first_actor && `初审 ${p.first_actor}`,
        p.final_actor && `终审 ${p.final_actor}`,
        p.review_comment,
      ]
        .filter(Boolean)
        .join(" · ")}
    >
      <Tag
        color={
          p.changed_after_review
            ? "red"
            : p.review_status === "final_passed"
              ? "green"
              : p.can_finalize
                ? "blue"
                : "default"
        }
      >
        {p.changed_after_review ? "数据已变" : (states[p.review_status] ?? "未启用")}
      </Tag>
    </Tooltip>
  );
}

export function ReviewActions({
  rows,
  batch = false,
  confirmOnly = false,
  onDone,
}: {
  rows: Period[];
  batch?: boolean;
  confirmOnly?: boolean;
  onDone?: () => void;
}) {
  const [cmd, setCmd] = useState<{ key: string; id: string; items: Period[] }>();
  const [comment, setComment] = useState("");
  const [history, setHistory] = useState(false);
  const [busy, setBusy] = useState(false);
  const [api, holder] = message.useMessage();
  const refresh = useWfsRefresh();
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 300000 });
  const row = rows[0];
  const log = useQuery({
    queryKey: [...ROOT_KEY, "review-history", row?.store_id, row?.report_key],
    enabled: history && !!row,
    queryFn: async () =>
      (
        await backendRequest<Event[]>(
          path + "/history?" + new URLSearchParams({ store_id: row.store_id, report_key: row.report_key! }),
        )
      ).data,
    retry: false,
  });
  const menu = actions
    .filter((a) =>
      hasPermission(me.data?.permissions, "action:finance:wfs-fees:review" + (a.key.startsWith("first") ? "1" : "2") + (a.key.endsWith(":revert") ? "-revert" : "")),
    )
    .map((a) => ({
      ...a,
      label: batch && a.key.endsWith(":pass") ? "批量" + a.label : a.label,
      danger: a.key.endsWith(":reject"),
      onClick: () => {
        setComment("");
        setCmd({ key: a.key, id: requestId(), items: rows });
      },
    }));
  const blocked = cmd?.items.filter((p) => !allowed(p, cmd.key)) ?? [];
  const stage = row && ["first_passed", "final_passed"].includes(row.review_status) ? "终审" : "初审";
  const confirming = cmd?.key === confirmAction.key;
  if (
    confirmOnly &&
    !(row.confirmation_status === "pending" && hasPermission(me.data?.permissions, "action:finance:wfs-fees:period-confirm"))
  ) {
    const auto = row.confirmation_status === "auto_confirmed";
    const manual = row.confirmation_status === "manual_confirmed";
    return (
      <Tooltip title={tolerance}>
        <Tag color={auto ? "green" : manual ? "blue" : "default"}>
          {auto
            ? "自动确认"
            : manual
              ? "人工确认"
              : row.confirmation_status === "pending"
                ? "待确认"
                : row.status === "no_fees"
                  ? "无需确认"
                  : "数据待齐"}
        </Tag>
      </Tooltip>
    );
  }
  async function submit() {
    if (!cmd || busy || blocked.length) return;
    setBusy(true);
    const [stage, decision] = cmd.key.split(":");
    try {
      const results = (
        await backendRequest<Result[]>(path + "/review", {
          method: "POST",
          headers: { "Idempotency-Key": cmd.id },
          body: JSON.stringify({
            stage,
            decision,
            confirmed: true,
            comment,
            items: cmd.items.map((p) => ({
              store_id: p.store_id,
              report_key: p.report_key,
              version: p.review_version,
              snapshot: p.snapshot,
            })),
          }),
        })
      ).data;
      const failed = results.filter((r) => r.error);
      if (failed.length)
        Modal.warning({
          title: `成功 ${results.length - failed.length} 期，失败 ${failed.length} 期`,
          content: (
            <div style={{ maxHeight: 320, overflow: "auto" }}>
              {failed.map((r) => (
                <div key={JSON.stringify(r)}>
                  {r.store_id} · {r.report_key} · {reasons[r.error!] ?? r.error}
                </div>
              ))}
            </div>
          ),
        });
      else void api.success(`已处理 ${results.length} 个账期`);
      setCmd(undefined);
      onDone?.();
      void refresh();
    } catch (e) {
      void api.error(wfsErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Space size={2}>
      {holder}
      {confirmOnly && (
        <Tooltip title={tolerance}>
          <Button
            type="link"
            size="small"
            onClick={() => {
              setComment("");
              setCmd({ key: confirmAction.key, id: requestId(), items: rows });
            }}
          >
            确认差异
          </Button>
        </Tooltip>
      )}
      {!confirmOnly && menu.length > 0 && (
        <Dropdown menu={{ items: menu }} disabled={!rows.length} trigger={["click"]}>
          <Button type={batch ? "primary" : "link"} size={batch ? "middle" : "small"}>
            {batch ? `批量审核（${rows.length}）` : stage} <span aria-hidden="true">▾</span>
          </Button>
        </Dropdown>
      )}
      {!confirmOnly && !batch && row?.report_key && (
        <Button type="link" size="small" onClick={() => setHistory(true)}>
          记录
        </Button>
      )}
      <Modal title="账期审批记录" open={history} width={760} footer={null} onCancel={() => setHistory(false)}>
        {log.error ? (
          <Alert type="error" message={wfsErrorText(log.error)} />
        ) : (
          <Table<Event>
            size="small"
            rowKey="version"
            dataSource={log.data ?? []}
            loading={log.isPending}
            pagination={{ pageSize: 8 }}
            columns={[
              {
                title: "时间 / 操作人",
                render: (_, r) => (
                  <>
                    {new Date(r.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Taipei" })}
                    <br />
                    {r.actor === "system:wfs" ? "系统" : r.actor}
                  </>
                ),
              },
              {
                title: "动作",
                render: (_, r) =>
                  r.stage === "confirm" && r.decision === "auto"
                    ? "自动确认"
                    : ([confirmAction, ...actions].find((a) => a.key === r.stage + ":" + r.decision)?.label ??
                      "自动失效"),
              },
              { title: "状态", render: (_, r) => states[r.status] },
              { title: "差额", render: (_, r) => <FinMoney cur="USD" value={num(r.delta)} /> },
              { title: "备注", dataIndex: "comment" },
            ]}
          />
        )}
      </Modal>
      {cmd && (
        <Modal
          open
          title={
            [confirmAction, ...actions].find((a) => a.key === cmd.key)?.label + " · " + cmd.items.length + " 个账期"
          }
          width={690}
          confirmLoading={busy}
          okText="确认提交"
          onOk={() => void submit()}
          onCancel={() => setCmd(undefined)}
          closable={!busy}
          maskClosable={false}
          cancelButtonProps={{ disabled: busy }}
          okButtonProps={{
            danger: cmd.key.endsWith(":reject"),
            disabled: !!blocked.length || ((confirming || cmd.key.endsWith("reject")) && !comment.trim()),
          }}
        >
          {blocked.length > 0 && (
            <Alert
              type="warning"
              showIcon
              message={
                blocked.length === 1 && cmd.items.length === 1
                  ? blockReason(blocked[0], cmd.key)
                  : blocked.length + " 个账期暂不能执行该操作，请检查后重新选择"
              }
            />
          )}
          {confirming && (
            <Alert type="info" message="确认将保留原差额，不会修改金额或通过初审。" description={tolerance} />
          )}
          <Table<Period>
            size="small"
            rowKey={(p) => p.store_id + "|" + p.report_key}
            dataSource={cmd.items}
            pagination={{ pageSize: 6 }}
            columns={[
              { title: "店铺", render: (_, p: Period) => p.store_name || p.store_code },
              { title: "账单日", dataIndex: "report_date" },
              { title: "账单金额", render: (_, p) => <FinMoney cur="USD" value={num(p.bill_amount)} /> },
              { title: "差额", render: (_, p) => <FinMoney cur="USD" value={num(p.delta)} /> },
              { title: "生效金额", render: (_, p) => <FinMoney cur="USD" value={num(p.report_amount)} /> },
              { title: "分类差异", dataIndex: "differences" },
              { title: "已编辑", dataIndex: "edited_rows" },
              ...(blocked.length && cmd.items.length > 1
                ? [
                    {
                      title: "无法提交原因",
                      render: (_: unknown, p: Period) => (allowed(p, cmd.key) ? "—" : blockReason(p, cmd.key)),
                    },
                  ]
                : []),
            ]}
          />
          <Input.TextArea
            placeholder={
              confirming ? "差异确认原因（必填）" : cmd.key.endsWith("reject") ? "退回原因（必填）" : "审核备注（选填）"
            }
            maxLength={2000}
            disabled={busy || !!blocked.length}
            value={comment}
            onChange={(e) => {
              setComment(e.target.value);
              setCmd({ ...cmd, id: requestId() });
            }}
          />
        </Modal>
      )}
    </Space>
  );
}
