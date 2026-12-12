import { ListingStageIcon } from "./ListingStatusVisuals";
import { stageTone, listingGradeTone } from "./listingStatusPalette";
import type { ListingManagementRow } from "@/pages/products/listingManagementData";
import "./ListingExplanationCards.css";

// LIFECYCLE_COMPACT_REASON_20261105: operational wording, concise evidence, no raw codes.


// Do not invent fractional "pieces": 0.0000 -> 0 件; non-integer pieces -> data anomaly.
const displayLifecycleEvidenceValue = (label: string, raw: string): string => {
  if (label === "截止日WFS可售" || label === "Listing当前WFS库存") {
    const matched = /^\s*(-?\d+(?:\.\d+)?)\s*件\s*$/.exec(raw);
    if (matched) {
      const qty = Number(matched[1]);
      return Number.isSafeInteger(qty) ? `${qty.toLocaleString("zh-CN")} 件` : "库存数量异常，请核对";
    }
    return raw === "缺失" ? "暂无数据" : raw;
  }
  if (label === "四周销量已核实日期数（早→近）" && /^\d+(?:\/\d+){3}$/.test(raw)) {
    return `${raw.replace(/\//g, "、")} 天`;
  }
  return raw.replace(/(\d+)\/(\d+)天/g, "$1 / $2 天");
};


const displayValue = (value: string | number | null | undefined) =>
  value == null || value === "" || value === "缺失" ? "—" : String(value);

const percent = (value?: string | null) => {
  if (value == null || value === "") return "—";
  const number = Number(value);
  return Number.isFinite(number) ? `${number.toFixed(2)}%` : "—";
};

const decimal = (value?: string | null) => {
  if (value == null || value === "") return "—";
  const number = Number(value);
  return Number.isFinite(number)
    ? number.toLocaleString("zh-CN", { maximumFractionDigits: 2, minimumFractionDigits: 0 })
    : "—";
};

const amount = (value?: string | null, currency?: string) => {
  if (value == null || value === "" || !currency) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  const unit = currency === "USD" ? "美元" : currency === "CNY" ? "人民币" : currency;
  return `${number.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${unit}`;
};

