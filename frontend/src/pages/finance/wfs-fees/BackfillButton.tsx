import { Button, message, Tooltip } from "antd";
import { useState } from "react";
import { backendRequest } from "@/api/backendApi";
import WfsReportBackfillModal from "../../data-center/components/WfsReportBackfillModal";
import type { ApiBillPeriod } from "./wfsFeesApi";

type Config = { id: string; is_enabled: boolean };
type Preset = { stores: string[]; settlement?: [string, string]; storage?: [string, string] };

function common(rows: ApiBillPeriod[], kind: "period" | "storage"): [string, string] | undefined {
  const start = kind === "period" ? "period_start_date" : "storage_start_date";
  const end = kind === "period" ? "period_end_date" : "storage_end_date";
  const a = rows[0]?.[start],
    b = rows[0]?.[end];
  if (!a || !b || rows.some((p) => p[start] !== a || p[end] !== b)) return;
  if (kind === "period" && Date.parse(b) - Date.parse(a) >= 45 * 86400000) return;
  return [a, b];
}

export default function BackfillButton({
  enabled,
  periods,
  stores,
  onDone,
}: {
  enabled?: boolean;
  periods: ApiBillPeriod[];
  stores: string[];
  onDone: () => void;
}) {
  const [open, setOpen] = useState<{ id: string; preset: Preset }>();
  const [busy, setBusy] = useState(false);
  const [api, holder] = message.useMessage();
  async function start() {
    setBusy(true);
    try {
      const { data } = await backendRequest<{ items: Config[] }>(
        "/api/integrations/sync-configs?provider=walmart&interface_key=walmartWfsFeeReports&enabled=true&page=1&page_size=2",
      );
      if (data.items.length !== 1 || !data.items[0].is_enabled) {
        api.warning("请到任务中心确认唯一可用的 WFS 拉取配置");
        return;
      }
      setOpen({
        id: data.items[0].id,
        preset: {
          stores: periods.length ? [...new Set(periods.map((p) => p.store_id))] : stores,
          settlement: common(periods, "period"),
          storage: common(periods, "storage"),
        },
      });
    } catch {
      api.error("无法读取 WFS 拉取配置，请检查任务中心权限");
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {holder}
      <Tooltip
        title={
          enabled ? "带入已选店铺。账期不同时请在弹窗中选择范围，确认后提交。" : "任务中心的 WFS 费用报表拉取尚未开启"
        }
      >
        <Button disabled={!enabled} loading={busy} onClick={() => void start()}>
          指定补拉
        </Button>
      </Tooltip>
      {open && (
        <WfsReportBackfillModal
          configId={open.id}
          preset={open.preset}
          onCancel={() => setOpen(undefined)}
          onSubmitted={() => {
            setOpen(undefined);
            api.success("已提交补拉，请查看拉取记录");
            onDone();
          }}
        />
      )}
    </>
  );
}
