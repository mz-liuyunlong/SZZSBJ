import { describe, expect, it } from "vitest";
import { trackingReviewReasonLength, validTrackingReviewReason } from "./trackingReviewReason";
import source from "./NewProductPages.tsx?raw";

describe("tracking review reason", () => {
  it.each(["", "  \n\t　", "123456789", "12345 6789", "123456789\u0085"])("rejects %j", value => {
    expect(validTrackingReviewReason(value)).toBe(false);
  });
  it.each(["1234567890", "12345 67890", "销量持续下降需要继续优化", "123456789😀"])("accepts %j", value => {
    expect(validTrackingReviewReason(value)).toBe(true);
  });
  it("counts code points and non-blank characters", () => {
    expect(trackingReviewReasonLength("一 二\n三😀　")).toBe(4);
  });
  it("guards both submit paths and preserves historical read-only display", () => {
    expect(source.match(/if\(!validTrackingReviewReason\(note\)\)/g)).toHaveLength(2);
    expect(source).toContain("disabled={flowSaving || !validTrackingReviewReason(note)");
    expect(source).toContain("aria-required={!reviewReadOnly}");
    expect(source).toContain('reviewReadOnly ? "仅供查看" : `');
  });
});

// NP_TRACKING_INDEPENDENT_RESULT_V2
it("allows both final outcomes to save independently of purchase and permits unarchived results to be edited", () => {
  expect(source).toContain('!reviewReadOnly && ["打品成功","打品失败"].includes(trackingChosenResult)');
  expect(source).toContain('{label:"打品成功", value:"打品成功"}');
  expect(source).toContain('{label:"打品失败", value:"打品失败"}');
  expect(source).not.toContain('{label:"继续观察", value:"继续观察"}');
  expect(source).not.toContain('{label:"需要优化", value:"需要优化"}');
  expect(source).toContain('打品成功已确认，本次未申请采购');
  expect(source).not.toContain('打品结果已保存，请填写采购数量及备注');
  expect(source).toContain('const [applyPurchase,setApplyPurchase]=useState(false)');
  expect(source).toContain('同时提交采购申请');
  expect(source).toContain('确认结果并申请采购');
  expect(source).toContain('提交采购申请');
  expect(source).toContain('const reviewReadOnly = !p?.backend || Boolean(p.backend.trackingArchive?.archived);');
  expect(source).toContain('已归档，恢复后可修改');
  expect(source).toContain('修改打品结果');
  expect(source).not.toContain('成功或失败已锁定，不能修改');
});

it("treats a refresh error after a saved result as a refresh failure", () => {
  const block = source.slice(source.indexOf('const saveReview=async'), source.indexOf('const calculateGrade=async'));
  expect(block).toContain('await saveNewProductTrackingDecision(');
  expect(block).toContain('close();');
  expect(block).toContain('打品结果已保存，列表刷新失败，请刷新列表');
  expect(block).not.toContain('submitNewProductPurchase(');
});
