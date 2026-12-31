import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Empty,
  Input,
  Modal,
  Space,
  Spin,
  Tag,
  message,
} from "antd";
import { backendRequest } from "@/api/backendApi";

interface FillItem {
  base_key: string;
  target_open_id: string;
  owner_name: string;
  store_name: string;
  sku: string;
  msku: string;
  product_name: string;
  launch_date_cn: string;
  no_ads_days: number;
  cycle: number;
}

interface FillData {
  fill_items: FillItem[];
}

interface FillModalProps {
  target: string | null;
  open: boolean;
  onClose: () => void;
  onSubmitted?: () => void;
}

export function Arr05FillModal(props: FillModalProps) {
  return props.open ? <FillContent key={props.target} {...props} /> : null;
}

function FillContent({ target, open, onClose, onSubmitted }: FillModalProps) {
  const [messageApi, holder] = message.useMessage();
  const [data, setData] = useState<FillData | null>(null);
  const [loading, setLoading] = useState(Boolean(target));
  const [error, setError] = useState<string | null>(target ? null : "缺少 ARR-05 提醒参数，请从飞书卡片重新打开");
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [submitted, setSubmitted] = useState(false);

  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!target) return;
    let active = true;
    void backendRequest<FillData, null>(`/api/alert-scripts/arr05/pending?target=${encodeURIComponent(target)}`)
      .then(response => { if (active) setData(response.data); })
      .catch(loadError => { if (active) setError(loadError instanceof Error ? loadError.message : "加载失败"); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [target, revision]);

  const submitReason = async (item: FillItem) => {
    const reason = (reasons[item.base_key] ?? "").trim();
    if (!reason) {
      void messageApi.warning("请填写原因（纯文本，必填）");
      return;
    }
    setSubmitting(item.base_key);
    try {
      await backendRequest("/api/alert-scripts/arr05/requests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_open_id: item.target_open_id,
          base_key: item.base_key,
          cycle: item.cycle,
          reason,
        }),
      });
      setSubmitted(true);
      void messageApi.success("原因已提交，已生成审批单，等待林翔审批");
      setData(null);
      setLoading(true);
      setRevision(value => value + 1);
      onSubmitted?.();
    } catch (submitError) {
      void messageApi.error(
        submitError instanceof Error ? submitError.message : "提交失败",
      );
    } finally {
      setSubmitting(null);
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={920}
      destroyOnHidden
      title="ARR-05 · 填写原因"
    >
      {holder}
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        {submitted ? (
          <Alert
            type="success"
            showIcon
            message="原因已提交"
            description={onSubmitted ? "审批单已提交给林翔，可在审批工作台的「我的提交」查看进度。" : "审批单已提交给林翔。"}
          />
        ) : null}
        {error ? <Alert type="error" showIcon message={error} /> : null}
        {loading ? (
          <Spin />
        ) : data && data.fill_items.length > 0 ? (
          data.fill_items.map((item) => (
            <Card key={`${item.base_key}-${item.cycle}`} size="small">
              <Descriptions size="small" column={2}>
                <Descriptions.Item label="店铺">{item.store_name || "-"}</Descriptions.Item>
                <Descriptions.Item label="负责人">{item.owner_name || "-"}</Descriptions.Item>
                <Descriptions.Item label="SKU">{item.sku || "-"}</Descriptions.Item>
                <Descriptions.Item label="MSKU">{item.msku || "-"}</Descriptions.Item>
                <Descriptions.Item label="商品">{item.product_name || "-"}</Descriptions.Item>
                <Descriptions.Item label="可售日">{item.launch_date_cn}</Descriptions.Item>
                <Descriptions.Item label="已无广告">{item.no_ads_days} 天</Descriptions.Item>
                <Descriptions.Item label="本周期">
                  <Tag color="red">可售满 {item.cycle} 天</Tag>
                </Descriptions.Item>
              </Descriptions>
              <Space.Compact style={{ width: "100%", marginTop: 8 }}>
                <Input.TextArea
                  rows={2}
                  maxLength={1000}
                  showCount
                  placeholder="请填写未创建广告的原因（必填，纯文本）"
                  value={reasons[item.base_key] ?? ""}
                  onChange={(event) =>
                    setReasons((current) => ({
                      ...current,
                      [item.base_key]: event.target.value,
                    }))
                  }
                />
                <Button
                  type="primary"
                  danger
                  loading={submitting === item.base_key}
                  onClick={() => void submitReason(item)}
                >
                  提交审批
                </Button>
              </Space.Compact>
            </Card>
          ))
        ) : (
          !error && (
            <Empty description="当前没有待填写原因的 ARR-05 记录" />
          )
        )}
      </Space>
    </Modal>
  );
}
