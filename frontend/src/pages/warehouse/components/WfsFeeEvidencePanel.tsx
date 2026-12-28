/** Read-only settlement evidence; all displayed money remains a candidate, not a profit posting. */
import { Alert, Button, Segmented, DatePicker, Descriptions, Drawer, Input, Modal, Space, Tag, Typography, message, type TablePaginationConfig } from "antd";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import ResizableColumnTitle from "@/components/report-table/ResizableColumnTitle";
import { REPORT_TABLE_DEFAULT_PAGE_SIZE, REPORT_TABLE_PAGE_SIZE_OPTIONS } from "@/components/report-table/pagination";
import { useEffect, useState } from "react";
import type { Dayjs } from "dayjs";
import { backendRequest } from "@/api/backendApi";
import * as XLSX from "xlsx";

type Money = string | number | null;
type RequestTransaction = { raw_json: string; fields: Record<string, string | null> };
type Mode = "orders" | "raw-pages";
type RawFieldMode = "valid" | "all" | "empty";
type Range = [Dayjs | null, Dayjs | null] | null;
interface Meta { page: number; page_size: number; total: number }
interface Snapshot {
  id: string; source_account_ref: string; store_id: string; item_id: string; msku: string;
  platform_order_no: string | null; sales_num: Money; actual_fee_amount: Money;
  currency_code: string; settlement_date: string | null; business_date_la: string;
  source_observed_at: string | null; collection_id: string | null;
  collection_status: string | null; wfs_scope_status: string | null;
  source_raw_request_ref_id: string | null;
}
interface FeeRow extends Snapshot {
  local_sku: string | null; store_name: string | null; snapshot_count: number; version_count: number;
  sale_date: string | null; matched_order_quantity: Money; stored_expected_unit: Money;
  stored_expected_total: Money; candidate_fee_difference: Money;
  actual_unit: Money; match_status: string;
}
interface RawPage {
  id: string; run_id: string; source_account_ref: string; store_id: string | null;
  start_date: string | null; end_date: string | null; page_no: string | null;
  received_at: string; is_success: boolean; response_count: number | null;
  http_status: number | null; provider_code: string | null; storage_mode: string;
  payload_available: boolean;
}
interface RawDetail extends RawPage { transactions: RequestTransaction[]; payload: unknown; payload_text: string | null }
interface RawTransaction {
  request_id: string; run_id: string; source_account_ref: string; request_store_id: string | null;
  request_page_no: string | null; received_at: string; is_success: boolean; ordinal: number;
  raw_json: string; fields: Record<string, string | null>;
}
interface RawTxn {
  key: string; uid: string; store: string; order: string; sku: string;
  date: string; transaction: string; fulfilment: string; currency: string;
  quantity: string; fee: string; original: string;
}
interface Filters { store: string; keyword: string; settlement: Range; sale: Range }
const ROOT = "/api/warehouse/wfs-fee-evidence";
const emptyFilters = (): Filters => ({ store: "", keyword: "", settlement: null, sale: null });
const shown = (value: unknown) => value === null || value === undefined || value === "" ? "—" : String(value);
const money = (value: unknown) => value == null ? "—" : Number(value).toFixed(4);
const label: Record<string, string> = {
  snapshot_conflict: "快照冲突", order_unmatched: "订单未匹配", order_ambiguous: "订单日期不唯一",
  unverified_fee: "费用待核实", uncertain_standard: "标准费用待核实",
  quantity_mismatch: "数量不一致", matched_candidate: "订单匹配候选",
};
function transactionRows(rows: RequestTransaction[] = []): RawTxn[] {
  return rows.map(({ fields: f, raw_json }, index) => ({
    key: String(index), uid: shown(f["/uniqueId"]), store: shown(f["/storeId"]),
    order: shown(f["/platformOrderNo"]), sku: shown(f["/msku"]),
    date: shown(f["/settlementTime"] ?? f["/settlementDate"]),
    transaction: shown(f["/transactionType"]),
    fulfilment: shown(f["/fulfilmentType"] ?? f["/fulfillmentType"]),
    currency: shown(f["/currency"] ?? f["/currencyCode"]),
    quantity: shown(f["/profitItems/commonSalesVolume"]),
    fee: shown(f["/profitItems/walmartWfsDeliveryFee"]), original: raw_json,
  }));
}
function queryParams(filters: Filters, page: number, size: number, mode: Mode) {
  const p = new URLSearchParams({ page: String(page), page_size: String(size) });
  if (filters.store.trim()) p.set("store_id", filters.store.trim());
  if (filters.keyword.trim()) p.set("keyword", filters.keyword.trim());
  for (const [name, range] of [["settlement", filters.settlement], ["sale", mode === "orders" ? filters.sale : null]] as const) {
    if (range?.[0]) p.set(`${name}_start`, range[0].format("YYYY-MM-DD"));
    if (range?.[1]) p.set(`${name}_end`, range[1].format("YYYY-MM-DD"));
  }
  return p.toString();
}
function exportRows(name: string, rows: Record<string, unknown>[]) {
  // String fields are written as literal XLSX strings, not formula objects.
  const workbook = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(workbook, XLSX.utils.json_to_sheet(rows), "明细");
  XLSX.writeFile(workbook, `${name}.xlsx`);
}
function feeExport(row: FeeRow): Record<string, unknown> {
  return { 账号: row.source_account_ref, 店铺: row.store_name ?? row.store_id, 店铺ID: row.store_id,
    SKU: row.local_sku ?? "", MSKU: row.msku, ItemID: row.item_id, 订单号: row.platform_order_no ?? "",
    销售日期: row.sale_date ?? "", 结算日期: row.settlement_date ?? "", 接口数量: row.sales_num,
    匹配订单数量: row.matched_order_quantity, 账面标准单价USD: row.stored_expected_unit, 账面标准总价USD: row.stored_expected_total,
    候选费用差额USD: row.candidate_fee_difference,
    最新快照实际单价USD: row.actual_unit, 最新快照实际总价USD: row.actual_fee_amount,
    币种: row.currency_code, 快照数: row.snapshot_count, 金额版本数: row.version_count,
    状态: label[row.match_status] ?? row.match_status, 批次状态: row.collection_status,
    WFS范围: row.wfs_scope_status, 原始请求ID: row.source_raw_request_ref_id };
}
const rawLabels: Record<string, string> = {
  "/storeName": "店铺名称",
  "/storeId": "店铺ID",
  "/platformName": "平台名称",
  "/platformCode": "平台代码",
  "/country": "国家",
  "/area": "区域",
  "/localSku": "本地SKU",
  "/msku": "MSKU",
  "/mskuId": "MSKU编号",
  "/asin": "ASIN",
  "/skc": "SKC",
  "/spuId": "SPU编号",
  "/productName": "产品名称",
  "/brand": "品牌",
  "/category": "商品类目",
  "/developer": "开发人员",
  "/platformOrderNo": "平台订单号",
  "/orderItemNo": "订单明细编号",
  "/stockOrderNo": "备货单号",
  "/packageNo": "包裹单号",
  "/waybillNo": "物流运单号",
  "/uniqueId": "原始交易ID",
  "/hasOriginalOrder": "是否存在原始订单",
  "/transactionType": "交易类型",
  "/fulfilmentType": "履约类型",
  "/purchaseDate": "购买日期",
  "/purchaseTime": "购买时间",
  "/shipmentDate": "发货日期",
  "/shipmentTime": "发货时间",
  "/settlementTime": "结算时间",
  "/originSettlementTime": "原始结算时间",
  "/currency": "币种",
  "/currencyIcon": "货币符号",
  "/costSource": "成本来源",
  "/profitItems/commonSalesVolume": "通用销售数量",
  "/profitItems/salesVolume": "销售数量",
  "/profitItems/commonRefundVolume": "通用退款数量",
  "/profitItems/refundVolume": "退款数量",
  "/profitItems/returnVolume": "退货数量",
  "/profitItems/reshipmentVolume": "补发数量",
  "/profitItems/manualAddVolume": "手动增加数量",
  "/profitItems/commonProductAmount": "商品销售金额",
  "/profitItems/commonProductAmountRefund": "商品金额退款",
  "/profitItems/salesAmount": "销售金额",
  "/profitItems/salesRevenue": "销售收入",
  "/profitItems/salesSummary": "销售汇总",
  "/profitItems/platformIncome": "平台收入",
  "/profitItems/incomeRefund": "收入退款",
  "/profitItems/otherIncome": "其他收入",
  "/profitItems/buyerFreight": "买家运费",
  "/profitItems/commonBuyerFreight": "通用买家运费",
  "/profitItems/commonBuyerFreightRefund": "买家运费退款",
  "/profitItems/freightSubsidy": "运费补贴",
  "/profitItems/commonPlatformDiscount": "平台折扣",
  "/profitItems/commonPlatformDiscountRefund": "平台折扣退款",
  "/profitItems/commonSellerDiscount": "卖家折扣",
  "/profitItems/commonSellerDiscountRefund": "卖家折扣退款",
  "/profitItems/promotionDiscount": "促销折扣",
  "/profitItems/walmartPromotionSubsidy": "沃尔玛促销补贴",
  "/profitItems/platformCommission": "平台佣金",
  "/profitItems/walmartProductCommission": "沃尔玛商品佣金",
  "/profitItems/walmartProductCommissionRefund": "商品佣金退款",
  "/profitItems/walmartProductCommissionDiscount": "商品佣金折扣",
  "/profitItems/walmartCommissionAdjustment": "佣金调整",
  "/profitItems/walmartCommissionChange": "佣金变更",
  "/profitItems/walmartCommissionSubsidyRefund": "佣金补贴退款",
  "/profitItems/walmartShippingCommission": "运费佣金",
  "/profitItems/walmartShippingCommissionRefund": "运费佣金退款",
  "/profitItems/walmartWfsDeliveryFee": "WFS配送费",
  "/profitItems/walmartWfsCrossBorderDeliveryFee": "WFS跨境配送费",
  "/profitItems/walmartWfsFulfillmentFeeDiscount": "WFS履约费折扣",
  "/profitItems/walmartWfsFirstMileShippingFee": "WFS头程运输费",
  "/profitItems/walmartWfsShippingPackagingFee": "WFS运输包装费",
  "/profitItems/walmartWfsStorageFee": "WFS仓储费",
  "/profitItems/walmartWfsLongTermStorageFee": "WFS长期仓储费",
  "/profitItems/walmartWfsReturnDeliveryFee": "WFS退货配送费",
  "/profitItems/walmartWfsReturnProcessingFee": "WFS退货处理费",
  "/profitItems/walmartWfsReturnDisposalFee": "WFS退货弃置费",
  "/profitItems/walmartWfsDisposalFee": "WFS弃置费",
  "/profitItems/walmartWfsRemovalFee": "WFS移除费",
  "/profitItems/walmartWfsInventoryReturnToSellerFee": "WFS库存退回卖家费用",
  "/profitItems/walmartWfsInventoryDamage": "WFS库存损坏款项",
  "/profitItems/walmartWfsInventoryLoss": "WFS库存丢失款项",
  "/profitItems/walmartWfsInventoryRecovery": "WFS库存追回款项",
  "/profitItems/walmartWfsWarehouseTransferFee": "WFS仓库调拨费",
  "/profitItems/walmartWfsWarehouseTransferHandlingFee": "WFS仓库调拨处理费",
  "/profitItems/walmartWfsDeductionAdjustment": "WFS扣款调整",
  "/profitItems/walmartWfsRefundAdjustment": "WFS退款调整",
  "/profitItems/walmartWfsMultichannelLogisticsFee": "WFS多渠道物流费",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaid": "WFS多渠道物流预付款",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaidAdjustment": "WFS多渠道物流预付款调整",
  "/profitItems/walmartWfsMultichannelReturnLogisticsFee": "WFS多渠道退货物流费",
  "/profitItems/walmartWfsMultichannelReturnFeeAdjustment": "WFS多渠道退货费用调整",
  "/profitItems/walmartOversizeSurchargeAdjustment": "超大件附加费调整",
  "/profitItems/walmartOversizeSurchargeRefund": "超大件附加费退款",
  "/profitItems/storageFee": "仓储费",
  "/profitItems/storageLogisticsFee": "仓储物流费",
  "/profitItems/platformDeliveryFee": "平台配送费",
  "/profitItems/thirdPartyDeliveryFee": "第三方配送费",
  "/profitItems/multiChannelLogisticsFee": "多渠道物流费",
  "/profitItems/otherLogisticsFee": "其他物流费",
  "/profitItems/walmartWmscLogisticsServiceFee": "WMSC物流服务费",
  "/profitItems/walmartBuyerReturnShippingFee": "买家退货运费",
  "/profitItems/walmartCarrierProtectionFee": "承运商保障费",
  "/profitItems/walmartDeliverySignatureServiceFee": "配送签收服务费",
  "/profitItems/walmartGlobalLabelServiceFee": "全球面单服务费",
  "/profitItems/walmartLabelServiceFee": "面单服务费",
  "/profitItems/walmartUnusedLabelRefund": "未使用面单退款",
  "/profitItems/walmartShippingInsurance": "运输保险费",
  "/profitItems/walmartShippingInsuranceClaim": "运输保险理赔",
  "/profitItems/walmartShippingInsuranceReturn": "运输保险退回款",
  "/profitItems/walmartReturnProcessingFee": "退货处理费",
  "/profitItems/walmartReturnUnsignedProcessingFee": "退货未签收处理费",
  "/profitItems/walmartWalmartReturnServiceFee": "沃尔玛退货服务费",
  "/profitItems/walmartRefundAdjustment": "退款调整",
  "/profitItems/walmartRefundCareReversal": "退款保障冲销",
  "/profitItems/walmartReturnDeliveryFeeReversal": "退货配送费冲销",
  "/profitItems/walmartReturnRefundReversal": "退货退款冲销",
  "/profitItems/walmartReturnDisputeReversal": "退货争议款项冲销",
  "/profitItems/walmartDisputeReturnDeliveryFeeReversal": "争议退货配送费冲销",
  "/profitItems/walmartBuyerCreditCardChargebackDispute": "买家信用卡拒付争议",
  "/profitItems/feeRefund": "费用退款",
  "/profitItems/walmartBillReversal": "账单冲销",
  "/profitItems/buyerTax": "买家税费",
  "/profitItems/commonProductTax": "商品税费",
  "/profitItems/commonProductTaxRefund": "商品税费退款",
  "/profitItems/commonProductTaxPayment": "商品税费缴纳",
  "/profitItems/commonFreightTax": "运费税费",
  "/profitItems/commonFreightTaxRefund": "运费税费退款",
  "/profitItems/commonShippingTaxPayment": "运费税费缴纳",
  "/profitItems/commonOtherTaxFee": "其他税费",
  "/profitItems/commonOtherTaxFeeRefund": "其他税费退款",
  "/profitItems/commonOtherTaxPayment": "其他税费缴纳",
  "/profitItems/walmartProductTaxPaymentRefund": "商品税费缴纳退款",
  "/profitItems/walmartShippingTaxPaymentRefund": "运费税费缴纳退款",
  "/profitItems/walmartOtherTaxPaymentRefund": "其他税费缴纳退款",
  "/profitItems/walmartCaliforniaMattressDisposalFee": "加州床垫回收费",
  "/profitItems/platformTax": "平台税费",
  "/profitItems/tax": "税费汇总",
  "/profitItems/advertisingFee": "广告费",
  "/profitItems/walmartProductAdvertisingFee": "沃尔玛商品广告费",
  "/profitItems/walmartProductAdvertisingCreditCardCharge": "商品广告信用卡扣款",
  "/profitItems/walmartSemPromotionFee": "SEM推广费",
  "/profitItems/affiliateMarketingFee": "联盟营销费",
  "/profitItems/customPromotionFee": "自定义推广费",
  "/profitItems/operationPromotionFee": "运营推广费",
  "/profitItems/otherPromotionFee": "其他推广费",
  "/profitItems/promotionCommissionFee": "推广佣金",
  "/profitItems/promotionPrincipalFee": "推广本金费用",
  "/profitItems/walmartPlatformReviewInvitationFee": "平台评价邀请费",
  "/profitItems/walmartSocialCommerceCreatorCollaboration": "社交电商创作者合作费",
  "/profitItems/platformCompensation": "平台赔偿",
  "/profitItems/logisticsCompensation": "物流赔偿",
  "/profitItems/platformSubsidy": "平台补贴",
  "/profitItems/walmartPlatformSupport": "沃尔玛平台支持款项",
  "/profitItems/walmartWalmartSalesIncentive": "沃尔玛销售激励",
  "/profitItems/walmartLostDeductionRecovery": "损失扣款追回",
  "/profitItems/platformAdjustmentFee": "平台调整费用",
  "/profitItems/platformPenalty": "平台罚款",
  "/profitItems/platformServiceFee": "平台服务费",
  "/profitItems/platformOtherFee": "平台其他费用",
  "/profitItems/commonOrderOtherFee": "订单其他费用",
  "/profitItems/commonOrderOtherFeeRefund": "订单其他费用退款",
  "/profitItems/walmartActiveWithdrawalFee": "主动提款手续费",
  "/profitItems/walmartPaymentPlatformError": "支付平台错误款项",
  "/profitItems/walmartMiscellaneousFee": "沃尔玛杂项费用",
  "/profitItems/walmartOtherFee": "沃尔玛其他费用",
  "/profitItems/walmartOtherType": "沃尔玛其他类型款项",
  "/profitItems/walmartOtherTypeRefund": "沃尔玛其他类型退款",
  "/profitItems/platformFee": "平台费用汇总",
  "/profitItems/productCost": "商品成本",
  "/profitItems/purchaseCostAmount": "采购成本金额",
  "/profitItems/firstLegCost": "头程成本",
  "/profitItems/headCostAmount": "头程成本金额",
  "/profitItems/tailCostAmount": "尾程成本金额",
  "/profitItems/otherCost": "其他成本",
  "/profitItems/otherCostAmount": "其他成本金额",
  "/profitItems/cost": "成本",
  "/profitItems/costSubtotal": "成本小计",
  "/profitItems/exchangeGainLoss": "汇兑损益",
  "/profitItems/platformSettlement": "平台结算金额",
  "/profitItems/profit": "利润",
  "/profitItems/profitAmount": "利润金额",
  "/profitItems/profitMargin": "利润率",
  "/profitItems/profitMarginDenominator": "利润率计算分母",
  "/itemId": "商品ID",
  "/productId": "产品ID",
  "/itemName": "商品名称",
  "/title": "商品标题",
  "/sku": "SKU",
  "/orderId": "订单ID",
  "/orderNo": "订单号",
  "/orderItemId": "订单明细ID",
  "/transactionId": "交易ID",
  "/fulfillmentType": "履约方式",
  "/orderTime": "下单时间",
  "/orderDate": "下单日期",
  "/saleDate": "销售日期",
  "/transactionTime": "交易时间",
  "/settlementDate": "结算日期",
  "/originSettlementDate": "原始结算日期",
  "/refundTime": "退款时间",
  "/refundDate": "退款日期",
  "/deliveryTime": "配送时间",
  "/deliveryDate": "配送日期",
  "/currencyCode": "币种代码",
  "/quantity": "数量",
  "/profitItems/walmartProductPrice": "沃尔玛商品价格"
};

