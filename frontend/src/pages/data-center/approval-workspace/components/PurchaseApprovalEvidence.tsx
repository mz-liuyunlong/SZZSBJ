/** Read-only as-submitted evidence for initial-purchase approval. Never rescore. */
import { SafetyCertificateOutlined, BarChartOutlined, CheckSquareOutlined, InboxOutlined, UnorderedListOutlined, FileTextOutlined } from '@ant-design/icons';
import type { ApprovalDetail, ApprovalItem, PurchaseApprovalEvidenceView } from '../approvalTypes';
import { Tooltip } from 'antd';
import { reviewReasonType } from '../evaluationReviewPresentation';
import './PurchaseApprovalEvidence.css';

type Dimension = 'speed' | 'ad' | 'profit' | 'trust' | 'market';
const dimensions: Array<{key: Dimension; label: string}> = [
  {key:'speed', label:'出单速度'},
  {key:'ad', label:'广告有效性'},
  {key:'profit', label:'利润空间'},
  {key:'trust', label:'数据可信度'},
  {key:'market', label:'市场竞争评分'},
];
const asScore = (value: string | null | undefined): number | null => {
  if (value == null || value.trim() === '') return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 && n <= 10 ? n : null;
};
const shown = (value: number | null) => value == null ? '—' : value.toFixed(2);
const isRecorded = (value: string | null | undefined) => Boolean(value?.trim());

/** Exported for component tests; counts describe actual net edits, not historical edit events. */
// eslint-disable-next-line react-refresh/only-export-components
export function evidenceDimensionStatus(evidence: PurchaseApprovalEvidenceView, key: Dimension) {
  const current = asScore(evidence.effective_dimensions?.[key]);
  const original = key === 'market' ? null : asScore(evidence.system_dimensions?.[key]);
  return {
    current, original,
    status: key === 'market' ? (current == null ? 'missing' : 'manual') :
      current == null || original == null ? 'missing' :
      Math.abs(current - original) > 0.000001 ? 'changed' : 'unchanged',
  } as const;
}

// eslint-disable-next-line react-refresh/only-export-components
export function shouldShowPurchaseReason(requested: number | null | undefined, suggested: number | null | undefined): boolean {
  return Number.isSafeInteger(requested) && Number.isSafeInteger(suggested) && requested !== suggested;
}

function Badges({values, tone}: {values: string[]; tone: 'red'|'blue'}) {
  return <div className="purchase-evidence__pills">{values.map((value, index) =>
    <span className={`purchase-evidence__pill purchase-evidence__pill--${tone}`} key={`${value}-${index}`}>{value}</span>)}</div>;
}

function RiskRow({evidence}: {evidence: PurchaseApprovalEvidenceView}) {
  const manual = evidence.manual_risks;
  const system = evidence.system_risks ?? [];
  const recordedNone = Array.isArray(manual) && manual.length === 1 && manual[0] === '无';
  const actual = [...new Set([...(manual ?? []).filter(value => value !== '无'), ...system])];
  const isNone = recordedNone && actual.length === 0;
  return <div className="purchase-evidence__entry">
    <div className="purchase-evidence__entry-label"><span className="purchase-evidence__entry-icon" aria-hidden="true"><SafetyCertificateOutlined/></span>风险条件</div>
    <div className="purchase-evidence__entry-body purchase-evidence__entry-body--risk">
      <div className="purchase-evidence__risk-status">
        <strong>风险条件：</strong>{actual.length > 0 ? <><span className="purchase-evidence__pill purchase-evidence__pill--red">有（{actual.length} 项）</span></> :
        isNone ? <span className="purchase-evidence__pill purchase-evidence__pill--green">无</span> :
        <span className="purchase-evidence__pill purchase-evidence__pill--muted">未核实</span>}
      </div>
      {actual.length > 0 && <div className="purchase-evidence__risk-tags">
        <strong>风险标签：</strong><Badges values={actual} tone="red"/>
      </div>}
    </div>
  </div>;
}

function MarketRow({evidence}: {evidence: PurchaseApprovalEvidenceView}) {
  const none = evidence.no_competitors === true;
  const ids = !none && evidence.no_competitors === false ? evidence.competitor_ids ?? [] : [];
  const status = none ? <span className="purchase-evidence__pill purchase-evidence__pill--red">无</span> :
    ids.length ? <span className="purchase-evidence__pill purchase-evidence__pill--green">已填写（{ids.length} 个）</span> :
    <span className="purchase-evidence__pill purchase-evidence__pill--muted">未核实</span>;
  return <div className="purchase-evidence__entry">
    <div className="purchase-evidence__entry-label"><span className="purchase-evidence__entry-icon" aria-hidden="true"><BarChartOutlined/></span>市场竞争判断</div>
    <div className="purchase-evidence__entry-body purchase-evidence__entry-body--market">
      <div className="purchase-evidence__market-reason">
        <strong>市场评分依据：</strong><span>{evidence.market_reason || '未记录'}</span>
      </div>
      <div className="purchase-evidence__competitors">
        <strong>竞品 ID：</strong>{status}
        {ids.length > 0 && <Badges values={ids} tone="blue"/>}
      </div>
    </div>
  </div>;
}

