// 金额、缺数原因与合计说明共用卡片，不更改其他财务页面的提示。
import { Tooltip } from "antd";
import { InlineDetail } from "./detailContext";
import { useContext, type ReactElement, type ReactNode } from "react";

export function ProfitTip({ title, note, children, detail }: {
  title: string; note?: string; children: ReactElement; detail?: ReactNode;
}) {
  const card = <section className="sp-detail">
      <strong>{title}</strong>
      {detail && <><header><span>项目</span><span>金额</span><span>占比</span></header>{detail}</>}
      {note && <p>{note}</p>}
    </section>;
  if (useContext(InlineDetail)) return card;
  return <Tooltip color="white" mouseEnterDelay={0.2} mouseLeaveDelay={0.12}
    styles={{ root: { maxWidth: "min(410px, 94vw)" }, body: { padding: 0, borderRadius: 10, boxShadow: "0 6px 24px #15355920, 0 0 0 1px #dde6f0" } }}
    title={card}>{children}</Tooltip>;
}
