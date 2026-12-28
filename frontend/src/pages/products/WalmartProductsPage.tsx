import { backendRequest } from "@/api/backendApi";
import { loadStores } from "@/api/walmartViews";
// WALMART_SPLIT_COLUMNS_V4
import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  Alert,
  Button,
  Card,
  Modal,
  Space,
  Tag,
  Typography,
  message,
} from "antd";
import { SettingOutlined, ReloadOutlined } from "@ant-design/icons";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import PageShell from "@/components/page/PageShell";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import ReportSummaryCards from "@/components/report-table/ReportSummaryCards";
import ConnectedSearch from "@/components/report-table/ConnectedSearch";
import ResetButton from "@/components/report-table/ResetButton";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import {
  CopyableTextCell,
  ImageCell,
  WalmartItemLink,
} from "@/components/report-table/cells";
import {
  REPORT_TABLE_DEFAULT_PAGE_SIZE,
  REPORT_TABLE_PAGE_SIZE_OPTIONS,
} from "@/components/report-table/pagination";
import ReportFacetSelect, {
  type ReportFilterOption,
} from "@/shared/report-filters";
import type { NavigationPage } from "@/config/navigation";

const SCHEMA = "szzsbj.walmart-products.gateway.v1";
type Attr = {
  name: string;
  value?: unknown;
  score?: number | null;
  issues?: unknown[];
};
type Quality = {
  itemId: string;
  sku: string;
  qualityScore?: number | null;
  attributes: Attr[];
  qualityComponents?: unknown[];
};
type Row = {
  extra?: Record<string, Record<string, unknown>[]>;
  store: string;
  item: Record<string, string>;
  quality?: Quality | null;
  wfs?: Record<string, string> | null;
  itemObservedAt?: string | null;
  qualityObservedAt?: string | null;
  wfsObservedAt?: string | null;
  wfsPeriod?: Record<string, string> | null;
};
type StoreStatus = {
  store: string;
  base: string;
  details: string;
  wfs: string;
  rows: number;
  detailsMatched?: number;
  wfsMatched?: number;
};
type Snapshot = {
  schema: string;
  generatedAt: string;
  stores: StoreStatus[];
  rows: Row[];
};
type Field = { key: string; title: string; width?: number; numeric?: boolean };
// WALMART_COLUMNS_REMOVE_V3
const GROUPS: { title: string; fields: Field[] }[] = [
  {
    title: "商品基础信息",
    fields: [
      { key: "image", title: "商品图片", width: 76 },
      { key: "Product Name", title: "商品标题", width: 260 },
      { key: "Item ID", title: "Item ID / MSKU", width: 190 },
      { key: "store", title: "店铺 / 负责人", width: 150 },
      { key: "Brand", title: "品牌", width: 130 },
      { key: "Product Category", title: "商品大类 / 商品类型", width: 210 },
      { key: "Primary Category Path", title: "商品完整类目路径", width: 340 },
      { key: "Shelf Name", title: "末级导航类目", width: 180 },
      { key: "GTIN", title: "GTIN", width: 165 },
      { key: "UPC", title: "UPC", width: 155 },
      { key: "WPID", title: "WPID", width: 160 },
    ],
  },
  {
    title: "商品状态",
    fields: [
      { key: "Publish Status", title: "发布状态", width: 110 },
      { key: "Lifecycle Status", title: "生命周期", width: 110 },
      { key: "Status Change Reason", title: "状态变更原因", width: 210 },
      { key: "Searchable?", title: "是否可被搜索", width: 130 },
      { key: "Item Creation Date", title: "商品创建 / 更新时间", width: 190 },
    ],
  },
  {
    title: "商品价格",
    fields: [
      { key: "Price", title: "售价", width: 110, numeric: true },
      { key: "ext:PROMO:data.Current Price", title: "促销报表价", width: 125 },
      { key: "ext:PROMO:data.Promotion Status", title: "促销状态", width: 130 },
      { key: "Price Type", title: "售价类型", width: 115 },
      {
        key: "Comparison Price",
        title: "对比参考价",
        width: 140,
        numeric: true,
      },
      { key: "Comparison Price Type", title: "对比参考价类型", width: 150 },
      { key: "MSRP", title: "厂商建议零售价", width: 150, numeric: true },
      { key: "Promo Start Date", title: "促销期间", width: 190 },
      { key: "Offer Start Date", title: "销售报价生效时间", width: 175 },
      { key: "Offer End Date", title: "销售报价失效时间", width: 175 },
      { key: "Product Tax Code", title: "商品税务分类编码", width: 160 },
    ],
  },
  {
    title: "购物车与竞品",
    fields: [
      {
        key: "Buy Box Item Price",
        title: "购物车商品价",
        width: 140,
        numeric: true,
      },
      {
        key: "Buy Box Shipping Price",
        title: "购物车运费",
        width: 135,
        numeric: true,
      },
      { key: "Buy Box Eligible", title: "是否具备购物车资格", width: 170 },
      { key: "Competitor URL", title: "平台匹配竞品链接", width: 155 },
      {
        key: "Competitor Price",
        title: "平台匹配竞品售价",
        width: 155,
        numeric: true,
      },
      {
        key: "Competitor Ship Price",
        title: "平台匹配竞品运费",
        width: 155,
        numeric: true,
      },
      {
        key: "Competitor Last Date Fetched",
        title: "竞品价格采集时间",
        width: 180,
      },
    ],
  },
  {
    title: "评价与商品内容",
    fields: [
      {
        key: "Average Rating",
        title: "评分 / 评论数量",
        width: 130,
        numeric: true,
      },
      { key: "imageCount", title: "图片数量", width: 105, numeric: true },
      { key: "keyFeatures", title: "五点描述", width: 120 },
      { key: "description", title: "商品详细描述", width: 135 },
      { key: "attributes", title: "商品属性", width: 135 },
      {
        key: "qualityScore",
        title: "Listing质量评分",
        width: 140,
        numeric: true,
      },
      { key: "qualityIssues", title: "Listing质量问题", width: 140 },
    ],
  },
  {
    title: "变体信息",
    fields: [
      { key: "Variant Group Id", title: "变体组ID", width: 160 },
      { key: "Primary Variant?", title: "是否主变体", width: 130 },
      {
        key: "Variant Grouping Attributes",
        title: "变体属性 / 属性值",
        width: 185,
      },
    ],
  },
  {
    title: "履约与规格",
    fields: [
      { key: "dimensions", title: "商品自身尺寸", width: 185 },
      { key: "weight", title: "商品自身重量", width: 140 },
      { key: "Shipping Weight", title: "运输重量", width: 145, numeric: true },
      { key: "detailStatus", title: "商品详情", width: 120 },
      { key: "wfsDimensions", title: "WFS仓库实测尺寸", width: 190 },
      { key: "wfsWeight", title: "WFS仓库实测重量", width: 160, numeric: true },
      { key: "Fulfillment Type", title: "商品履约方式", width: 165 },
      { key: "Lagtime Category", title: "备货时效适用类目", width: 210 },
    ],
  },
  {
    title: "数据来源及时间",
    fields: [{ key: "itemObservedAt", title: "基础资料采集时间", width: 180 }],
  },
];
// WALMART_EXTENDED_PRODUCT_DATA_V1

