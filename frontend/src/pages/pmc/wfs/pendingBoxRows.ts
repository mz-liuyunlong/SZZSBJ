import type { BoardRow } from "./pendingCreationApi";

export type BoxRow = BoardRow & {
  portion?: { index: number; count: number; label: string; lineId: string; boxes: number; units: number };
};

export function boxRows(row: BoardRow): BoxRow[] {
  const pending = row.pending;
  const set = pending?.order.box_set;
  if (!pending || !set?.lines || set.lines.length < 2) return [row];
  const visible = set.lines.filter(line => pending.blocked_reasons.length || pending.available_by_line?.[line.id] !== 0);
  return visible.sort((a, b) => a.line_no - b.line_no).map((line, index, lines) => {
    const available = pending.available_by_line?.[line.id] ?? (pending.occupied_boxes ? 0 : line.boxes);
    const boxes = pending.blocked_reasons.length ? 0 : available;
    const units = boxes * line.units_per_box;
    return {
      ...row,
      key: JSON.stringify([row.key, set.version, line.id, available]),
      detail: pending.blocked_reasons.length ? row.detail : `可建 ${boxes} 箱 / ${units} 件`,
      portion: { index, count: lines.length, label: `箱规${line.line_no}`, lineId: line.id, boxes, units },
    };
  });
}

// The API expects at most one selection for each packing order.
export function pickedOrders(rows: BoardRow[], checked: BoxRow[]): BoardRow[] {
  return rows.flatMap(row => {
    const pending = row.pending;
    if (!pending) return [];
    const parts = checked.filter(item => item.order_id === row.order_id);
    if (!parts.length) return [];
    if (!parts[0].portion) return [row];
    const byLine: Record<string, number> = {};
    for (const part of parts) {
      if (!part.portion) continue;
      const { lineId, boxes } = part.portion;
      byLine[lineId] = pending.selected_by_line?.[lineId] ?? boxes;
    }
    const count = Object.values(byLine).reduce((sum, n) => sum + n, 0);
    return [{ ...row, pending: { ...pending, selected_boxes: count, selected_by_line: byLine } }];
  });
}