const REASON_CN: Record<string, string> = {
  OWNER_ACCEPTED_HISTORICAL_WFS_BASELINE: "首次有货已核实；趋势数据尚不足，因此先归为启动期。",
  HISTORICAL_FIRST_WFS_NOT_LAUNCH_VERIFIED: "首次有货日期还没核实清楚。",
  FIRST_WFS_POSITIVE_NOT_VERIFIED: "还没有找到可信的首次有货记录。",
  CUTOFF_WFS_SNAPSHOT_MISSING: "截止日库存记录缺失。",
  MANUAL_STAGE_PROTECTED: "当前生命周期是人工设置，系统不自动改。",
  WORKFLOW_STAGE_PROTECTED: "当前生命周期由业务流程控制，系统不自动改。",
  ACTIVE_NEW_PRODUCT_TESTING: "依据新品管理实际测评状态归入测品期。",
  ACTIVE_NEW_PRODUCT_PROMOTION: "依据实际打品跟踪业务状态归入打品期。",
  ARCHIVED_PROTECTED: "该商品已归档，不参与自动判断。",
  STOCKOUT_PREVIOUS_STAGE_UNKNOWN: "缺少断货前阶段记录。",
  REPAIR_HISTORY_UNKNOWN: "缺少修复期历史记录。",
  STARTUP_OBSERVATION_INCOMPLETE: "启动自然日尚未满规定周期。",
  STARTUP_DATE_OR_COUNT_UNKNOWN: "首次可售日期尚未核实。",
  REPAIR_OBSERVATION_INCOMPLETE: "修复自然日尚未满规定周期。",
  REPAIR_COUNT_UNKNOWN: "修复起算日期尚未核实。",
  LOW_STOCK_DURATION_MET: "连续低库存自然日达到断货门槛。",
  WEIGHTED_DAILY_SALES_BELOW_THRESHOLD: "固定自然日窗口加权销量低于滞销阈值。",
  GROWTH_DECLINE_OR_STABLE_FALLBACK: "按四个自然周的销量趋势判定。",
  TURNOVER_COVERAGE_INSUFFICIENT: "销量窗口存在未核实日期。",
  TREND_COVERAGE_INSUFFICIENT: "四周销量窗口存在未核实日期。",
  FINANCIAL_COVERAGE_INSUFFICIENT: "财务窗口存在未核实日期，当前等级保留。",
  GRADE_FIRST_WFS_DATE_UNVERIFIED: "首次可售日期未核实，不补造开售前经营数据。",
  GRADE_WINDOW_PRECEDES_FIRST_WFS: "自然日窗口包含首次可售前日期。",
  NO_REVENUE_NO_ACTIVITY: "两个窗口均无经营活动，非滞销阶段暂不评级。",
  MARGIN_UNDEFINED: "销售额分母不足，无法计算利润率。",
  MIXED_PROFIT_POLICY_PENDING: "两个窗口盈亏方向不同，规则待核实。",
  MEDIUM_MARGIN_ONLY: "短期无经营活动，使用中期实际利润率。",
  STOCKOUT_RECOVERY_NOT_VERIFIED: "截止日库存恢复尚未核实。",
  STOCKOUT_RECOVERY_DURATION_UNKNOWN: "断货持续时间证据不足。",
  RUNNING_CLEARANCE_STAGE_MISMATCH: "进行中的清货与当前生命周期不一致，待核实审批和人工状态。",
  WORKFLOW_OR_MANUAL_PROTECTED: "新品业务、清货、归档或人工状态受保护。",
  UNRECOGNIZED_EXISTING_STAGE: "当前生命周期暂时无法识别。",
  REQUEST_TIMEOUT: "读取超时，请重新打开。",
  NOT_FOUND: "商品不存在或无查看权限。",
  FORBIDDEN: "无查看权限。",
  DATA_SCOPE_DENIED: "无查看权限。",
  LISTING_DIAGNOSTIC_READ_FAILED: "数据读取失败，请重新打开。",
};

const chineseText = (raw?: string | null, fallback = "原因未记录") => {
  if (!raw) return fallback;
  const text = raw.trim();
  const prefix = /^([A-Z][A-Z0-9_]+)\s*[:：]\s*/.exec(text);
  const body = prefix ? text.slice(prefix[0].length).trim() : text;
  const localized = body
    .replace(/\bWFS\b/g, "沃尔玛仓")
    .replace(/\bMSKU\b/g, "店铺商品编码")
    .replace(/\bSKU\b/g, "商品编码")
    .replace(/\bItem\s*ID\b/gi, "商品编号")
    .replace(/\bUSD\b/g, "美元")
    .replace(/\bLA\b/g, "美国西部")
    .replace(/试算/g, "计算")
    .replace(/（[A-Z][A-Z0-9_]+）/g, "")
    .trim();
  if (/[\u3400-\u9fff]/.test(localized) && !/[A-Z][A-Z0-9_]*_[A-Z0-9_]+/.test(localized)) return localized;
  return REASON_CN[text] ?? (prefix ? REASON_CN[prefix[1]] : undefined) ?? fallback;
};

const weekLabel = (cutoff: string, index: number) => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(cutoff)) return `第${index + 1}周`;
  const last = new Date(`${cutoff}T00:00:00Z`);
  if (!Number.isFinite(last.getTime()) || last.toISOString().slice(0, 10) !== cutoff) return `第${index + 1}周`;
  const shift = (days: number) => new Date(last.getTime() + days * 86400000);
  const start = shift(-27 + index * 7);
  const end = shift(-21 + index * 7);
  const label = (day: Date) => `${String(day.getUTCMonth() + 1).padStart(2, "0")}/${String(day.getUTCDate()).padStart(2, "0")}`;
  return <span className="lec-week-date" title={`${start.toISOString().slice(0, 10)} 至 ${end.toISOString().slice(0, 10)}`}>
    <span>{label(start)}</span>
    <span className="lec-week-end">至 {label(end)}</span>
  </span>;
};