const FIELDS = GROUPS.flatMap((g) => g.fields);
const DEFAULT_KEYS = FIELDS.map((f) => f.key);
const FACETS = [
  { key: "store", label: "店铺" },
  { key: "Brand", label: "品牌" },
  { key: "Publish Status", label: "发布状态" },
  { key: "Lifecycle Status", label: "生命周期" },
  { key: "Product Category", label: "商品大类" },
  { key: "Fulfillment Type", label: "履约方式" },
  { key: "detailStatus", label: "详情状态" },
];
const text = (v: unknown): string =>
  v === null || v === undefined
    ? ""
    : typeof v === "string"
      ? v
      : typeof v === "number" || typeof v === "boolean"
        ? String(v)
        : JSON.stringify(v);
const attr = (r: Row, k: string) =>
  text(r.quality?.attributes.find((a) => a.name === k)?.value);
const identity = (r: Row) =>
  JSON.stringify([r.store, r.item["Item ID"], r.item.SKU]);
const dimensions = (xs: string[]) =>
  xs.some(Boolean) ? xs.map((x) => x || "—").join(" × ") : "";
const extendedParts = (k: string) => {
  const [, source, ...path] = k.split(":");
  return { source, path: path.join(":") };
};
function extendedValue(r: Row, k: string): string {
  const { source, path } = extendedParts(k);
  const list = r.extra?.[source] ?? [];
  if (!list.length) return "";
  if (!path) return String(list.length);
  if (path.startsWith("@")) {
    if (list.length !== 1) return "";
    const nodes = list[0].nodes;
    if (!Array.isArray(nodes) || !nodes.length) return "";
    const name = path.slice(1),
      ids = new Set<string>(),
      units = new Set<string>();
    let sum = 0;
    for (const node of nodes) {
      const v = node?.[name],
        id = node?.shipNode;
      if (
        typeof id !== "string" ||
        !id ||
        ids.has(id) ||
        typeof v?.amount !== "number" ||
        !Number.isFinite(v.amount) ||
        typeof v.unit !== "string"
      )
        return "";
      ids.add(id);
      units.add(v.unit);
      sum += v.amount;
    }
    return units.size === 1 ? String(sum) : "";
  }
  const vals = list
    .map((record) =>
      path
        .split(".")
        .reduce<unknown>(
          (x, part) =>
            x && typeof x === "object"
              ? (x as Record<string, unknown>)[part]
              : undefined,
          record,
        ),
    )
    .filter((x) => x !== null && x !== undefined && x !== "")
    .map(text);
  const unique = [...new Set(vals)];
  return unique.join(" / ");
}
const value = (r: Row, k: string): string => {
  if (k.startsWith("ext:")) return extendedValue(r, k);
  switch (k) {
    case "store":
      return r.store;
    case "owner":
      return "";
    case "detailStatus":
      return r.quality ? "已获取" : "未获取";
    case "imageCount":
      return attr(r, "images");
    case "keyFeatures":
      return attr(r, "product_long_description");
    case "description":
      return attr(r, "product_short_description");
    case "attributes":
      return r.quality
        ? String(
            r.quality.attributes.filter((x) => text(x.value).trim()).length,
          )
        : "";
    case "dimensions":
      return dimensions([
        attr(r, "assembled_product_length"),
        attr(r, "assembled_product_width"),
        attr(r, "assembled_product_height"),
      ]);
    case "weight":
      return attr(r, "assembled_product_weight");
    case "wfsDimensions":
      return dimensions(
        ["Length (in)", "Width (in)", "Height (in)"].map((x) =>
          r.wfs?.[x] ? `${r.wfs[x]} in` : "",
        ),
      );
    case "wfsWeight":
      return text(r.wfs?.["Weight (lb)"]);
    case "qualityScore":
      return text(r.quality?.qualityScore);
    case "qualityIssues":
      return r.quality
        ? String(
            r.quality.attributes.reduce(
              (n, a) => n + (a.issues?.length ?? 0),
              0,
            ),
          )
        : "";
    case "itemObservedAt":
      return text(r.itemObservedAt);
    case "qualityObservedAt":
      return text(r.qualityObservedAt);
    case "wfsObservedAt":
      return text(r.wfsObservedAt);
    case "wfsPeriod":
      return r.wfsPeriod
        ? `${r.wfsPeriod.dataStartTime?.slice(0, 10) ?? ""} ~ ${r.wfsPeriod.dataEndTime?.slice(0, 10) ?? ""}`
        : "";
    default:
      return text(r.item[k]);
  }
};
// WALMART_GROUPED_COLUMNS_V2: display-only translations; keep official raw filter values.
const DISPLAY_ENUMS: Record<string, Record<string, string>> = {
  "Publish Status": {
    PUBLISHED: "已发布",
    UNPUBLISHED: "未发布",
    SYSTEM_PROBLEM: "系统异常",
    "SYSTEM PROBLEM": "系统异常",
    IN_PROGRESS: "处理中",
    "IN PROGRESS": "处理中",
  },
  "Lifecycle Status": { ACTIVE: "有效", RETIRED: "已停用", ARCHIVED: "已归档" },
  "Fulfillment Type": {
    "WFS Eligible": "符合WFS资格",
    "Walmart Fulfilled": "WFS履约",
    "Seller Fulfilled": "卖家自配送",
  },
  "Price Type": { Base: "基础售价", "Promo price": "促销售价" },
  "Comparison Price Type": { "Was Price": "原售价", "List Price": "标价" },
  "Product Condition": { New: "全新", Used: "二手", Refurbished: "翻新" },
  "Ship Methods": {
    ALWAYS_TWO_DAY: "始终两日达",
    NEVER_TWO_DAY: "不提供两日达",
  },
  "Shelf Name": { UNNAV: "无有效导航类目" },
  "Buy Box Eligible": { Yes: "是", No: "否", Y: "是", N: "否" },
  "Primary Variant?": { Yes: "是", No: "否", Y: "是", N: "否" },
  "Searchable?": { Yes: "是", No: "否", Y: "是", N: "否" },
};
function displayValue(k: string, v: string): string {
  if (!v.trim()) return "—";
  if (k === "Primary Category Path") {
    try {
      const path: unknown = JSON.parse(v);
      if (Array.isArray(path) && path.every((x) => typeof x === "string"))
        return path.length === 1 && path[0] === "UNNAV"
          ? "无有效导航类目"
          : path.join(" / ");
    } catch {
      /* keep original */
    }
  }
  return Object.prototype.hasOwnProperty.call(DISPLAY_ENUMS[k] ?? {}, v)
    ? DISPLAY_ENUMS[k][v]
    : v;
}
function displayMoney(r: Row, k: string): string {
  const v = value(r, k);
  return v.trim() ? `${v} ${r.item.Currency ?? ""}`.trim() : "—";
}
function stacked(
  first: ReactNode,
  second: ReactNode,
  align: "start" | "end" = "start",
) {
  return (
    <Space
      direction="vertical"
      size={0}
      align={align}
      style={{ maxWidth: "100%" }}
    >
      <Typography.Text>{first}</Typography.Text>
      <Typography.Text type="secondary">{second}</Typography.Text>
    </Space>
  );
}
function safeText(s: string) {
  const doc = new DOMParser().parseFromString(s, "text/html");
  doc
    .querySelectorAll("script,style,iframe,object,embed")
    .forEach((x) => x.remove());
  return doc.body.textContent ?? "";
}
function bullets(s: string) {
  const doc = new DOMParser().parseFromString(s, "text/html");
  return Array.from(doc.querySelectorAll("li")).map((li) =>
    safeText(li.innerHTML),
  );
}
function compare(a: string, b: string, numeric: boolean) {
  if (!a.trim()) return b.trim() ? 1 : 0;
  if (!b.trim()) return -1;
  if (numeric && Number.isFinite(Number(a)) && Number.isFinite(Number(b)))
    return Number(a) - Number(b);
  return a.localeCompare(b, undefined, { numeric: true });
}
function validate(x: unknown): Snapshot {
  if (!x || typeof x !== "object") throw Error("数据格式错误");
  const d = x as Snapshot;
  if (
    d.schema !== SCHEMA ||
    !Array.isArray(d.rows) ||
    !Array.isArray(d.stores) ||
    typeof d.generatedAt !== "string"
  )
    throw Error("Walmart 商品数据格式不匹配");
  const ids = new Set<string>();
  const storeSet = new Set(d.stores.map((s) => s.store));
  for (const r of d.rows) {
    if (
      !r ||
      typeof r.store !== "string" ||
      !storeSet.has(r.store) ||
      !r.item ||
      typeof r.item.SKU !== "string" ||
      !r.item.SKU ||
      typeof r.item["Item ID"] !== "string" ||
      !r.item["Item ID"] ||
      Object.values(r.item).some((v) => typeof v !== "string" && v !== null)
    )
      throw Error("商品身份或字段格式错误");
    if (
      r.quality &&
      (!Array.isArray(r.quality.attributes) ||
        r.quality.itemId !== r.item["Item ID"] ||
        r.quality.sku !== r.item.SKU)
    )
      throw Error("详情匹配错误");
    const id = identity(r);
    if (ids.has(id)) throw Error("重复商品身份");
    ids.add(id);
  }
  return d;
}
const facetValue = (r: Row, key: string) => value(r, key) || "（未获取）";

