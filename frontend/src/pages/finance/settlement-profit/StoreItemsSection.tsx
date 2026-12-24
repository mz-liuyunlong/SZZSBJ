/**
 * 结算利润 SP-2：店铺级审核区 + 待指定处理 + 调整记录（方案 SP-2 v2 §1、§2）。
 * - 审核区：要人审的店铺级项目（评价加速器、返还、ITS调拨费、无订单号多渠道配送费）批量初审 / 终审 / 退回 / 撤销；不审的显示「不审」。
 * - 待指定：分不出的仓储费 / ITS调拨费 / 评价加速器「指定商品」；缺售价的评价加速器「改按销售额分」。调整立刻重算，调整记录再走初审 / 终审。
 * - 没有对应动作权限的按钮不显示；所有金额后端给，前端只显示。
 */
import { AutoComplete, Alert, Button, Drawer, Input, Modal, Segmented, Space, Table, Tag, Typography, message } from "antd";
import { useMemo, useState } from "react";
import { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import { spErrorText, useSpRefresh } from "./settlementProfitApi";
import {
  ASSIGN_TEXT, BATCH_CONFIRM_THRESHOLD, KIND_TEXT, REASON_TEXT, REVIEW_TEXT, canAssign, canSalesWeight, createAdjustment, reviewRows, revertStage, revokeAdjustment, staleCount, useAdjustments, useStoreItems,
  type ApiAdjustment, type ApiStoreItem, type Decision, type ReviewTarget, type Stage,
} from "./reviewApi";

type View = "review" | "pending" | "all";
interface Props {
  month: string;
  storeParam?: string;
  canReview1: boolean;
  canReview2: boolean;
  canAdjust: boolean;
  /** 指定商品弹窗的候选：本页结算利润表里出现过的 ItemID（按店铺） */
  itemOptions: Record<string, string[]>;
}
type Pending = { kind: "assign" | "sales"; row: ApiStoreItem } | null;

const num = (value: string) => Number(value);

function StoreItemsSection({ month, storeParam, canReview1, canReview2, canAdjust, itemOptions }: Props) {
  const [view, setView] = useState<View>("review");
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [rejecting, setRejecting] = useState<{ target: ReviewTarget; ids: string[]; stage: Stage } | null>(null);
  const [comment, setComment] = useState("");
  /** ≥ 20 行的批量通过：先弹窗写明行数，确认后才提交（方案用例 5，与订单审核页一致） */
  const [confirming, setConfirming] = useState<{ ids: string[]; stage: Stage } | null>(null);
  const [pending, setPending] = useState<Pending>(null);
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [drawer, setDrawer] = useState(false);
  const [revoking, setRevoking] = useState<ApiAdjustment | null>(null);
  const [messageApi, holder] = message.useMessage();
  const refresh = useSpRefresh();
  const filter = view === "review" ? { review_status: "pending,first_passed,rejected" } : view === "pending" ? { assign_status: "pending" } : {};
  const items = useStoreItems({ bill_month: month, store_id: storeParam, ...filter });
  const adjustments = useAdjustments({ bill_month: month, store_id: storeParam }, drawer);
  const rows = useMemo(() => (items.data?.items ?? []).filter((r) => view !== "review" || r.needs_review), [items.data, view]);
  const canReview = canReview1 || canReview2;

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try {
      await fn();
      void messageApi.success(ok);
      setSelected([]);
      void refresh();
      return true;
    } catch (error) {
      void messageApi.error(spErrorText(error));
      return false;
    } finally {
      setBusy(false);
    }
  };
  /** 批量审核：每行单独成败，每行带列表里看到的版本；有没过的行，把第一条原因提示出来 */
  const review = async (target: ReviewTarget, ids: string[], stage: Stage, decision: Decision, text?: string, confirmed = false) => {
    setBusy(true);
    try {
      const versions = new Map<string, number>(
        target === "store-items" ? (items.data?.items ?? []).map((r) => [r.id, r.version]) : (adjustments.data ?? []).map((r) => [r.id, r.version]),
      );
      const result = await reviewRows(target, ids.map((id) => ({ id, expected_version: versions.get(id) ?? 1 })), stage, decision, text, confirmed);
      const stale = staleCount(result);
      const failed = result.items.find((i) => !i.ok);
      // 数据已变化的行：提示刷新，列表重新拉取（下面 refresh），不自动重试
      if (stale) void messageApi.warning(`${stale} 行数据已变化，请刷新后再审`);
      else if (failed) void messageApi.warning(`${result.succeeded} 行成功，${result.failed} 行没过：${failed.message ?? failed.error_code ?? ""}`);
      else void messageApi.success(decision === "reject" ? "已退回" : decision === "revert" ? "已撤销" : "已通过");
      setSelected([]);
      void refresh();
      return result.succeeded > 0;
    } catch (error) {
      void messageApi.error(spErrorText(error));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const columns = [
    { title: "店铺", width: 110, render: (_: unknown, r: ApiStoreItem) => r.store_name ?? r.store_id },
    { title: "期", dataIndex: "period_key", width: 110 },
    { title: "种类", width: 170, render: (_: unknown, r: ApiStoreItem) => (r.source_kind === "unassigned_bill" && r.transaction_type ? `${KIND_TEXT.unassigned_bill} · ${KIND_TEXT[r.transaction_type] ?? r.transaction_type}` : KIND_TEXT[r.source_kind] ?? r.source_kind) },
    { title: "金额", width: 110, align: "right" as const, render: (_: unknown, r: ApiStoreItem) => <FinMoney value={num(r.amount_usd)} cur="USD" /> },
    { title: "指定", width: 100, render: (_: unknown, r: ApiStoreItem) => (r.assign_status === "pending" ? <Tag color="orange" bordered={false}>待指定</Tag> : ASSIGN_TEXT[r.assign_status] ?? r.assign_status) },
    { title: "审核", width: 110, render: (_: unknown, r: ApiStoreItem) => (
      <span>{REVIEW_TEXT[r.review_status] ?? r.review_status}{r.reasons.includes("changed_after_review") ? <Tag color="gold" bordered={false} className="fin-sp__tag">审核后数据有变</Tag> : null}</span>
    ) },
    { title: "说明", render: (_: unknown, r: ApiStoreItem) => [...r.reasons.filter((x) => x !== "changed_after_review").map((x) => REASON_TEXT[x] ?? x), ...r.notes].join("；") || "—" },
    ...(canAdjust ? [{ title: "处理", width: 200, render: (_: unknown, r: ApiStoreItem) => (
      <Space size={4}>
        {canAssign(r) && <Button size="small" onClick={() => { setPending({ kind: "assign", row: r }); setTarget(""); setReason(""); }}>指定商品</Button>}
        {canSalesWeight(r) && <Button size="small" onClick={() => { setPending({ kind: "sales", row: r }); setReason(""); }}>改按销售额分</Button>}
        {r.active_adjustment_id && <Typography.Text type="secondary">已有调整</Typography.Text>}
      </Space>
    ) }] : []),
  ];

  const selectedRows = rows.filter((r) => selected.includes(r.id));
  const pass = (stage: Stage) => {
    if (selected.length >= BATCH_CONFIRM_THRESHOLD) setConfirming({ ids: selected, stage });
    else void review("store-items", selected, stage, "pass");
  };
  const reviewBar = canReview && view === "review" && (
    <Space wrap>
      {canReview1 && <Button disabled={!selected.length || busy} onClick={() => pass("first")}>初审通过</Button>}
      {canReview2 && <Button disabled={!selected.length || busy} onClick={() => pass("final")}>终审通过</Button>}
      <Button disabled={!selected.length || busy} onClick={() => { setRejecting({ target: "store-items", ids: selected, stage: selectedRows.every((r) => r.review_status === "first_passed") && canReview2 ? "final" : "first" }); setComment(""); }}>退回</Button>
      <Button disabled={selectedRows.length !== 1 || busy} onClick={() => void review("store-items", selected, revertStage(selectedRows[0]?.review_status ?? ""), "revert")}>撤销</Button>
      {selected.length > 0 && <Typography.Text type="secondary">已选 {selected.length} 行</Typography.Text>}
    </Space>
  );

  const submitAdjustment = async () => {
    if (!pending) return;
    const row = pending.row;
    const ok = await run(
      () => createAdjustment(pending.kind === "assign"
        ? { store_item_id: row.id, kind: "assign_item", target_item_id: target.trim(), reason: reason.trim(), expected_version: row.version }
        : { store_item_id: row.id, kind: "note", action: "sales_weight", note: "改按销售额分", reason: reason.trim(), expected_version: row.version }),
      pending.kind === "assign" ? "已指定商品，已重算" : "已改按销售额分，已重算",
    );
    if (ok) setPending(null);
  };

  return (
    <div className="fin-sp__store-items">
      {holder}
      <Space className="fin-sp__section" wrap>
        <Typography.Title level={5} style={{ margin: 0 }}>店铺级费用：审核与待指定</Typography.Title>
        <Segmented<View> value={view} onChange={(v) => { setView(v); setSelected([]); }} options={[{ value: "review", label: "要审核的" }, { value: "pending", label: "待指定" }, { value: "all", label: "全部" }]} />
        <Button onClick={() => setDrawer(true)}>调整记录</Button>
      </Space>
      {reviewBar}
      {items.error ? <Alert type="error" showIcon message={spErrorText(items.error)} /> : (
        <Table<ApiStoreItem> size="small" bordered pagination={false} rowKey="id" dataSource={rows} columns={columns} loading={items.isPending} scroll={{ x: 1000 }}
          rowSelection={canReview && view === "review" ? { selectedRowKeys: selected, onChange: (keys) => setSelected(keys.map(String)) } : undefined}
          locale={{ emptyText: view === "pending" ? "没有待指定" : "这个月没有要审的店铺级费用" }} />
      )}
      <Modal open={!!rejecting} title="退回" okText="确认退回" cancelText="取消" confirmLoading={busy} okButtonProps={{ disabled: !comment.trim() }}
        onCancel={() => setRejecting(null)} onOk={async () => { if (rejecting && (await review(rejecting.target, rejecting.ids, rejecting.stage, "reject", comment.trim(), true))) setRejecting(null); }} destroyOnHidden>
        {rejecting && rejecting.ids.length >= BATCH_CONFIRM_THRESHOLD && <Alert type="warning" showIcon className="fin-sp__section" message={`一次退回 ${rejecting.ids.length} 行（≥ ${BATCH_CONFIRM_THRESHOLD} 行），确认后提交`} />}
        <Input.TextArea aria-label="退回原因" placeholder="退回原因（必填）" value={comment} onChange={(e) => setComment(e.target.value)} rows={3} />
      </Modal>
      <Modal open={!!confirming} title="批量审核确认" okText="确认提交" cancelText="取消" confirmLoading={busy}
        onCancel={() => setConfirming(null)} onOk={async () => { if (confirming && (await review("store-items", confirming.ids, confirming.stage, "pass", undefined, true))) setConfirming(null); }} destroyOnHidden>
        {confirming && <Alert type="warning" showIcon message={`一次${confirming.stage === "first" ? "初审" : "终审"}通过 ${confirming.ids.length} 行（≥ ${BATCH_CONFIRM_THRESHOLD} 行），确认后提交`} />}
      </Modal>
      <Modal open={!!pending} title={pending?.kind === "assign" ? "指定商品" : "改按销售额分"} okText="确定并重算" cancelText="取消" confirmLoading={busy}
        okButtonProps={{ disabled: !reason.trim() || (pending?.kind === "assign" && !target.trim()) }} onCancel={() => setPending(null)} onOk={() => void submitAdjustment()} destroyOnHidden>
        <Space direction="vertical" style={{ width: "100%" }}>
          {pending && <Typography.Text>{`${pending.row.period_key ?? ""} · ${KIND_TEXT[pending.row.transaction_type ?? ""] ?? ""} · $${pending.row.amount_usd}`}</Typography.Text>}
          {pending?.kind === "assign" ? (
            <AutoComplete aria-label="指定的 ItemID" placeholder="本店本月已有的 ItemID" value={target} onChange={setTarget} style={{ width: "100%" }}
              options={(itemOptions[pending.row.store_id] ?? []).map((value) => ({ value }))} filterOption={(input, option) => String(option?.value ?? "").includes(input.trim())} />
          ) : (
            <Typography.Text type="secondary">这笔评价加速器查不到售价，确认后按报名商品当月销售额分摊。</Typography.Text>
          )}
          <Input.TextArea aria-label="调整原因" placeholder="原因（必填）" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} />
          <Typography.Text type="secondary">确定后立刻重算这家店这个月；调整记录还要初审、终审。</Typography.Text>
        </Space>
      </Modal>
      <AdjustmentsDrawer open={drawer} onClose={() => setDrawer(false)} rows={adjustments.data ?? []} loading={adjustments.isPending} error={adjustments.error}
        canReview1={canReview1} canReview2={canReview2} canAdjust={canAdjust} busy={busy}
        onReview={(ids, stage, decision) => {
          if (decision === "reject") { setRejecting({ target: "adjustments", ids, stage }); setComment(""); return; }
          void review("adjustments", ids, stage, decision);
        }}
        onRevoke={(row) => { setRevoking(row); setReason(""); }} />
      <Modal open={!!revoking} title="撤销调整" okText="确认撤销并重算" cancelText="取消" confirmLoading={busy} okButtonProps={{ disabled: !reason.trim() }}
        onCancel={() => setRevoking(null)} onOk={async () => { if (revoking && (await run(() => revokeAdjustment(revoking.id, reason.trim(), revoking.version), "已撤销，已重算"))) setRevoking(null); }} destroyOnHidden>
        <Input.TextArea aria-label="撤销原因" placeholder="撤销原因（必填）" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} />
      </Modal>
    </div>
  );
}

