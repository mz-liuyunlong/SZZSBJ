import dayjs from "dayjs";
import { formatDateTime } from "@/shared/formatters/date";

export const adReportTasks = new Set([
  "walmartAdItemSpList",
  "walmartAdItemSbList",
  "walmartAdItemSvList",
  "walmartSpSearchTermList",
]);

const la = "America/Los_Angeles";

export function adBackfillWindow([start, end]: [string, string]) {
  const days = dayjs(end).diff(dayjs(start), "day") + 1;
  if (!(days >= 1 && days <= 31) || end > formatDateTime(new Date(), { timezone: la, format: "YYYY-MM-DD" })) {
    throw new Error("请选择最多 31 个洛杉矶业务日，结束日期不能晚于当地今天。");
  }
  const options = { timezone: la, format: "YYYY-MM-DDTHH:mm:ssZ" };
  return {
    window_start: formatDateTime(start + " 00:00:00", options),
    window_end: formatDateTime(end + " 23:59:59", options),
  };
}
