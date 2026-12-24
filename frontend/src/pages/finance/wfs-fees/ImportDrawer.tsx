import { requestId } from "./requestId";
/**
 * 手工导入卖家后台下载的入库运输报告，支持 CSV 和 ZIP。
 * 系统按内容认报表类型，按 Partner ID / 文件里的商品认店铺，按报表自带的账期归期。
 * 认不出店铺的文件才在那一行给店铺下拉，选了重新导入（只补认不出的，认得出的不会被改）。
 */
import { Alert, Button, Drawer, Select, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import { MAX_UPLOAD_BYTES, SOURCE_TEXT, uploadReport, wfsErrorText, type ApiImport } from "./wfsFeesApi";

interface UploadRow { key: string; file: File; results?: ApiImport[]; error?: string; storeId?: string; busy?: boolean }

const one = (r: ApiImport) => {
  if (r.status === "rejected") return <Typography.Text type="danger">拒收：{r.reject_reason}</Typography.Text>;
  const period = r.period_start ? ` ${r.period_start} ~ ${r.period_end}` : "";
  const head = `${SOURCE_TEXT[r.fee_source]}${period} · `;
  if (r.status === "empty") return <span>{head}<Typography.Text type="secondary">{r.warnings.length ? `没有要入表的费用：${r.warnings.join("；")}` : "空报告，已记录（该期没有这类费用）"}</Typography.Text></span>;
  return <span>{head}{r.duplicate_of_file ? "同一份文件，已刷新 " : ""}新增 {r.rows_new} 行，重复 {r.rows_duplicate} 行{r.warnings.length ? <Typography.Text type="secondary">；{r.warnings.join("；")}</Typography.Text> : null}</span>;
};

const summary = (row: UploadRow) => {
  if (row.error) return <Typography.Text type="danger">{row.error}</Typography.Text>;
  if (!row.results) return <Typography.Text type="secondary">上传中…</Typography.Text>;
  if (row.results.length === 1) return one(row.results[0]);
  // ZIP：里面每个 CSV 一行
  return <div>{row.results.map((r) => <div key={r.file_name}><Typography.Text type="secondary">{r.file_name.split("/").pop()}：</Typography.Text>{one(r)}</div>)}</div>;
};

const needsStore = (row: UploadRow) => Boolean(row.results?.some((r) => r.needs_store));

function ImportDrawer({ open, stores, onClose, onDone }: { open: boolean; stores: [string, string][]; onClose: () => void; onDone: () => void }) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [rows, setRows] = useState<UploadRow[]>([]);
  const [uploading, setUploading] = useState(false);
  const patchRow = (key: string, patch: Partial<UploadRow>) => setRows((current) => current.map((row) => (row.key === key ? { ...row, ...patch } : row)));
  const send = (file: File, storeId?: string): Promise<Partial<UploadRow>> => (file.size > MAX_UPLOAD_BYTES
    ? Promise.resolve({ error: "超过 16MB，未上传" })
    : uploadReport(file, { storeId }).then((results) => ({ results, error: undefined }), (error: unknown) => ({ error: wfsErrorText(error) })));
  const upload = async (files: File[]) => {
    if (!files.length) return;
    setUploading(true);
    const batch = requestId();
    const added = files.map((file, index) => ({ key: `${batch}-${index}`, file }));
    setRows(added);
    for (const row of added) patchRow(row.key, await send(row.file));
    setUploading(false);
    onDone();
  };
  const retry = async (row: UploadRow) => {
    patchRow(row.key, { busy: true });
    patchRow(row.key, { ...(await send(row.file, row.storeId)), busy: false });
    onDone();
  };
  return (
    <Drawer open={open} width={860} title="导入入库运输报告" onClose={onClose}
      extra={<Button type="primary" loading={uploading} onClick={() => inputRef.current?.click()}>选择文件上传</Button>}>
      <input ref={inputRef} type="file" multiple accept=".csv,.zip,text/csv,application/zip" style={{ display: "none" }} aria-label="选择报表文件" onChange={(event) => {
        const files = Array.from(event.target.files ?? []);
        event.target.value = "";
        void upload(files);
      }} />
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Typography.Text>可多选入库运输报告的 CSV 或 ZIP 文件，ZIP 无需解压。系统从报告读取账期，无法识别店铺时可选店重传。</Typography.Text>
        {rows.length > 0 && <Table<UploadRow> rowKey="key" size="small" bordered pagination={false} dataSource={rows} columns={[
          { title: "文件", width: 260, ellipsis: true, render: (_, row) => row.file.name },
          { title: "结果", render: (_, row) => (
            <Space direction="vertical" size={6} style={{ width: "100%" }}>
              {summary(row)}
              {needsStore(row) && (
                <Space>
                  <Select size="small" showSearch placeholder="选店铺" style={{ width: 160 }} value={row.storeId} optionFilterProp="label"
                    options={stores.map(([id, code]) => ({ value: id, label: code }))} onChange={(value) => patchRow(row.key, { storeId: value })} />
                  <Button size="small" type="primary" disabled={!row.storeId} loading={row.busy} onClick={() => void retry(row)}>重新导入</Button>
                </Space>
              )}
            </Space>
          ) },
        ]} />}
        <Alert type="info" showIcon message="哪里下载" description="卖家后台 → WFS → 报告 → 入库运输（Inbound Transportation）→ 按账期下载。只有使用沃尔玛承运的货件才会产生运费，该期没有费用时也请导入空报告。" />
        <Typography.Paragraph type="secondary">同一份报告重复上传只刷新已有记录。同店同账期重传会覆盖原明细，账期部分重叠会拒收并显示原因。</Typography.Paragraph>
      </Space>
    </Drawer>
  );
}

export default ImportDrawer;
