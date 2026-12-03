/** Read-only view adapter. Never replace the review snapshot with current scoring. */
import type { Identity, NewProductListing, RealScore } from "@/pages/products/new-product/newProductBusinessApi";
import type { ApprovalDetail, ApprovalItem, PurchaseApprovalEvidenceView } from "./approvalTypes";
import type { DemoSeed } from "./approvalDemoData";
import type { DemoBusinessProfile } from "./approvalDemoPresentation";

const keys = ['speed','ad','profit','trust','market'] as const;
const asObject = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string,unknown> : {};
const stringValue = (value: unknown): string | null => typeof value === 'string' && value.trim() ? value.trim() : null;
const scoreValue = (value: unknown): string | null => {
  if (typeof value !== 'number' && typeof value !== 'string') return null;
  if (typeof value === 'string' && !value.trim()) return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 && n <= 10 ? String(value) : null;
};
const gradeValue = (value: unknown): RealScore['grade'] =>
  typeof value === 'string' && ['S','A','B','C','D','Pass'].includes(value) ? value as RealScore['grade'] : null;
const dimensions = (value: unknown): PurchaseApprovalEvidenceView['effective_dimensions'] => {
  const raw = asObject(value);
  return {speed:scoreValue(raw.speed),ad:scoreValue(raw.ad),profit:scoreValue(raw.profit),trust:scoreValue(raw.trust),market:scoreValue(raw.market)};
};
const conclusion = (value: unknown): PurchaseApprovalEvidenceView['manual_conclusion'] => {
  const raw = asObject(value);
  return raw.decision === 'passed' || raw.decision === 'failed'
    ? {decision:raw.decision,reason:stringValue(raw.reason)} : null;
};

export function evaluationReviewIdentity(detail: ApprovalDetail | undefined): Identity | undefined {
  if (!detail || detail.approval_type !== 'new_product_evaluation_review') return undefined;
  const snapshot = detail.snapshot;
  if (!snapshot || snapshot.source_account_ref !== detail.source_account_ref ||
      snapshot.registry_id !== detail.business_ref) return undefined;
  const store = stringValue(snapshot.store_id), item = stringValue(snapshot.item_id);
  return store && item && detail.source_account_ref
    ? {source_account_ref:detail.source_account_ref,store_id:store,item_id:item} : undefined;
}

export function reviewPresentation(detail: ApprovalItem, listRow: ApprovalItem = detail): {seed:DemoSeed; profile:DemoBusinessProfile} {
  const snapshot: Record<string, unknown> = 'snapshot' in detail ? (detail as ApprovalDetail).snapshot : {};
  const score = scoreValue(snapshot.score);
  // The page enrichment is current identity data, not the application score snapshot.
  const info = listRow.id === detail.id && listRow.source_account_ref === detail.source_account_ref &&
    listRow.business_ref === detail.business_ref ? listRow.review_details : null;
  return {
    seed:{id:detail.id,approval_type:detail.approval_type,title:detail.title,business_ref:detail.business_ref,
      applicant:detail.applicant_name || '申请人待核实',store:info?.store_name || '—',status:detail.status as DemoSeed['status'],
      risk:detail.risk_level as DemoSeed['risk'],amount:null,submitted_at:detail.submitted_at || '',
      reason:detail.reason || '',evidence:'evidence' in detail && typeof detail.evidence === 'string' ? detail.evidence : '',sku:info?.sku || '—',plan:''},
    profile:{kind:'purchase',purchaseKind:'initial',applicationSource:'operator',
      product:info?.product_name || undefined,sku:info?.sku || undefined,owner:info?.owner_name || undefined,
      scoreTotal:score === null ? undefined : Number(score),initialGrade:gradeValue(snapshot.grade) ?? undefined},
  };
}

