/** 导入录成本的文件读写（xlsx 库），和组件分开放，组件文件只导出组件。 */
import * as XLSX from "xlsx";
import { IMPORT_HEADERS, type ImportRowInput } from "./orderReviewView";

/** 导入模板：表头一行 + 两行示例（合成值） */
export function downloadImportTemplate() {
  const sheet = XLSX.utils.aoa_to_sheet([
    [...IMPORT_HEADERS],
    ["SYN01", "SYN-001", "SP2026T0001", "", "", "29.00", "13.87", "", "按采购合同修正"],
    ["SYN01", "SYN-002", "", "", "900000000000000001", "21.93", "9.07", "6.50", "自发货补尾程"],
  ]);
  sheet["!cols"] = IMPORT_HEADERS.map((h) => ({ wch: h === "原因" ? 30 : h === "平台订单号" ? 22 : 14 }));
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, sheet, "录成本");
  XLSX.writeFile(book, "订单审核_录成本导入模板.xlsx");
}

/** 读上传的表格第一张工作表 → 行对象（按表头取值，全部当文字） */
export async function readImportFile(file: File): Promise<Partial<ImportRowInput>[]> {
  const book = XLSX.read(await file.arrayBuffer(), { type: "array" });
  const sheet = book.Sheets[book.SheetNames[0]];
  if (!sheet) return [];
  return XLSX.utils.sheet_to_json<Partial<ImportRowInput>>(sheet, { defval: "", raw: false });
}
