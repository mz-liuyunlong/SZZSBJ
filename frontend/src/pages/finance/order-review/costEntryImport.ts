/** 导入录成本的文件读写（xlsx 库），和组件分开放，组件文件只导出组件。 */
import * as XLSX from "xlsx";
import { IMPORT_HEADERS, IMPORT_TEMPLATE_HEADERS } from "./orderReviewView";

/**
 * 导入模板（PR-B：只按订单录）：表头一行（带「必填」说明）+ 两行示例（合成值）。
 * 表格库免费版不能设字体颜色，必填写在表头文字里；上传时去掉括号说明再对列。
 */
export function downloadImportTemplate() {
  const headers = IMPORT_HEADERS.map((h) => IMPORT_TEMPLATE_HEADERS[h]);
  const sheet = XLSX.utils.aoa_to_sheet([
    headers,
    ["SYN01", "SYN-001", "900000000000000001", "29.00", "13.87", "", "按采购合同修正"],
    ["SYN01", "SYN-002", "129000000000000002", "21.93", "9.07", "6.50", "自发货补尾程（填的是采购订单号）"],
  ]);
  sheet["!cols"] = headers.map((h) => ({ wch: h.startsWith("订单号") ? 34 : h.startsWith("原因") ? 30 : 16 }));
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, sheet, "录成本");
  XLSX.writeFile(book, "订单审核_录成本导入模板.xlsx");
}

/** 读上传的表格第一张工作表 → 行对象（按表头取值，全部当文字） */
export async function readImportFile(file: File): Promise<Record<string, unknown>[]> {
  const book = XLSX.read(await file.arrayBuffer(), { type: "array" });
  const sheet = book.Sheets[book.SheetNames[0]];
  if (!sheet) return [];
  return XLSX.utils.sheet_to_json<Record<string, unknown>>(sheet, { defval: "", raw: false });
}
