import {
  ShopOutlined,
  InfoCircleOutlined,
  DownOutlined,
} from "@ant-design/icons";
import { useEffect, useState, useRef } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Drawer,
  Tabs,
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
  const cents = Math.round(
    (Math.round(value * 10000) * Math.round(factor * 100)) / 10000,
  );
  return (Math.floor(cents / 10) * 10 + 9) / 100;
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
  const [error, fail] = useState("");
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
  const badPrice = draft.some((d) =>
    [
      d.price,
      ...targets
        .filter((t) => !t.skip.includes(d.row.id) && t.id in d.overrides)
        .map((t) => d.overrides[t.id]),
    ].some((v) => v != null && Math.round(v * 100) % 10 !== 9),
  );

  const invalid =
    badPrice ||
    draft.some(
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
  const [review, openReview] = useState(false);

  const many = rows.length > 1;
  const [fold, toggle] = useState<string[]>([]);
  const first = draft[0];

  const source = (d: Draft) =>
    d.row.store.match(/^[A-Z]{2}\d{4}/)?.[0] || d.row.store;

  const live = (d: Draft) => targets.filter((t) => !t.skip.includes(d.row.id));

  const mult = (
    <div className="bar">
      原售价 ×
      <InputNumber
        min={0.01}
        precision={2}
        value={factor}
        onChange={setFactor}
        aria-label="定价倍数"
      />
      <Button
        disabled={!factor}
        onClick={() => {
          if (
            draft.some((d) => Object.keys(d.overrides).length) &&
            !window.confirm("应用全部将重置分店价，继续吗？")
          )
            return;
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
        应用全部
      </Button>
    </div>
  );

  function fields(d: Draft) {
    const r = d.row;
    const ts = live(d);
    const open = ts.length > 0 && fold.includes(r.id);

    const vals = ts.map((t) =>
      t.id in d.overrides ? d.overrides[t.id] : d.price,
    );

    const prices = vals.filter((x): x is number => x !== null);
    const lo = Math.min(...prices);
    const hi = Math.max(...prices);

    const product = (
      <div className="bar">
        <div className="photo">
          {r.image.startsWith("https://") && <img src={r.image} alt="" />}
        </div>
        <div style={{ minWidth: 0 }}>
          <b title={r.productName}>{many ? r.sku : r.productName}</b>
          <small title={r.productName}>
            {many ? r.productName : r.sku + " | 原店铺 " + source(d)}
          </small>
        </div>
      </div>
    );

    const sku = (
      <Input
        aria-label={r.sku + " 跟卖MSKU"}
        value={d.msku}
        maxLength={50}
        onChange={(e) => update(d, { msku: e.target.value })}
      />
    );

    const price = (t?: Shop) => (
      <InputNumber
        prefix="$"
        min={0.01}
        precision={2}
        aria-label={r.sku + " " + (t ? t.code + " 分店价" : "跟卖售价")}
        value={t && t.id in d.overrides ? d.overrides[t.id] : d.price}
        onChange={(v) =>
          update(
            d,
            t ? { overrides: { ...d.overrides, [t.id]: v } } : { price: v },
          )
        }
      />
    );

    const btn = (
      <button
        disabled={!ts.length}
        aria-expanded={open}
        onClick={() =>
          toggle(open ? fold.filter((x) => x !== r.id) : [...fold, r.id])
        }
      >
        {open ? "收起" : many ? "分店价" : "展开"}{" "}
        <DownOutlined rotate={open ? 180 : 0} />
      </button>
    );

    const detail = open && (
      <div className="branches">
        {ts.map((t) => (
          <div key={t.id} className="bar">
            {t.code}
            {price(t)}
            <button
              disabled={!(t.id in d.overrides)}
              onClick={() => {
                const o = { ...d.overrides };
                delete o[t.id];
                update(d, { overrides: o });
              }}
            >
              恢复
            </button>
          </div>
        ))}
      </div>
    );

    if (many) {
      return (
        <div key={r.id}>
          <div className="line">
            {product}

            <div>
              {source(d)}
              <small>{money(r.salePrice)}</small>
            </div>

            {sku}
            {price()}

            <div className="bar">
              {btn}

              {draft.length > 1 && (
                <button
                  style={{ color: "#dc3434" }}
                  onClick={() => {
                    confirm(false);
                    setDraft(draft.filter((x) => x !== d));
                  }}
                >
                  移除
                </button>
              )}
            </div>
          </div>
          {detail}
        </div>
      );
    }

    return (
      <div className="one">
        <div className="bar">
          {product}
          <div style={{ marginLeft: "auto", textAlign: "right" }}>
            <small>原售价</small>
            <strong>{money(r.salePrice)}</strong>
          </div>
        </div>

        <h4>跟卖 MSKU</h4>
        {sku}

        <div className="pricing">
          <div>
            <h4>定价倍数</h4>
            {mult}
          </div>
          <div>
            <h4>跟卖售价 (USD)</h4>
            {price()}
          </div>
        </div>

        <div className="bar">
          <strong>分店定价</strong>
          <span style={{ marginRight: "auto", color: "#64738b" }}>
            {ts.length} 家店铺
          </span>
          {btn}
        </div>

        {detail || (
          <div className="summary">
            {!ts.length ? (
              "请选择目标店铺"
            ) : prices.length !== ts.length ? (
              "待完善"
            ) : (
              <>
                <b>{ts.map((t) => t.code).join(" / ")}</b>
                {lo === hi ? money(lo) : money(lo) + " – " + money(hi)}
              </>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <Modal
      open
      centered
      className="cross637"
      width={many ? "min(1240px,97vw)" : "min(1000px,96vw)"}
      maskClosable={false}
      onCancel={() => {
        if (!saving) close();
      }}
      title={
        <div className="bar">
          <ShopOutlined />
          {many ? "批量跟卖" : "单个跟卖"}
        </div>
      }
      footer={
        <div className="bar">
          <span style={{ marginRight: "auto" }}>
            {draft.length} 个商品 × {targets.length} 家店铺 &emsp;
            {many && <>跳过 {pairs - count} 条&emsp;</>}
            │&emsp;预计提交{" "}
            <strong style={{ color: "#1564ef" }}>{count}</strong> 条
          </span>

          <Button disabled={saving} onClick={close}>
            取消
          </Button>

          <Button
            type="primary"
            disabled={!count || saving || badPrice}
            onClick={() => {
              confirm(false);
              openReview(true);
            }}
          >
            确认跟卖
          </Button>
        </div>
      }
    >
      {holder}

      <div className="intro">
        <InfoCircleOutlined />
        先以零库存跟卖，核对原 Item ID 后自动转 WFS。原店铺和已有商品自动跳过。
      </div>

      <div className={many ? "layout many" : "layout"}>
        <section>
          <div className="bar">
            <strong>目标店铺</strong>

            <span style={{ color: "#1564ef", marginRight: "auto" }}>
              已选 {targets.length} 家
            </span>

            <button
              onClick={() =>
                changeSelection(
                  shops.filter((t) => eligible(t).length).map((t) => t.id),
                )
              }
            >
              全选
            </button>

            <button onClick={() => changeSelection([])}>清空</button>
          </div>

          {many && (
            <div className="shop hd">
              <span>店铺</span>
              <span>可跟卖</span>
              <span>跳过</span>
            </div>
          )}

          <div className="scroll">
            <Spin spinning={busy}>
              {shops.map((t) => {
                const n = eligible(t).length;
                const checked = !!n && selected.includes(t.id);

                return (
                  <div
                    key={t.id}
                    className={"shop" + (checked ? " picked" : "")}
                  >
                    <Checkbox
                      checked={checked}
                      disabled={!n}
                      onChange={(e) =>
                        changeSelection(
                          e.target.checked
                            ? [...selected, t.id]
                            : selected.filter((x) => x !== t.id),
                        )
                      }
                    >
                      <b>{t.code}</b>
                      <small title={t.name}>
                        {t.name.replace(t.code, "").replace(/^[- —]+/, "")}
                      </small>
                    </Checkbox>

                    {many ? (
                      <>
                        <b>{n}</b>
                        <span>{draft.length - n || "—"}</span>
                      </>
                    ) : (
                      !n && (
                        <Tag>
                          {first.row.storeId === t.id
                            ? "原店铺"
                            : "已有商品或任务"}
                        </Tag>
                      )
                    )}
                  </div>
                );
              })}

              {!busy && !shops.length && (error || "没有可选店铺")}
            </Spin>
          </div>
        </section>

        <section>
          <div className="bar">
            <strong>商品与定价</strong>

            {many && (
              <>
                <span style={{ color: "#1564ef", marginRight: "auto" }}>
                  {draft.length} 个商品
                </span>
                {mult}
              </>
            )}
          </div>

          <div className="scroll">
            {many ? (
              <>
                <div className="line hd">
                  {[
                    "商品 / SKU",
                    "原店铺 / 售价",
                    "跟卖 MSKU",
                    "跟卖售价 (USD)",
                    "操作",
                  ].map((x) => (
                    <span key={x}>{x}</span>
                  ))}
                </div>

                {draft.map((d) => fields(d))}
              </>
            ) : (
              fields(first)
            )}
          </div>

          <small
            style={{
              marginTop: 10,
              color: badPrice ? "#cf1322" : undefined,
            }}
          >
            <InfoCircleOutlined />
            {badPrice
              ? "售价小数第二位须为 9"
              : "自动定价以 9 结尾，分店价优先。"}
          </small>
        </section>
      </div>

      <style>{`
.cross637{
  --edge:1px solid #e6ebf2;
  padding-bottom:0;
}
.cross637 .ant-modal-content{
  padding:0;
  border-radius:16px;
  overflow:hidden;
  color:#17253d;
}
.cross637 .ant-modal-header,
.cross637 .ant-modal-footer{
  margin:0;
  padding:16px 24px;
  border-bottom:var(--edge);
}
.cross637 .ant-modal-footer{
  border-top:var(--edge);
  text-align:left;
}
.cross637 .ant-modal-footer>.bar{
  width:100%;
}
body .ant-modal.cross637 .ant-modal-header{
  height:68px!important;
  padding-left:24px!important;
}
body .ant-modal.cross637 .ant-modal-title{
  font-size:20px!important;
}
body .ant-modal.cross637 .ant-modal-close{
  top:18px!important;
  right:24px;
  border:0!important;
}
.cross637 .anticon-shop{
  background:#eaf2ff;
  color:#1564ef;
  padding:7px;
  border-radius:9px;
}
.cross637 .anticon-info-circle{
  margin-right:8px;
}
.cross637 .intro{
  background:#f7faff;
  color:#425779;
  padding:11px 24px;
  font-size:13px;
  border-bottom:var(--edge);
}
.cross637 .layout{
  display:grid;
  grid-template-columns:36% minmax(0,1fr);
  height:min(548px,calc(94dvh - 182px));
}
.cross637 .many{
  grid-template-columns:clamp(290px,26vw,330px) minmax(0,1fr);
  height:min(626px,calc(95dvh - 182px));
}
.cross637 section{
  padding:0 22px 16px;
  display:flex;
  flex-direction:column;
  min-height:0;
  min-width:0;
}
.cross637 section:first-child{
  border-right:var(--edge);
}
.cross637 .bar{
  display:flex;
  align-items:center;
  gap:10px;
  min-width:0;
  white-space:nowrap;
}
.cross637 section>.bar{
  min-height:64px;
  overflow:auto;
}
.cross637 strong{
  font-size:17px;
}
.cross637 .scroll{
  overflow:auto;
  min-height:0;
}
.cross637 button:not([class]){
  background:none;
  border:0;
  padding:0;
  color:#1564ef;
  cursor:pointer;
}
.cross637 button:disabled:not([class]){
  color:#97a4b5;
  cursor:default;
}
.cross637 .shop,
.cross637 .line{
  display:grid;
  align-items:center;
  gap:10px;
  padding:9px 12px;
  min-height:52px;
  border-bottom:var(--edge);
  grid-template-columns:minmax(0,1fr) auto;
}
.cross637 .many .shop{
  grid-template-columns:minmax(0,1fr) 42px 30px;
  margin-bottom:4px;
  border-radius:6px;
}
.cross637 .shop .ant-checkbox-wrapper,
.cross637 .shop .ant-checkbox-wrapper>span:last-child{
  display:flex;
  align-items:center;
  min-width:0;
  gap:6px;
}
.cross637 .picked{
  background:#eaf3ff;
  color:#1564ef;
}
.cross637 .picked b{
  color:#1564ef;
}
.cross637 .shop>span:last-child{
  color:#64738b;
}
.cross637 small,
.cross637 b{
  display:block;
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
}
.cross637 small{
  font-size:13px;
  color:#64738b;
}
.cross637 .line{
  min-width:760px;
  grid-template-columns:2fr 1fr 1.5fr 1.2fr 120px;
  min-height:60px;
}
.cross637 .hd{
  background:#f6f8fc;
  font-size:12px;
  color:#52647b;
  min-height:40px;
  position:sticky;
  top:0;
  z-index:2;
}
.cross637 .many section+section .scroll{
  flex:1;
  border:var(--edge);
  border-radius:9px;
}
.cross637 .photo{
  width:42px;
  height:42px;
  flex:none;
  border:var(--edge);
  border-radius:7px;
  overflow:hidden;
}
.cross637 .photo img{
  width:100%;
  height:100%;
  object-fit:contain;
}
.cross637 .one .photo{
  width:80px;
  height:76px;
}
.cross637 .one b{
  font-size:16px;
}
.cross637 .one h4{
  margin:15px 0 8px;
}
.cross637 .ant-input-number-affix-wrapper,
.cross637 .ant-input-number{
  width:100%;
}
.cross637 .bar>.ant-input-number{
  width:78px;
  flex:1;
}
.cross637 .ant-input,
.cross637 .ant-input-number-input,
.cross637 .ant-btn{
  height:36px;
}
.cross637 section .ant-btn{
  border-color:#85afff;
  color:#1564ef;
}
.cross637 .ant-input-number-affix-wrapper input{
  font-weight:600;
}
.cross637 .pricing{
  display:grid;
  grid-template-columns:55% 45%;
  padding-bottom:18px;
  border-bottom:var(--edge);
  margin-bottom:15px;
}
.cross637 .pricing>div+div{
  border-left:var(--edge);
  padding-left:20px;
}
.cross637 .pricing>div:first-child{
  padding-right:20px;
}
.cross637 .branches,
.cross637 .summary{
  padding:14px;
  background:#f7f9fc;
  margin-top:10px;
  border-radius:8px;
  text-align:center;
}
.cross637 .branches{
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
  gap:10px;
}
@media(max-width:850px){
  .cross637 .layout{
    display:block;
    overflow:auto;
    height:calc(95dvh - 205px);
  }
  .cross637 section:first-child .scroll{
    max-height:180px;
  }
  .cross637 .pricing{
    display:block;
  }
  .cross637 .pricing>div+div{
    padding:0;
    border:0;
  }
  .cross637 .ant-modal-footer .bar{
    white-space:normal;
    flex-wrap:wrap;
  }
}
    `}</style>
      <Modal
        title="核对件数"
        open={review}
        onCancel={() => {
          if (!saving) openReview(false);
        }}
        okText="确认提交"
        cancelText="返回"
        confirmLoading={saving}
        okButtonProps={{
          disabled:
            !confirmed || invalid || duplicate || pairs > 1000 || !count,
        }}
        onOk={() => void submit()}
      >
        <div style={{ maxHeight: "38vh", overflow: "auto" }}>
          {draft.map((d) => (
            <Flex
              key={d.row.id}
              justify="space-between"
              align="center"
              style={{ marginBottom: 8 }}
            >
              {d.row.sku}
              <InputNumber
                min={1}
                max={99999}
                precision={0}
                value={d.quantity}
                placeholder="件数"
                onChange={(v) => update(d, { quantity: v })}
              />
            </Flex>
          ))}
        </div>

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
  can_check?: boolean;
  history: { time: string; phase: string; note: string; feed?: string }[];
};
const labels: Record<string, string> = {
  running: "处理中",
  success: "跟卖成功",
  failed: "跟卖失败",
  released: "跟卖失败",
  review: "待核实",
  checking: "核实中",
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
  const [loaded, setLoaded] = useState<{
    filter: typeof filter;
    page: number;
    version: number;
  }>();
  const [acting, setActing] = useState(false);
  const [results, show] = useState<{
    items: Entry[];
    total: number;
    counts?: Record<string, number>;
    stores?: string[];
    actors?: string[];
  }>({
    items: [],
    total: 0,
  });
  const [err, setErr] = useState(false);
  const [api, holder] = message.useMessage();
  const [dialog, context] = Modal.useModal();
  const loading =
    loaded?.filter !== filter ||
    loaded.page !== page ||
    loaded.version !== version;
  const blocked = loading || err || acting;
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
      } finally {
        if (live) setLoaded({ filter, page, version });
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
  async function check(row: Entry) {
    if (blocked || !row.can_check) return;
    setActing(true);
    try {
      await post("recheck/" + row.id, {});
      void api.success("已申请核实");
    } catch {
      void api.error("核实申请失败，请刷新记录");
    } finally {
      setActing(false);
      refresh((v) => v + 1);
    }
  }
  function retry(list: Entry[]) {
    if (blocked || !list.length) return;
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
          setActing(true);
          await post("retry", { ids: list.map((x) => x.id), confirmed: true });
          void api.success("已排队");
        } catch {
          void api.error("记录已变化或存在冲突，请重新核实");
        } finally {
          setActing(false);
          refresh((v) => v + 1);
        }
      },
    });
  }
  const [expanded, expand] = useState<string[]>([]);
  const retryable = results.items.filter((r) => r.retryable);
  return (
    <Drawer
      title="跟卖记录"
      open
      onClose={close}
      width="min(1150px, 98vw)"
      styles={{ body: { paddingTop: 0 } }}
    >
      {holder}
      {context}

      <Tabs
        activeKey={filter.status || "all"}
        onChange={(v) => change("status", v === "all" ? "" : v)}
        items={Object.entries({
          all: "全部",
          running: "处理中",
          success: "成功",
          failed: "失败",
          skipped: "已跳过",
        }).map(([key, title]) => ({
          key,
          label:
            title + " " + (results.counts ? (results.counts[key] ?? 0) : "—"),
        }))}
      />

      <Flex wrap gap={10} style={{ marginBottom: 12 }}>
        <Input
          style={{ width: 185 }}
          allowClear
          placeholder="SKU / MSKU / 商品ID"
          value={filter.keyword}
          onChange={(e) => change("keyword", e.target.value)}
        />

        {(["store", "actor"] as const).map((k) => (
          <Select
            key={k}
            style={{ width: 144 }}
            value={filter[k]}
            options={[
              {
                value: "",
                label: k === "store" ? "全部目标店铺" : "全部提交人",
              },
              ...(k === "store"
                ? (results.stores ?? [])
                : (results.actors ?? [])
              )
                .filter(Boolean)
                .map((value) => ({ value, label: value })),
            ]}
            onChange={(v) => change(k, v)}
          />
        ))}

        <Input
          type="date"
          style={{ width: 150 }}
          value={filter.day}
          onChange={(e) => change("day", e.target.value)}
        />

        <Button
          onClick={() => {
            go(1);
            setFilter({
              keyword: "",
              store: "",
              actor: "",
              day: "",
              status: "",
            });
          }}
        >
          重置
        </Button>

        <Button
          style={{ marginLeft: "auto" }}
          disabled={!retryable.length || blocked}
          onClick={() => retry(retryable)}
        >
          批量重试
        </Button>
      </Flex>
      {err && <Alert type="error" message="刷新失败，当前为上次记录" />}
      <Table<Entry>
        size="middle"
        style={{
          border: "1px solid #e5e7eb",
          borderRadius: 8,
          overflow: "hidden",
        }}
        rowKey="id"
        pagination={{
          total: results.total,
          current: page,
          pageSize: 30,
          hideOnSinglePage: true,
          showSizeChanger: false,
          onChange: go,
        }}
        loading={loading && !err}
        dataSource={results.items}
        scroll={{ x: 930 }}
        expandable={{
          showExpandColumn: false,
          expandedRowKeys: expanded,
          expandedRowRender: (r) => (
            <Space direction="vertical">
              <b>
                原 Item ID {r.item_id} 净含量 {r.quantity} Count
              </b>
              {r.status === "review" && (
                <Typography.Text copyable>{r.id}</Typography.Text>
              )}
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
                {new Date(r.created_at)
                  .toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
                  .slice(5, 16)}
                <br />
                <Typography.Text type="secondary">
                  {r.actor_name}
                </Typography.Text>
              </>
            ),
          },
          {
            title: "商品 / 跟卖 MSKU",
            width: 160,
            render: (_, r) => (
              <>
                {r.sku}
                <br />
                <Typography.Text type="secondary">{r.msku}</Typography.Text>
              </>
            ),
          },
          {
            title: "原店铺 → 目标店铺",
            width: 160,
            render: (_, r) => r.source_code + " → " + r.target_code,
          },
          {
            title: "跟卖价",
            width: 86,
            render: (_, r) =>
              r.status === "skipped" ? "—" : money(Number(r.price)),
          },
          {
            title: "状态",
            render: (_, r) => (
              <>
                <Tag
                  color={
                    (
                      {
                        running: "blue",
                        success: "green",
                        failed: r.phase === "convert" ? "orange" : "red",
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
                {r.reason && (
                  <div>
                    <Typography.Text type="secondary">
                      {r.reason}
                    </Typography.Text>
                  </div>
                )}
              </>
            ),
          },
          {
            title: "操作",
            width: 165,
            render: (_, r) => (
              <>
                <Button
                  size="small"
                  type="link"
                  onClick={() => expand(expanded.includes(r.id) ? [] : [r.id])}
                >
                  {expanded.includes(r.id) ? "收起" : "详情"}
                </Button>
                {r.can_check && (
                  <Button
                    type="link"
                    size="small"
                    disabled={blocked}
                    onClick={() => void check(r)}
                  >
                    核实结果
                  </Button>
                )}
                {r.retryable && (
                  <Button
                    size="small"
                    type="link"
                    disabled={blocked}
                    onClick={() => retry([r])}
                  >
                    {r.feed_id
                      ? "续查回执"
                      : r.phase === "convert"
                        ? "重试 WFS"
                        : "重试"}
                  </Button>
                )}
              </>
            ),
          },
        ]}
      />
    </Drawer>
  );
}