const rawPriority = [
  "/storeName",
  "/storeId",
  "/platformName",
  "/platformCode",
  "/country",
  "/area",
  "/localSku",
  "/msku",
  "/mskuId",
  "/asin",
  "/skc",
  "/spuId",
  "/productName",
  "/brand",
  "/category",
  "/developer",
  "/platformOrderNo",
  "/orderItemNo",
  "/stockOrderNo",
  "/packageNo",
  "/waybillNo",
  "/uniqueId",
  "/hasOriginalOrder",
  "/transactionType",
  "/fulfilmentType",
  "/purchaseDate",
  "/purchaseTime",
  "/shipmentDate",
  "/shipmentTime",
  "/settlementTime",
  "/originSettlementTime",
  "/currency",
  "/currencyIcon",
  "/costSource",
  "/profitItems/commonSalesVolume",
  "/profitItems/salesVolume",
  "/profitItems/commonRefundVolume",
  "/profitItems/refundVolume",
  "/profitItems/returnVolume",
  "/profitItems/reshipmentVolume",
  "/profitItems/manualAddVolume",
  "/profitItems/commonProductAmount",
  "/profitItems/commonProductAmountRefund",
  "/profitItems/salesAmount",
  "/profitItems/salesRevenue",
  "/profitItems/salesSummary",
  "/profitItems/platformIncome",
  "/profitItems/incomeRefund",
  "/profitItems/otherIncome",
  "/profitItems/buyerFreight",
  "/profitItems/commonBuyerFreight",
  "/profitItems/commonBuyerFreightRefund",
  "/profitItems/freightSubsidy",
  "/profitItems/commonPlatformDiscount",
  "/profitItems/commonPlatformDiscountRefund",
  "/profitItems/commonSellerDiscount",
  "/profitItems/commonSellerDiscountRefund",
  "/profitItems/promotionDiscount",
  "/profitItems/walmartPromotionSubsidy",
  "/profitItems/platformCommission",
  "/profitItems/walmartProductCommission",
  "/profitItems/walmartProductCommissionRefund",
  "/profitItems/walmartProductCommissionDiscount",
  "/profitItems/walmartCommissionAdjustment",
  "/profitItems/walmartCommissionChange",
  "/profitItems/walmartCommissionSubsidyRefund",
  "/profitItems/walmartShippingCommission",
  "/profitItems/walmartShippingCommissionRefund",
  "/profitItems/walmartWfsDeliveryFee",
  "/profitItems/walmartWfsCrossBorderDeliveryFee",
  "/profitItems/walmartWfsFulfillmentFeeDiscount",
  "/profitItems/walmartWfsFirstMileShippingFee",
  "/profitItems/walmartWfsShippingPackagingFee",
  "/profitItems/walmartWfsStorageFee",
  "/profitItems/walmartWfsLongTermStorageFee",
  "/profitItems/walmartWfsReturnDeliveryFee",
  "/profitItems/walmartWfsReturnProcessingFee",
  "/profitItems/walmartWfsReturnDisposalFee",
  "/profitItems/walmartWfsDisposalFee",
  "/profitItems/walmartWfsRemovalFee",
  "/profitItems/walmartWfsInventoryReturnToSellerFee",
  "/profitItems/walmartWfsInventoryDamage",
  "/profitItems/walmartWfsInventoryLoss",
  "/profitItems/walmartWfsInventoryRecovery",
  "/profitItems/walmartWfsWarehouseTransferFee",
  "/profitItems/walmartWfsWarehouseTransferHandlingFee",
  "/profitItems/walmartWfsDeductionAdjustment",
  "/profitItems/walmartWfsRefundAdjustment",
  "/profitItems/walmartWfsMultichannelLogisticsFee",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaid",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaidAdjustment",
  "/profitItems/walmartWfsMultichannelReturnLogisticsFee",
  "/profitItems/walmartWfsMultichannelReturnFeeAdjustment",
  "/profitItems/walmartOversizeSurchargeAdjustment",
  "/profitItems/walmartOversizeSurchargeRefund",
  "/profitItems/storageFee",
  "/profitItems/storageLogisticsFee",
  "/profitItems/platformDeliveryFee",
  "/profitItems/thirdPartyDeliveryFee",
  "/profitItems/multiChannelLogisticsFee",
  "/profitItems/otherLogisticsFee",
  "/profitItems/walmartWmscLogisticsServiceFee",
  "/profitItems/walmartBuyerReturnShippingFee",
  "/profitItems/walmartCarrierProtectionFee",
  "/profitItems/walmartDeliverySignatureServiceFee",
  "/profitItems/walmartGlobalLabelServiceFee",
  "/profitItems/walmartLabelServiceFee",
  "/profitItems/walmartUnusedLabelRefund",
  "/profitItems/walmartShippingInsurance",
  "/profitItems/walmartShippingInsuranceClaim",
  "/profitItems/walmartShippingInsuranceReturn",
  "/profitItems/walmartReturnProcessingFee",
  "/profitItems/walmartReturnUnsignedProcessingFee",
  "/profitItems/walmartWalmartReturnServiceFee",
  "/profitItems/walmartRefundAdjustment",
  "/profitItems/walmartRefundCareReversal",
  "/profitItems/walmartReturnDeliveryFeeReversal",
  "/profitItems/walmartReturnRefundReversal",
  "/profitItems/walmartReturnDisputeReversal",
  "/profitItems/walmartDisputeReturnDeliveryFeeReversal",
  "/profitItems/walmartBuyerCreditCardChargebackDispute",
  "/profitItems/feeRefund",
  "/profitItems/walmartBillReversal",
  "/profitItems/buyerTax",
  "/profitItems/commonProductTax",
  "/profitItems/commonProductTaxRefund",
  "/profitItems/commonProductTaxPayment",
  "/profitItems/commonFreightTax",
  "/profitItems/commonFreightTaxRefund",
  "/profitItems/commonShippingTaxPayment",
  "/profitItems/commonOtherTaxFee",
  "/profitItems/commonOtherTaxFeeRefund",
  "/profitItems/commonOtherTaxPayment",
  "/profitItems/walmartProductTaxPaymentRefund",
  "/profitItems/walmartShippingTaxPaymentRefund",
  "/profitItems/walmartOtherTaxPaymentRefund",
  "/profitItems/walmartCaliforniaMattressDisposalFee",
  "/profitItems/platformTax",
  "/profitItems/tax",
  "/profitItems/advertisingFee",
  "/profitItems/walmartProductAdvertisingFee",
  "/profitItems/walmartProductAdvertisingCreditCardCharge",
  "/profitItems/walmartSemPromotionFee",
  "/profitItems/affiliateMarketingFee",
  "/profitItems/customPromotionFee",
  "/profitItems/operationPromotionFee",
  "/profitItems/otherPromotionFee",
  "/profitItems/promotionCommissionFee",
  "/profitItems/promotionPrincipalFee",
  "/profitItems/walmartPlatformReviewInvitationFee",
  "/profitItems/walmartSocialCommerceCreatorCollaboration",
  "/profitItems/platformCompensation",
  "/profitItems/logisticsCompensation",
  "/profitItems/platformSubsidy",
  "/profitItems/walmartPlatformSupport",
  "/profitItems/walmartWalmartSalesIncentive",
  "/profitItems/walmartLostDeductionRecovery",
  "/profitItems/platformAdjustmentFee",
  "/profitItems/platformPenalty",
  "/profitItems/platformServiceFee",
  "/profitItems/platformOtherFee",
  "/profitItems/commonOrderOtherFee",
  "/profitItems/commonOrderOtherFeeRefund",
  "/profitItems/walmartActiveWithdrawalFee",
  "/profitItems/walmartPaymentPlatformError",
  "/profitItems/walmartMiscellaneousFee",
  "/profitItems/walmartOtherFee",
  "/profitItems/walmartOtherType",
  "/profitItems/walmartOtherTypeRefund",
  "/profitItems/platformFee",
  "/profitItems/productCost",
  "/profitItems/purchaseCostAmount",
  "/profitItems/firstLegCost",
  "/profitItems/headCostAmount",
  "/profitItems/tailCostAmount",
  "/profitItems/otherCost",
  "/profitItems/otherCostAmount",
  "/profitItems/cost",
  "/profitItems/costSubtotal",
  "/profitItems/exchangeGainLoss",
  "/profitItems/platformSettlement",
  "/profitItems/profit",
  "/profitItems/profitAmount",
  "/profitItems/profitMargin",
  "/profitItems/profitMarginDenominator",
  "/itemId",
  "/productId",
  "/itemName",
  "/title",
  "/sku",
  "/orderId",
  "/orderNo",
  "/orderItemId",
  "/transactionId",
  "/fulfillmentType",
  "/orderTime",
  "/orderDate",
  "/saleDate",
  "/transactionTime",
  "/settlementDate",
  "/originSettlementDate",
  "/refundTime",
  "/refundDate",
  "/deliveryTime",
  "/deliveryDate",
  "/currencyCode",
  "/quantity",
  "/profitItems/walmartProductPrice"
];

