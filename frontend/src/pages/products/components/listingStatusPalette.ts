// Presentation only: values and workflow protections are unchanged.
const listingStageTone: Record<string, string> = {
  "测品期": "test", "打品期": "launch-test", "启动期": "launch",
  "上升期": "rise", "稳定期": "stable", "下滑期": "decline", "滞销期": "slow",
  "断货期": "stockout", "修复期": "repair", "清货期": "clearance",
  "已归档": "neutral",
};
export const stageTone = (stage?: string | null) => listingStageTone[stage ?? ""] ?? "neutral";
export const listingGradeTone: Record<string, string> = {
  A: "green", B: "blue", C: "orange", D: "red", E: "purple",
};