const lifecycleMeaning = (stage?: string) => {
  if (stage === "滞销期") return "固定自然日窗口的加权日均销量低于配置阈值。";
  if (stage?.includes("启动")) return "从已确认首次WFS可售日期开始，按自然日计算启动周期。";
  if (stage?.includes("成长期")) return "销量开始爬升，商品进入持续放量阶段。";
  if (stage?.includes("稳定")) return "销量和库存相对稳定，维持正常经营。";
  if (stage?.includes("衰退")) return "销量走弱，需要关注库存和利润变化。";
  if (stage?.includes("修复")) return "数据或经营状态异常，等待恢复后再判断。";
  if (stage?.includes("断货")) return "当前缺货，系统按缺货状态管理。";
  return "根据近期库存和销量表现，系统自动判断当前经营阶段。";
};

// LA business dates are calendar dates, not browser-local timestamps.
const calculationPeriod = (cutoff?: string, days?: number) => {
  if (!cutoff || !/^\d{4}-\d{2}-\d{2}$/.test(cutoff)) return null;
  const end = new Date(`${cutoff}T00:00:00Z`);
  if (!Number.isFinite(end.getTime()) || end.toISOString().slice(0, 10) !== cutoff) return null;
  if (days == null || !Number.isSafeInteger(days) || days < 1) return null;
  const start = new Date(end.getTime() - (days - 1) * 86400000);
  if (!Number.isFinite(start.getTime())) return null;
  const first = start.toISOString().slice(0, 10);
  const sameYear = start.getUTCFullYear() === end.getUTCFullYear();
  const short = (date: string) => date.slice(5).replace("-", "/");
  return {
    text: `${sameYear ? short(first) : first} ～ ${sameYear ? short(cutoff) : cutoff}（${days}天）`,
    full: `${first} 至 ${cutoff}（美国西部业务日期，共${days}天）`,
  };
};

function HeaderBar({ icon, title, version, cutoff, days }: { icon: string; title: string; version?: number; cutoff?: string; days?: number }) {
  const period = calculationPeriod(cutoff, days);
  return <div className="lec-topbar">
    <div className="lec-topbar-left">
      <div className="lec-topbar-icon">{icon}</div>
      <div className="lec-topbar-title">{title}</div>
      {version != null && version > 0 && <div className="lec-version">规则 {version}</div>}
    </div>
    <div className="lec-cutoff" title={period?.full ?? "美国西部业务日期"}>{period ? `计算日期：${period.text}` : cutoff ? `数据截至：${cutoff}（美国西部）` : "计算日期：—"}</div>
  </div>;
}

function MetricBox({ tone, icon, label, value }: { tone: string; icon: string; label: string; value: string }) {
  return <div className={`lec-metric-box ${tone}`}>
    <div className="lec-metric-icon">{icon}</div>
    <div className="lec-metric-content">
      <div className="lec-metric-label">{label}</div>
      <div className="lec-metric-value">{value}</div>
    </div>
  </div>;
}

function SectionTitle({ icon, children }: { icon: string; children: React.ReactNode }) {
  return <div className="lec-section-title"><span>{icon}</span><strong>{children}</strong></div>;
}