export default function WalmartProductsPage({
  page,
}: {
  page: NavigationPage;
}) {
  const [data, setData] = useState<Snapshot | null>(null),
    [loading, setLoading] = useState(true),
    [error, setError] = useState("");
  const [filters, setFilters] = useState<Record<string, string[]>>({});
  const [searchType, setSearchType] = useState("all"),
    [draft, setDraft] = useState(""),
    [search, setSearch] = useState({ type: "all", keyword: "" });
  const [current, setCurrent] = useState(1),
    [size, setSize] = useState(REPORT_TABLE_DEFAULT_PAGE_SIZE),
    [keys, setKeys] = useState(DEFAULT_KEYS),
    [config, setConfig] = useState(false);
  const [detail, setDetail] = useState<{
    title: string;
    row: Row;
    key: string;
  } | null>(null);
  const [revision, setRevision] = useState(0);
  const rows = useMemo(() => data?.rows ?? [], [data]);
  const searched = useMemo(() => {
    const q = search.keyword.toLowerCase();
    return !q
      ? rows
      : rows.filter((r) =>
          (search.type === "all"
            ? [
                r.item.SKU,
                r.item["Item ID"],
                r.item.GTIN,
                r.item["Product Name"],
              ]
            : [value(r, search.type)]
          ).some((x) => text(x).toLowerCase().includes(q)),
        );
  }, [rows, search]);
  const matches = useCallback(
    (r: Row, except?: string) =>
      Object.entries(filters).every(
        ([key, vs]) =>
          key === except || !vs.length || vs.includes(facetValue(r, key)),
      ),
    [filters],
  );
  const filtered = useMemo(
    () => searched.filter((r) => matches(r)),
    [searched, matches],
  );
  const options = useMemo(
    () =>
      Object.fromEntries(
        FACETS.map((f) => {
          const counts = new Map<string, number>();
          for (const r of searched) {
            if (matches(r, f.key)) {
              const x = facetValue(r, f.key);
              counts.set(x, (counts.get(x) ?? 0) + 1);
            }
          }
          return [
            f.key,
            [...counts]
              .sort(([a], [b]) => a.localeCompare(b))
              .map(([v, count]): ReportFilterOption => ({
                value: v,
                label: displayValue(f.key, v),
                count,
              })),
          ];
        }),
      ),
    [searched, matches],
  );
  const reset = () => {
    setFilters({});
    setSearchType("all");
    setDraft("");
    setSearch({ type: "all", keyword: "" });
    setCurrent(1);
  };
  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    const options = { signal, cache: "no-store" as const };
    const noPromo: string[] = [];
    void loadStores("products", signal, async (path, store) => {
      const { data: base } = await backendRequest<{ rows: Row[] }>(
        path,
        options,
      );
      if (base.rows.some((row) => row.store !== store))
        throw Error("商品店铺不匹配");
      const index = new Map(base.rows.map((row) => [identity(row), row]));
      try {
        const { data: promo } = await backendRequest<{
          rows: Record<string, string>[];
          observedAt: string;
        }>(path + "&kind=promotions", options);
        for (const record of promo.rows) {
          const row = index.get(
            JSON.stringify([store, record["Item ID"], record.SKU]),
          );
          if (!row) continue;
          row.extra ??= {};
          (row.extra.PROMO ??= []).push({
            data: record,
            observedAt: promo.observedAt,
          });
        }
      } catch (e) {
        if (signal.aborted) throw e;
        noPromo.push(store);
      }
      return base.rows;
    })
      .then(({ stores, loaded, failed }) => {
        if (signal.aborted) return;
        const parsed = validate({
          schema: SCHEMA,
          generatedAt: new Date().toISOString(),
          rows: stores.flatMap((store) => loaded.get(store) ?? []),
          stores: stores.map((store) => ({
            store,
            base: loaded.has(store) ? "DOWNLOADED" : "FAILED",
            details: "UNAVAILABLE",
            wfs: "UNAVAILABLE",
            rows: loaded.get(store)?.length ?? 0,
          })),
        });
        setData(parsed);
        setCurrent(1);
        setError(
          [
            failed.length ? "商品读取失败：" + failed.join("、") : "",
            noPromo.length ? "促销报表不可用：" + noPromo.join("、") : "",
          ]
            .filter(Boolean)
            .join("。"),
        );
      })
      .catch((e) => {
        if (!controller.signal.aborted)
          setError(e instanceof Error ? e.message : "读取失败");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [revision]);
  const supplement = useCallback(async (row: Row, kind: "quality" | "wfs") => {
    const store = encodeURIComponent(row.store);
    try {
      if (kind === "quality") {
        const { data: result } = await backendRequest<{
          rows: Quality[];
          observedAt: string;
        }>("/api/walmart-views/products/quality?store=" + store, {
          method: "POST",
          body: JSON.stringify([row.item.SKU]),
        });
        const matched = result.rows.filter(
          (q) =>
            String(q.itemId) === row.item["Item ID"] && q.sku === row.item.SKU,
        );
        if (matched.length !== 1) {
          message.warning("未匹配到唯一商品详情");
          return;
        }
        setData(
          (prev) =>
            prev && {
              ...prev,
              rows: prev.rows.map((r) =>
                r === row
                  ? {
                      ...r,
                      quality: { ...matched[0], itemId: r.item["Item ID"] },
                      qualityObservedAt: result.observedAt,
                    }
                  : r,
              ),
            },
        );
        return;
      }
      const { data: fees } = await backendRequest<{
        rows: Record<string, string>[];
      }>("/api/walmart-views/products/specifications?store=" + store, {
        cache: "no-store",
      });
      const byId = new Map<string, Record<string, string>>();
      for (const fee of fees.rows) {
        if (fee.store !== row.store) continue;
        const id = JSON.stringify([fee.store, fee.item_id, fee.sku, fee.gtin]);
        const previous = byId.get(id);
        if (!previous || fee.period_end > previous.period_end)
          byId.set(id, fee);
      }
      setData(
        (prev) =>
          prev && {
            ...prev,
            rows: prev.rows.map((r) => {
              const fee = byId.get(
                JSON.stringify([
                  r.store,
                  r.item["Item ID"],
                  r.item.SKU,
                  r.item.GTIN,
                ]),
              );
              if (!fee) return r;
              return {
                ...r,
                wfs: {
                  "Length (in)": fee.length_in,
                  "Height (in)": fee.height_in,
                  "Width (in)": fee.width_in,
                  "Weight (lb)": fee.weight_lb,
                },
                wfsPeriod: {
                  dataStartTime: fee.period_start,
                  dataEndTime: fee.period_end,
                },
              };
            }),
          },
      );
    } catch {
      message.error("无法读取，请检查权限、可用报表或接口限流。");
    }
  }, []);
  const columns = useMemo(
    () =>
      keys.flatMap((k): ProColumns<Row>[] => {
        const f = FIELDS.find((x) => x.key === k);
        if (!f) return [];
        return [
          {
            title: f.title,
            key: k,
            width: f.width ?? 130,
            ellipsis: true,
            align: k === "image" ? "center" : f.numeric ? "right" : "left",
            fixed: k === "image" ? "left" : undefined,
            sorter:
              k === "image"
                ? undefined
                : (a, b) =>
                    compare(value(a, k), value(b, k), Boolean(f.numeric)),
            render: (_, r) => {
              const v = value(r, k);
              if (k === "detailStatus" && !r.quality)
                return (
                  <Button
                    size="small"
                    type="link"
                    onClick={() => void supplement(r, "quality")}
                  >
                    读取详情
                  </Button>
                );
              if (k === "wfsDimensions" && !r.wfs)
                return (
                  <Button
                    size="small"
                    type="link"
                    onClick={() => void supplement(r, "wfs")}
                  >
                    读取本店规格
                  </Button>
                );
              if (k.startsWith("ext:")) {
                const { source, path } = extendedParts(k),
                  list = r.extra?.[source] ?? [];
                if (!list.length) return "—";
                if (!path || list.length > 1)
                  return (
                    <Button
                      type="link"
                      size="small"
                      title={path ? v : undefined}
                      onClick={() =>
                        setDetail({ title: f.title, row: r, key: k })
                      }
                    >
                      {path ? v || "查看" : `查看 (${list.length})`}
                    </Button>
                  );
                return <span title={v}>{v || "—"}</span>;
              }
              if (k === "image")
                return r.item["Primary Image URL"] &&
                  /^https:\/\//i.test(r.item["Primary Image URL"]) ? (
                  <ImageCell
                    src={r.item["Primary Image URL"]}
                    alt={r.item["Product Name"]}
                    thumbnailSize={44}
                  />
                ) : (
                  "—"
                );
              if (k === "Item ID")
                return (
                  <Space direction="vertical" size={0} align="start">
                    <WalmartItemLink itemId={v} />
                    {r.item.SKU ? (
                      <CopyableTextCell text={r.item.SKU} label="MSKU" />
                    ) : (
                      "—"
                    )}
                  </Space>
                );
              if (k === "store")
                return (
                  <Space direction="vertical" size={0} align="start">
                    <Typography.Text>{v || "—"}</Typography.Text>
                    <Typography.Text type="secondary">
                      {value(r, "owner") || "—"}
                    </Typography.Text>
                  </Space>
                );
              if (k === "Average Rating")
                return (
                  <Space direction="vertical" size={0} align="end">
                    <Typography.Text strong>{v || "—"}</Typography.Text>
                    <Typography.Text type="secondary">
                      {value(r, "Reviews Count")
                        ? `${value(r, "Reviews Count")} 条`
                        : "—"}
                    </Typography.Text>
                  </Space>
                );
              if (k === "Product Category")
                return stacked(
                  displayValue(k, v),
                  displayValue("Product Type", value(r, "Product Type")),
                );
              if (k === "Price") return displayMoney(r, k);
              if (k === "Publish Status" || k === "Lifecycle Status")
                return v.trim() ? (
                  <Tag
                    color={
                      ["PUBLISHED", "ACTIVE"].includes(v)
                        ? "green"
                        : ["UNPUBLISHED", "RETIRED", "ARCHIVED"].includes(v)
                          ? "default"
                          : "orange"
                    }
                  >
                    {displayValue(k, v)}
                  </Tag>
                ) : (
                  "—"
                );
              if (k === "Promo Start Date")
                return stacked(
                  `开始：${displayValue(k, v)}`,
                  `结束：${displayValue("Promo End Date", value(r, "Promo End Date"))}`,
                );
              if (k === "Item Creation Date")
                return stacked(
                  `创建：${displayValue(k, v)}`,
                  `更新：${displayValue("Item Last Updated", value(r, "Item Last Updated"))}`,
                );
              if (k === "Variant Grouping Attributes")
                return stacked(
                  displayValue(k, v),
                  displayValue(
                    "Variant Grouping Values",
                    value(r, "Variant Grouping Values"),
                  ),
                );
              if (k === "Minimum Seller Allowed Price")
                return stacked(
                  `最低：${displayMoney(r, k)}`,
                  `最高：${displayMoney(r, "Maximum Seller Allowed Price")}`,
                  "end",
                );
              if (k === "Shipping Weight") {
                const unit = value(r, "Shipping Weight Unit").replaceAll(
                  '"',
                  "",
                );
                return v.trim()
                  ? `${v} ${unit}`.trim()
                  : unit
                    ? `— ${unit}`
                    : "—";
              }
              if (!v.trim()) return "—";
              if (k === "SKU")
                return <CopyableTextCell text={v} label="MSKU" />;
              if (
                [
                  "keyFeatures",
                  "description",
                  "attributes",
                  "qualityIssues",
                  "Primary Image URL",
                  "Item Page URL",
                  "Competitor URL",
                ].includes(k)
              )
                return (
                  <Button
                    type="link"
                    size="small"
                    onClick={() =>
                      setDetail({ title: f.title, row: r, key: k })
                    }
                  >
                    {k === "attributes" || k === "qualityIssues"
                      ? `查看 (${v})`
                      : "查看"}
                  </Button>
                );
              if (k === "imageCount")
                return (
                  <Button
                    type="link"
                    size="small"
                    onClick={() =>
                      setDetail({ title: "商品图片", row: r, key: k })
                    }
                  >
                    {v} 张
                  </Button>
                );
              if (k === "wfsWeight") return `${v} lb`;
              if (
                [
                  "Price",
                  "Comparison Price",
                  "Buy Box Item Price",
                  "Buy Box Shipping Price",
                  "MSRP",
                  "Competitor Price",
                  "Competitor Ship Price",
                  "Minimum Seller Allowed Price",
                  "Maximum Seller Allowed Price",
                ].includes(k)
              )
                return `${v} ${r.item.Currency ?? ""}`.trim();
              const shown = displayValue(k, v);
              return <span title={shown}>{shown}</span>;
            },
          },
        ];
      }),
    [keys, supplement],
  );
  // WALMART_HEADER_STATS_V5: whole-snapshot metrics; filters and pagination remain independent.
  const summary = useMemo(() => {
    const total = rows.length;
    const published = rows.filter(
      (r) => r.item["Publish Status"] === "PUBLISHED",
    ).length;
    const details = rows.filter((r) => r.quality != null).length;
    const wfs = rows.filter((r) => r.wfs != null).length;
    const storeTotal = data?.stores.length ?? 0;
    const loadedStores =
      data?.stores.filter((s) => s.base === "DOWNLOADED").length ?? 0;
    const fmt = (n: number) => (data ? n.toLocaleString("zh-CN") : "—");
    return [
      {
        id: "stores",
        title: "店铺覆盖",
        badge: "",
        accent: "#1677ff",
        metrics: [
          { label: "已加载店铺", value: fmt(loadedStores) },
          { label: "全部店铺", value: fmt(storeTotal) },
        ],
      },
      {
        id: "products",
        title: "商品概况",
        badge: "",
        accent: "#1677ff",
        metrics: [
          { label: "商品总数", value: fmt(total) },
          { label: "已发布商品", value: fmt(published) },
        ],
      },
      {
        id: "details",
        title: "商品详情",
        badge: "",
        accent: "#1677ff",
        metrics: [
          { label: "已获取", value: fmt(details) },
          { label: "未获取", value: fmt(total - details) },
        ],
      },
      {
        id: "wfs",
        title: "WFS实测规格",
        badge: "",
        accent: "#1677ff",
        metrics: [
          { label: "已获取", value: fmt(wfs) },
          { label: "未获取规格", value: fmt(total - wfs) },
        ],
      },
    ] satisfies import("@/components/report-table/ReportSummaryCards").ReportSummaryCard[];
  }, [data, rows]);
  const detailValue = detail ? value(detail.row, detail.key) : "";

  return (
    <PageShell page={page}>
      <Card
        size="small"
        style={{ height: "100%", display: "flex", flexDirection: "column" }}
        styles={{
          body: {
            display: "flex",
            flexDirection: "column",
            gap: 8,
            minHeight: 0,
            flex: 1,
          },
        }}
      >
        <ReportSummaryCards ariaLabel="Walmart商品统计" cards={summary} />
        {error && (
          <Alert type={data ? "warning" : "error"} showIcon message={error} />
        )}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            flexShrink: 0,
            minWidth: 0,
          }}
          role="search"
          aria-label="Walmart产品筛选"
        >
          <div
            style={{
              flex: "1 1 auto",
              minWidth: 0,
              overflowX: "auto",
              paddingBottom: 2,
            }}
          >
            <Space size={8}>
              {FACETS.map((f) => (
                <ReportFacetSelect
                  key={f.key}
                  mode="multiple"
                  ariaLabel={f.label}
                  placeholder={f.label}
                  value={filters[f.key] ?? []}
                  options={options[f.key] ?? []}
                  onChange={(v) => {
                    setFilters((prev) => ({
                      ...prev,
                      [f.key]: Array.isArray(v)
                        ? v
                        : typeof v === "string"
                          ? [v]
                          : [],
                    }));
                    setCurrent(1);
                  }}
                />
              ))}
              <ConnectedSearch
                typeAriaLabel="搜索类型"
                typeValue={searchType}
                typeOptions={[
                  { value: "all", label: "全部" },
                  { value: "SKU", label: "MSKU" },
                  { value: "Item ID", label: "Item ID" },
                  { value: "GTIN", label: "GTIN" },
                  { value: "Product Name", label: "品名" },
                ]}
                inputAriaLabel="搜索商品"
                inputPlaceholder="搜索商品"
                inputValue={draft}
                onTypeChange={setSearchType}
                onInputChange={setDraft}
                onSearch={() => {
                  setSearch({ type: searchType, keyword: draft.trim() });
                  setCurrent(1);
                }}
              />
              <ResetButton onClick={reset} />
            </Space>
          </div>
          <Space size={8} style={{ flexShrink: 0 }}>
            <Button
              icon={<ReloadOutlined />}
              loading={loading}
              onClick={() => {
                setData(null);
                setDetail(null);
                setLoading(true);
                setError("");
                setRevision((n) => n + 1);
              }}
            >
              刷新数据
            </Button>
            <Button
              icon={<SettingOutlined />}
              aria-label="列配置"
              onClick={() => setConfig(true)}
            />
          </Space>
        </div>
        <ReportTableShell label="Walmart产品列表">
          <ProTable<Row>
            rowKey={identity}
            columns={columns}
            dataSource={filtered}
            loading={loading}
            search={false}
            options={false}
            toolBarRender={false}
            tableAlertRender={false}
            bordered
            size="small"
            tableLayout="fixed"
            scroll={{
              x: columns.reduce(
                (n, c) => n + (typeof c.width === "number" ? c.width : 130),
                0,
              ),
              y: "100%",
            }}
            pagination={{
              current,
              pageSize: size,
              total: filtered.length,
              showSizeChanger: true,
              pageSizeOptions: REPORT_TABLE_PAGE_SIZE_OPTIONS,
              showQuickJumper: true,
              showTotal: (t) => `共 ${t} 条`,
              onChange: (p, s) => {
                setCurrent(s === size ? p : 1);
                setSize(s);
              },
            }}
          />
        </ReportTableShell>
        {config && (
          <RuntimeColumnConfigDrawer
            open
            groups={GROUPS}
            fixedKeys={["image"]}
            defaultKeys={DEFAULT_KEYS}
            appliedKeys={keys}
            onApply={setKeys}
            onClose={() => setConfig(false)}
            onSaveTemplate={() =>
              void message.info("当前仅支持会话列配置，不保存服务器模板")
            }
          />
        )}
        <Modal
          title={detail?.title}
          open={!!detail}
          onCancel={() => setDetail(null)}
          footer={<Button onClick={() => setDetail(null)}>关闭</Button>}
          width={800}
          destroyOnHidden
        >
          {detail && (
            <div style={{ maxHeight: "65vh", overflow: "auto" }}>
              {detail.key.startsWith("ext:") ? (
                <Typography.Paragraph
                  copyable
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {JSON.stringify(
                    detail.row.extra?.[extendedParts(detail.key).source] ?? [],
                    null,
                    2,
                  )}
                </Typography.Paragraph>
              ) : detail.key === "attributes" ? (
                detail.row.quality?.attributes.map((a, i) => (
                  <p key={`${a.name}:${i}`}>
                    <strong>{a.name}</strong>：{safeText(text(a.value)) || "—"}
                  </p>
                ))
              ) : detail.key === "qualityIssues" ? (
                detail.row.quality?.attributes
                  .filter((a) => a.issues?.length)
                  .map((a, i) => (
                    <p key={`${a.name}:${i}`}>
                      <strong>{a.name}</strong>：{text(a.issues)}
                    </p>
                  ))
              ) : detail.key === "imageCount" ? (
                <Space direction="vertical">
                  <Typography.Text>
                    官方报告图片数：{detailValue}；目前仅取得主图URL。
                  </Typography.Text>
                  {/^https:\/\//i.test(
                    detail.row.item["Primary Image URL"] ?? "",
                  ) && (
                    <ImageCell
                      src={detail.row.item["Primary Image URL"]}
                      thumbnailSize={180}
                    />
                  )}
                </Space>
              ) : detail.key === "keyFeatures" &&
                bullets(detailValue).length ? (
                <ol>
                  {bullets(detailValue).map((s, i) => (
                    <li key={i}>{s}</li>
                  ))}
                </ol>
              ) : (
                <Typography.Paragraph
                  copyable
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {safeText(detailValue)}
                </Typography.Paragraph>
              )}
            </div>
          )}
        </Modal>
      </Card>
    </PageShell>
  );
}
