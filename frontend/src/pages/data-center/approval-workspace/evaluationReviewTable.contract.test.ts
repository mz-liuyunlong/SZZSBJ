import { describe, expect, it } from 'vitest';
import { approvalBusinessByKey } from './approvalBusiness';
import workspace from './ApprovalWorkspacePage.tsx?raw';

describe('evaluation review list fields', () => {
  it('uses the dedicated ordered columns and retains status/actions', () => {
    expect(approvalBusinessByKey.newProduct.columns).toEqual([
      'reviewProduct','reviewStoreOwner','reviewSource','reviewReason','risk_level',
      'applicant_id','submitted_at','status','action',
    ]);
    expect(approvalBusinessByKey.purchase.columns).toContain('assessment');
    expect(approvalBusinessByKey.all.columns).not.toContain('reviewProduct');
    expect(workspace).toContain('r.review_details?.owner_name');
    expect(workspace).toContain('row.reason');
    expect(workspace).toContain('r.review_details?.application_source');
  });
});