// Fixed display policy based on reviewed provider fields.
const RAW_DEFAULT_HIDDEN = new Set<string>([
  "/asin",
  "/brand",
  "/costSource",
  "/orderItemNo",
  "/originSettlementTime",
  "/packageNo",
  "/shipmentDate",
  "/skc",
  "/stockOrderNo",
  "/waybillNo",
  "/profitItems/advertisingFee",
  "/profitItems/affiliateMarketingFee",
  "/profitItems/buyerFreight",
  "/profitItems/buyerTax",
  "/profitItems/commonBuyerFreight",
  "/profitItems/commonBuyerFreightRefund",
  "/profitItems/commonFreightTax",
  "/profitItems/commonFreightTaxRefund",
  "/profitItems/commonOrderOtherFee",
  "/profitItems/commonOrderOtherFeeRefund",
  "/profitItems/commonOtherTaxFee",
  "/profitItems/commonOtherTaxFeeRefund",
  "/profitItems/commonOtherTaxPayment",
  "/profitItems/commonPlatformDiscount",
  "/profitItems/commonPlatformDiscountRefund",
  "/profitItems/commonProductAmount",
  "/profitItems/commonProductAmountRefund",
  "/profitItems/commonProductTax",
  "/profitItems/commonProductTaxPayment",
  "/profitItems/commonProductTaxRefund",
  "/profitItems/commonRefundVolume",
  "/profitItems/commonSalesVolume",
  "/profitItems/commonSellerDiscount",
  "/profitItems/commonSellerDiscountRefund",
  "/profitItems/commonShippingTaxPayment",
  "/profitItems/cost",
  "/profitItems/costSubtotal",
  "/profitItems/customPromotionFee",
  "/profitItems/exchangeGainLoss",
  "/profitItems/feeRefund",
  "/profitItems/firstLegCost",
  "/profitItems/freightSubsidy",
  "/profitItems/headCostAmount",
  "/profitItems/incomeRefund",
  "/profitItems/logisticsCompensation",
  "/profitItems/manualAddVolume",
  "/profitItems/multiChannelLogisticsFee",
  "/profitItems/operationPromotionFee",
  "/profitItems/otherCost",
  "/profitItems/otherCostAmount",
  "/profitItems/otherIncome",
  "/profitItems/otherLogisticsFee",
  "/profitItems/otherPromotionFee",
  "/profitItems/platformAdjustmentFee",
  "/profitItems/platformCommission",
  "/profitItems/platformCompensation",
  "/profitItems/platformFee",
  "/profitItems/platformIncome",
  "/profitItems/platformOtherFee",
  "/profitItems/platformPenalty",
  "/profitItems/platformServiceFee",
  "/profitItems/platformSubsidy",
  "/profitItems/platformTax",
  "/profitItems/productCost",
  "/profitItems/profitMarginDenominator",
  "/profitItems/promotionCommissionFee",
  "/profitItems/promotionDiscount",
  "/profitItems/promotionPrincipalFee",
  "/profitItems/purchaseCostAmount",
  "/profitItems/refundVolume",
  "/profitItems/reshipmentVolume",
  "/profitItems/returnVolume",
  "/profitItems/salesAmount",
  "/profitItems/salesRevenue",
  "/profitItems/salesSummary",
  "/profitItems/salesVolume",
  "/profitItems/storageFee",
  "/profitItems/tailCostAmount",
  "/profitItems/tax",
  "/profitItems/thirdPartyDeliveryFee",
  "/profitItems/walmartActiveWithdrawalFee",
  "/profitItems/walmartBillReversal",
  "/profitItems/walmartBuyerCreditCardChargebackDispute",
  "/profitItems/walmartBuyerReturnShippingFee",
  "/profitItems/walmartCaliforniaMattressDisposalFee",
  "/profitItems/walmartCarrierProtectionFee",
  "/profitItems/walmartCommissionAdjustment",
  "/profitItems/walmartCommissionChange",
  "/profitItems/walmartCommissionSubsidyRefund",
  "/profitItems/walmartDeliverySignatureServiceFee",
  "/profitItems/walmartDisputeReturnDeliveryFeeReversal",
  "/profitItems/walmartGlobalLabelServiceFee",
  "/profitItems/walmartLabelServiceFee",
  "/profitItems/walmartLostDeductionRecovery",
  "/profitItems/walmartMiscellaneousFee",
  "/profitItems/walmartOtherFee",
  "/profitItems/walmartOtherTaxPaymentRefund",
  "/profitItems/walmartOtherType",
  "/profitItems/walmartOtherTypeRefund",
  "/profitItems/walmartOversizeSurchargeAdjustment",
  "/profitItems/walmartOversizeSurchargeRefund",
  "/profitItems/walmartPaymentPlatformError",
  "/profitItems/walmartPlatformReviewInvitationFee",
  "/profitItems/walmartPlatformSupport",
  "/profitItems/walmartProductAdvertisingCreditCardCharge",
  "/profitItems/walmartProductAdvertisingFee",
  "/profitItems/walmartProductCommission",
  "/profitItems/walmartProductCommissionDiscount",
  "/profitItems/walmartProductCommissionRefund",
  "/profitItems/walmartProductTaxPaymentRefund",
  "/profitItems/walmartPromotionSubsidy",
  "/profitItems/walmartRefundAdjustment",
  "/profitItems/walmartRefundCareReversal",
  "/profitItems/walmartReturnDeliveryFeeReversal",
  "/profitItems/walmartReturnDisputeReversal",
  "/profitItems/walmartReturnProcessingFee",
  "/profitItems/walmartReturnRefundReversal",
  "/profitItems/walmartReturnUnsignedProcessingFee",
  "/profitItems/walmartSemPromotionFee",
  "/profitItems/walmartShippingCommission",
  "/profitItems/walmartShippingCommissionRefund",
  "/profitItems/walmartShippingInsurance",
  "/profitItems/walmartShippingInsuranceClaim",
  "/profitItems/walmartShippingInsuranceReturn",
  "/profitItems/walmartShippingTaxPaymentRefund",
  "/profitItems/walmartSocialCommerceCreatorCollaboration",
  "/profitItems/walmartUnusedLabelRefund",
  "/profitItems/walmartWalmartReturnServiceFee",
  "/profitItems/walmartWalmartSalesIncentive",
  "/profitItems/walmartWfsCrossBorderDeliveryFee",
  "/profitItems/walmartWfsDeductionAdjustment",
  "/profitItems/walmartWfsDisposalFee",
  "/profitItems/walmartWfsFirstMileShippingFee",
  "/profitItems/walmartWfsFulfillmentFeeDiscount",
  "/profitItems/walmartWfsInventoryDamage",
  "/profitItems/walmartWfsInventoryLoss",
  "/profitItems/walmartWfsInventoryRecovery",
  "/profitItems/walmartWfsInventoryReturnToSellerFee",
  "/profitItems/walmartWfsLongTermStorageFee",
  "/profitItems/walmartWfsMultichannelLogisticsFee",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaid",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaidAdjustment",
  "/profitItems/walmartWfsMultichannelReturnFeeAdjustment",
  "/profitItems/walmartWfsMultichannelReturnLogisticsFee",
  "/profitItems/walmartWfsRefundAdjustment",
  "/profitItems/walmartWfsRemovalFee",
  "/profitItems/walmartWfsReturnDeliveryFee",
  "/profitItems/walmartWfsReturnDisposalFee",
  "/profitItems/walmartWfsReturnProcessingFee",
  "/profitItems/walmartWfsShippingPackagingFee",
  "/profitItems/walmartWfsStorageFee",
  "/profitItems/walmartWfsWarehouseTransferFee",
  "/profitItems/walmartWfsWarehouseTransferHandlingFee",
  "/profitItems/walmartWmscLogisticsServiceFee"
]);

