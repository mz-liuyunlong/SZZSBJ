import { Popover } from "antd";
import { useContext, useState, type ReactNode } from "react";
import { useSummary, type ApiProfitRow } from "./settlementProfitApi";
import { DetailScope, InlineDetail } from "./detailContext";

export function LazyFee({ row, children, render }: {
  row: ApiProfitRow; children: ReactNode; render: (loaded: ApiProfitRow) => ReactNode;
}) {
  const scope = useContext(DetailScope);
  const [open, setOpen] = useState(false);
  if (!scope || !row.display?.version) return children;
  return <Popover trigger="click" open={open} onOpenChange={setOpen} destroyOnHidden
    content={<LoadedFee version={row.display.version} render={render} />}>
    <button type="button" className="sp-open-fee" aria-expanded={open}>{children}</button>
  </Popover>;
}

function LoadedFee({ version, render }: { version: string; render: (row: ApiProfitRow) => ReactNode }) {
  const { request, userId } = useContext(DetailScope)!;
  const result = useSummary({ ...request, detail: version }, true, userId);
  if (result.isPending) return <>正在读取明细…</>;
  if (result.error || !result.data?.items[0]?.fee_parts) return <>明细不可用或数据已变化，请刷新列表。</>;
  return <InlineDetail.Provider value>{render(result.data.items[0])}</InlineDetail.Provider>;
}
