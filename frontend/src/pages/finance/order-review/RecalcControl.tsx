/**
 * 自动重算开关（重算修复 P0 的暂停 / 恢复，Rocky 2026-12-09：页面上自己恢复，不用找人调接口）。
 * 显示运行中 / 暂停中、排队和失败的期数（30 秒刷新一次）；有重算权限的人可以暂停 / 恢复，
 * 点之前二次确认。暂停时同步照常入队、录成本照常入队，只是后台不算；页面「重算」不受影响。
 */
import { useQuery } from "@tanstack/react-query";
import { Button, Popconfirm, Space, Tag, Tooltip, message } from "antd";
import { useState } from "react";
import { errorText, getRecalcControl, postRecalcControl } from "./orderReviewApi";
import { localTime } from "./orderReviewView";

const RECALC_CONTROL_KEY = ["finance-order-review", "recalc-control"] as const;

export default function RecalcControl({ canChange }: { canChange: boolean }) {
  const [messageApi, holder] = message.useMessage();
  const [busy, setBusy] = useState(false);
  // 拿不到（没权限 403 等）不重试、不再轮询，免得刷日志（审核 P3-1）
  const status = useQuery({
    queryKey: RECALC_CONTROL_KEY,
    queryFn: getRecalcControl,
    retry: false,
    refetchInterval: (query) => (query.state.error ? false : 30_000),
  });
  const data = status.data;
  if (!data || typeof data.paused !== "boolean") return null;
  const waiting = (data.queued ?? 0) + (data.running ?? 0);
  const action = data.paused ? "resume" : "pause";
  const toggle = async () => {
    setBusy(true);
    try {
      // 点确认前先取一次最新状态：别人刚改过就不再按旧状态发（审核 P3-2）
      const fresh = (await status.refetch()).data;
      if (!fresh || fresh.paused !== data.paused) {
        void messageApi.info(`自动重算刚被改成「${fresh?.paused ? "暂停中" : "运行中"}」，这次没有再改`);
        return;
      }
      await postRecalcControl(action, crypto.randomUUID());
      void messageApi.success(action === "resume" ? "已恢复自动重算，排队的期会一期一期算" : "已暂停自动重算（正在算的那一期会算完）");
      await status.refetch();
    } catch (e) {
      void messageApi.error(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const who = data.paused_at ? `${data.paused ? "暂停" : "恢复"}于 ${localTime(data.paused_at)}${data.paused_by ? `（${data.paused_by}）` : ""}` : "";
  const tip = [
    data.paused ? "自动重算已暂停：同步和录成本照常排队，后台不算；页面「重算」仍可用。" : "自动重算运行中：同步和录成本后变了的期排队，后台一期一期算。",
    who,
    data.oldest_requested_at ? `最早排队：${localTime(data.oldest_requested_at)}` : "",
  ].filter(Boolean).join("\n");
  return (
    <Space size={4}>
      {holder}
      <Tooltip title={<span style={{ whiteSpace: "pre-line" }}>{tip}</span>}>
        <Tag color={data.paused ? "orange" : "green"}>
          自动重算：{data.paused ? "暂停中" : "运行中"}{waiting ? ` · 排队 ${waiting} 期` : ""}{data.failed ? ` · 失败 ${data.failed} 期` : ""}
        </Tag>
      </Tooltip>
      {canChange && (
        <Popconfirm
          title={action === "resume" ? "恢复自动重算？" : "暂停自动重算？"}
          description={action === "resume" ? "排队的期会按顺序一期一期算。" : "正在算的那一期会算完，之后不再领新的期。"}
          okText={action === "resume" ? "恢复" : "暂停"}
          cancelText="取消"
          onConfirm={() => void toggle()}
        >
          <Button size="small" loading={busy}>{action === "resume" ? "恢复" : "暂停"}</Button>
        </Popconfirm>
      )}
    </Space>
  );
}