function ConclusionRow({evidence, record}: {evidence:PurchaseApprovalEvidenceView; record:ApprovalItem}) {
  const manual = evidence.manual_conclusion;
  const decision = manual?.decision?.trim();
  const isPassed = decision != null && /^(passed|pass|approved|测评通过|通过)$/i.test(decision);
  const isFailed = decision != null && /^(failed|fail|rejected|测评未通过|不通过)$/i.test(decision);
  const grade = record.purchase_details?.initial_grade;
  return <div className="purchase-evidence__entry">
    <div className="purchase-evidence__entry-label"><span className="purchase-evidence__entry-icon" aria-hidden="true"><CheckSquareOutlined/></span>人工测评结论</div>
    <div className="purchase-evidence__entry-body">
      <div className="purchase-evidence__conclusion"><strong>测评结论：</strong>{decision ?
        <span className={`purchase-evidence__pill purchase-evidence__pill--${isPassed?'green':isFailed?'red':'blue'}`}>
          {isPassed?'测评通过':isFailed?'测评未通过':decision}</span> :
        <span className="purchase-evidence__pill purchase-evidence__pill--muted">人工结论未记录</span>}
        {!decision && grade && <span className="purchase-evidence__caption">申请时评级 {grade}，不能代替人工结论</span>}
      </div>
      {isRecorded(manual?.reason) && <p><strong>人工测评原因：</strong>{manual?.reason}</p>}
    </div>
  </div>;
}

function ReasonRow({record,reviewDetail}: {record:ApprovalItem;reviewDetail?:ApprovalDetail}) {
  if (reviewDetail) return <div className="purchase-evidence__entry">
    <div className="purchase-evidence__entry-label"><span className="purchase-evidence__entry-icon" aria-hidden="true"><InboxOutlined/></span>申请说明</div>
    <div className="purchase-evidence__entry-body">
      <p><strong>复核类型：</strong>{reviewReasonType(reviewDetail)}</p>
      <p><strong>申请原因：</strong>{reviewDetail.reason || '未记录'}</p>
      <p><strong>申请证据：</strong>{reviewDetail.evidence || '未附证据'}</p>
      {reviewDetail.snapshot.operator_decision_requested === 'passed' || reviewDetail.snapshot.operator_decision_requested === 'failed' ?
        <p><strong>申请调整为：</strong>{reviewDetail.snapshot.operator_decision_requested === 'passed' ? '测评通过' : '测评未通过'}</p> : null}
      <p className="purchase-evidence__caption">纠错通过保留原分，等待真实证据修复；特殊情况特批不修改原系统评级。</p>
    </div>
  </div>;
  const requested = record.purchase_details?.requested_qty;
  const suggested = record.purchase_details?.suggested_qty;
  if (!shouldShowPurchaseReason(requested, suggested)) return null;
  return <div className="purchase-evidence__entry">
    <div className="purchase-evidence__entry-label"><span className="purchase-evidence__entry-icon" aria-hidden="true"><InboxOutlined/></span>采购申请说明</div>
    <div className="purchase-evidence__entry-body">
      <div className="purchase-evidence__qty">
        <strong>申请采购数量：{requested} 件</strong><span aria-hidden="true">｜</span>
        <strong>系统建议采购量：{suggested} 件</strong>
      </div>
      {record.reason?.trim() ? <p><strong>采购数量调整原因：</strong>{record.reason}</p> :
        <p className="purchase-evidence__missing">采购数量不同于系统建议，但申请说明未记录</p>}
    </div>
  </div>;
}

// NP_PURCHASE_SCORE_HOVER_HEADER_V2: display only the locked application evidence.
// eslint-disable-next-line react-refresh/only-export-components
export function approvalScoreDisplay(evidence: PurchaseApprovalEvidenceView | null | undefined) {
  if (!evidence?.frozen) return {revised:false,verifiedUnchanged:false,previous:null,gradeChange:null};
  const keys = ['speed','ad','profit','trust'] as const;
  const states = keys.map(key=>evidenceDimensionStatus(evidence,key));
  const previous = asScore(evidence.system_total);
  const effective = asScore(evidence.effective_total);
  const gradeChange = evidence.system_grade && evidence.effective_grade && evidence.system_grade!==evidence.effective_grade
    ? `${evidence.system_grade}级 → ${evidence.effective_grade}级` : null;
  const totalChanged = previous!==null && effective!==null && previous!==effective;
  const revised = evidence.correction_history.length>0 || states.some(s=>s.status==='changed') || Boolean(gradeChange) || totalChanged;
  return {revised,verifiedUnchanged:!revised && states.every(s=>s.status==='unchanged'),
    previous:totalChanged ? shown(previous) : null, gradeChange};
}

