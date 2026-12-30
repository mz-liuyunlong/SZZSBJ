import { useEffect, useState, useRef } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Drawer,
  Flex,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from "antd";
import { backendRequest } from "@/api/backendApi";
import type { ListingManagementRow as Row } from "../listingManagementData";

const root = "/api/listings/cross-sell/";
const post = async <T,>(path: string, body: unknown) =>
  (
    await backendRequest<T>(root + path, {
      method: "POST",
      body: JSON.stringify(body),
    })
  ).data;
type Shop = { id: string; code: string; name: string; skip: string[] };
type Draft = {
  row: Row;
  msku: string;
  price: number | null;
  quantity: number | null;
  overrides: Record<string, number | null>;
};
function defaultPrice(value: number | null, factor = 1.8) {
  if (!value || value <= 0 || factor <= 0) return null;
  return (
    Math.round((Math.round(value * 10000) * Math.round(factor * 100)) / 10000) /
    100
  );
}
function createDraft(row: Row): Draft {
  const found = row.title.match(
    /\b(\d{1,5})[ -]*(?:pack|pcs|count|ct|pieces?)\b/i,
  );
  return {
    row,
    msku: row.sku + "-1U",
    price: defaultPrice(row.salePrice),
    quantity: found ? Number(found[1]) : null,
    overrides: {},
  };
}
const money = (n: number | null) =>
  n == null ? "—" : "$" + Number(n).toFixed(2);
