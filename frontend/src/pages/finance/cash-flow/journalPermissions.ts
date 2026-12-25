const events: Record<string, string> = {
  review1_undo: "review1-undo", review2_undo: "review2-undo",
  exclude: "exclude", unexclude: "unexclude",
  "review1_pass": "review1",
  "review1_reject": "reject1",
  "review2_pass": "review2",
  "review2_reject": "reject2",
  "set_text": "edit-text",
  "set_part_text": "edit-text",
  "set_category": "edit-category",
  "set_part_category": "edit-category",
  "attach_ref": "attach",
  "attach_part_ref": "attach",
  "detach_ref": "detach",
  "detach_part_ref": "detach",
  "set_cny": "set-cny",
  "confirm_fee": "confirm-fee",
  "split": "split",
  "unsplit": "unsplit"
};

const prefix = "action:finance:cash-flow:journal-";
export function journalGrants(keys: readonly string[]) {
  const admin = keys.includes("*");
  const can = (action: string) => Boolean(action) && (admin || keys.includes(prefix + action));
  const batch = ["exclude", "review1", "review2", "reject2", "edit-category", "pair"].some(can);
  const review = ["review1", "review2", "reject1", "reject2"].some(can);
  return { admin, can, batch, review, event: (kind: string) => Object.hasOwn(events, kind) && can(events[kind]),
    any: admin || keys.some((key) => key.startsWith(prefix)) };
}