export function LifecycleDiagnosticCard({ diagnostic, stage }: {
  diagnostic: NonNullable<ListingManagementRow["lifecycleDiagnostic"]>;
  stage: string;
}) {
  const main = diagnostic.reasons[0];
  const loading = diagnostic.reasonCode === "DIAGNOSTIC_LOADING";
  const pending = diagnostic.reasonCode === "PREVIEW_NOT_AVAILABLE";
  const error = diagnostic.latestError;
  const ready = !loading && !pending && !error && diagnostic.latestAvailable !== false;
  const get = (label: string) => {
    const value = diagnostic.evidence.find((entry) => entry.label === label)?.value;
    return value == null ? "—" : displayValue(displayLifecycleEvidenceValue(label, value));
  };
  const reason = chineseText(main?.detail, "依据不足");
  return <div className="lec-panel lifecycle" data-tone={stageTone(stage)}>
    <HeaderBar icon="📈" title="生命周期判定说明" version={diagnostic.ruleVersion} cutoff={diagnostic.cutoffLa} days={30} />
    <div className="lec-hero lifecycle">
      <div className="lec-hero-main">
        <div className="lec-hero-label">当前生命周期</div>
        <div className="lec-hero-result">{stage || "待判定"}</div>
      </div>
      <div className="lec-hero-divider" />
      <div className="lec-hero-detail">
        <div className="lec-hero-label with-icon">ⓘ 阶段含义</div>
        <div className="lec-hero-text">{lifecycleMeaning(stage)}</div>
      </div>
      <div className="lec-hero-art" aria-hidden="true"><ListingStageIcon stage={stage} /></div>
    </div>
    {!loading && !pending && !error && diagnostic.latestAvailable !== false && <div className="lec-info-row">本轮只读候选：{diagnostic.candidateStage ?? "未形成阶段"}；当前正式生命周期不因试算而改变。</div>}
    {error && <div className="lec-error" role="alert">{chineseText(error, "数据读取失败，请重新打开")}</div>}
    {(loading || pending) && <div className="lec-loading">读取中…</div>}
    {ready && <>
      <SectionTitle icon="📚">近期库存与销量</SectionTitle>
      <div className="lec-metric-grid">
        <MetricBox tone="blue" icon="📅" label="最早有货日期" value={get("历史首次有货观测")} />
        <MetricBox tone="purple" icon="📦" label="截止日仓库可售库存" value={get("截止日WFS可售")} />
        <MetricBox tone="green" icon="📊" label="近30天库存达标日" value={get("近30天库存达标日")} />
        <MetricBox tone="orange" icon="⚠️" label="连续低库存" value={get("当前连续低库存")} />
      </div>
      {diagnostic.evidence.some((entry) => entry.label === "加权日均销量") && <div className="lec-info-row"><strong>加权日均销量：</strong>{get("加权日均销量")}</div>}
      {stage === "启动期" && <div className="lec-info-row"><strong>启动期自然日：</strong>{get("启动期自然日")}</div>}
      {stage === "修复期" && <div className="lec-info-row"><strong>修复期自然日：</strong>{get("修复期自然日")}</div>}
      <SectionTitle icon="📶">近四周销量趋势</SectionTitle>
      <div className="lec-table-shell">
        <table className="lec-table lec-weeks" aria-label="近四周销量趋势">
          <thead>
            <tr>
              <th>指标</th>
              {[0, 1, 2, 3].map((week) => <th key={week}>{weekLabel(diagnostic.cutoffLa, week)}</th>)}
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>已核实日期数</td>
              {[0, 1, 2, 3].map((index) => <td key={index}>{displayValue(diagnostic.weeklyValidDays?.[index])}</td>)}
            </tr>
            <tr>
              <td>日均销量</td>
              {[0, 1, 2, 3].map((index) => <td key={index}>{decimal(diagnostic.weeklyAverageSales?.[index])}</td>)}
            </tr>
          </tbody>
        </table>
      </div>
      <div className="lec-info-row"><strong>近期判断：</strong>{reason}</div>
    </>}
  </div>;
}