function priceBox(
  value: number | null,
  change: (n: number | null) => void,
  label: string,
) {
  return (
    <InputNumber
      aria-label={label}
      value={value}
      prefix="$"
      min={0.01}
      precision={2}
      style={{ width: 115 }}
      onChange={change}
    />
  );
}
export function CrossSellModal({
  rows,
  close,
  done,
}: {
  rows: Row[];
  close: () => void;
  done: (count: number) => void;
}) {
  const [draft, setDraft] = useState(() => rows.map(createDraft));
  const [shops, setShops] = useState<Shop[]>([]);
  const [busy, setBusy] = useState(true),
    [saving, setSaving] = useState(false);
  const [selected, choose] = useState<string[]>([]);
  const [q, search] = useState(""),
    [error, fail] = useState("");
  const [factor, setFactor] = useState<number | null>(1.8);
  const [confirmed, confirm] = useState(false);
  const [batch] = useState(() => crypto.randomUUID());
  const lock = useRef(false);
  const [api, holder] = message.useMessage();
  useEffect(() => {
    let active = true;
    post<Shop[]>("preview", { ids: rows.map((r) => r.id) })
      .then((list) => {
        if (active) setShops(list);
      })
      .catch(() => {
        if (active) fail("无法读取店铺，请核对来源账号、店铺权限及网关映射。");
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [rows]);
  const eligible = (s: Shop) => draft.filter((d) => !s.skip.includes(d.row.id));
  const visible = shops.filter((s) =>
    (s.name + s.code).toUpperCase().includes(q.trim().toUpperCase()),
  );
  const targets = shops.filter(
    (s) => selected.includes(s.id) && eligible(s).length,
  );
  const count = targets.reduce((n, s) => n + eligible(s).length, 0);
  const pairs = draft.length * targets.length;
  const duplicate = targets.some(
    (s) =>
      new Set(eligible(s).map((d) => d.msku.trim().toUpperCase())).size !==
      eligible(s).length,
  );
  const invalid = draft.some(
    (d) =>
      !d.quantity ||
      !d.price ||
      !/^[A-Za-z0-9_.-]{1,50}$/.test(d.msku.trim()) ||
      targets.some(
        (s) => !s.skip.includes(d.row.id) && d.overrides[s.id] === null,
      ),
  );
  function update(d: Draft, patch: Partial<Draft>) {
    confirm(false);
    setDraft((old) => old.map((x) => (x === d ? { ...x, ...patch } : x)));
  }
  function changeSelection(ids: string[]) {
    confirm(false);
    choose(ids);
    setDraft((old) =>
      old.map((d) => ({
        ...d,
        overrides: Object.fromEntries(
          Object.entries(d.overrides).filter(([k]) => ids.includes(k)),
        ),
      })),
    );
  }
  async function submit() {
    if (
      lock.current ||
      !confirmed ||
      !count ||
      invalid ||
      duplicate ||
      pairs > 1000
    )
      return;
    lock.current = true;
    setSaving(true);
    try {
      const res = await post<{ queued: number }>("submit", {
        batch_id: batch,
        confirmed,
        targets: targets.map((s) => s.id),
        lines: draft.map((d) => ({
          listing_id: d.row.id,
          destinations: Object.fromEntries(
            targets
              .filter((s) => !s.skip.includes(d.row.id))
              .map((s) => [s.id, s.code]),
          ),
          source_id: d.row.storeId,
          sku: d.row.sku,
          item_id: d.row.productId,
          msku: d.msku.trim(),
          quantity: d.quantity,
          price: d.price,
          overrides: Object.fromEntries(
            targets
              .filter((s) => !s.skip.includes(d.row.id) && s.id in d.overrides)
              .map((s) => [s.id, d.overrides[s.id]]),
          ),
        })),
      });
      done(res.queued);
    } catch {
      void api.error("未取得提交确认，请先查跟卖记录，避免重复操作。");
    } finally {
      lock.current = false;
      setSaving(false);
    }
  }
  return (
    <Modal
      title={rows.length > 1 ? "批量跟卖" : "单个跟卖"}
      open
      width={1020}
      centered
      maskClosable={false}
      onCancel={() => {
        if (!saving) close();
      }}
      styles={{
        body: { maxHeight: "73vh", overflow: "auto", paddingRight: 4 },
      }}
      footer={
        <Flex justify="space-between" align="center" wrap gap={8}>
          <span>
            {draft.length} 个商品 × {targets.length} 家店铺 跳过 {pairs - count}{" "}
            条 预计提交{" "}
            <Typography.Text strong type="success">
              {count}
            </Typography.Text>{" "}
            条
          </span>
          <Space>
            <Button disabled={saving} onClick={close}>
              取消
            </Button>
            <Button
              type="primary"
              loading={saving}
              disabled={
                !count || !confirmed || invalid || duplicate || pairs > 1000
              }
              onClick={() => void submit()}
            >
              确认跟卖
            </Button>
          </Space>
        </Flex>
      }
    >
      {holder}
      <Alert
        type="info"
        showIcon
        message="零库存跟卖 → 核对原 Item ID → 转 WFS。自动跳过已有商品，各店价格独立。"
      />
      <Flex
        align="center"
        justify="space-between"
        wrap
        gap={8}
        style={{ marginBlock: 12 }}
      >
        <strong>选择目标店铺 已选 {targets.length} 家</strong>
        <Space>
          <Input
            allowClear
            placeholder="搜索店铺"
            onChange={(e) => search(e.target.value)}
          />
          <Button
            type="link"
            onClick={() =>
              changeSelection([
                ...new Set([
                  ...selected,
                  ...visible.filter((s) => eligible(s).length).map((s) => s.id),
                ]),
              ])
            }
          >
            全选可用店铺
          </Button>
          <Button type="link" onClick={() => changeSelection([])}>
            清空
          </Button>
        </Space>
      </Flex>
      <Spin spinning={busy}>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit,minmax(250px,1fr))",
            gap: 8,
            maxHeight: 208,
            overflowY: "auto",
          }}
        >
          {visible.map((s) => {
            const n = eligible(s).length,
              checked = !!n && selected.includes(s.id);
            return (
              <Checkbox
                key={s.id}
                disabled={!n}
                checked={checked}
                style={{
                  border: "1px solid " + (checked ? "#4096ff" : "#dce3ed"),
                  padding: 9,
                  borderRadius: 8,
                  background: checked ? "#f2f8ff" : "#fff",
                  margin: 0,
                }}
                onChange={(e) =>
                  changeSelection(
                    e.target.checked
                      ? [...selected, s.id]
                      : selected.filter((id) => id !== s.id),
                  )
                }
              >
                <b>
                  {s.name.includes(s.code) ? s.name : s.code + " " + s.name}
                </b>
                <br />
                <Typography.Text type={n ? "secondary" : "warning"}>
                  {n
                    ? "可跟卖 " + n + " 跳过 " + (draft.length - n)
                    : "原店铺、已有商品或任务"}
                </Typography.Text>
              </Checkbox>
            );
          })}
          {!busy && !visible.length && (
            <Typography.Text type="secondary">
              {error || "没有可选店铺"}
            </Typography.Text>
          )}
        </div>
      </Spin>
      <Flex
        justify="space-between"
        align="center"
        wrap
        gap={8}
        style={{ marginBlock: 12 }}
      >
        <strong>确认商品 {draft.length} 个</strong>
        <Space>
          原售价 ×{" "}
          <InputNumber
            aria-label="售价倍率"
            min={0.01}
            max={100}
            precision={2}
            step={0.1}
            value={factor}
            onChange={setFactor}
          />
          <Button
            disabled={!factor}
            onClick={() => {
              confirm(false);
              setDraft(
                draft.map((d) => ({
                  ...d,
                  price: defaultPrice(d.row.salePrice, factor ?? 0),
                  overrides: {},
                })),
              );
            }}
          >
            应用全部并重置分店价
          </Button>
        </Space>
      </Flex>
      <Table<Draft>
        rowKey={(d) => d.row.id}
        size="small"
        pagination={false}
        scroll={{ x: 890, y: 260 }}
        dataSource={draft}
        expandable={
          targets.length
            ? {
                rowExpandable: (d) =>
                  targets.some((s) => !s.skip.includes(d.row.id)),
                expandedRowRender: (d) => (
                  <Flex wrap gap={16}>
                    {targets.map((s) => (
                      <Space key={s.id}>
                        {s.code}
                        {s.skip.includes(d.row.id) ? (
                          <Tag>跳过</Tag>
                        ) : (
                          priceBox(
                            s.id in d.overrides ? d.overrides[s.id] : d.price,
                            (value) =>
                              update(d, {
                                overrides: { ...d.overrides, [s.id]: value },
                              }),
                            s.code + " 分店价",
                          )
                        )}
                      </Space>
                    ))}
                  </Flex>
                ),
              }
            : undefined
        }
        columns={[
          {
            title: "商品 / SKU",
            width: 205,
            render: (_, d) => (
              <Space>
                {d.row.image.startsWith("https://") && (
                  <img
                    src={d.row.image}
                    alt=""
                    width={38}
                    height={38}
                    style={{ objectFit: "contain" }}
                  />
                )}
                <div>
                  {d.row.sku}
                  <br />
                  <Typography.Text
                    ellipsis={{ tooltip: d.row.productName }}
                    style={{ maxWidth: 137, fontSize: 12 }}
                    type="secondary"
                  >
                    {d.row.productName}
                  </Typography.Text>
                </div>
              </Space>
            ),
          },
          {
            title: "原店铺",
            width: 110,
            ellipsis: true,
            render: (_, d) => d.row.store,
          },
          {
            title: "原售价",
            width: 80,
            render: (_, d) => money(d.row.salePrice),
          },
          {
            title: "跟卖 MSKU",
            width: 166,
            render: (_, d) => (
              <Input
                aria-label={d.row.sku + " 跟卖MSKU"}
                value={d.msku}
                maxLength={50}
                onChange={(e) => update(d, { msku: e.target.value })}
              />
            ),
          },
          {
            title: "跟卖售价 (USD)",
            width: 136,
            render: (_, d) => (
              <>
                {priceBox(
                  d.price,
                  (v) => update(d, { price: v, overrides: {} }),
                  d.row.sku + " 跟卖售价",
                )}
                {Object.keys(d.overrides).length > 0 && (
                  <Tag color="blue">分店价</Tag>
                )}
              </>
            ),
          },
          {
            title: "净含量 (Count)",
            width: 130,
            render: (_, d) => (
              <InputNumber
                aria-label={d.row.sku + " 净含量"}
                min={1}
                max={99999}
                precision={0}
                placeholder="件数"
                value={d.quantity}
                onChange={(v) => update(d, { quantity: v })}
              />
            ),
          },
          {
            title: "操作",
            render: (_, d) => (
              <Button
                type="link"
                danger
                size="small"
                disabled={draft.length === 1}
                onClick={() => {
                  confirm(false);
                  setDraft(draft.filter((x) => x !== d));
                }}
              >
                移除
              </Button>
            ),
          },
        ]}
      />
      <Typography.Paragraph type="secondary" style={{ marginBlock: 8 }}>
        展开商品可单独设置分店价。修改该行售价会重置该行分店价。净含量按件填写，请核实预填值。
      </Typography.Paragraph>
      {(invalid || duplicate || pairs > 1000) && (
        <Alert
          type="warning"
          message={
            pairs > 1000
              ? "每批最多 1000 个商品与店铺组合"
              : duplicate
                ? "同一店铺的 MSKU 不可重复"
                : "请核对售价、净含量和 MSKU（仅字母、数字、点、短横线、下划线）"
          }
        />
      )}
      <Checkbox
        style={{ marginTop: 10 }}
        checked={confirmed}
        onChange={(e) => confirm(e.target.checked)}
      >
        已核实件数。所选均为中国制造的非电子新品，无电池、化学品、气雾剂、农药、州销售限制或
        Prop 65 警告要求。允许转换时回传原图文和品牌，可能更新共享详情页。
      </Checkbox>
    </Modal>
  );
}
type Entry = {
  id: string;
  created_at: string;
  actor_name: string;
  source_code: string;
  target_code: string;
  sku: string;
  msku: string;
  price: string;
  quantity: number;
  item_id: string;
  status: string;
  phase: string;
  reason: string;
  feed_id?: string;
  retryable: boolean;
  history: { time: string; phase: string; note: string; feed?: string }[];
};
const labels: Record<string, string> = {
  running: "处理中",
  success: "跟卖成功",
  failed: "失败",
  released: "跟卖失败",
  review: "待核实",
  skipped: "已跳过",
};
const when = (d: string) =>
  new Date(d).toLocaleString("zh-CN", {
    timeZone: "Asia/Taipei",
    hour12: false,
  });
