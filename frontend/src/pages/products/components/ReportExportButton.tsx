import { useRef, useState } from "react";
import { Button, message } from "antd";
import { CloudDownloadOutlined } from "@ant-design/icons";
import ListExportModal, { type ListExportColumnGroup } from "@/pages/products/components/ListExportModal";
import { backendDownload, backendDownloadErrorMessage, backendRequest } from "@/api/backendApi";

export type ProductReportName = "performance" | "tracking" | "sku-progress" | "clearance-analysis" | "clearance-management";
type Props = { report: ProductReportName; filters: Record<string, unknown>; buttonLabel?: string; scopeLabel?: string };
type Catalog = { groups: ListExportColumnGroup[]; max_rows: number };
const title: Record<ProductReportName, string> = {
  performance: "新品详情", tracking: "打品详情", "sku-progress": "新品管理",
  "clearance-analysis": "清货分析", "clearance-management": "清货管理",
};

/** Compose the existing field chooser and protected download transport. */
export default function ReportExportButton({ report, filters, buttonLabel="导出", scopeLabel="当前筛选范围" }: Props) {
  const [messageApi, contextHolder] = message.useMessage();
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const opening = useRef(false);
  const submitting = useRef(false);
  const snapshot = useRef<Record<string, unknown>>({});
  const base = "/api/report-exports";
  const open = async () => {
    if (opening.current || submitting.current) return;
    opening.current = true;
    setLoading(true);
    // Capture only the committed criteria when opening, not the table's page number.
    snapshot.current = JSON.parse(JSON.stringify(filters)) as Record<string, unknown>;
    try {
      const result = await backendRequest<Catalog>(`${base}/${report}/columns`);
      if (!result.data.groups.length) throw new Error("无可导出的字段");
      setCatalog(result.data);
    } catch (error) {
      void messageApi.error(backendDownloadErrorMessage(error));
    } finally {
      opening.current = false;
      setLoading(false);
    }
  };
  const download = async (columns: string[]) => {
    if (submitting.current || !catalog || !columns.length) return;
    submitting.current = true;
    setExporting(true);
    const group = report.startsWith("clearance-") ? "clearance" : "new-products";
    try {
      await backendDownload(`${base}/${group}/${report}`, `${title[report]}.csv`, {
        method: "POST", body: JSON.stringify({ columns, filters: snapshot.current }),
      });
      setCatalog(null);
      void messageApi.success("导出文件已开始下载");
    } catch (error) {
      void messageApi.error(backendDownloadErrorMessage(error));
    } finally {
      submitting.current = false;
      setExporting(false);
    }
  };
  return <>
    {contextHolder}
    <Button icon={<CloudDownloadOutlined aria-hidden="true" />} loading={loading || exporting} onClick={() => void open()}>{buttonLabel}</Button>
    {catalog && <ListExportModal open title="导出数据"
      subtitle={`${scopeLabel} · 配置导出字段 · 每次最多 ${catalog.max_rows.toLocaleString()} 行`}
      columnGroups={catalog.groups} exporting={exporting}
      onClose={() => { if (!submitting.current) setCatalog(null); }} onExport={download} />}
  </>;
}