const RAW_KNOWN_FIELDS: string[] = [
  "/area",
  "/category",
  "/country",
  "/currency",
  "/currencyIcon",
  "/developer",
  "/fulfilmentType",
  "/hasOriginalOrder",
  "/localSku",
  "/msku",
  "/mskuId",
  "/platformCode",
  "/platformName",
  "/platformOrderNo",
  "/productName",
  "/purchaseDate",
  "/purchaseTime",
  "/settlementTime",
  "/shipmentTime",
  "/spuId",
  "/storeId",
  "/storeName",
  "/transactionType",
  "/uniqueId",
  "/profitItems/platformDeliveryFee",
  "/profitItems/platformSettlement",
  "/profitItems/profit",
  "/profitItems/profitAmount",
  "/profitItems/profitMargin",
  "/profitItems/storageLogisticsFee",
  "/profitItems/walmartWfsDeliveryFee",
  "/asin",
  "/brand",
  "/costSource",
  "/orderItemNo",
  "/originSettlementTime",
  "/packageNo",
  "/shipmentDate",
  "/skc",
  "/stockOrderNo",
  "/waybillNo",
  "/profitItems/advertisingFee",
  "/profitItems/affiliateMarketingFee",
  "/profitItems/buyerFreight",
  "/profitItems/buyerTax",
  "/profitItems/commonBuyerFreight",
  "/profitItems/commonBuyerFreightRefund",
  "/profitItems/commonFreightTax",
  "/profitItems/commonFreightTaxRefund",
  "/profitItems/commonOrderOtherFee",
  "/profitItems/commonOrderOtherFeeRefund",
  "/profitItems/commonOtherTaxFee",
  "/profitItems/commonOtherTaxFeeRefund",
  "/profitItems/commonOtherTaxPayment",
  "/profitItems/commonPlatformDiscount",
  "/profitItems/commonPlatformDiscountRefund",
  "/profitItems/commonProductAmount",
  "/profitItems/commonProductAmountRefund",
  "/profitItems/commonProductTax",
  "/profitItems/commonProductTaxPayment",
  "/profitItems/commonProductTaxRefund",
  "/profitItems/commonRefundVolume",
  "/profitItems/commonSalesVolume",
  "/profitItems/commonSellerDiscount",
  "/profitItems/commonSellerDiscountRefund",
  "/profitItems/commonShippingTaxPayment",
  "/profitItems/cost",
  "/profitItems/costSubtotal",
  "/profitItems/customPromotionFee",
  "/profitItems/exchangeGainLoss",
  "/profitItems/feeRefund",
  "/profitItems/firstLegCost",
  "/profitItems/freightSubsidy",
  "/profitItems/headCostAmount",
  "/profitItems/incomeRefund",
  "/profitItems/logisticsCompensation",
  "/profitItems/manualAddVolume",
  "/profitItems/multiChannelLogisticsFee",
  "/profitItems/operationPromotionFee",
  "/profitItems/otherCost",
  "/profitItems/otherCostAmount",
  "/profitItems/otherIncome",
  "/profitItems/otherLogisticsFee",
  "/profitItems/otherPromotionFee",
  "/profitItems/platformAdjustmentFee",
  "/profitItems/platformCommission",
  "/profitItems/platformCompensation",
  "/profitItems/platformFee",
  "/profitItems/platformIncome",
  "/profitItems/platformOtherFee",
  "/profitItems/platformPenalty",
  "/profitItems/platformServiceFee",
  "/profitItems/platformSubsidy",
  "/profitItems/platformTax",
  "/profitItems/productCost",
  "/profitItems/profitMarginDenominator",
  "/profitItems/promotionCommissionFee",
  "/profitItems/promotionDiscount",
  "/profitItems/promotionPrincipalFee",
  "/profitItems/purchaseCostAmount",
  "/profitItems/refundVolume",
  "/profitItems/reshipmentVolume",
  "/profitItems/returnVolume",
  "/profitItems/salesAmount",
  "/profitItems/salesRevenue",
  "/profitItems/salesSummary",
  "/profitItems/salesVolume",
  "/profitItems/storageFee",
  "/profitItems/tailCostAmount",
  "/profitItems/tax",
  "/profitItems/thirdPartyDeliveryFee",
  "/profitItems/walmartActiveWithdrawalFee",
  "/profitItems/walmartBillReversal",
  "/profitItems/walmartBuyerCreditCardChargebackDispute",
  "/profitItems/walmartBuyerReturnShippingFee",
  "/profitItems/walmartCaliforniaMattressDisposalFee",
  "/profitItems/walmartCarrierProtectionFee",
  "/profitItems/walmartCommissionAdjustment",
  "/profitItems/walmartCommissionChange",
  "/profitItems/walmartCommissionSubsidyRefund",
  "/profitItems/walmartDeliverySignatureServiceFee",
  "/profitItems/walmartDisputeReturnDeliveryFeeReversal",
  "/profitItems/walmartGlobalLabelServiceFee",
  "/profitItems/walmartLabelServiceFee",
  "/profitItems/walmartLostDeductionRecovery",
  "/profitItems/walmartMiscellaneousFee",
  "/profitItems/walmartOtherFee",
  "/profitItems/walmartOtherTaxPaymentRefund",
  "/profitItems/walmartOtherType",
  "/profitItems/walmartOtherTypeRefund",
  "/profitItems/walmartOversizeSurchargeAdjustment",
  "/profitItems/walmartOversizeSurchargeRefund",
  "/profitItems/walmartPaymentPlatformError",
  "/profitItems/walmartPlatformReviewInvitationFee",
  "/profitItems/walmartPlatformSupport",
  "/profitItems/walmartProductAdvertisingCreditCardCharge",
  "/profitItems/walmartProductAdvertisingFee",
  "/profitItems/walmartProductCommission",
  "/profitItems/walmartProductCommissionDiscount",
  "/profitItems/walmartProductCommissionRefund",
  "/profitItems/walmartProductTaxPaymentRefund",
  "/profitItems/walmartPromotionSubsidy",
  "/profitItems/walmartRefundAdjustment",
  "/profitItems/walmartRefundCareReversal",
  "/profitItems/walmartReturnDeliveryFeeReversal",
  "/profitItems/walmartReturnDisputeReversal",
  "/profitItems/walmartReturnProcessingFee",
  "/profitItems/walmartReturnRefundReversal",
  "/profitItems/walmartReturnUnsignedProcessingFee",
  "/profitItems/walmartSemPromotionFee",
  "/profitItems/walmartShippingCommission",
  "/profitItems/walmartShippingCommissionRefund",
  "/profitItems/walmartShippingInsurance",
  "/profitItems/walmartShippingInsuranceClaim",
  "/profitItems/walmartShippingInsuranceReturn",
  "/profitItems/walmartShippingTaxPaymentRefund",
  "/profitItems/walmartSocialCommerceCreatorCollaboration",
  "/profitItems/walmartUnusedLabelRefund",
  "/profitItems/walmartWalmartReturnServiceFee",
  "/profitItems/walmartWalmartSalesIncentive",
  "/profitItems/walmartWfsCrossBorderDeliveryFee",
  "/profitItems/walmartWfsDeductionAdjustment",
  "/profitItems/walmartWfsDisposalFee",
  "/profitItems/walmartWfsFirstMileShippingFee",
  "/profitItems/walmartWfsFulfillmentFeeDiscount",
  "/profitItems/walmartWfsInventoryDamage",
  "/profitItems/walmartWfsInventoryLoss",
  "/profitItems/walmartWfsInventoryRecovery",
  "/profitItems/walmartWfsInventoryReturnToSellerFee",
  "/profitItems/walmartWfsLongTermStorageFee",
  "/profitItems/walmartWfsMultichannelLogisticsFee",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaid",
  "/profitItems/walmartWfsMultichannelLogisticsPrepaidAdjustment",
  "/profitItems/walmartWfsMultichannelReturnFeeAdjustment",
  "/profitItems/walmartWfsMultichannelReturnLogisticsFee",
  "/profitItems/walmartWfsRefundAdjustment",
  "/profitItems/walmartWfsRemovalFee",
  "/profitItems/walmartWfsReturnDeliveryFee",
  "/profitItems/walmartWfsReturnDisposalFee",
  "/profitItems/walmartWfsReturnProcessingFee",
  "/profitItems/walmartWfsShippingPackagingFee",
  "/profitItems/walmartWfsStorageFee",
  "/profitItems/walmartWfsWarehouseTransferFee",
  "/profitItems/walmartWfsWarehouseTransferHandlingFee",
  "/profitItems/walmartWmscLogisticsServiceFee"
];

