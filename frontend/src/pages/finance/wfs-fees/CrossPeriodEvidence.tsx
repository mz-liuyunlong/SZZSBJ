import { Tag } from "antd";

export interface CrossEvidence {
  kind: "disposal" | "inbound";
  total: string;
  bill_date?: string | null;
  settlement_date?: string | null;
  shares: { report_date: string; amount: string; rows: number }[];
}

const money = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2,
});

export function CrossPeriodEvidence({ items, current }: {
  items?: CrossEvidence[];
  current: string | null;
}) {
  if (!items?.length) return null;
  return (
    <div style={{ flex: "0 0 auto", marginBottom: 8, maxHeight: 152, overflow: "auto", lineHeight: 1.7 }}>
      {items.map((e, index) => (
        <div key={index}>
          {e.kind === "disposal" ? (
            <>
              <Tag color="blue">处置费跨期</Tag>
              {e.shares[0]?.rows} 笔合计 {money.format(Number(e.total))}，领星账单日 {e.bill_date}，
              Walmart 结算归属账单日 {e.settlement_date}。两期处置费合计一致。
            </>
          ) : (
            <>
              <Tag color="blue">运输费跨期</Tag>
              同一货件专报合计 {money.format(Number(e.total))}，已按结算明细计入
              {e.shares.map((part, i) => (
                <span key={part.report_date}>
                  {i === 0 ? " " : "、"}
                  {part.report_date}{current === part.report_date && "（本期）"}
                  {" "}{money.format(Number(part.amount))}（{part.rows} 笔）
                </span>
              ))}。专报不再重复计费。
            </>
          )}
        </div>
      ))}
    </div>
  );
}
