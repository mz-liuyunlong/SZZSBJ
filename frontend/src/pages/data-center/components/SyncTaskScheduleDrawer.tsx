import { Button, Drawer, Radio, Space, Tag, Typography } from "antd";
import { useState } from "react";
import type { SyncScheduleItem, SyncScheduleTab, SyncTaskStatus } from "@/pages/data-center/syncTaskTypes";
import { formatSyncTaskDateTime, formatSyncTaskFrequency } from "@/pages/data-center/syncTaskDisplayFormatters";

interface SyncTaskScheduleDrawerProps {
  open: boolean;
  initialTab: SyncScheduleTab;
  dayItems: SyncScheduleItem[];
  weekItems: SyncScheduleItem[];
  weeklyItems: SyncScheduleItem[];
  truncated: boolean;
  unsupportedCount: number;
  onClose: () => void;
  onOpenGlobalLog: () => void;
}

const scheduleTimeText = (value: string) => formatSyncTaskDateTime(value) ?? value;
const scheduleFrequencyText = (value: string) => formatSyncTaskFrequency(value);

const statusColors: Record<SyncTaskStatus, string> = {
  进行中: "processing",
  已完成: "success",
  需关注: "warning",
  已调度: "blue",
  成功: "success",
  失败: "error",
  运行中: "processing",
  部分成功: "warning",
  超时: "orange",
  已停用: "default",
  未执行: "default",
};

function ScheduleTimeline({ items }: { items: SyncScheduleItem[] }) {
  return (
    <div className="sync-task__timeline">
      {items.map((item) => (
        <div key={item.id} className="sync-task__time-row">
          <div className="sync-task__time">{scheduleTimeText(item.time)}</div>
          <div>
            <div className="sync-task__time-title">{item.taskName}</div>
            <div className="sync-task__time-sub">
              {scheduleFrequencyText(item.frequency)} · {item.module} · {item.status}
            </div>
          </div>
          <Tag color={statusColors[item.status]}>{item.status}</Tag>
        </div>
      ))}
    </div>
  );
}

function WeeklyList({ items, weeklyOnly }: { items: SyncScheduleItem[]; weeklyOnly?: boolean }) {
  return (
    <div className="sync-task__week-list">
      {items.map((item) => (
        <div key={item.id} className="sync-task__week-row">
          <strong>{weeklyOnly ? item.taskName : `${item.weekDay ?? "周任务"} ${scheduleTimeText(item.time)} · ${item.taskName}`}</strong>
          <div className="sync-task__time-sub">
            {weeklyOnly ? scheduleFrequencyText(item.frequency) : `${item.module} · ${scheduleFrequencyText(item.frequency)}`} · 自动同步
          </div>
        </div>
      ))}
    </div>
  );
}

function SyncTaskScheduleDrawer({
  open,
  initialTab,
  dayItems,
  weekItems,
  weeklyItems,
  truncated,
  unsupportedCount,
  onClose,
  onOpenGlobalLog,
}: SyncTaskScheduleDrawerProps) {
  const [tabOverride, setTabOverride] = useState<{
    initialTab: SyncScheduleTab;
    activeTab: SyncScheduleTab;
  }>();
  const activeTab = tabOverride?.initialTab === initialTab
    ? tabOverride.activeTab
    : initialTab;

  const closeDrawer = () => {
    setTabOverride(undefined);
    onClose();
  };

  const openGlobalLog = () => {
    setTabOverride(undefined);
    onOpenGlobalLog();
  };

  return (
    <Drawer
      className="sync-task__schedule-drawer"
      title="同步日程"
      width={560}
      open={open}
      destroyOnHidden
      onClose={closeDrawer}
      footer={(
        <Space className="sync-task__drawer-footer">
          <Button onClick={openGlobalLog}>查看全局日志</Button>
          <Button onClick={closeDrawer}>关闭</Button>
        </Space>
      )}
    >
      <div className="sync-task__schedule-toolbar">
        <Radio.Group
          optionType="button"
          buttonStyle="solid"
          value={activeTab}
          options={[
            { label: "今日安排", value: "day" },
            { label: "本周安排", value: "week" },
            { label: "只看周任务", value: "weeklyOnly" },
          ]}
          onChange={(event) => setTabOverride({
            initialTab,
            activeTab: event.target.value as SyncScheduleTab,
          })}
        />
        <Typography.Text type="secondary">按调度器 UTC Cron 计算中国时区的本周和今日安排；周视图每任务每天只显示首个触发。</Typography.Text>
        {unsupportedCount > 0 && <Typography.Text type="warning">有 {unsupportedCount} 个复杂 Cron 暂不能预览，请以调度器下次执行时间为准。</Typography.Text>}
      </div>
      {activeTab === "day" && <>
        {truncated && <Typography.Text type="warning">今日计划超过 500 项，仅展示前 500 项。</Typography.Text>}
        <ScheduleTimeline items={dayItems} />
      </>}
      {activeTab === "week" && <WeeklyList items={weekItems} />}
      {activeTab === "weeklyOnly" && <WeeklyList items={weeklyItems} weeklyOnly />}
    </Drawer>
  );
}

export default SyncTaskScheduleDrawer;