function rawFieldGroup(path: string): [number, string] {
  const key = path.toLowerCase();
  const leaf = key.split("/").at(-1) ?? key;

  if (!key.startsWith("/profititems/")) {
    if (/store|account|platformcode|platformname/.test(leaf)) return [10, "店铺"];
    if (/sku|product|itemid|itemname|title|asin|upc/.test(leaf)) return [20, "商品"];
    if (/order|uniqueid/.test(leaf) && !/time|date/.test(leaf)) return [30, "订单"];
    if (/transactiontype|fulfil|fulfill/.test(leaf)) return [40, "交易"];
    if (/date|time/.test(leaf)) return [50, "日期"];
    if (/currency/.test(leaf)) return [60, "币种"];
  }

  if (/refund|return/.test(leaf)) return [80, "退款"];
  if (/wfs|warehouse|storage|fulfil|fulfill/.test(leaf)) return [100, "仓储履约"];
  if (/commission|referral/.test(leaf)) return [90, "平台佣金"];
  if (/advertis|promotion|marketing/.test(leaf)) return [110, "广告推广"];
  if (/tax|vat|duty/.test(leaf)) return [120, "税费"];
  if (/reimburse|compensation|subsid|adjust/.test(leaf)) return [130, "补偿调整"];
  if (/shipping|delivery|freight/.test(leaf)) return [140, "物流"];
  if (/profit|total|net|settlement/.test(leaf)) return [150, "汇总"];
  if (/sales|sale|revenue|quantity|volume/.test(leaf)) return [70, "销售"];
  if (key.startsWith("/profititems/")) return [160, "其他财务项目"];
  return [170, "其他原始字段"];
}




