import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  Select,
  Space,
  Table,
  Typography,
} from "antd";
import { backendRequest } from "@/api/backendApi";

export interface Group {
  source_account_ref: string;
  advertiser_id: string;
  campaign_id: string;
  campaign_name: string | null;
  ad_group_id: string;
  ad_group_name: string | null;
  stores: string[];
  item_ids: string[];
  observed_at: string;
}

interface Results {
  rows: Group[];
  total: number;
  stores: { id: string; name: string }[];
}

interface Filters {
  store_id?: string;
  group?: string;
  item_id?: string;
}

const taipei = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Taipei",
  dateStyle: "short",
  timeStyle: "medium",
  hour12: false,
});

export function ItemIds({ ids }: { ids: string[] }) {
  const [expanded, setExpanded] = useState(false);
  if (!ids.length)
    return <Typography.Text type="secondary">未获取</Typography.Text>;
  return (
    <Space direction="vertical" size={2}>
      {(expanded ? ids : ids.slice(0, 3)).map((id) => (
        <Typography.Text key={id} copyable={{ text: id }}>
          {id}
        </Typography.Text>
      ))}
      {ids.length > 1 && (
        <Space>
          {ids.length > 3 && (
            <Button
              size="small"
              type="link"
              onClick={() => setExpanded(!expanded)}
            >
              {expanded ? "收起" : `展开全部 ${ids.length} 个`}
            </Button>
          )}
          <Typography.Text
            type="secondary"
            copyable={{
              text: ids.join("\n"),
              tooltips: ["复制全部商品 ID", "已复制"],
            }}
          >
            共 {ids.length} 个
          </Typography.Text>
        </Space>
      )}
    </Space>
  );
}

export default function AdGroupItems() {
  const [filters, setFilters] = useState<Filters>({});
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(20);
  const [form] = Form.useForm<Filters>();
  const query = useQuery({
    queryKey: ["ads-group-items", filters, page, size],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({
        page: String(page),
        page_size: String(size),
      });
      for (const [key, value] of Object.entries(filters))
        if (value?.trim()) params.set(key, value.trim());
      return (
        await backendRequest<Results>("/api/ads/ad-groups/items?" + params, {
          signal,
        })
      ).data;
    },
    retry: false,
    gcTime: 0,
  });
  function search(values: Filters) {
    setFilters(values);
    setPage(1);
  }
  return (
    <Card
      size="small"
      title="SP 广告组"
      extra={
        <Button loading={query.isFetching} onClick={() => void query.refetch()}>
          刷新
        </Button>
      }
    >
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        <Form
          form={form}
          layout="inline"
          onFinish={search}
          style={{ rowGap: 8 }}
        >
          <Form.Item name="store_id" label="店铺">
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="全部店铺"
              style={{ width: 170 }}
              options={query.data?.stores.map((s) => ({
                value: s.id,
                label: s.name,
              }))}
            />
          </Form.Item>
          <Form.Item name="group" label="广告组">
            <Input allowClear placeholder="广告组名称或 ID" maxLength={256} />
          </Form.Item>
          <Form.Item name="item_id" label="商品 ID">
            <Input allowClear placeholder="完整 Item ID" maxLength={128} />
          </Form.Item>
          <Space>
            <Button type="primary" htmlType="submit">
              查询
            </Button>
            <Button
              onClick={() => {
                form.resetFields();
                search({});
              }}
            >
              重置
            </Button>
          </Space>
        </Form>
        <Typography.Text type="secondary">
          按最近同步的配置展示。搜索商品 ID
          后可查看同组其他商品。同步时间为台北时间。
        </Typography.Text>
        {query.isError ? (
          <Alert
            type="error"
            showIcon
            message="广告组加载失败，请检查查看权限或稍后重试"
            action={<Button onClick={() => void query.refetch()}>重试</Button>}
          />
        ) : (
          <Table<Group>
            size="small"
            loading={query.isFetching}
            dataSource={query.data?.rows ?? []}
            scroll={{ x: 1000 }}
            rowKey={(r) =>
              JSON.stringify([
                r.source_account_ref,
                r.advertiser_id,
                r.campaign_id,
                r.ad_group_id,
              ])
            }
            locale={{ emptyText: "暂无匹配的广告组" }}
            pagination={{
              current: page,
              pageSize: size,
              total: query.data?.total ?? 0,
              showTotal: (n) => `共 ${n} 个广告组`,
              showSizeChanger: true,
              onChange: (next, n) => {
                setPage(size === n ? next : 1);
                setSize(n);
              },
            }}
            columns={[
              {
                title: "店铺",
                width: 155,
                render: (_, r) => r.stores.join("、"),
              },
              {
                title: "广告活动",
                width: 230,
                render: (_, r) => (
                  <>
                    {r.campaign_name}
                    <div>
                      <Typography.Text type="secondary">
                        {r.campaign_id}
                      </Typography.Text>
                    </div>
                  </>
                ),
              },
              {
                title: "广告组",
                width: 230,
                render: (_, r) => (
                  <>
                    {r.ad_group_name}
                    <div>
                      <Typography.Text type="secondary" copyable>
                        {r.ad_group_id}
                      </Typography.Text>
                    </div>
                  </>
                ),
              },
              {
                title: "商品 ID（Item ID）",
                width: 220,
                render: (_, r) => <ItemIds ids={r.item_ids} />,
              },
              {
                title: "最近同步",
                width: 170,
                render: (_, r) => taipei.format(new Date(r.observed_at)),
              },
            ]}
          />
        )}
      </Space>
    </Card>
  );
}