export function CrossSellRecords({ close }: { close: () => void }) {
  const [filter, setFilter] = useState({
    keyword: "",
    store: "",
    actor: "",
    day: "",
    status: "",
  });
  const [page, go] = useState(1),
    [version, refresh] = useState(0);
  const [results, show] = useState<{ items: Entry[]; total: number }>({
    items: [],
    total: 0,
  });
  const [err, setErr] = useState(false);
  const [api, holder] = message.useMessage();
  const [dialog, context] = Modal.useModal();
  function change(key: string, value: string) {
    go(1);
    setFilter((f) => ({ ...f, [key]: value }));
  }
  useEffect(() => {
    let live = true,
      timer: number | undefined;
    async function load() {
      const params = new URLSearchParams({ ...filter, page: String(page) });
      if (!filter.day) params.delete("day");
      try {
        const { data } = await backendRequest<typeof results>(
          root + "records?" + params,
        );
        if (!live) return;
        show(data);
        setErr(false);
      } catch {
        if (live) setErr(true);
      }
      if (live) timer = window.setTimeout(load, 10000);
    }
    const debounce = window.setTimeout(load, 200);
    return () => {
      live = false;
      clearTimeout(timer);
      clearTimeout(debounce);
    };
  }, [filter, page, version]);
  function retry(list: Entry[]) {
    const reads = list.filter((x) => x.feed_id).length;
    const wfs = list.filter((x) => !x.feed_id && x.phase === "convert").length;
    dialog.confirm({
      title: "确认继续处理 " + list.length + " 条记录？",
      content:
        "续查回执 " +
        reads +
        " 条，重新跟卖 " +
        (list.length - reads - wfs) +
        " 条，仅重试 WFS " +
        wfs +
        " 条。请确认已核实最新标题、品牌、主图、尺寸和毛重。重新提交将使用这些资料，可能更新共享详情页。已有回执只续查。",
      okText: "确认重试",
      cancelText: "取消",
      onOk: async () => {
        try {
          await post("retry", { ids: list.map((x) => x.id), confirmed: true });
          void api.success("已排队");
        } catch {
          void api.error("记录已变化或存在冲突，请重新核实");
        } finally {
          refresh((v) => v + 1);
        }
      },
    });
  }
  const retryable = results.items.filter((r) => r.retryable);
  return (
    <Drawer
      title="跟卖记录"
      open
      onClose={close}
      width="min(1150px, 98vw)"
      extra={<Button onClick={() => refresh((v) => v + 1)}>刷新</Button>}
    >
      {holder}
      {context}
      <Flex wrap gap={8} style={{ marginBottom: 14 }}>
        {(["keyword", "store", "actor", "day"] as const).map((k, i) => (
          <Input
            key={k}
            style={{ width: i === 0 ? 200 : 147 }}
            type={i === 3 ? "date" : "text"}
            value={filter[k]}
            allowClear
            placeholder={
              ["SKU / MSKU / 商品ID", "目标店铺编码", "提交人", "提交日期"][i]
            }
            onChange={(e) => change(k, e.target.value)}
          />
        ))}
        <Select
          style={{ width: 128 }}
          value={filter.status}
          options={[
            { label: "全部状态", value: "" },
            ...Object.entries(labels)
              .filter(([k]) => k !== "released")
              .map(([value, label]) => ({ value, label })),
          ]}
          onChange={(v) => change("status", v)}
        />
        <Button
          onClick={() => {
            setFilter({
              keyword: "",
              store: "",
              actor: "",
              day: "",
              status: "",
            });
            go(1);
          }}
        >
          重置
        </Button>
        <Button
          disabled={!retryable.length || err}
          onClick={() => retry(retryable)}
        >
          重试本页失败 ({retryable.length})
        </Button>
      </Flex>
      {err && (
        <Alert type="error" message="刷新失败，以下可能是旧记录，请稍后刷新" />
      )}
      <Table<Entry>
        size="small"
        rowKey="id"
        pagination={{
          total: results.total,
          current: page,
          pageSize: 30,
          showSizeChanger: false,
          onChange: go,
        }}
        dataSource={results.items}
        scroll={{ x: 930 }}
        expandable={{
          expandedRowRender: (r) => (
            <Space direction="vertical">
              <b>
                原 Item ID {r.item_id} 净含量 {r.quantity} Count
              </b>
              {r.history.map((h, i) => (
                <span key={i}>
                  {when(h.time)}
                  {h.phase === "match" ? "零库存跟卖" : "转 WFS"} {h.note}
                  {h.feed && (
                    <Typography.Text copyable>{h.feed}</Typography.Text>
                  )}
                </span>
              ))}
              {r.status === "success" && (
                <Tag color="green">
                  已核实 WFS 与原商品，新增 Listing 由领星同步
                </Tag>
              )}
            </Space>
          ),
        }}
        columns={[
          {
            title: "提交时间 / 提交人",
            width: 175,
            render: (_, r) => (
              <>
                {when(r.created_at)}
                <br />
                {r.actor_name}
              </>
            ),
          },
          {
            title: "SKU / MSKU",
            width: 160,
            render: (_, r) => (
              <>
                {r.sku}
                <br />
                {r.msku}
              </>
            ),
          },
          {
            title: "原店 → 目标店",
            width: 160,
            render: (_, r) => r.source_code + " → " + r.target_code,
          },
          {
            title: "售价",
            width: 86,
            render: (_, r) =>
              r.status === "skipped" ? "—" : money(Number(r.price)),
          },
          {
            title: "处理状态",
            render: (_, r) => (
              <>
                <Tag
                  color={
                    (
                      {
                        running: "blue",
                        success: "green",
                        failed: "red",
                        released: "red",
                        review: "orange",
                      } as Record<string, string>
                    )[r.status]
                  }
                >
                  {r.status === "running"
                    ? r.phase === "match"
                      ? "零库存跟卖中"
                      : "转 WFS 中"
                    : r.status === "failed" && r.phase === "convert"
                      ? "WFS 转换失败"
                      : labels[r.status]}
                </Tag>
                {r.reason && <div>{r.reason}</div>}
              </>
            ),
          },
          {
            title: "操作",
            width: 120,
            render: (_, r) =>
              r.retryable ? (
                <Button
                  size="small"
                  type="link"
                  disabled={err}
                  onClick={() => retry([r])}
                >
                  {r.feed_id
                    ? "续查回执"
                    : r.phase === "convert"
                      ? "重试 WFS"
                      : "重试"}
                </Button>
              ) : (
                "—"
              ),
          },
        ]}
      />
    </Drawer>
  );
}