/** Snapshot has only original dimensions; live evidence is explicitly current, never frozen. */
export function reviewEvidence(detail: ApprovalDetail, row: NewProductListing | null): PurchaseApprovalEvidenceView {
  const snapshot = detail.snapshot;
  const identity = evaluationReviewIdentity(detail);
  const live = identity && row && row.listing.source_account_ref === identity.source_account_ref &&
    row.listing.store_id === identity.store_id && row.listing.item_id === identity.item_id ? row : null;
  const system = dimensions(snapshot.auto_dimensions);
  const effective = dimensions(null);
  effective.market = scoreValue(snapshot.market_score);
  if (live) {
    const current = dimensions(live.evaluation.dimensions);
    const correction = live.score_correction_state === 'applied' ? live.score_correction : null;
    const consistent = correction && keys.every(key => {
      const v = scoreValue(correction.effective.dimensions[key]), c = current[key];
      return v === null || c === null ? v === c : Number(v) === Number(c);
    });
    return {
      frozen:false,score_rule_version:live.evaluation.rule_version,
      system_dimensions:consistent ? dimensions(correction.system.dimensions) :
        live.score_correction_state === 'none' ? current : dimensions(null),
      effective_dimensions:current,weights:null,
      correction_history:consistent ? correction.history.map(h=>({dimension:h.dimension,before:h.before,after:h.after,
        reason:h.reason,actor_id:h.actor_id,at:h.at,revision:h.revision})) : [],
      system_grade:consistent ? gradeValue(correction.system.grade) : null,
      effective_grade:live.evaluation.grade,system_total:consistent ? scoreValue(correction.system.total) : null,
      effective_total:scoreValue(live.evaluation.total),manual_risks:null,
      system_risks:live.system_risk_display?.rules.filter(r=>r.enabled && r.status==='hit').map(r=>r.name) ?? null,
      competitor_ids:live.market_competitor_ids ?? null,no_competitors:live.market_no_competitors ?? null,
      market_reason:live.market_reason,manual_conclusion:conclusion(live.evaluation_decision),
    };
  }
  return {frozen:false,score_rule_version:0,system_dimensions:system,effective_dimensions:effective,weights:null,
    correction_history:[],system_grade:null,effective_grade:gradeValue(snapshot.grade),system_total:null,
    effective_total:scoreValue(snapshot.score),manual_risks:null,system_risks:null,competitor_ids:null,
    no_competitors:null,market_reason:null,manual_conclusion:conclusion(snapshot.operator_decision_before)};
}

export function reviewReasonType(detail: ApprovalDetail): string {
  const labels: Record<string,string> = {calculation_error:'计算错误',scoring_basis_error:'评分依据错误',
    manual_decision_change:'人工测评结论调整',special_exception:'特殊情况复核',special_case:'特殊情况复核'};
  const raw = stringValue(detail.snapshot.review_reason_type);
  return raw ? labels[raw] ?? raw : '未记录';
}

// NP_REVIEW_WORKBENCH_PRELOAD_V1: validate the page cache before opening.
export function verifiedReviewPreload(row: ApprovalItem | undefined) {
  if (!row || row.approval_type !== 'new_product_evaluation_review') return undefined;
  const cached = row.review_details?.preloaded;
  if (!cached?.detail || !cached.read) return undefined;
  const {detail, read} = cached;
  const identity = evaluationReviewIdentity(detail);
  if (!identity || detail.id !== row.id || detail.version !== row.version ||
      detail.approval_type !== row.approval_type || detail.source_account_ref !== row.source_account_ref ||
      detail.business_ref !== row.business_ref || detail.applicant_id !== row.applicant_id ||
      detail.status !== row.status || detail.can_review !== row.can_review ||
      detail.requires_verification !== row.requires_verification ||
      read.application_id !== row.id || read.version !== row.version ||
      read.source_account_ref !== identity.source_account_ref ||
      read.store_id !== identity.store_id || read.item_id !== identity.item_id ||
      row.review_details?.store_id !== identity.store_id || row.review_details?.item_id !== identity.item_id ||
      !Array.isArray(detail.events) || read.unit_purchase_cost_cny !== null) return undefined;
  const listing = read.listing?.listing;
  if (read.listing != null && (!listing || listing.source_account_ref !== identity.source_account_ref ||
      listing.store_id !== identity.store_id || listing.item_id !== identity.item_id)) return undefined;
  return cached;
}
