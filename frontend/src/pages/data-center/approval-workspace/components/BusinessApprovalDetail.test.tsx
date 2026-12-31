import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import type { ApprovalDetail } from "../approvalTypes";
import BusinessApprovalDetail from "./BusinessApprovalDetail";

function render(approval_type: string, evidence: string) {
  const detail: ApprovalDetail = {
    id: "1", version: 1, business_ref: "sample", title: "测试申请", source_account_ref: "test",
    applicant_id: "1", status: "submitted", risk_level: "medium", amount: null,
    currency_code: null, submitted_at: null, reviewed_at: null, reviewed_by: null,
    can_review: false, requires_verification: false, current_case: null,
    data_changed: false, can_supplement: false,
    approval_type, evidence, snapshot: { msku: "SKU-123" }, events: [],
    applicant_name: "张三", reason: "等待素材",
  };
  return renderToStaticMarkup(<BusinessApprovalDetail detail={detail} />);
}

it("ARR-05 保留业务快照与原因，隐藏原始证据", () => {
  const html = render("arr05_reason", '{"base_key":"internal"}');
  expect(html).not.toContain("申请证据");
  expect(html).not.toContain("base_key");
  for (const value of ["SKU-123", "张三", "等待素材", "审批历史"]) expect(html).toContain(value);
});

it("采购审批继续展示证据", () => {
  const html = render("purchase_exception", "采购凭证");
  expect(html).toContain("申请证据");
  expect(html).toContain("采购凭证");
});