export default function PurchaseApprovalEvidence({record,reviewDetail,reviewEvidence,reviewCurrent}: {
  record: ApprovalItem; reviewDetail?:ApprovalDetail; reviewEvidence?:PurchaseApprovalEvidenceView; reviewCurrent?:boolean;
}) {
  const evidence = reviewDetail ? reviewEvidence : record.purchase_details?.approval_evidence;
  // PURCHASE_APPROVAL_REFERENCE_V2: preserve frozen proof.
  // The list response intentionally lacks as-of audit details; do not show current data as a substitute.
  if (!evidence || (!reviewDetail && !evidence.frozen)) return <section className="purchase-evidence purchase-evidence--pending">
    <h3>审批依据摘要</h3><p>{record.approval_type === "new_product_evaluation_review" ? "正在读取复核申请时的评分及审计记录；未核实的信息不展示。" : "正在读取采购申请时的评分及审计记录；未核实的信息不展示。"}</p>
  </section>;
  const states = dimensions.map(({key,label}) => ({key,label,...evidenceDimensionStatus(evidence,key)}));
  const changed = states.filter(s=>s.status==='changed').length;
  const unchanged = states.filter(s=>s.status==='unchanged').length;
  const manual = states.filter(s=>s.status==='manual').length;
  const missing = states.filter(s=>s.status==='missing').length;
  return <div className="purchase-evidence">
    <section className="purchase-evidence__scores" aria-label="五维测评分数（含人工修正记录）">
      <header className="purchase-evidence__heading">
        <h3><span className="purchase-evidence__heading-icon" aria-hidden="true"><UnorderedListOutlined/></span>五维测评分数（含人工修正记录）</h3>
        <div className="purchase-evidence__stats">{reviewDetail && <span>{reviewCurrent ? "当前测评 · 非申请快照" : "申请时部分快照"}</span>}
          <span>已修改：{changed} 项</span><span>未修改：{unchanged} 项</span>
          <span>人工填写：{manual} 项</span>{missing>0&&<span>未核实：{missing} 项</span>}
        </div>
      </header>
      <div className="purchase-evidence__cards">
        {states.map(({key,label,original,current,status}) => {
          const history = evidence.correction_history.filter(item=>item.dimension===key);
          const last = history.length ? history[history.length-1] : undefined;
          const hasHistory = history.length>0;
          const reason = last?.reason?.trim();
          return <div key={key} className={`purchase-evidence__score-card ${key==='market'?'is-market':''}`}>
            <div className="purchase-evidence__score-head"><strong>{label}</strong><span>权重 {evidence.weights?.[key] == null ? '—' : `${evidence.weights[key]}%`}</span></div>
            <div className={`purchase-evidence__state purchase-evidence__state--${status}`}>
              {status==='manual'?'人工填写':status==='changed'?'已修改':status==='unchanged'?'未修改':'未核实'}</div>
            <div className="purchase-evidence__score-numbers">
              {status==='changed'&&<><b>{shown(original)}</b><span className="purchase-evidence__arrow">→</span></>}
              <strong>{shown(reviewDetail && !reviewCurrent && current == null ? original : current)}</strong><span>/10</span>
            </div>
            {/* NP_PURCHASE_REASON_TOOLTIP_V3: use the existing two-line reason and default Ant Tooltip. */}
            {status==='changed' || (status==='unchanged' && hasHistory) ? <>
              {status==='unchanged' && <div className="purchase-evidence__unchanged-caption">已恢复系统原始评分</div>}
              <div className="purchase-evidence__correction-preview"><strong>修正原因</strong>
                <Tooltip trigger={['hover','focus']} placement="top" autoAdjustOverflow zIndex={1300}
                  title={reason ? <span style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{reason}</span> : undefined}>
                  <p tabIndex={reason ? 0 : undefined}>{reason || '修正记录缺少原因'}</p>
                </Tooltip>
              </div>
            </> : <div className="purchase-evidence__unchanged-caption">
              {reviewDetail && !reviewCurrent && current == null && original != null ? '申请时系统分 · 修正后未核实' : status==='manual'?(reviewDetail?'人工填写的市场评分':'申请前人工填写的市场评分'):status==='missing'?'评分证据未核实':'系统自动评分'}</div>}


          </div>;
        })}
      </div>
    </section>
    <section className="purchase-evidence__summary" aria-label="审批依据摘要">
      <header className="purchase-evidence__heading"><h3><span className="purchase-evidence__heading-icon" aria-hidden="true"><FileTextOutlined/></span>审批依据摘要</h3><span className="purchase-evidence__caption">{reviewDetail ? (reviewCurrent ? "当前测评 · 只读（原始评级及总分见顶部）" : "申请时部分快照 · 只读") : "申请时留存 · 只读"}</span></header>
      <div className="purchase-evidence__entries">
        <RiskRow evidence={evidence}/>
        <MarketRow evidence={evidence}/>
        <ConclusionRow evidence={evidence} record={record}/>
        <ReasonRow record={record} reviewDetail={reviewDetail}/>
      </div>
    </section>
  </div>;
}

// PURCHASE_APPROVAL_LAYOUT_ALIGNMENT_V1

// PURCHASE_RISK_MARKET_DETAIL_ALIGNMENT_V2
