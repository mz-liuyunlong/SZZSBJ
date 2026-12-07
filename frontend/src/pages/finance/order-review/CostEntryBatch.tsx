/**
 * 订单审核第三批（Rocky 2026-12-06）：批量录成本、导入录成本。
 * - 批量：勾选的行必须是同一本地 SKU；一组采购价 / 头程 / 尾程录到每个范围（店铺 × MSKU × 单据）；
 * - 导入：下载模板 → 上传 → 先预览（后端只校验不写）→ 确认提交；每行各管各的 MSKU；
 * - 两者一律按「修正」处理，原因必填（Rocky 定）；录入后进待审，不自动通过。
 */
import { DownloadOutlined, UploadOutlined } from "@ant-design/icons";
import { Alert, Button, Drawer, Form, Input, InputNumber, Modal, Space, Table, Tag, Typography, Upload, message } from "antd";
import { useMemo, useRef, useState } from "react";
import { downloadImportTemplate, readImportFile } from "./costEntryImport";
import { COST_ENTRY_BATCH_MAX, errorText, postCostEntries, type ApiCostEntryBatchItemResult, type ApiLine, type CostEntryBatchItem } from "./orderReviewApi";
import { batchScopesOf, parseImportRows, scopeRefOf, scopesOf, type ImportRow } from "./orderReviewView";

const okText = (r: ApiCostEntryBatchItemResult) => (r.replayed ? "已录（重试）" : `影响 ${r.affected_lines} 行`);

function resultSummary(items: ApiCostEntryBatchItemResult[], periods: number): string {
  const ok = items.filter((i) => i.ok).length;
  const firstError = items.find((i) => !i.ok)?.message;
  return `录入 ${ok} 条，失败 ${items.length - ok} 条${firstError ? `（${firstError}）` : ""}，重算 ${periods} 期；请同时去领星把发货单的值改掉`;
}

/** 批量录成本：勾选的行 → 范围清单 → 一组价格 + 原因 */
export function BatchCostModal({ rows, open, onClose, onDone }: { rows: ApiLine[]; open: boolean; onClose: () => void; onDone: () => void }) {
  const [form] = Form.useForm();
  const [messageApi, holder] = message.useMessage();
  const [busy, setBusy] = useState(false);
  const plan = useMemo(() => batchScopesOf(rows, scopesOf), [rows]);
  const seller = "scopes" in plan && plan.scopes.some((s) => s.seller);
  // 请求编号：要提交的内容（范围、价格、原因）和上次一样就沿用上次的编号，网络超时后再点「录入」
  // 后端能认出是重试；内容变了才换新编号；录成功后清掉（#399 复审第 2 项）
  const lastSubmit = useRef<{ content: string; key: string } | null>(null);

  const submit = async () => {
    if (!("scopes" in plan)) return;
    const values = await form.validateFields();
    const items: CostEntryBatchItem[] = plan.scopes.map((s) => ({
      store_id: s.store_id,
      scope: { msku: s.msku, shipping_list_code: s.shipping_list_code ?? null, outbound_order_no: s.outbound_order_no ?? null, platform_order_no: s.platform_order_no ?? null },
      purchase_cny: values.purchase_cny == null ? null : String(values.purchase_cny),
      head_cny: values.head_cny == null ? null : String(values.head_cny),
      last_leg_cny: s.seller && values.last_leg_cny != null ? String(values.last_leg_cny) : null,
    }));
    setBusy(true);
    try {
      const content = JSON.stringify([items, values.reason.trim()]);
      const previous = lastSubmit.current;
      const key = previous && previous.content === content ? previous.key : crypto.randomUUID();
      lastSubmit.current = { content, key };
      const result = await postCostEntries(items, values.reason.trim(), false, key);
      lastSubmit.current = null;
      void messageApi.success(resultSummary(result.items, result.recalculated_periods));
      onDone();
      onClose();
    } catch (e) {
      void messageApi.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} title={`批量录成本 · ${rows.length} 行`} okText="录入" confirmLoading={busy} okButtonProps={{ disabled: !("scopes" in plan) }} onOk={() => void submit()} onCancel={onClose} destroyOnHidden>
      {holder}
      {"error" in plan ? <Alert type="warning" showIcon message={plan.error} /> : (
        <>
          <Typography.Paragraph>
            本地 SKU <Typography.Text strong>{plan.sku}</Typography.Text>，共 {plan.scopes.length} 个范围（店铺 × MSKU × 单据），同一组价格录到每个范围，覆盖范围内所有订单行（含跨期）。批量一律整组录（采购价、头程都要填，自发货再填尾程）；只想改其中一项，用行上的「录成本」。
            {plan.skipped ? ` 另有 ${plan.skipped} 行没有可录范围，跳过。` : ""}
          </Typography.Paragraph>
          <Typography.Paragraph type="secondary" className="fin-or__stack">{plan.scopes.map((s) => <span key={`${s.store_id}|${s.msku}|${s.label}`}>{s.label}{s.rows > 1 ? ` × ${s.rows} 行` : ""}</span>)}</Typography.Paragraph>
          <Form form={form} layout="vertical" initialValues={{ reason: "" }}>
            <Form.Item name="purchase_cny" label="采购价（¥ / 件）" rules={[{ required: true, message: "必填" }]}><InputNumber min={0} precision={2} style={{ width: "100%" }} /></Form.Item>
            <Form.Item name="head_cny" label="头程（¥ / 件，= 出库头程 + 头程费用 + 税）" rules={[{ required: true, message: "必填" }]}><InputNumber min={0} precision={2} style={{ width: "100%" }} /></Form.Item>
            {seller && <Form.Item name="last_leg_cny" label="尾程（¥ / 件；只录到自发货订单的范围）" rules={[{ required: true, message: "必填" }]}><InputNumber min={0} precision={2} style={{ width: "100%" }} /></Form.Item>}
            <Form.Item name="reason" label="修正原因（必填；批量 / 导入一律按修正处理，系统不回写领星）" rules={[{ required: true, whitespace: true, message: "必填" }]}><Input.TextArea rows={2} maxLength={2000} /></Form.Item>
          </Form>
        </>
      )}
    </Modal>
  );
}