export function GradeDiagnosticCard({ diagnostic, grade }: {
  diagnostic: NonNullable<ListingManagementRow["gradeDiagnostic"]>;
  grade: string;
}) {
  const loading = diagnostic.reason.startsWith("正在读取判定数据");
  const pending = diagnostic.reason.includes("点击图标读取判定依据");
  const ready = !loading && !pending && !diagnostic.latestError && (diagnostic.valid7 != null || diagnostic.valid14 != null);
  const short = diagnostic.shortWindow;
  const medium = diagnostic.mediumWindow;
  const shortDays = short?.days ?? diagnostic.shortDays;
  const mediumDays = medium?.days ?? diagnostic.mediumDays;
  const weight = (value?: number) => value == null ? "—" : `${value}%`;
  const shortMargin = short?.margin_percent ?? diagnostic.margin7;
  const mediumMargin = medium?.margin_percent ?? diagnostic.margin14;
  const rows = [
    ["财务数据覆盖（自然日）", short?.valid_days != null && shortDays != null ? `${short.valid_days} / ${shortDays} 天` : "—", medium?.valid_days != null && mediumDays != null ? `${medium.valid_days} / ${mediumDays} 天` : "—"],
    ["销售额", amount(short?.sales_amount, short?.currency_code), amount(medium?.sales_amount, medium?.currency_code)],
    ["实际利润", amount(short?.profit_amount, short?.currency_code), amount(medium?.profit_amount, medium?.currency_code)],
    ["利润率", percent(shortMargin), percent(mediumMargin)],
    ["计算权重", weight(short?.weight_percent), weight(medium?.weight_percent)],
  ];
  const formulaAvailable = shortMargin != null && mediumMargin != null && short?.weight_percent != null && medium?.weight_percent != null && diagnostic.weightedMargin != null;
  return <div className="lec-panel grade" data-tone={listingGradeTone[grade] ?? "neutral"}>
    <HeaderBar icon="⭐" title="产品等级判定说明" version={diagnostic.ruleVersion} cutoff={diagnostic.cutoffLa} days={mediumDays} />
    <div className="lec-hero grade">
      <div className="lec-grade-card">
        <div className="lec-hero-label">当前商品等级</div>
        <div className={`lec-grade-result grade-${grade || "empty"}`}>{grade || "待评级"}</div>
      </div>
      <div className="lec-hero-divider" />
      <div className="lec-grade-summary">
        <div className="lec-hero-label">{grade === "E" ? "等级含义" : "近期加权利润率"}</div>
        <div className="lec-grade-margin">{grade === "E" ? "低动销、不亏损" : ready ? percent(diagnostic.weightedMargin) : "—"}</div>
      </div>
      <div className="lec-hero-art" aria-hidden="true"><span className="lec-grade-art-badge">{listingGradeTone[grade] ? grade : "—"}</span></div>
    </div>
    {diagnostic.history && <div className="lec-info-row">正式等级：{diagnostic.history.result}；发布截止日：{diagnostic.history.cutoff_la ?? "未记录"}</div>}
    {!loading && !pending && !diagnostic.latestError && <div className="lec-info-row">本轮只读候选：{diagnostic.candidate ?? "未形成等级"}；当前正式等级不因只读试算而改变。</div>}
    {!loading && !pending && !diagnostic.latestError && grade && !diagnostic.candidate && <div className="lec-info-row">本轮未形成可发布的新等级；当前显示为保留的历史等级，不代表本轮财务评级已通过。</div>}
    {!loading && !pending && !diagnostic.latestError && !diagnostic.history && <div className="lec-info-row">当前等级的正式发布记录尚未核实。</div>}
    {diagnostic.latestError && <div className="lec-error" role="alert">{chineseText(diagnostic.latestError, "数据读取失败，请重新打开")}</div>}
    {(loading || pending) && <div className="lec-loading">读取中…</div>}
    {ready && <>
      <SectionTitle icon="📶">近期销售与利润</SectionTitle>
      <div className="lec-table-shell">
        <table className="lec-table" aria-label="等级计算明细">
          <thead>
            <tr><th>计算指标</th><th>{shortDays != null ? `近${shortDays}天` : "短期"}</th><th>{mediumDays != null ? `近${mediumDays}天` : "中期"}</th></tr>
          </thead>
          <tbody>
            {rows.map(([label, a, b]) => <tr key={label}><td>{label}</td><td>{a}</td><td>{b}</td></tr>)}
          </tbody>
        </table>
      </div>
      {shortMargin == null && mediumMargin != null && Number(short?.sales_amount) === 0 && Number(short?.profit_amount) === 0 && diagnostic.weightedMargin != null && <div className="lec-info-row">短期无经营活动，评级采用中期实际利润率。</div>}
      {formulaAvailable && <div className="lec-formula"><strong>加权利润率计算：</strong>{percent(shortMargin)} × {weight(short?.weight_percent)} + {percent(mediumMargin)} × {weight(medium?.weight_percent)} = <span>{percent(diagnostic.weightedMargin)}</span></div>}
    </>}
    {!diagnostic.candidate && !loading && !pending && !diagnostic.latestError && <div className="lec-info-row">{chineseText(diagnostic.reason, "评级依据不足")}</div>}
  </div>;
}
