/** The ONLY conversion from persisted PR337 backend records to the accepted UI model.
 * Numeric compatibility fields are not evidence of valid observations. All
 * business scoring, grade and purchase recommendation come from `evaluation`.
 */
import type { Product, Grade } from './newProductModel';
import { resolveNewProductFlow, resolveNewProductEvaluationFlow } from './newProductFlowState';
import type { NewProductListing, Identity, RealScore, SystemRiskDisplay } from './newProductBusinessApi';
import { confirmedScoringDefaults, speedResult, type ScoringFacts } from './NewProductConfirmedScoring';

export type PersistedProduct = Product & {
  initialGrade?:Grade;
  backend: {
    identity: Identity;
    marketVersion: number;
    evaluationDecision?: NewProductListing["evaluation_decision"];
    failedAssessmentInfo?: NewProductListing["failed_assessment_info"];
    scoreCorrection?:import("./newProductBusinessApi").ScoreCorrectionView|null;
    scoreCorrectionRevision:number|null;
    scoreCorrectionState:"none"|"applied"|"stale"|null;
    gradeConfirmation?:NewProductListing["evaluation_grade_confirmation"];
    ruleVersion: number;
    evaluation: RealScore;
    scoringFacts: Record<string, unknown>;
    systemRiskDisplay?: SystemRiskDisplay | null;
    suggestedQty: number | null;
    automaticWeightedPoints: number | null;
    automaticCoveredWeightPct: number | null;
    available: Record<string, boolean>;
    firstWfsDate: string | null;
    firstOrderDate: string | null;
  };
  imageUrl?: string | null;
  msku?: string | null;
  storeName?: string | null;
};

const finite = (value: unknown): number | null => {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
};
const numberOrZero = (value: number | null) => value ?? 0;
const datePart = (value: unknown): string =>
  typeof value === 'string' && /^\d{4}-\d{2}-\d{2}/.test(value) ? value.slice(0,10) : '';

