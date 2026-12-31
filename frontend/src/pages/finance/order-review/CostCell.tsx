/**
 * 成本格直接录入（PR-B，Rocky 2026-12-09 / 12-10）：采购价 / 头程 / 尾程格，鼠标移上去出现铅笔，点开小框（数字 + 取消 / 确定），
 * 「确定」才保存；一次只改这一行的这一项，按订单录（同一订单同一 MSKU 的行一起生效）。
 * - 待审 / 自动通过 / 退回可直接改；初审、终审通过的铅笔置灰「先退回再改」；不填原因；没有撤销按钮，改了又改直接改。
 * - 保存后格子先显示新值 + 小标记「录」，悬停看谁、什么时候、原来是多少；点「录」看这一行完整的修改历史
 *   （Rocky 2026-12-11：不只最后一次）；货本合计、利润等后台重算完再变。
 */
import { EditOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, InputNumber, Modal, Popover, Space, Table, Tag, Tooltip, Typography, message } from "antd";
import { useRef, useState, type ReactNode } from "react";
import { COST_FIELD_KEY, COST_FIELD_TEXT, ROOT_KEY, errorText, getLineCostHistory, getMissingReference, putLineCost, type ApiCostHistoryItem, type ApiLine, type CostField } from "./orderReviewApi";
import { cellEditState, cellPrefill, localTime, queuedText, requestKeyFor, type RequestKeySlot } from "./orderReviewView";

// 历史和提示统一显示两位；编辑和提交保留四位。
const amountText = (value: string | null | undefined) => (value == null ? "空" : Number(value).toFixed(2));

/** 「录」标记的悬停内容：谁、什么时候、这次改的哪一项、原来是多少 */
function entryTitle(line: ApiLine): ReactNode {
  const entry = line.cost_entry;
  if (!entry) return null;
  const changed = entry.field ? COST_FIELD_TEXT[entry.field] : null;
  const before = entry.before ?? {};
  const previous = (Object.keys(COST_FIELD_KEY) as CostField[])
    .filter((f) => !changed || f === entry.field)
    .map((f) => `${COST_FIELD_TEXT[f]} ${amountText(before[COST_FIELD_KEY[f]])}`)
    .join("，");
  return (
    <span className="fin-or__stack">
      <span>人工录入：{entry.actor_name || entry.actor_id} · {localTime(entry.created_at)}</span>
      {changed && <span>这次改的是{changed}</span>}
      {previous && <span>原来：{previous}</span>}
      {line.pending_entry && <span>还没重算完：货本合计、利润稍后更新</span>}
      <span>点「录」看完整修改历史</span>
    </span>
  );
}

const SCOPE_KIND_TEXT: Record<string, string> = { order: "按订单", shipping: "按发货单", outbound: "按出库单" };
const STATUS_TEXT: Record<string, string> = {
  pending_first: "生效 · 待初审", first_passed: "生效 · 初审通过", final_passed: "生效 · 终审通过", rejected: "生效 · 退回", revoked: "已失效",
};
const valuesText = (item: Pick<ApiCostHistoryItem, "purchase_cny" | "head_cny" | "last_leg_cny">) =>
  (Object.keys(COST_FIELD_KEY) as CostField[]).filter((f) => item[COST_FIELD_KEY[f]] != null).map((f) => `${COST_FIELD_TEXT[f]} ${amountText(item[COST_FIELD_KEY[f]])}`).join("，") || "—";