type PreviewRow = ImportRow & { check?: ApiCostEntryBatchItemResult };

/** 导入录成本：模板 → 上传 → 预览（dry_run）→ 提交 */
export function ImportCostDrawer({ open, storeIdOf, onClose, onDone }: { open: boolean; storeIdOf: (nameOrId: string) => string | null; onClose: () => void; onDone: () => void }) {
  const [messageApi, holder] = message.useMessage();
  const [rows, setRows] = useState<PreviewRow[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [checked, setChecked] = useState(false);
  const [key, setKey] = useState(() => crypto.randomUUID());
  const ready = rows.filter((r) => r.item && (!r.check || r.check.ok));
  const fileErrors = rows.filter((r) => r.error).length;

  const reset = () => { setRows([]); setReason(""); setChecked(false); setKey(crypto.randomUUID()); };
  const load = async (file: File) => {
    try {
      const parsed = parseImportRows(await readImportFile(file), storeIdOf);
      if (!parsed.length) { void messageApi.warning("表格里没有数据行"); return false; }
      if (parsed.length > COST_ENTRY_BATCH_MAX) { void messageApi.warning(`一次最多 ${COST_ENTRY_BATCH_MAX} 行，表格里有 ${parsed.length} 行，请分开导`); return false; }
      setRows(parsed);
      setChecked(false);
      setKey(crypto.randomUUID());
    } catch (e) {
      void messageApi.error(`读不了这个文件：${e instanceof Error ? e.message : String(e)}`);
    }
    return false;
  };
  /** 结果对回行：后端返回的范围要和这一行的单号一致，不一致当失败（#397 审核 P2-1） */
  const matched = (r: PreviewRow, check: ApiCostEntryBatchItemResult | undefined): ApiCostEntryBatchItemResult | undefined => {
    if (!check || !check.ok || !check.scope_ref || !r.item || check.scope_ref === scopeRefOf(r.item.scope)) return check;
    return { ...check, ok: false, replayed: false, error_code: "SCOPE_MISMATCH", message: "返回的范围和这一行对不上，请换个文件重新上传" };
  };
  /** 预览 / 提交：只送表格本身没错的行；后端按行返回能不能录、影响几行 */
  const send = async (dryRun: boolean) => {
    // 预览送表格本身没错的全部行；正式提交只送预览标绿的行，两边用同一条件对回结果
    const pick = (r: PreviewRow) => !!r.item && (dryRun || !r.check || r.check.ok);
    const candidates = rows.filter(pick);
    if (!candidates.length) { void messageApi.warning("没有可提交的行"); return; }
    if (!reason.trim()) { void messageApi.warning("请先填修正原因（写到每一行）"); return; }
    setBusy(true);
    try {
      const result = await postCostEntries(candidates.map((r) => r.item as CostEntryBatchItem), reason.trim(), dryRun, dryRun ? crypto.randomUUID() : key);
      const byIndex = new Map(result.items.map((i) => [i.index, i]));
      let cursor = 0;
      setRows(rows.map((r) => (pick(r) ? { ...r, check: matched(r, byIndex.get(cursor++)) } : r)));
      if (dryRun) {
        setChecked(true);
        void messageApi.info(`预览：${result.succeeded} 行可以录，${result.failed} 行有问题`);
      } else {
        void messageApi.success(resultSummary(result.items, result.recalculated_periods));
        onDone();
        if (result.failed === 0) { reset(); onClose(); }
        else void messageApi.warning("失败的行请在表格里改好后重新上传、再预览提交");
        // 后端已经回了结果：下次再提交就是新的一批，换请求编号，不会把结果对到上一批去（#397 审核 P2-1）；
        // 没收到结果（网络断了）时留着编号，重试能原样拿回上一次的结果。
        // 有失败行时「确认录入」先关掉，必须重新预览（已录的行会标已存在），免得把绿行再发一遍（审核第二轮 P3-1）
        setKey(crypto.randomUUID());
        setChecked(false);
      }
    } catch (e) {
      void messageApi.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const columns = [
    { title: "行", dataIndex: "row", width: 56 },
    { title: "店铺", dataIndex: "store", width: 120 },
    { title: "MSKU", dataIndex: "msku", width: 130 },
    { title: "单号", dataIndex: "ref", width: 170 },
    { title: "采购价", dataIndex: "purchase", width: 80, align: "right" as const },
    { title: "头程", dataIndex: "head", width: 80, align: "right" as const },
    { title: "尾程", dataIndex: "lastLeg", width: 80, align: "right" as const },
    { title: "原因", dataIndex: "reason", ellipsis: true },
    { title: "校验", key: "status", width: 220, render: (_: unknown, r: PreviewRow) => (
      r.error ? <Tag color="red" bordered={false}>{r.error}</Tag>
        : r.check ? (r.check.ok ? <Tag color="green" bordered={false}>{okText(r.check)}</Tag> : <Tag color="red" bordered={false}>{r.check.message ?? r.check.error_code}</Tag>)
          : <Tag bordered={false}>待预览</Tag>
    ) },
  ];

  return (
    <Drawer open={open} title="导入录成本" width={960} onClose={() => { reset(); onClose(); }} destroyOnHidden
      footer={<Space>
        <Button onClick={() => { reset(); onClose(); }}>关闭</Button>
        <Button loading={busy} disabled={!rows.length} onClick={() => void send(true)}>预览（只校验不写）</Button>
        <Button type="primary" loading={busy} disabled={!checked || !ready.length} onClick={() => void send(false)}>确认录入{checked ? `（${ready.length} 行）` : ""}</Button>
      </Space>}>
      {holder}
      <Space direction="vertical" size={12} style={{ width: "100%" }}>
        <Alert type="info" showIcon message="一行一条：店铺（店铺名或店铺编号）、MSKU、发货单号 / 出库单号 / 平台订单号三选一、采购价 / 头程 / 尾程至少一项（¥ / 件）、原因（可留空，用下面整批的原因）。先预览，预览里标绿的行才会录入；一律按修正处理，录入后进待审。" />
        <Space wrap>
          <Button icon={<DownloadOutlined aria-hidden="true" />} onClick={downloadImportTemplate}>下载模板</Button>
          <Upload accept=".xlsx,.xls,.csv" showUploadList={false} beforeUpload={(file) => load(file)}>
            <Button icon={<UploadOutlined aria-hidden="true" />}>选择文件</Button>
          </Upload>
          {rows.length > 0 && <Typography.Text type="secondary">{rows.length} 行{fileErrors ? `，其中 ${fileErrors} 行表格本身有错，不会提交` : ""}</Typography.Text>}
        </Space>
        <Input.TextArea aria-label="修正原因" rows={2} maxLength={2000} placeholder="修正原因（必填，写到每一行；某行自己填了原因就用它自己的）" value={reason} onChange={(e) => { setReason(e.target.value); setChecked(false); setKey(crypto.randomUUID()); }} />
        {rows.length > 0 && <Table<PreviewRow> size="small" rowKey="row" pagination={{ pageSize: 50, showSizeChanger: false }} columns={columns} dataSource={rows} scroll={{ x: 1000 }} />}
      </Space>
    </Drawer>
  );
}
