import { Button, Card, Form, Input, Select, Space, Table, Tag, Typography, message } from "antd";
import { useEffect, useState } from "react";
import { backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";

interface StoreChoice {
  source_account_ref: string;
  store_id: string;
  store_code: string;
  display_name: string;
  route_ready: boolean;
  recovery_ready: boolean;
}

type JobStatus = "queued" | "running" | "succeeded" | "failed" | "needs_review" | "recovering";

interface RemoteJob {
  id: string;
  source_account_ref: string;
  store_id: string;
  store_code: string;
  operations: string[];
  status: JobStatus;
  run_id: string | null;
  files_verified: number | null;
  error_code: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

const operations = [
  { value: "wfs_inventory", label: "WFS 在库库存" },
  { value: "inbound_shipments", label: "入库货件" },
  { value: "inbound_shipment_items", label: "货件商品明细" },
  { value: "inventory_log", label: "库存流水" },
];

export default function WalmartRemotePage({ page, permissions = [] }: { page: NavigationPage; permissions?: readonly string[] }) {
  const canCreate = permissions.includes("*") || permissions.includes("action:data-center:walmart-remote:create");
  const canRecover = permissions.includes("*") || permissions.includes("action:data-center:walmart-remote:recover");
  const [form] = Form.useForm<{ store: string; operations: string[]; requestKey: string }>();
  const [jobs, setJobs] = useState<RemoteJob[]>([]);
  const [loading, setLoading] = useState(false);
  const [stores, setStores] = useState<StoreChoice[]>([]);
  const [storesError, setStoresError] = useState<string>();
  const [messageApi, holder] = message.useMessage();

  useEffect(() => {
    let mounted = true;
    void backendRequest<StoreChoice[]>("/api/integrations/walmart-remote/stores")
      .then((response) => { if (mounted) setStores(response.data); })
      .catch((error: unknown) => { if (mounted) setStoresError(error instanceof Error ? error.message : "店铺列表不可用"); });
    return () => { mounted = false; };
  }, []);

  const reloadJobs = async () => {
    try {
      const response = await backendRequest<RemoteJob[]>(
        "/api/integrations/walmart-remote/jobs?limit=50&offset=0",
      );
      setJobs(response.data);
    } catch (error) {
      void messageApi.error(error instanceof Error ? error.message : "任务列表加载失败");
    }
  };

  useEffect(() => {
    let mounted = true;
    void backendRequest<RemoteJob[]>("/api/integrations/walmart-remote/jobs?limit=50")
      .then((response) => { if (mounted) setJobs(response.data); })
      .catch(() => { /* Page may be disabled before server-side rollout. */ });
    return () => { mounted = false; };
  }, []);

  const create = async (values: { store: string; operations: string[]; requestKey: string }) => {
    if (!canCreate) return;
    const chosen = stores.find((store) => store.store_id === values.store && store.route_ready);
    if (!chosen) return;
    setLoading(true);
    try {
      const response = await backendRequest<RemoteJob>("/api/integrations/walmart-remote/jobs", {
        method: "POST",
        body: JSON.stringify({
          source_account_ref: chosen.source_account_ref,
          store_id: chosen.store_id,
          operations: values.operations,
          request_key: values.requestKey,
        }),
      });
      setJobs((existing) => [response.data, ...existing.filter((job) => job.id !== response.data.id)]);
      void messageApi.success("任务已创建，状态以服务器返回为准");
    } catch (error) {
      void messageApi.error(error instanceof Error ? error.message : "任务创建失败");
    } finally {
      setLoading(false);
    }
  };

  const recover = async (job: RemoteJob) => {
    if (!canRecover) return;
    setLoading(true);
    try {
      await backendRequest<RemoteJob>(
        `/api/integrations/walmart-remote/jobs/${encodeURIComponent(job.id)}/recover`,
        { method: "POST" },
      );
      void messageApi.success("已提交恢复请求。系统会校验原文件，必要时从已验证的断点续采。");
      await reloadJobs();
    } catch (error) {
      void messageApi.error(error instanceof Error ? error.message : "恢复请求提交失败");
    } finally {
      setLoading(false);
    }
  };

  const refresh = async (job: RemoteJob) => {
    try {
      const response = await backendRequest<RemoteJob>(
        `/api/integrations/walmart-remote/jobs/${encodeURIComponent(job.id)}`,
      );
      setJobs((existing) => existing.map((item) => item.id === job.id ? response.data : item));
    } catch (error) {
      void messageApi.error(error instanceof Error ? error.message : "查询失败");
    }
  };

  return (
    <div style={{ padding: 20 }}>
      {holder}
      <Typography.Title level={4}>{page.title}</Typography.Title>
      <Typography.Paragraph type="secondary">
        通过 Walmart 公共网关只读采集。恢复时优先校验原文件，有可信断点时只续采缺失页。
      </Typography.Paragraph>
      {storesError && <Typography.Text type="danger">{storesError}</Typography.Text>}
      <Card title="创建手动采集任务" style={{ marginBottom: 16 }}>
        {!canCreate ? <Typography.Paragraph type="secondary">未授权创建采集任务</Typography.Paragraph>
          : !stores.some((store) => store.route_ready) && <Typography.Paragraph type="secondary">当前没有已授权且执行通道可用的店铺，暂不能提交。</Typography.Paragraph>}
        <Form form={form} layout="inline" onFinish={(values) => void create(values)}
          initialValues={{ operations: ["wfs_inventory"] }}>
          <Form.Item name="store" label="店铺" rules={[{ required: true }]}>
            <Select style={{ width: 145 }} options={stores.map((s) => ({ value: s.store_id, label: s.store_code, disabled: !s.route_ready }))} />
          </Form.Item>
          <Form.Item name="operations" label="只读接口" rules={[{ required: true }]}>
            <Select mode="multiple" style={{ minWidth: 250 }} options={operations} />
          </Form.Item>
          <Form.Item name="requestKey" label="任务编号"
            rules={[{ required: true, pattern: /^[a-zA-Z0-9_-]{8,128}$/ }]}>
            <Input style={{ width: 195 }} placeholder="自定义唯一任务编号" />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={loading} disabled={!canCreate || !stores.some((s) => s.route_ready)}>提交任务</Button>
          </Form.Item>
        </Form>
      </Card>
      <Card title="采集任务历史" extra={<Button size="small" onClick={() => void reloadJobs()}>刷新列表</Button>}>
        <Table dataSource={jobs} rowKey="id" pagination={{ pageSize: 10 }} scroll={{ x: 900 }}
          columns={[
            { title: "店铺", dataIndex: "store_code", width: 100 },
            { title: "操作", dataIndex: "operations", render: (v: string[]) => v.join("、") },
            { title: "状态", dataIndex: "status", width: 110,
              render: (v: JobStatus) => <Tag color={v === "succeeded" ? "green" : v === "failed" ? "red" : "blue"}>{v}</Tag> },
            { title: "校验文件", dataIndex: "files_verified", width: 90, render: (v: number | null) => v ?? "—" },
            { title: "错误码", dataIndex: "error_code", width: 190, render: (v: string | null) => v ?? "—" },
            { title: "创建时间", dataIndex: "created_at", width: 190 },
            { title: "操作", width: 100, render: (_: unknown, record: RemoteJob) => <Space><Button size="small" onClick={() => void refresh(record)}>刷新</Button>{canRecover && record.status === "needs_review" && <Button size="small" disabled={loading || !stores.some((s) => s.store_id === record.store_id && s.recovery_ready)} onClick={() => void recover(record)}>恢复采集</Button>}</Space> },
          ]}
        />
      </Card>
    </div>
  );
}
