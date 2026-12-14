/**
 * 订单审核第三批（Rocky 2026-12-06）：批量录成本、导入录成本。
 * - 批量：勾选的行按本地 SKU 分组，每组填自己的采购价 / 头程 / 尾程；PR-B 起每一单各录一条（店铺 × MSKU × 客户订单号），
 *   同一单的多行只录一次（Rocky 2026-12-08 改：可勾不同本地 SKU，方案 A）；
 * - 导入：下载模板 → 上传 → 先预览（后端只校验不写）→ 确认提交；PR-B 起只按订单号录（客户订单号或采购订单号）；
 * - 两者一律按「修正」处理；原因可不填（Rocky 2026-12-08），不填后端记「人工修正（未填原因）」；录入后进待审，不自动通过。
 */
import { DownloadOutlined, UploadOutlined } from "@ant-design/icons";
import { Alert, Button, Drawer, Form, Input, InputNumber, Modal, Space, Table, Tag, Typography, Upload, message } from "antd";
import { useMemo, useRef, useState } from "react";
import { downloadImportTemplate, readImportFile } from "./costEntryImport";
import { COST_ENTRY_BATCH_MAX, errorText, postCostEntries, type ApiCostEntryBatchItemResult, type ApiLine, type CostEntryBatchItem } from "./orderReviewApi";
import { batchGroupsOf, orderScopesOf, parseImportRows, queuedText, requestKeyFor, scopeRefOf, type ImportRow, type RequestKeySlot } from "./orderReviewView";

const okText = (r: ApiCostEntryBatchItemResult) => (r.replayed ? "已录（重试）" : `影响 ${r.affected_lines} 行`);

function resultSummary(items: ApiCostEntryBatchItemResult[], queued?: number, untilResume?: boolean): string {
  const ok = items.filter((i) => i.ok).length;
  const firstError = items.find((i) => !i.ok)?.message;
  return `录入 ${ok} 条，失败 ${items.length - ok} 条${firstError ? `（${firstError}）` : ""}${queuedText(queued, untilResume)}；系统不回写领星`;
}

interface GroupPrice { purchase_cny?: number | null; head_cny?: number | null; last_leg_cny?: number | null }
const priceText = (value: number | null | undefined) => (value == null ? null : String(value));
/** 每组下面最多列几个范围，多的写「等 N 个」 */
const SCOPES_SHOWN = 5;

