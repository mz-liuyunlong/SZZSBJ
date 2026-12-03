import { describe, expect, it } from 'vitest';
import type { ApprovalDetail, ApprovalItem } from './approvalTypes';
import { evaluationReviewIdentity, reviewEvidence, reviewPresentation, reviewReasonType, verifiedReviewPreload } from './evaluationReviewPresentation';
import drawer from './components/ApprovalDetailDrawer.tsx?raw';
import shared from './components/PurchaseApprovalDecisionDrawer.tsx?raw';
import evidence from './components/PurchaseApprovalEvidence.tsx?raw';
import model from './purchaseApprovalReadModel.ts?raw';

const detail = {id:'review-1',approval_type:'new_product_evaluation_review',business_ref:'registry-1',
  source_account_ref:'account-a',reason:'Test reason',snapshot:{source_account_ref:'account-a',registry_id:'registry-1',
    store_id:'store-a',item_id:'item-a',grade:'D',score:'5.8669',auto_dimensions:{speed:'4',ad:'2',profit:'7',trust:'8'},
    market_score:'6',review_reason_type:'calculation_error'}} as unknown as ApprovalDetail;

describe('review uses the purchase presentation, not purchase decisions',()=>{
  it('preserves the exact scoped identity and rejects mismatched registry/account',()=>{
    expect(evaluationReviewIdentity(detail)).toEqual({source_account_ref:'account-a',store_id:'store-a',item_id:'item-a'});
    expect(evaluationReviewIdentity({...detail,business_ref:'wrong'})).toBeUndefined();
    expect(evaluationReviewIdentity({...detail,source_account_ref:'wrong'})).toBeUndefined();
  });
  it('keeps original score and grade and never invents a procurement quantity',()=>{
    const p=reviewPresentation(detail).profile;
    expect(p.scoreTotal).toBe(5.8669); expect(p.initialGrade).toBe('D');
    expect(p.quantity).toBeUndefined(); expect(p.suggestedQty).toBeUndefined();
    expect(reviewReasonType(detail)).toBe('计算错误');
  });
  it('does not claim absent historical revisions or amounts as verified',()=>{
    const e=reviewEvidence(detail,null);
    expect(e.frozen).toBe(false); expect(e.system_dimensions.speed).toBe('4');
    expect(e.effective_dimensions.speed).toBeNull(); expect(e.effective_dimensions.market).toBe('6');
    expect(e.correction_history).toEqual([]); expect(e.weights).toBeNull();
  });
  it('keeps the existing review decision modal and no procurement request',()=>{
    expect(drawer).toContain('reviewDetail={shown}');
    expect(drawer).toContain('decideNewProductEvaluationReview(shown.id, shown.version');
    expect(drawer).toContain("openAction(next === 'approve' ? 'approved' : 'rejected')");
    expect(shared).toContain('!isEvaluationReview');
    expect(model).toContain('enabled:includePurchaseCost && enabled && sku !== null');
    expect(evidence).toContain('申请说明</div>');
  });
});

describe('review fast-open uses the purchase shell in all states', () => {
  it('renders real list identity immediately without inventing snapshot values', () => {
    const row = {id:detail.id, business_ref:detail.business_ref, source_account_ref:detail.source_account_ref,
      approval_type:detail.approval_type, reason:'review reason', title:'Review item', status:'submitted',
      review_details:{sku:'TEST-SKU',product_name:'Test name',store_name:'Test store',owner_name:'Test owner',application_source:'operator'}} as unknown as ApprovalItem;
    const loading = reviewPresentation(row);
    expect(loading.profile).toMatchObject({product:'Test name',sku:'TEST-SKU',owner:'Test owner',purchaseKind:'initial'});
    expect(loading.seed.store).toBe('Test store');
    expect(loading.profile.scoreTotal).toBeUndefined();
    expect(loading.profile.initialGrade).toBeUndefined();
    expect(loading.profile.quantity).toBeUndefined();
    expect(reviewPresentation(detail,row).profile).toMatchObject({sku:'TEST-SKU',scoreTotal:5.8669,initialGrade:'D'});
    expect(reviewPresentation(detail,{...row,business_ref:'other'}).profile.sku).toBeUndefined();
  });
  it('mounts the shared component from the list row, including load errors', () => {
    expect(drawer).toContain('reviewPresentation(shown ?? selected, selected)');
    expect(drawer).toContain('record={shown ?? selected}');
    expect(drawer).toContain('detailState={reviewDetailState}');
    expect(drawer).toContain('onAction={mayApprove ?');
    expect(drawer).not.toContain('message="复核详情或商品身份未核实"');
    expect(shared).toContain("record.approval_type === 'new_product_evaluation_review'");
    expect(shared).toContain("detailState === 'ready' && record.status === 'submitted'");
    expect(shared).toContain('!isEvaluationReview');
  });
});

describe('review uses verified current-page preload before first render', () => {
  it('accepts exact version, account, store and item only', () => {
    const snapshot = {...detail, version:1, status:'submitted', applicant_id:'user-a', can_review:true,
      requires_verification:false, events:[]} as ApprovalDetail;
    const read = {application_id:snapshot.id,version:1,source_account_ref:'account-a',store_id:'store-a',
      item_id:'item-a',listing:null,daily:null,unit_purchase_cost_cny:null};
    const row = {...snapshot,review_details:{item_id:'item-a',store_id:'store-a',sku:null,product_name:null,
      store_name:null,owner_name:null,application_source:'operator',preloaded:{detail:snapshot,read}}} as ApprovalItem;
    expect(verifiedReviewPreload(row)).toBe(row.review_details?.preloaded);
    expect(verifiedReviewPreload({...row,version:2})).toBeUndefined();
    expect(verifiedReviewPreload({...row,source_account_ref:'other'})).toBeUndefined();
    expect(verifiedReviewPreload({...row,can_review:false})).toBeUndefined();
    expect(verifiedReviewPreload({...row,review_details:{...row.review_details!,preloaded:{detail:snapshot,
      read:{...read,item_id:'other'}}}})).toBeUndefined();
  });
  it('skips the click-time detail fetch and disables the shared read hooks with a preload', () => {
    expect(drawer).toContain('if (!selected || cachedReview) return;');
    expect(drawer).toContain('cachedReview?.detail ?? detail');
    expect(drawer).toContain('preloadedRead={cachedReview?.read}');
    expect(drawer).toContain('reviewOnly ? undefined : verifiedReviewPreload(selected)');
    expect(model).toContain('const enabled = !preloaded');
    expect(drawer).toContain('decideNewProductEvaluationReview(shown.id, shown.version');
  });
});
