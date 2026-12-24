import { Alert, Button, Card, message, Popconfirm, Select, Space, Table, Tag } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { BackendRequestError } from "@/api/backendApi";
import { randomId } from "./safeUuid";
import {
  activateNotificationPilot, getNotificationPilot, getPilotDeliveries, pauseNotificationPilot,
  queueNotificationPilotTest, type NotificationPilot, type PilotDelivery, type StoredNotificationRule,
} from "@/api/notificationRulesApi";

const errors: Record<string, string> = {
  NOTIFICATION_PILOT_DISABLED: "当前环境未启用飞书试点。",
  NOTIFICATION_PILOT_STORAGE_UNAVAILABLE: "当前环境尚未完成试点迁移。",
  NOTIFICATION_PILOT_SOURCE_NOT_APPROVED: "当前试点未绑定获批的采购计划同步配置。",
  NOTIFICATION_PILOT_RULE_CHANGED: "规则版本有变化，请刷新后重试。",
  NOTIFICATION_PILOT_PAUSE_FIRST: "请先暂停当前规则版本。",
  NOTIFICATION_PILOT_RULE_UNSUPPORTED: "请检查同步任务类型、试点飞书群和发送策略。",
  NOTIFICATION_PILOT_RULE_NO_MATCH: "该规则条件不会命中采购计划同步失败。",
  NOTIFICATION_TEST_RATE_LIMIT: "试发已达到限额，请稍后再试。",
};

const statuses: Record<PilotDelivery["status"], string> = {
  queued: "等待发送", retry: "等待重试", sent: "已发送", failed: "发送失败",
  unknown: "待核对", blocked: "已阻止", skipped: "已跳过",
};

export default function NotificationPilotPanel({ rules }: { rules: StoredNotificationRule[] }) {
  const [messageApi, holder] = message.useMessage();
  const [state, setState] = useState<NotificationPilot | null>(null);
  const [deliveries, setDeliveries] = useState<PilotDelivery[]>([]);
  const [selectedId, setSelectedId] = useState<string>();
  const [busy, setBusy] = useState(false);
  const requestId = useRef<string | null>(null);

  const refresh = useCallback(async () => {
    const [pilot, rows] = await Promise.all([getNotificationPilot(), getPilotDeliveries()]);
    setState(pilot);
    setDeliveries(rows);
  }, []);

  useEffect(() => {
    let active = true;
    void Promise.all([getNotificationPilot(), getPilotDeliveries()]).then(([pilot, rows]) => {
      if (active) {
        setState(pilot);
        setDeliveries(rows);
      }
    }).catch(() => {
      if (active) messageApi.error("试点状态或发送记录读取失败。");
    });
    return () => { active = false; };
  }, [messageApi]);

  const perform = async (operation: () => Promise<void>, refreshAfter = true) => {
    setBusy(true);
    try {
      await operation();
      if (refreshAfter) await refresh();
    } catch (error) {
      const code = error instanceof BackendRequestError ? error.code : undefined;
      messageApi.error((code && errors[code]) || "操作未确认，请刷新发送记录后重试。");
    } finally {
      setBusy(false);
    }
  };

  const candidates = rules.filter(rule => rule.event_key === "sync_failed");
  const selected = candidates.find(rule => rule.id === selectedId);

  return <Card size="small" title="采购计划失败通知试点" extra={
    <Button aria-label="刷新发送记录" aria-busy={busy} loading={busy}
      onClick={() => void perform(refresh, false)}>刷新发送记录</Button>
  }>
    {holder}
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      {state && <Alert type={state.configured ? "info" : "warning"} showIcon
        message={state.configured ? "试点环境已配置" : "当前环境未启用真实试点"}
        description={state.rule_id ? `已激活 V${state.rule_version}。修改草稿后，需暂停并重新启用才能应用新版本。`
          : "选择「接口同步失败」草稿。条件使用「同步任务类型」，值为 purchasePlanList。通知对象选择试点飞书群，并关闭恢复通知。"} />}
      <Space wrap>
        <Select aria-label="试点通知规则" placeholder="选择同步失败草稿" value={selectedId}
          style={{ minWidth: 200 }} onChange={setSelectedId}
          options={candidates.map(rule => ({ value: rule.id, label: `${rule.name} V${rule.version}` }))} />
        <Popconfirm title="启用采购计划失败通知？" onConfirm={() => perform(async () => {
          if (selected) await activateNotificationPilot(selected.id, selected.version);
        })}>
          <Button disabled={busy || !state?.configured || !!state.rule_id || !selected}>启用试点</Button>
        </Popconfirm>
        <Popconfirm title="暂停自动发送？"
          onConfirm={() => perform(async () => { await pauseNotificationPilot(); })}>
          <Button disabled={busy || !state?.rule_id}>暂停试点</Button>
        </Popconfirm>
        <Popconfirm title="向已配置的试点群发送一条固定验收消息？"
          onConfirm={() => perform(async () => {
            requestId.current ??= randomId();
            await queueNotificationPilotTest(requestId.current);
            requestId.current = null;
            messageApi.success("试发已入队，请刷新发送记录查看结果。");
          })}>
          <Button disabled={busy || !state?.configured}>试发一条</Button>
        </Popconfirm>
      </Space>
      <Table size="small" rowKey="id" dataSource={deliveries} pagination={{ pageSize: 5 }}
        scroll={{ x: 700 }} columns={[
          { title: "来源", dataIndex: "source_run_id", render: value => value ?? "手工试发", ellipsis: true },
          { title: "状态", dataIndex: "status", render: (value: PilotDelivery["status"]) => (
            <Tag color={value === "sent" ? "success" : undefined}>{statuses[value]}</Tag>
          ) },
          { title: "发送尝试", dataIndex: "attempts", width: 90 },
          { title: "飞书回执", dataIndex: "provider_message_id", ellipsis: true },
          { title: "状态原因", dataIndex: "reason", ellipsis: true },
        ]} />
    </Space>
  </Card>;
}