export function toPersistedProduct(row: NewProductListing): PersistedProduct {
  const listing = row.listing;
  const f = row.facts || {};
  const e = row.evaluation;
  const identity:Identity = {
    source_account_ref:listing.source_account_ref,
    store_id:listing.store_id,
    item_id:listing.item_id,
  };
  const market = finite(f.market_score);
  // PR337_V4_VERIFIED_SPEED_DISPLAY_20261114
  // Only verified V4 facts can replace a stale display score.
  const verifiedV4Speed = (() => {
    if (
      e.rule_version !== 0 ||
      e.observation_state === 'frozen' ||
      e.grade !== null ||
      e.total !== null ||
      row.tracking_decision === '打品成功' ||
      row.tracking_decision === '打品失败' ||
      f.auto_scoring_provenance !== 'PR337_SOURCE_REBUILD_V4' ||
      f.speed_evidence_source !== 'PR337_V4_VERIFIED_ORDER_FACT'
    ) return null;

    const first = finite(f.first_order_day);
    const elapsed = finite(f.elapsed_days);
    const orders = finite(f.effective_orders_14d);

    if (
      first === null ||
      !Number.isInteger(first) ||
      first < 1 ||
      first > 14 ||
      elapsed === null ||
      elapsed < 0 ||
      orders === null ||
      !Number.isInteger(orders) ||
      orders < 1
    ) return null;

    const input: ScoringFacts = {
      firstOrderDay: first,
      elapsedDays: elapsed,
      ordersInWindow: orders,
      adStatus: 'unknown',
      adClicks: null,
      adSpend: null,
      adOrders: null,
      adRevenue: null,
      roi: null,
      grossMarginPct: null,
      validSoldUnits: null,
      validOrders: null,
      singleUnitOrders: null,
      marketScore: null,
    };

    try {
      const value = speedResult(
        input,
        confirmedScoringDefaults
      ).score;

      return value !== null &&
        Number.isFinite(value) &&
        value >= 0 &&
        value <= 10
          ? value.toFixed(2)
          : null;
    } catch {
      return null;
    }
  })();

  const candidateEvaluation: RealScore =
    verifiedV4Speed === null
      ? e
      : {
          ...e,
          dimensions: {
            ...e.dimensions,
            speed: verifiedV4Speed,
          },
        };

  // PR337_FLOW_WFS_REAL_STATUS_20261116: no first WFS day means no open-period score.
  // Finished items preserve their already frozen final snapshot.
  const day = datePart(f.first_wfs_available_date_la) || datePart(listing.first_wfs_available_date_la);
  const hasListingStart = Boolean(day || datePart(listing.launch_date_cn));
  const frozen = e.observation_state === 'frozen' ||
    ['打品成功', '打品失败'].includes(row.tracking_final_result || row.tracking_decision || '');
  const evaluation: RealScore = !hasListingStart && !frozen
    ? {
        ...candidateEvaluation, total: null, grade: null,
        dimensions: {...candidateEvaluation.dimensions, speed: null, ad: null, profit: null, trust: null},
        missing: [...candidateEvaluation.missing, 'WFS首次可售时间未核实'],
        observation_state: 'not_calculated',
      }
    : candidateEvaluation;
  const dimensions = evaluation.dimensions;
  const speed = finite(dimensions.speed), ad = finite(dimensions.ad);
  const profit = finite(dimensions.profit), trust = finite(dimensions.trust);
  const roi = finite(f.roi), margin = finite(f.gross_margin_pct);
  const spend = finite(f.ad_spend_usd), clicks = finite(f.ad_clicks);
  // The source Listing sales_7d is units, not order count.
  const qty7 = finite(f.orders_7d), sales30 = finite(listing.sales_30d); // 7-day order count is authoritative, not Listing units
  const inventory = finite(listing.wfs_available_quantity);
  const price = finite(listing.sale_price_amount);
  const acos = finite(f.acos_pct); // saved authoritative ACOS only; no inferred attribution
  const awaitingCalculation = evaluation.observation_state === 'not_calculated';
  const state = resolveNewProductFlow(row, evaluation);
  const tracking = row.tracking_page_decision ?? (frozen
    ? (row.tracking_final_result || row.tracking_decision || '未判定')
    : awaitingCalculation ? '未判定' : (row.tracking_decision ?? (day ? '未判定' : '等待开售')));
  return {
    id:`${identity.source_account_ref}::${identity.store_id}::${identity.item_id}`,
    initialGrade: row.tracking_initial_grade === "待评分" ? undefined : row.tracking_initial_grade ?? undefined,
    sku:listing.local_sku || '—',
    name:listing.local_name || listing.title || '品名待同步',
    item:listing.item_id,
    owner:listing.owner_name || '—',
    days:finite(f.elapsed_days) ?? 0,
    market,
    marketReason:row.market_reason ?? '',
    marketCompetitorIds:Array.isArray(row.market_competitor_ids) ? row.market_competitor_ids : [],
    marketNoCompetitors:row.market_no_competitors === true,
    scores:{speed:numberOrZero(speed),ad:numberOrZero(ad),profit:numberOrZero(profit),trust:numberOrZero(trust)},
    penalties:0,penaltyFlags:[],
    roi:numberOrZero(roi),margin:numberOrZero(margin),
    acos:numberOrZero(acos),
    clicks:numberOrZero(clicks),orders:numberOrZero(finite(f.valid_orders_14d)),
    qty7:numberOrZero(qty7),sales30:numberOrZero(sales30),
    spend:numberOrZero(spend),unitCost:0,price:numberOrZero(price),
    inventory:numberOrZero(inventory),
    risk:awaitingCalculation?'尚未执行后台计算':e.missing.length?`数据待评估：${e.missing.join('、')}`:(row.system_recommendation?.reasons || []).join('、'),
    status:state,evaluationStatus:row.evaluation_status || resolveNewProductEvaluationFlow(row,evaluation),evaluationReviewStatus:row.evaluation_review_status ?? null,evaluationReviewId:row.evaluation_review_id ?? null,evaluationJobStatus:row.evaluation_job_status ?? null,evaluationManualException:row.evaluation_manual_exception ?? false,evaluationRecheckRequired:row.evaluation_recheck_required ?? false,suggested:row.suggested_qty,requestQty:row.requested_qty??null,requestReason:row.purchase_reason??'',
    tracking, sales60:0,sales90:0,margin60:0,acos60:0,
    launch:datePart(listing.launch_date_cn),arrival:day,
    sold30:numberOrZero(sales30),sold60:0,sold90:0,
    actualQty:row.approved_qty??0,reasonFailure:row.tracking_reason ?? '',
    category:listing.category || undefined,
    developer:listing.product_developer_name || undefined,
    operator:listing.owner_name || undefined,
    imageUrl:listing.picture_url,msku:listing.msku,storeName:listing.store_name,
    backend:{identity,performanceRemark:row.performance_remark,scoreCorrection:row.score_correction??null,
      scoreCorrectionRevision:typeof row.score_correction_revision==="number"
        ?row.score_correction_revision:null,
      scoreCorrectionState:row.score_correction_state??null,
      gradeConfirmation:row.evaluation_grade_confirmation??null,purchaseStatus:row.purchase_status??null,
      purchaseReviewReason:row.purchase_review_reason??null,
      purchaseSuggestedQty:row.purchase_suggested_qty??null,
      purchaseApprovedQty:row.approved_qty??null,
      purchaseSourceStoreId:row.purchase_source_store_id??null,
      approvedPurchaseStoreId:row.approved_purchase_store_id??null,
      approvedPurchaseStoreName:row.approved_purchase_store_name??null,
      purchaseReviewedBy:row.purchase_reviewed_by??null,
      purchaseReviewedAt:row.purchase_reviewed_at??null,systemRiskDisplay:row.system_risk_display ?? null,
      marketVersion:row.market_version??0,evaluationDecision:row.evaluation_decision??null,failedAssessmentInfo:row.failed_assessment_info??null,ruleVersion:row.evaluation.rule_version,
      purchaseId:row.purchase_id??null,purchaseVersion:row.purchase_version??0,trackingVersion:row.tracking_version??0,
      trackingReplenishment:row.tracking_replenishment??null,trackingArchive:row.tracking_archive,
      evaluation,reviewApplication:row.tracking_review_application ?? null,scoringFacts:{...f},suggestedQty:row.suggested_qty ?? null,firstWfsDate:day || null,
      automaticWeightedPoints:finite(f.automatic_weighted_points),
      automaticCoveredWeightPct:finite(f.automatic_covered_weight_pct),
      firstOrderDate:datePart(f.first_order_date) || null,
      available:{elapsedDays:finite(f.elapsed_days)!==null,speed:speed!==null,ad:ad!==null,profit:profit!==null,trust:trust!==null,
        roi:roi!==null,margin:margin!==null,orders14:finite(f.valid_orders_14d)!==null,
        qty7:qty7!==null,sales30:sales30!==null,
        spend:spend!==null,inventory:inventory!==null,price:price!==null,clicks:clicks!==null,acos:acos!==null}},
  };
}

// NP_PURCHASE_REAPPLY_SELF_CONTAINED_V5
