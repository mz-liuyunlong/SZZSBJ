/** 流水详情抽屉和其中的异常说明；从 FinanceCashFlowPage.tsx 原样搬出。 */
import { CheckOutlined, CloseOutlined } from "@ant-design/icons";
import { Popconfirm, Button, Descriptions, Divider, Drawer, Space, Tag, Tooltip, Typography } from "antd";
import { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import { asLive, exclNote, fxNote, type LiveCashLine } from "@/pages/finance/cash-flow/journalApi";
import { ALERT_GUIDE, alertSectionView, type CashAlert, type FsDetail } from "@/pages/finance/cash-flow/data";
import { accountLabel, type CashLine, type CashSnapshot, type FeishuApproval } from "@/pages/finance/localFinData";
import { EMPTY, type ReviewMark, REVIEW_TAG, baseReview, PREVIEW_ACTION_TIP, type ApprovalView, amountDiff, compareRows } from "@/pages/finance/cash-flow/journalShared";
import { CompareTable, ApprovalPanel } from "@/pages/finance/cash-flow/ApprovalDrawer";
import { EditableText, FeeConfirm, PairButton, ReviewUndo, SplitButton, SplitParts } from "@/pages/finance/cash-flow/LineActions";
import { AlertCloseButton, CnyEditButton } from "@/pages/finance/cash-flow/LineExtraActions";
import { approvalRefCount, partApprovalGroups, partGroupCompareLine, wholeCompareLine } from "@/pages/finance/cash-flow/journalParts";
import type { ReviewStage } from "@/pages/finance/cash-flow/journalShared";

/* ======================================================= 异常（并入日记账；不分等级，所有异常都要处理） */
export function AlertSection({ alerts, line, can, closedReasons = new Map() }: { can?: (key: string) => boolean; alerts: CashAlert[]; line?: LiveCashLine; closedReasons?: Map<string, string> }) {
  if (!alerts.length) return null;
  const { count, items, hints } = alertSectionView(alerts, closedReasons);
  return (
    <>
      <Divider orientation="left">异常（{count}）</Divider>
      <div className="fin-cash-flow__alerts">
        {items.map(({ item, closed, view }) => (
          <div key={item.id} className="fin-cash-flow__alert">
            <Space size={8} wrap><Tooltip title={view.tip}><Tag color={view.color} bordered={false}>{view.text}</Tag></Tooltip><Typography.Text type="secondary">编号 {item.ref}</Typography.Text></Space>
            <Typography.Paragraph type={closed ? "secondary" : undefined} className="fin-cash-flow__alert-msg">{item.msg}</Typography.Paragraph>
            {closed ? <Typography.Text type="secondary">{view.tip}</Typography.Text> : ALERT_GUIDE[item.type] && <Typography.Text type="secondary">处理：{ALERT_GUIDE[item.type].guide}</Typography.Text>}
            {line && !closed && <Space size={8}>{can?.("confirm-fee") && <FeeConfirm key={`${line.id}-${item.id}`} line={line} alert={item} />}{can?.("close-alert") && <AlertCloseButton alert={item} />}</Space>}
          </div>
        ))}
        {hints.map((item) => (
          <div key={item.id} className="fin-cash-flow__alert">
            <Space size={8} wrap><Tag bordered={false}>{item.type}</Tag><Typography.Text type="secondary">数据提示，不算异常</Typography.Text></Space>
            <Typography.Paragraph type="secondary" className="fin-cash-flow__alert-msg">{item.msg}</Typography.Paragraph>
          </div>
        ))}
      </div>
    </>
  );
}

/* ======================================================= 流水详情抽屉
 * 顺序（Rocky 11-03）：流水字段 → 关联审批单（比对 + 字段 + 凭证）→ 底部终审按钮。终审一笔一笔点；终审不通过必填原因，驳回到待初审。 */
export function LineDrawer({ line, review, data, approvalsOf, alerts, live, can, stageOf, onClose, onOpenApproval, onPass, onReject, onExclude, onUnexclude, closedReasons }: {
  onExclude?: (line: LiveCashLine) => void;
  onUnexclude?: (line: LiveCashLine) => void;
  line?: CashLine; review?: ReviewMark; data: CashSnapshot; alerts: CashAlert[]; details: Record<string, FsDetail>; approvalsOf: (line: CashLine) => ApprovalView[];
  live?: boolean; can: (action: string) => boolean; stageOf?: (line: CashLine) => ReviewStage; onClose: () => void; onOpenApproval: (item: FeishuApproval) => void; onPass: (line: CashLine) => void; onReject: (line: CashLine) => void;
  /** 已关闭的异常：编号 → 关闭原因（详情和表格同一个显示规则） */
  closedReasons?: Map<string, string>;
}) {
  if (!line) return null;
  const account = data.accounts.find((item) => item.id === line.acct);
  const cat = data.cats.find((item) => item.code === line.cat);
  const approvals = new Map(data.feishu.map((item) => [item.serial, item]));
  const mark = review ?? baseReview(line);
  /* 整笔挂的单只和没被拆分行占用的金额比（刘云龙 #339 第二轮终审，和后端分摊口径一致） */
  const wholeLine = wholeCompareLine(line);
  const views = approvalsOf(line);
  /* 拆分行挂的审批单（刘云龙 #339 终审）：按各行折人民币比对；差额说明只看整笔挂的单 */
  const partGroups = partApprovalGroups(line);
  const finalTurn = mark.stage === "ok1";
  const turnTip = finalTurn ? "" : mark.stage === "ok2" ? "已终审" : "还没初审通过，轮不到终审";
  const liveLine = live ? asLive(line) : undefined;
  const locked = liveLine?.monthClosed;
  const undo = mark.stage === "ok1" || mark.stage === "rej1" ? can("review1-undo") : (mark.stage === "ok2" || mark.stage === "rej2") && can("review2-undo");
  const resets = mark.stage === "ok1" || mark.stage === "ok2";
  const canReset = !resets || (can("review1-undo") && (mark.stage !== "ok2" || can("review2-undo")));
  const editableLine = !locked && can("set-cny") ? liveLine : undefined;
  return (
    <Drawer open width={720} rootClassName="fin-cash-flow__drawer" onClose={onClose} title={`流水 ${line.date} · ${accountLabel(account) || line.acct}`}
      extra={locked ? <Tag>已锁月</Tag> : liveLine && <Space>
        {liveLine.autoExcludeReason ? <Tag>自动剔除，改分类可恢复</Tag> : liveLine.excludeReason ?
          can("unexclude") && <Popconfirm title={resets ? "撤销剔除并退回待初审？" : "撤销剔除？"} onConfirm={() => onUnexclude?.(liveLine)}>
            <Button disabled={!canReset} title={canReset ? undefined : "需要对应撤审权限"}>撤销剔除</Button>
          </Popconfirm> :
          can("exclude") && <Button danger disabled={!canReset || !!liveLine.parts?.length} title={!canReset ? "需要对应撤审权限" : liveLine.parts?.length ? "先还原拆分" : undefined} onClick={() => onExclude?.(liveLine)}>剔除</Button>}
        {can(liveLine.manualPair ? "unpair" : "pair") && <PairButton key={liveLine.id + "-pair"} line={liveLine} data={data} stageOf={stageOf ?? ((item) => baseReview(item).stage)} />}
        {can(liveLine.parts?.length ? "unsplit" : "split") && <SplitButton key={liveLine.id} line={liveLine} />}
      </Space>}
      footer={!locked && (undo || can("review2") || can("reject2")) && <div className="fin-cash-flow__footer">

        {undo && liveLine && <ReviewUndo key={liveLine.id} line={liveLine} stage={mark.stage} />}
        {can("review2") && <Tooltip title={turnTip || (live ? "" : PREVIEW_ACTION_TIP)}><Button type="primary" icon={<CheckOutlined aria-hidden="true" />} disabled={!finalTurn} onClick={() => onPass(line)}>终审通过</Button></Tooltip>}
        {can("reject2") && <Tooltip title={turnTip || "必填原因，驳回到待初审"}><Button danger icon={<CloseOutlined aria-hidden="true" />} disabled={!finalTurn} onClick={() => onReject(line)}>终审不通过</Button></Tooltip>}
      </div>}>
      <Descriptions size="small" column={1} bordered>
        <Descriptions.Item label="流水 id">{line.id}</Descriptions.Item>
        <Descriptions.Item label="日期 / 时间">{line.date} {line.time ?? ""}</Descriptions.Item>
        <Descriptions.Item label="金额"><FinMoney value={line.amt} cur={line.cur} masked={line.masked} /></Descriptions.Item>
        {line.cur !== "CNY" && <Descriptions.Item label="折人民币"><FinMoney value={line.cny} masked={line.masked} />{fxNote(line) && <Typography.Text type="secondary">（{fxNote(line)}）</Typography.Text>}{editableLine && <CnyEditButton key={`${editableLine.id}-cny`} line={editableLine} />}</Descriptions.Item>}
        <Descriptions.Item label="余额"><FinMoney value={line.bal ?? null} cur={line.cur} masked={line.masked} /></Descriptions.Item>
        <Descriptions.Item label="摘要">{line.masked ? "****" : liveLine ? <EditableText key={`${liveLine.id}-sum`} line={liveLine} field="description" editable={!locked && can("edit-text")} /> : line.sum || EMPTY}</Descriptions.Item>
        <Descriptions.Item label="备注">{line.masked ? "****" : liveLine ? <EditableText key={`${liveLine.id}-memo`} line={liveLine} field="memo" editable={!locked && can("edit-text")} /> : line.memo || EMPTY}</Descriptions.Item>
        <Descriptions.Item label="对方">{line.party || EMPTY}</Descriptions.Item>
        {liveLine?.parts?.length ? <Descriptions.Item label={`拆分（${liveLine.parts.length} 行）`}><SplitParts line={liveLine} data={data} editable={!locked && can("edit-category")} /></Descriptions.Item> : <Descriptions.Item label="类别">{line.cat ? `${line.cat} ${cat?.big ?? ""}·${cat?.name ?? ""}` : <Tag color="red" bordered={false}>待分类</Tag>}<Typography.Text type="secondary">（来源：{line.cat_src || "—"}）</Typography.Text></Descriptions.Item>}
        <Descriptions.Item label="配对">{line.pair ? <Space size={6}>{line.pair}{liveLine?.manualPair && <Tag bordered={false} color="blue">人工配对</Tag>}{(() => { const others = data.lines.filter((item) => item.pair === line.pair && item.id !== line.id); return others.length ? <Typography.Text type="secondary">对方：{others.map((item) => `${item.date} ${accountLabel(data.accounts.find((acct) => acct.id === item.acct)) || item.acct} ${item.amt ?? ""}`).join("；")}</Typography.Text> : null; })()}</Space> : EMPTY}</Descriptions.Item>
        <Descriptions.Item label="标记">{line.flags.length ? line.flags.map((flag) => <Tag key={flag} bordered={false}>{flag}</Tag>) : EMPTY}</Descriptions.Item>
        {liveLine && exclNote(liveLine) && <Descriptions.Item label="剔除金额">{exclNote(liveLine)}</Descriptions.Item>}
        {(liveLine?.excludeReason || liveLine?.autoExcludeReason) && <Descriptions.Item label="剔除原因">{liveLine.excludeReason ?? `${liveLine.autoExcludeReason}（自动剔除，改类别即可撤销）`}</Descriptions.Item>}
        <Descriptions.Item label="审核"><Tag bordered={false} color={REVIEW_TAG[mark.stage].color}>{REVIEW_TAG[mark.stage].text}</Tag>{mark.reason && <Typography.Text type="danger">原因：{mark.reason}</Typography.Text>}</Descriptions.Item>
      </Descriptions>
      <AlertSection alerts={alerts} line={liveLine} can={locked ? undefined : can} closedReasons={closedReasons} />
      <Divider orientation="left">关联审批单（{approvalRefCount(line)}）</Divider>
      {views.length === 0 && partGroups.length === 0 ? <Typography.Text type="secondary">无审批单。日记账不强制匹配审批单，照样可以初审、终审。</Typography.Text> : <>
        {views.length > 0 && <>
          {partGroups.length > 0 && <Typography.Text strong>整笔挂的审批单（剩余 <FinMoney value={wholeLine.amt == null ? null : Math.abs(wholeLine.amt)} cur={wholeLine.cur} />）</Typography.Text>}
          <CompareTable rows={compareRows(wholeLine, views)} />
          {(amountDiff(wholeLine, views) ?? 0) !== 0 && (
            <div className="fin-cash-flow__section">
              <Typography.Text strong>差额说明（初审填）：</Typography.Text>
              {mark.note ? <Typography.Text>{mark.note}</Typography.Text> : <Typography.Text type="danger">还没填。初审通过时必须写。</Typography.Text>}
            </div>
          )}
          <div className="fin-cash-flow__section">
            {views.map((view) => <ApprovalPanel key={view.serial} view={view} onOpen={approvals.get(view.serial) ? () => onOpenApproval(approvals.get(view.serial) as FeishuApproval) : undefined} />)}
          </div>
        </>}
        {partGroups.map((group) => {
          const compareLine = partGroupCompareLine(line, group);
          const groupViews = approvalsOf(compareLine);
          return (
            <div key={group.index} className="fin-cash-flow__section">
              <Space size={6}><Tag bordered={false} color="blue">第 {group.index + 1} 行</Tag><Typography.Text type="secondary">这一行 <FinMoney value={group.amt} cur={line.cur} />{line.cur !== "CNY" && group.cny != null ? <>（折人民币 <FinMoney value={group.cny} />）</> : null}</Typography.Text></Space>
              <CompareTable rows={compareRows(compareLine, groupViews)} />
              {groupViews.map((view) => <ApprovalPanel key={view.serial} view={view} onOpen={approvals.get(view.serial) ? () => onOpenApproval(approvals.get(view.serial) as FeishuApproval) : undefined} />)}
            </div>
          );
        })}
      </>}
      <Typography.Paragraph type="secondary">可按授权审核本人经办的流水。初审通过后才能终审。驳回时请填写原因。</Typography.Paragraph>
    </Drawer>
  );
}