/** 一行的完整成本修改历史（新的在前）：每次修改一条，被替换 / 撤销的也在 */
function HistoryModal({ line, open, onClose }: { line: ApiLine; open: boolean; onClose: () => void }) {
  const history = useQuery({
    queryKey: [...ROOT_KEY, "cost-history", line.line_key],
    queryFn: () => getLineCostHistory(line.line_key),
    enabled: open,
    retry: false,
  });
  const columns = [
    { title: "时间", key: "at", width: 150, render: (_: unknown, r: ApiCostHistoryItem) => localTime(r.created_at) },
    { title: "修改人", key: "who", width: 100, render: (_: unknown, r: ApiCostHistoryItem) => r.actor_name || r.actor_id },
    { title: "范围", key: "scope", width: 90, render: (_: unknown, r: ApiCostHistoryItem) => SCOPE_KIND_TEXT[r.scope_kind] ?? r.scope_kind },
    { title: "改的项", key: "field", width: 80, render: (_: unknown, r: ApiCostHistoryItem) => (r.field ? COST_FIELD_TEXT[r.field] : "批量 / 导入") },
    { title: "改后", key: "after", render: (_: unknown, r: ApiCostHistoryItem) => valuesText(r) },
    { title: "改前", key: "before", render: (_: unknown, r: ApiCostHistoryItem) => (r.before && Object.keys(r.before).length ? valuesText({ purchase_cny: r.before.purchase_cny ?? null, head_cny: r.before.head_cny ?? null, last_leg_cny: r.before.last_leg_cny ?? null }) : "—") },
    { title: "状态", key: "status", width: 160, render: (_: unknown, r: ApiCostHistoryItem) => (
      r.status === "revoked"
        ? <Tooltip title={[r.revoke_reason, r.revoked_by_name || r.revoked_by, r.revoked_at ? localTime(r.revoked_at) : null].filter(Boolean).join(" · ")}><Typography.Text type="secondary">已失效{r.revoke_reason ? `（${r.revoke_reason}）` : ""}</Typography.Text></Tooltip>
        : STATUS_TEXT[r.status] ?? r.status
    ) },
  ];
  return (
    <Modal open={open} title={`成本修改历史 · 订单 ${line.platform_order_no}`} footer={null} width={860} onCancel={onClose} destroyOnHidden>
      {history.error && <Alert type="error" showIcon message={errorText(history.error)} />}
      <Table<ApiCostHistoryItem> size="small" rowKey="id" loading={history.isPending && open} pagination={false} columns={columns} dataSource={history.data ?? []} scroll={{ x: 760 }} />
    </Modal>
  );
}

