/**
 * 成本格直接录入（PR-B，Rocky 2026-12-09 / 12-10）：采购价 / 头程 / 尾程格，鼠标移上去出现铅笔，点开小框（数字 + 取消 / 确定），
 * 「确定」才保存；一次只改这一行的这一项，按订单录（同一订单同一 MSKU 的行一起生效）。
 * - 待审 / 自动通过 / 退回可直接改；初审、终审通过的铅笔置灰「先退回再改」；不填原因；没有撤销按钮，改了又改直接改。
 * - 保存后格子先显示新值 + 小标记「录」，悬停看谁、什么时候、原来是多少；货本合计、利润等后台重算完再变。
 */
import { EditOutlined } from "@ant-design/icons";
import { Button, InputNumber, Popover, Space, Tag, Tooltip, Typography, message } from "antd";
import { useRef, useState, type ReactNode } from "react";
import { COST_FIELD_KEY, COST_FIELD_TEXT, errorText, putLineCost, type ApiLine, type CostField } from "./orderReviewApi";
import { cellEditState, cellPrefill, localTime, queuedText, requestKeyFor, type RequestKeySlot } from "./orderReviewView";

// 和录入、格子同样四位小数（审核AI P3-2：两位会把 4.7025 显示成 4.70）
const amountText = (value: string | null | undefined) => (value == null ? "空" : Number(value).toFixed(4));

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
    </span>
  );
}

export default function CostCell({ line, field, canEdit, value, onSaved }: { line: ApiLine; field: CostField; canEdit: boolean; value: ReactNode; onSaved: () => void }) {
  const [messageApi, holder] = message.useMessage();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const lastSubmit = useRef<RequestKeySlot["current"]>(null);
  const state = cellEditState(line, field, canEdit);
  const entry = line.cost_entry;
  // 「录」只标在这条录入真正录了值的那几格
  const marked = !!entry && entry[COST_FIELD_KEY[field]] != null;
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
      onOpenChange={(next) => { setOpen(next); if (next) setDraft(cellPrefill(line, field)); }}
      title={`${label}（¥ / 件，按订单录）`}
      content={(
        <Space direction="vertical" size={8}>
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
      {marked && <Tooltip title={entryTitle(line)}><Tag color={line.pending_entry ? "processing" : "purple"} bordered={false} className="fin-or__entry-tag">录</Tag></Tooltip>}
      {pencil}
    </span>
  );
}