/** 批量录成本：勾选的行 → 按本地 SKU 分组 → 每组一组价格（原因可不填） */
export function BatchCostModal({ rows, open, onClose, onDone }: { rows: ApiLine[]; open: boolean; onClose: () => void; onDone: () => void }) {
  const [form] = Form.useForm();
  const [messageApi, holder] = message.useMessage();
  const [busy, setBusy] = useState(false);
  const plan = useMemo(() => batchGroupsOf(rows, orderScopesOf), [rows]);
  // 请求编号：要提交的内容（范围、价格、原因）和上次一样就沿用上次的编号，网络超时后再点「录入」
  // 后端能认出是重试；内容变了才换新编号；录成功后清掉（#399 复审第 2 项）
  const lastSubmit = useRef<RequestKeySlot["current"]>(null);
  /** 关弹窗（取消或录完）一律清空：各组价格、原因、请求编号；下次打开不管勾的是不是同一批 SKU 都从空白开始，
   * 旧价格不会带到下一批（#408 审核）。弹窗内容还在时先 resetFields，表单再设 preserve={false} 兜底 */
  const close = () => {
    form.resetFields();
    lastSubmit.current = null;
    onClose();
  };

  const submit = async () => {
    if (!("groups" in plan)) return;
    const values = await form.validateFields();
    const prices = (values.groups ?? []) as GroupPrice[];
    const items: CostEntryBatchItem[] = plan.groups.flatMap((group, index) => group.scopes.map((s) => ({
      store_id: s.store_id,
      scope: { msku: s.msku, shipping_list_code: s.shipping_list_code ?? null, outbound_order_no: s.outbound_order_no ?? null, platform_order_no: s.platform_order_no ?? null },
      purchase_cny: priceText(prices[index]?.purchase_cny),
      head_cny: priceText(prices[index]?.head_cny),
      last_leg_cny: s.seller ? priceText(prices[index]?.last_leg_cny) : null,
    })));
    const reason = String(values.reason ?? "").trim();
    setBusy(true);
    try {
      const key = requestKeyFor(lastSubmit, JSON.stringify([items, reason]));
      const result = await postCostEntries(items, reason, false, key);
      void messageApi.success(resultSummary(result.items, result.queued_periods, result.queued_until_resume));
      onDone();
      close();
    } catch (e) {
      void messageApi.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} title={`批量录成本 · ${rows.length} 行`} okText="录入" width={720} confirmLoading={busy} okButtonProps={{ disabled: !("groups" in plan) }} onOk={() => void submit()} onCancel={close} destroyOnHidden>
      {holder}
      {"error" in plan ? <Alert type="warning" showIcon message={plan.error} /> : (
        <>
          <Typography.Paragraph>
            按本地 SKU 分 {plan.groups.length} 组，共 {plan.scopes} 个订单（店铺 × MSKU × 订单号）。每组填自己的价格，每一单各录一条，同一单的行（含跨期）一起生效；这一单录过的会被替换。采购价、头程必填，组里有自发货订单再填尾程；只想改其中一项，用成本格上的铅笔。
            {plan.skipped ? ` 另有 ${plan.skipped} 行不用录或录不了（退款行、没有 MSKU 或客户订单号），跳过。` : ""}
          </Typography.Paragraph>
          <Form form={form} layout="vertical" preserve={false} initialValues={{ reason: "" }}>
            {plan.groups.map((group, index) => (
              <div key={group.key} className="fin-or__batch-group">
                <Typography.Text strong>{group.title}</Typography.Text>
                <Typography.Paragraph type="secondary" className="fin-or__stack">
                  {group.scopes.slice(0, SCOPES_SHOWN).map((s) => <span key={`${s.store_id}|${s.msku}|${s.label}`}>{s.label}{s.rows > 1 ? ` × ${s.rows} 行` : ""}</span>)}
                  {group.scopes.length > SCOPES_SHOWN && <span>等 {group.scopes.length} 个范围</span>}
                </Typography.Paragraph>
                <Space wrap align="start">
                  <Form.Item name={["groups", index, "purchase_cny"]} label="采购价（¥ / 件）" rules={[{ required: true, message: "必填" }]}><InputNumber min={0} precision={2} /></Form.Item>
                  <Form.Item name={["groups", index, "head_cny"]} label="头程（¥ / 件）" tooltip="= 出库头程 + 头程费用 + 税" rules={[{ required: true, message: "必填" }]}><InputNumber min={0} precision={2} /></Form.Item>
                  {group.seller && <Form.Item name={["groups", index, "last_leg_cny"]} label="尾程（¥ / 件）" tooltip="只录到自发货订单的范围" rules={[{ required: true, message: "必填" }]}><InputNumber min={0} precision={2} /></Form.Item>}
                </Space>
              </div>
            ))}
            <Form.Item name="reason" label="修正原因（可不填；批量 / 导入一律按修正处理，系统不回写领星）"><Input.TextArea rows={2} maxLength={2000} /></Form.Item>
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
  const lastSubmit = useRef<RequestKeySlot["current"]>(null);
  const ready = rows.filter((r) => r.item && (!r.check || r.check.ok));
  const fileErrors = rows.filter((r) => r.error).length;

  const reset = () => { setRows([]); setReason(""); setChecked(false); lastSubmit.current = null; };
  const load = async (file: File) => {
    try {
      const parsed = parseImportRows(await readImportFile(file), storeIdOf);
      if (!parsed.length) { void messageApi.warning("表格里没有数据行"); return false; }
      if (parsed.length > COST_ENTRY_BATCH_MAX) { void messageApi.warning(`一次最多 ${COST_ENTRY_BATCH_MAX} 行，表格里有 ${parsed.length} 行，请分开导`); return false; }
      setRows(parsed);
      setChecked(false);
    } catch (e) {
      void messageApi.error(`读不了这个文件：${e instanceof Error ? e.message : String(e)}`);
    }
    return false;
  };
  /** 结果对回行：后端返回的范围要和这一行的单号一致，不一致当失败（#397 审核 P2-1）。
   *  订单范围填的是采购订单号时后端换成了客户订单号，只要求同是订单范围 */
  const matched = (r: PreviewRow, check: ApiCostEntryBatchItemResult | undefined): ApiCostEntryBatchItemResult | undefined => {
    if (!check || !check.ok || !check.scope_ref || !r.item) return check;
    const expected = scopeRefOf(r.item.scope);
    if (check.scope_ref === expected || (expected.startsWith("order:") && check.scope_ref.startsWith("order:"))) return check;
    return { ...check, ok: false, replayed: false, error_code: "SCOPE_MISMATCH", message: "返回的范围和这一行对不上，请换个文件重新上传" };
  };
  /** 预览 / 提交：只送表格本身没错的行；后端按行返回能不能录、影响几行 */
  const send = async (dryRun: boolean) => {
    // 预览送表格本身没错的全部行；正式提交只送预览标绿的行，两边用同一条件对回结果
    const pick = (r: PreviewRow) => !!r.item && (dryRun || !r.check || r.check.ok);
    const candidates = rows.filter(pick);
    if (!candidates.length) { void messageApi.warning("没有可提交的行"); return; }
    setBusy(true);
    try {
      const items = candidates.map((r) => r.item as CostEntryBatchItem);
      // 预览不写库，每次新编号；正式提交按内容签名：内容没变沿用上次编号，网络超时重试能认出来
      const key = dryRun ? crypto.randomUUID() : requestKeyFor(lastSubmit, JSON.stringify([items, reason.trim()]));
      const result = await postCostEntries(items, reason.trim(), dryRun, key);
      const byIndex = new Map(result.items.map((i) => [i.index, i]));
      let cursor = 0;
      setRows(rows.map((r) => (pick(r) ? { ...r, check: matched(r, byIndex.get(cursor++)) } : r)));
      if (dryRun) {
        setChecked(true);
        void messageApi.info(`预览：${result.succeeded} 行可以录，${result.failed} 行有问题`);
      } else {
        void messageApi.success(resultSummary(result.items, result.queued_periods, result.queued_until_resume));
        onDone();
        if (result.failed === 0) { reset(); onClose(); }
        else void messageApi.warning("失败的行请在表格里改好后重新上传、再预览提交");
        // 后端已经回了结果：下次再提交就是新的一批，清掉编号，不会把结果对到上一批去（#397 审核 P2-1）；
        // 没收到结果（网络断了）时编号留着，内容没变重试能原样拿回上一次的结果。
        // 有失败行时「确认录入」先关掉，必须重新预览（已录的行会标已存在），免得把绿行再发一遍（审核第二轮 P3-1）
        lastSubmit.current = null;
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
    { title: "订单号", dataIndex: "ref", width: 170 },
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
        <Alert type="info" showIcon message="一行一条，按订单录：店铺（店铺名或店铺编号）、MSKU、订单号（客户订单号或采购订单号）必填；采购价 / 头程 / 尾程至少一项（¥ / 件）；原因可留空。这一单录过的会被替换（只替换这次填了的项）；这一单有已审核的行要先退回。先预览，预览里标绿的行才会录入；录入后进待审。旧模板（发货单号 / 出库单号）不能用了，请重新下载。" />
        <Space wrap>
          <Button icon={<DownloadOutlined aria-hidden="true" />} onClick={downloadImportTemplate}>下载模板</Button>
          <Upload accept=".xlsx,.xls,.csv" showUploadList={false} beforeUpload={(file) => load(file)}>
            <Button icon={<UploadOutlined aria-hidden="true" />}>选择文件</Button>
          </Upload>
          {rows.length > 0 && <Typography.Text type="secondary">{rows.length} 行{fileErrors ? `，其中 ${fileErrors} 行表格本身有错，不会提交` : ""}</Typography.Text>}
        </Space>
        <Input.TextArea aria-label="修正原因" rows={2} maxLength={2000} placeholder="修正原因（可不填，写到每一行；某行自己填了原因就用它自己的；都没填记「人工修正（未填原因）」）" value={reason} onChange={(e) => { setReason(e.target.value); setChecked(false); }} />
        {rows.length > 0 && <Table<PreviewRow> size="small" rowKey="row" pagination={{ pageSize: 50, showSizeChanger: false }} columns={columns} dataSource={rows} scroll={{ x: 1000 }} />}
      </Space>
    </Drawer>
  );
}