function rawFieldTitle(path: string): string {
  return rawLabels[path] ?? path.replace(/^\//, "");
}

function rawFieldKeys(rows: { fields: Record<string, string | null> }[]) {
  return sortRawFieldKeys(
    rows.flatMap(row => Object.keys(row.fields))
  );
}

function sortRawFieldKeys(paths: string[]) {
  const keys = [...new Set(paths)];
  return keys.sort((a, b) => {
    const group = rawFieldGroup(a)[0] - rawFieldGroup(b)[0];
    if (group) return group;
    const ai = rawPriority.indexOf(a);
    const bi = rawPriority.indexOf(b);
    return (ai < 0 ? 9999 : ai) - (bi < 0 ? 9999 : bi)
      || a.localeCompare(b);
  });
}

function rawExportTitles(keys: string[]): string[] {
  const used = new Set([
    "来源账号", "请求店铺ID", "接收时间", "同步批次",
    "请求ID", "请求页码", "原始行号", "请求状态"
  ]);
  return keys.map(key => {
    const base = rawFieldTitle(key);
    let title = base;
    let suffix = 2;
    while (used.has(title)) {
      title = `${base}（${suffix++}）`;
    }
    used.add(title);
    return title;
  });
}

function rawExport(row: RawTransaction, keys: string[]): Record<string, unknown> {
  const titles = rawExportTitles(keys);
  return {
    ...Object.fromEntries(keys.map((key, index) => [
      titles[index], row.fields[key] ?? null
    ])),
    来源账号: row.source_account_ref,
    请求店铺ID: row.request_store_id,
    接收时间: row.received_at,
    同步批次: row.run_id,
    请求ID: row.request_id,
    请求页码: row.request_page_no,
    原始行号: row.ordinal,
    请求状态: row.is_success ? "成功" : "失败",
  };
}

/** Compose the existing shared report shell, ProTable and shared column resize control. */
function EvidenceReport<T extends object>({ columns, rows, rowKey, loading, pagination, label, height }: {
  columns: ProColumns<T>[]; rows: T[]; rowKey: string | ((row: T) => string);
  loading?: boolean; pagination: TablePaginationConfig | false; label: string; height?: string;
}) {
  const [widths, setWidths] = useState<Record<string, number>>({});
  const sharedColumns = columns.map((column, index) => {
    const title = typeof column.title === "string" ? column.title : String(column.key ?? index);
    const key = String(column.key ?? column.dataIndex ?? title);
    const width = widths[key] ?? (Number(column.width) || 160);
    return { ...column, key, width, align: "left" as const,
      onHeaderCell: () => ({ className: "report-table-resizable-header-cell" }),
      title: <ResizableColumnTitle label={title} minWidth={90} width={width}
        onWidthChange={next => setWidths(current => ({ ...current, [key]: next }))} /> };
  });
  return <div style={{ display: "flex", flexDirection: "column", height, flex: height ? "0 0 auto" : "1 1 0", minHeight: 0, minWidth: 0, overflow: "hidden" }}>
    <ReportTableShell label={label}>
      <ProTable<T> columns={sharedColumns} rowKey={rowKey} dataSource={rows} loading={loading}
        search={false} options={false} toolBarRender={false} tableAlertRender={false} tableAlertOptionRender={false}
        bordered size="small" tableLayout="fixed" scroll={{ x: sharedColumns.reduce((sum, col) => sum + col.width, 0), y: "100%" }}
        pagination={pagination} />
    </ReportTableShell>
  </div>;
}

export default function WfsFeeEvidencePanel({ mode }: { mode: Mode }) {
  const [messageApi, messageHolder] = message.useMessage();
  const [draft, setDraft] = useState<Filters>(emptyFilters);
  const [filters, setFilters] = useState<Filters>(emptyFilters);
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(REPORT_TABLE_DEFAULT_PAGE_SIZE);
  const [total, setTotal] = useState(0);
  const [fees, setFees] = useState<FeeRow[]>([]);
  const [rawTransactions, setRawTransactions] = useState<RawTransaction[]>([]);
  const [fieldMode, setFieldMode] = useState<RawFieldMode>("valid");
  const [observedRawKeys, setObservedRawKeys] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [snapshotAnchor, setSnapshotAnchor] = useState<FeeRow>();
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [snapPage, setSnapPage] = useState(1);
  const [snapTotal, setSnapTotal] = useState(0);
  const [snapLoading, setSnapLoading] = useState(false);
  const [rawId, setRawId] = useState<string>();
  const [raw, setRaw] = useState<RawDetail>();
  const [rawLoading, setRawLoading] = useState(false);
  const [json, setJson] = useState<string>();

  useEffect(() => {
    const controller = new AbortController();
    const params = queryParams(filters, page, size, mode);
    const load = async () => {
      try {
        if (mode === "orders") {
          const result = await backendRequest<{ items: FeeRow[] }, Meta>(`${ROOT}/orders?${params}`, { signal: controller.signal });
          if (!controller.signal.aborted) { setFees(result.data.items); setTotal(result.meta.total); }
        } else {
          const result = await backendRequest<{ items: RawTransaction[] }, Meta>(`${ROOT}/raw-transactions?${params}`, { signal: controller.signal });
          if (!controller.signal.aborted) {
            setRawTransactions(result.data.items);
            setTotal(result.meta.total);
            setObservedRawKeys(previous => sortRawFieldKeys([
              ...previous,
              ...rawFieldKeys(result.data.items),
            ]));
          }
        }
      } catch {
        if (!controller.signal.aborted) { setTotal(0); setError("查询失败或超时，请缩小店铺、日期或订单号范围后重试。"); }
      } finally { if (!controller.signal.aborted) setLoading(false); }
    };
    void load();
    return () => controller.abort();
  }, [filters, mode, page, size, revision]);



  useEffect(() => {
    if (!snapshotAnchor) return;
    const controller = new AbortController();
    void backendRequest<{ items: Snapshot[] }, Meta>(
      `${ROOT}/orders/${snapshotAnchor.id}/snapshots?page=${snapPage}&page_size=50`, { signal: controller.signal },
    ).then(result => {
      if (!controller.signal.aborted) { setSnapshots(result.data.items); setSnapTotal(result.meta.total); }
    }).catch(() => { if (!controller.signal.aborted) void messageApi.error("历史快照加载失败"); })
      .finally(() => { if (!controller.signal.aborted) setSnapLoading(false); });
    return () => controller.abort();
  }, [snapshotAnchor, snapPage, messageApi]);

  useEffect(() => {
    if (!rawId) return;
    const controller = new AbortController();
    void backendRequest<RawDetail, null>(`${ROOT}/raw-pages/${rawId}`, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setRaw(result.data); })
      .catch(() => { if (!controller.signal.aborted) void messageApi.error("原始响应加载失败"); })
      .finally(() => { if (!controller.signal.aborted) setRawLoading(false); });
    return () => controller.abort();
  }, [rawId, messageApi]);

  const prepareList = () => { setLoading(true); setError(""); setFees([]); setRawTransactions([]); };
  const submit = () => {
    if (mode === "orders" && draft.sale?.some(Boolean) && !draft.store.trim() && !draft.keyword.trim()) {
      void messageApi.warning("按销售日期查询时，请同时输入店铺ID或准确SKU/订单号，以保护数据库。"); return;
    }
    prepareList(); setPage(1); setFilters({ ...draft }); setRevision(value => value + 1);
  };
  const reset = () => {
    prepareList();
    setDraft(emptyFilters());
    setFilters(emptyFilters());
    setPage(1);
  };
  const openRaw = (id: string | null) => { if (id && id !== rawId) { setRaw(undefined); setRawLoading(true); setRawId(id); } };
  const openSnapshots = (row: FeeRow) => { setSnapLoading(true); setSnapshots([]); setSnapPage(1); setSnapTotal(0); setSnapshotAnchor(row); };
  const feeColumns: ProColumns<FeeRow>[] = [
    { title: "店铺名称", dataIndex: "store_name", width: 145, render: (_, row) => shown(row.store_name) },
    { title: "店铺ID", dataIndex: "store_id", width: 210 },
    { title: "本地SKU", dataIndex: "local_sku", width: 150, render: (_, row) => shown(row.local_sku) },
    { title: "MSKU", dataIndex: "msku", width: 160 },
    { title: "商品ID", dataIndex: "item_id", width: 175 },
    { title: "订单号", dataIndex: "platform_order_no", width: 165, render: (_, row) => shown(row.platform_order_no) },
    { title: "销售日期（LA）", dataIndex: "sale_date", width: 130, render: (_, row) => shown(row.sale_date) },
    { title: "结算日期", dataIndex: "settlement_date", width: 115, render: (_, row) => shown(row.settlement_date) },
    { title: "接口数量", dataIndex: "sales_num", width: 100, render: (_, row) => shown(row.sales_num) },
    { title: "订单数量", dataIndex: "matched_order_quantity", width: 100, render: (_, row) => shown(row.matched_order_quantity) },
    { title: "账面标准单价 USD", dataIndex: "stored_expected_unit", width: 155, render: (_, row) => money(row.stored_expected_unit) },
    { title: "账面标准总价 USD", dataIndex: "stored_expected_total", width: 150, render: (_, row) => money(row.stored_expected_total) },
    { title: "最新实际单价 USD", dataIndex: "actual_unit", width: 150, render: (_, row) => money(row.actual_unit) },
    { title: "最新实际总价 USD", dataIndex: "actual_fee_amount", width: 150, render: (_, row) => money(row.actual_fee_amount) },
    { title: "候选差额 USD", dataIndex: "candidate_fee_difference", width: 130, render: (_, row) => money(row.candidate_fee_difference) },
    { title: "快照数量", dataIndex: "snapshot_count", width: 110 },
    { title: "金额版本数", dataIndex: "version_count", width: 120 },
    { title: "匹配状态", dataIndex: "match_status", width: 180, render: (_, row) => <Tag color={row.match_status === "matched_candidate" ? "default" : "orange"}>{label[row.match_status] ?? row.match_status}</Tag> },
    { title: "采集状态", dataIndex: "collection_status", width: 130, render: (_, row) => shown(row.collection_status) },
    { title: "WFS范围状态", dataIndex: "wfs_scope_status", width: 150, render: (_, row) => shown(row.wfs_scope_status) },
    { title: "同步时间", dataIndex: "source_observed_at", width: 200, render: (_, row) => shown(row.source_observed_at) },
    { title: "同步批次", dataIndex: "collection_id", width: 260, render: (_, row) => shown(row.collection_id) },
    { title: "操作", fixed: "right", width: 160, render: (_, row) => <Space><Button type="link" size="small" onClick={() => openSnapshots(row)}>历史快照</Button><Button type="link" size="small" disabled={!row.source_raw_request_ref_id} onClick={() => openRaw(row.source_raw_request_ref_id)}>原始数据</Button></Space> },
  ];
  const allRawKeys = sortRawFieldKeys([
    ...RAW_KNOWN_FIELDS,
    ...observedRawKeys,
    ...rawFieldKeys(rawTransactions),
  ]);

  const validRawKeys = allRawKeys.filter(
    key => !RAW_DEFAULT_HIDDEN.has(key)
  );

  const emptyRawKeys = allRawKeys.filter(
    key => RAW_DEFAULT_HIDDEN.has(key)
  );

  const rawKeys = fieldMode === "all"
    ? allRawKeys
    : fieldMode === "empty"
      ? emptyRawKeys
      : validRawKeys;

  const rawColumns: ProColumns<RawTransaction>[] = [
    ...rawKeys.map((key): ProColumns<RawTransaction> => ({ title: rawFieldTitle(key), key,
      width: key === "/uniqueId" || key === "/platformOrderNo" ? 230 : 195,
      ellipsis: true, render: (_, row) => shown(row.fields[key]) })),
    { title: "账号", dataIndex: "source_account_ref", width: 110 },
    { title: "请求店铺ID", dataIndex: "request_store_id", width: 210, render: (_, row) => shown(row.request_store_id) },
    { title: "接收时间", dataIndex: "received_at", width: 240 },
    { title: "请求页码", dataIndex: "request_page_no", width: 110, render: (_, row) => shown(row.request_page_no) },
    { title: "原始行号", dataIndex: "ordinal", width: 110 },
    { title: "请求ID", dataIndex: "request_id", width: 290, ellipsis: true },
    { title: "请求状态", dataIndex: "is_success", width: 100, render: (_, row) => row.is_success ? "成功" : "失败" },
    { title: "同步批次", dataIndex: "run_id", width: 290, ellipsis: true },
    { title: "操作", key: "actions", fixed: "right", width: 145, render: (_, row) => <Space size={0}>
      <Button size="small" type="link" onClick={() => setJson(row.raw_json)}>原始数据</Button>
      <Button size="small" type="link" onClick={() => openRaw(row.request_id)}>请求凭证</Button>
    </Space> },
  ];
  const snapshotColumns: ProColumns<Snapshot>[] = [
    { title: "结算日期", dataIndex: "settlement_date", render: (_, row) => shown(row.settlement_date) },
    { title: "记录数量", dataIndex: "sales_num", render: (_, row) => shown(row.sales_num) },
    { title: "实际费用 USD", dataIndex: "actual_fee_amount", render: (_, row) => money(row.actual_fee_amount) },
    { title: "同步时间", dataIndex: "source_observed_at", render: (_, row) => shown(row.source_observed_at) },
    { title: "批次", dataIndex: "collection_id", render: (_, row) => shown(row.collection_id) },
    { title: "状态", render: (_, row) => `${shown(row.collection_status)} / ${shown(row.wfs_scope_status)}` },
    { title: "凭证", render: (_, row) => <Button type="link" size="small" disabled={!row.source_raw_request_ref_id} onClick={() => openRaw(row.source_raw_request_ref_id)}>查看原始</Button> },
  ];
  const txnColumns: ProColumns<RawTxn>[] = [
    { title: "订单号", dataIndex: "order", width: 170 }, { title: "MSKU", dataIndex: "sku", width: 160 },
    { title: "结算时间", dataIndex: "date", width: 170 }, { title: "交易类型", dataIndex: "transaction", width: 90 },
    { title: "履约类型", dataIndex: "fulfilment", width: 110 }, { title: "币种", dataIndex: "currency", width: 80 },
    { title: "原始销售数量", dataIndex: "quantity", width: 120 }, { title: "原始WFS费用（保留正负号）", dataIndex: "fee", width: 190 },
    { title: "原始交易ID", dataIndex: "uid", width: 220 },
    { title: "操作", fixed: "right", width: 100, render: (_, row) => <Button size="small" type="link" onClick={() => setJson(row.original)}>原始数据</Button> },
  ];
  const transactions = transactionRows(raw?.transactions);
  const pagination = { current: page, pageSize: size, total, hideOnSinglePage: false, showSizeChanger: true,
    pageSizeOptions: REPORT_TABLE_PAGE_SIZE_OPTIONS.filter(value => Number(value) <= 200), showQuickJumper: true, showTotal: (n: number) => `共 ${n} 条`,
    onChange: (next: number, nextSize: number) => { if (next === page && nextSize === size) return; prepareList(); setPage(nextSize === size ? next : 1); setSize(nextSize); } };

  return <div style={{ display: "flex", flexDirection: "column", flex: "1 1 0", minHeight: 0, minWidth: 0, width: "100%", gap: 12, overflow: "hidden" }}>
    {messageHolder}
    <Alert type="info" showIcon message={mode === "orders" ? "订单快照用于核对，经营利润按销售日生效费率计算" : "领星原始交易明细：一条返回记录一行，直接查看所有保存的字段"}
      description={mode === "orders" ? "历史快照不累计。日期、SKU筛选匹配任一历史快照，列表仍显示最新快照；账面标准费用含可确认的低价附加费。无法分清附加费或采集未核实时不显示差额。候选差额不会重复扣款。" : "原始记录按交易分页，保留所有交易类型、费用正负号和重复同步快照。默认隐藏已确认的非必要字段，可手动切换全部字段，凭证可追溯至请求原文；无交易的空响应不占明细行。"} />
    <Space wrap>
      <Input value={draft.store} onChange={e => setDraft({ ...draft, store: e.target.value })} placeholder="店铺ID（精确）" style={{ width: 210 }} allowClear />
      <Input value={draft.keyword} onChange={e => setDraft({ ...draft, keyword: e.target.value })} onPressEnter={submit} placeholder="SKU / MSKU / 订单号（精确）" style={{ width: 260 }} allowClear />
      <Typography.Text>结算日期</Typography.Text><DatePicker.RangePicker value={draft.settlement} onChange={v => setDraft({ ...draft, settlement: v })} />
      {mode === "orders" && <><Typography.Text>销售日期</Typography.Text><DatePicker.RangePicker value={draft.sale} onChange={v => setDraft({ ...draft, sale: v })} /></>}
      <Button type="primary" onClick={submit}>查询</Button><Button onClick={reset}>重置</Button>
      <Button disabled={loading || (mode === "orders"
        ? fees.length === 0
        : rawTransactions.length === 0)}
        onClick={() => mode === "orders" ? exportRows("WFS订单费用_当前页", fees.map(feeExport)) : exportRows("WFS原始交易_当前页", rawTransactions.map(row => rawExport(row, rawKeys)))}>导出当前页 Excel</Button>
    </Space>
    {mode === "raw-pages" && <Space wrap>
      <Segmented<RawFieldMode>
        value={fieldMode}
        onChange={setFieldMode}
        options={[
          {
            value: "valid",
            label: `常用字段（${validRawKeys.length}）`,
          },
          {
            value: "all",
            label: `全部字段（${allRawKeys.length}）`,
          },
          {
            value: "empty",
            label: `已隐藏字段（${emptyRawKeys.length}）`,
          },
        ]}
      />
    </Space>}

    {error && <Alert type="error" showIcon message={error} />}
    {mode === "orders" ? <EvidenceReport<FeeRow> label="实际费用明细" rowKey="id" columns={feeColumns} rows={fees} loading={loading} pagination={pagination} /> :
      <EvidenceReport<RawTransaction> label="领星原始交易明细" rowKey={row => `${row.request_id}:${row.ordinal}`} columns={rawColumns} rows={rawTransactions} loading={loading} pagination={pagination} />}
    <Drawer title={`历史快照：${shown(snapshotAnchor?.platform_order_no)}`} width={1100} open={Boolean(snapshotAnchor)} onClose={() => setSnapshotAnchor(undefined)}>
      <Alert type="warning" showIcon message="不同批次的快照不可直接相加；金额或数量变化需人工核实。" />
      <EvidenceReport<Snapshot> label="历史快照" rowKey="id" columns={snapshotColumns} rows={snapshots} loading={snapLoading} height="65vh"
        pagination={{ current: snapPage, pageSize: 50, total: snapTotal, showSizeChanger: false, onChange: (next) => { if (next !== snapPage) { setSnapLoading(true); setSnapshots([]); setSnapPage(next); } } }} />
    </Drawer>
    <Drawer title="领星原始响应（已脱敏）" width={1220} open={Boolean(rawId)} onClose={() => { setRawId(undefined); setRaw(undefined); }}>
      {rawLoading && <Typography.Text>加载中…</Typography.Text>}
      {raw && <Space direction="vertical" style={{ width: "100%" }}>
        <Descriptions size="small" column={2} bordered items={[
          { key: "request", label: "请求ID", children: raw.id }, { key: "run", label: "同步批次", children: raw.run_id },
          { key: "store", label: "店铺", children: shown(raw.store_id) }, { key: "range", label: "请求范围", children: `${shown(raw.start_date)} ~ ${shown(raw.end_date)}` },
          { key: "time", label: "接收时间", children: raw.received_at }, { key: "status", label: "状态", children: `${raw.is_success ? "成功" : "失败"} / HTTP ${shown(raw.http_status)}` },
        ]} />
        {!raw.payload_available && <Alert type="warning" message="本请求原始内容不在数据库可读范围内。" />}
        <Space><Button disabled={!raw.payload_available} onClick={() => setJson(raw.payload_text ?? JSON.stringify(raw.payload, null, 2))}>完整响应 JSON</Button>
          <Button disabled={!transactions.length} onClick={() => exportRows("WFS原始交易_请求页", transactions.map(t => ({
            原始交易ID: t.uid, 店铺: t.store, 订单号: t.order, MSKU: t.sku, 结算日期: t.date,
            交易类型: t.transaction, 履约类型: t.fulfilment, 币种: t.currency, 销售数量: t.quantity, WFS费用原始金额: t.fee,
          })))}>导出本请求全部交易 Excel</Button></Space>
        <EvidenceReport<RawTxn> label="原始请求内交易" rowKey="key" columns={txnColumns} rows={transactions} pagination={{
          defaultPageSize: REPORT_TABLE_DEFAULT_PAGE_SIZE,
          pageSizeOptions: REPORT_TABLE_PAGE_SIZE_OPTIONS,
          showSizeChanger: true,
          showQuickJumper: true,
          hideOnSinglePage: false,
          showTotal: (total) => `共 ${total} 条记录`,
        }} height="50vh" />
      </Space>}
    </Drawer>
    <Modal title="已保存的原始 JSON" width={1000} open={json !== undefined} onCancel={() => setJson(undefined)} footer={null}>
      <pre style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: "65vh", overflow: "auto" }}>{json}</pre>
    </Modal>
  </div>;
}