function AdjustmentsDrawer({ open, onClose, rows, loading, error, canReview1, canReview2, canAdjust, busy, onReview, onRevoke }: {
  open: boolean; onClose: () => void; rows: ApiAdjustment[]; loading: boolean; error: unknown; canReview1: boolean; canReview2: boolean; canAdjust: boolean; busy: boolean;
  onReview: (ids: string[], stage: Stage, decision: Decision) => void; onRevoke: (row: ApiAdjustment) => void;
}) {
  const what = (r: ApiAdjustment) => (r.kind === "assign_item" ? `指定商品 ${r.target_item_id ?? ""}` : r.action === "sales_weight" ? "改按销售额分" : `备注：${r.note ?? ""}`);
  return (
    <Drawer open={open} onClose={onClose} width={860} title="调整记录">
      {error ? <Alert type="error" showIcon message={spErrorText(error)} /> : (
        <Table<ApiAdjustment> size="small" bordered pagination={false} rowKey="id" dataSource={rows} loading={loading} locale={{ emptyText: "这个月没有调整" }}
          columns={[
            { title: "调整", render: (_, r) => what(r) },
            { title: "期", dataIndex: "period_key", width: 110 },
            { title: "原因", dataIndex: "reason" },
            { title: "状态", width: 110, render: (_, r) => (r.status === "revoked" ? <Tag bordered={false}>{r.review_status === "rejected" ? "已驳回" : "已撤销"}</Tag> : REVIEW_TEXT[r.review_status] ?? r.review_status) },
            { title: "操作", width: 230, render: (_, r) => r.status === "active" && (
              <Space size={4} wrap>
                {canReview1 && r.review_status === "pending_first" && <Button size="small" disabled={busy} onClick={() => onReview([r.id], "first", "pass")}>初审通过</Button>}
                {canReview2 && r.review_status === "first_passed" && <Button size="small" disabled={busy} onClick={() => onReview([r.id], "final", "pass")}>终审通过</Button>}
                {((canReview1 && r.review_status === "pending_first") || (canReview2 && r.review_status !== "pending_first")) && (
                  <Button size="small" danger disabled={busy} onClick={() => onReview([r.id], r.review_status === "pending_first" ? "first" : "final", "reject")}>驳回</Button>
                )}
                {canAdjust && <Button size="small" disabled={busy} onClick={() => onRevoke(r)}>撤销</Button>}
              </Space>
            ) },
          ]} />
      )}
    </Drawer>
  );
}

export default StoreItemsSection;