export default function CostCell({ line, field, canEdit, value, onSaved }: { line: ApiLine; field: CostField; canEdit: boolean; value: ReactNode; onSaved: () => void }) {
  const [messageApi, holder] = message.useMessage();
  const [open, setOpen] = useState(false);
  const [input, setDraft] = useState<number | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const lastSubmit = useRef<RequestKeySlot["current"]>(null);
  const state = cellEditState(line, field, canEdit);
  const entry = line.cost_entry;
  // undefined 表示尚未编辑。即使用户清空输入，也不能被晚到的参考值覆盖。
  const missing = field !== "last_leg" && line.fulfillment_type === "wfs" && line.line_kind === "sale"
    && ["pending", "rejected"].includes(line.review_status)
    && line[field] == null && entry?.[COST_FIELD_KEY[field]] == null
    && line.cost_sources.length > 0 && line.cost_sources.every((s) =>
      s.kind === "missing" || (s.kind === "entry" && s.source_kind === "missing"));
  const reference = useQuery({
    queryKey: [...ROOT_KEY, "missing-reference", line.id, line.version, entry?.id],
    queryFn: () => getMissingReference(line.id),
    enabled: open && missing && !!state && !state.reason,
    staleTime: 60_000, retry: false, refetchOnWindowFocus: false,
  });
  const unit = missing ? reference.data?.[field] : null;
  const draft = input === undefined ? (unit ? Number(unit.amount) : null) : input;
  // 「录」只标在这条录入真正录了值的那几格
  const marked = !!entry && entry[COST_FIELD_KEY[field]] != null;
  // 只有旧的发货单 / 出库单范围录入（PR-B 之前录的）：在采购价格上标一个灰色「录」，同样能点开历史
  const legacy = !entry && (line.cost_entry_ids?.length ?? 0) > 0 && field === "purchase";
  const label = `改${COST_FIELD_TEXT[field]}`;

  const save = async () => {
    if (draft == null) return;
    const valueText = draft.toFixed(4);
    const expected = entry?.id ?? null;
    setBusy(true);
    try {
      // 内容没变（同一格、同一个值、同一个前提）沿用上次的请求编号：网络超时后再点不会重复录
      const key = requestKeyFor(lastSubmit, JSON.stringify([line.line_key, field, valueText, expected]));
      const result = await putLineCost(line.line_key, field, valueText, expected, key);
      lastSubmit.current = null;
      setOpen(false);
      void messageApi.success(`已保存${COST_FIELD_TEXT[field]}${result.queued_until_resume ? "，自动重算恢复后再算" : queuedText(result.queued_periods, false)}`);
      onSaved();
    } catch (error) {
      void messageApi.error(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  const pencil = state && (state.reason ? (
    <Tooltip title={state.reason}><Button size="small" type="text" aria-label={label} icon={<EditOutlined aria-hidden="true" />} disabled className="fin-or__pencil" /></Tooltip>
  ) : (
    <Popover
      trigger="click" open={open} destroyOnHidden
      onOpenChange={(next) => { setOpen(next); if (next) setDraft(missing ? undefined : cellPrefill(line, field)); }}
      title={`${label}（¥ / 件，按订单录）`}
      content={(
        <Space direction="vertical" size={8}>
          {missing && (
            <Typography.Text type="secondary" className="fin-or__cell-hint">
              {reference.isFetching ? "查询参考单价中，可直接输入" :
                reference.isError || reference.data?.source === "unavailable" ? "参考查询暂不可用，请手动输入" :
                unit ? `${reference.data?.basis} · 参考 ¥${amountText(unit.amount)}/件，请核实后保存` :
                "无可用参考单价，请手动输入"}
            </Typography.Text>
          )}
          {line.fixed_value_suggestion?.amounts[field] && (
            <Typography.Text type="secondary" className="fin-or__cell-hint">
              {line.fixed_value_suggestion.amounts[field]?.reason ?? "已填入近三月平均单价，请核实后保存"}
            </Typography.Text>
          )}
          <InputNumber aria-label={COST_FIELD_TEXT[field]} min={0} precision={4} value={draft} onChange={(v) => setDraft(v == null ? null : Number(v))} autoFocus />
          <Typography.Text type="secondary" className="fin-or__cell-hint">同一订单同一 MSKU 的行一起生效；只改这一项</Typography.Text>
          <Space>
            <Button size="small" onClick={() => setOpen(false)}>取消</Button>
            <Button size="small" type="primary" loading={busy} disabled={draft == null} onClick={() => void save()}>确定</Button>
          </Space>
        </Space>
      )}
    >
      <Button size="small" type="text" aria-label={label} icon={<EditOutlined aria-hidden="true" />} className="fin-or__pencil" onClick={(e) => e.stopPropagation()} />
    </Popover>
  ));

  return (
    <span className="fin-or__cost-cell">
      {holder}
      {value}
      {(marked || legacy) && (
        <Tooltip title={legacy ? "按发货单 / 出库单录过成本（旧录入），点开看修改历史" : entryTitle(line)}>
          <Tag color={legacy ? "default" : line.pending_entry ? "processing" : "purple"} bordered={false} className="fin-or__entry-tag" role="button" tabIndex={0} aria-label="成本修改历史"
            onClick={(e) => { e.stopPropagation(); setHistoryOpen(true); }} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") setHistoryOpen(true); }}>录</Tag>
        </Tooltip>
      )}
      {(marked || legacy) && <HistoryModal line={line} open={historyOpen} onClose={() => setHistoryOpen(false)} />}
      {pencil}
    </span>
  );
}
