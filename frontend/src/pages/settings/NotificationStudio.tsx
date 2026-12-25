import { useState, useEffect, useCallback, useRef } from "react";
import {
  Button,
  Input,
  InputNumber,
  Select,
  Segmented,
  Modal,
  message,
  Empty,
  Tabs,
  Tag,
  Dropdown,
  Tooltip,
  Switch,
  Alert,
  Spin,
} from "antd";
import {
  BellFilled,
  SendOutlined,
  PlusOutlined,
  RightOutlined,
  DeleteOutlined,
  ThunderboltOutlined,
  DatabaseOutlined,
  TeamOutlined,
  MessageOutlined,
  ClockCircleOutlined,
  EditOutlined,
  HistoryOutlined,
  AppstoreOutlined,
  ExperimentOutlined,
  EyeOutlined,
  BellOutlined,
  CopyOutlined,
  MoreOutlined,
  SearchOutlined,
  ReloadOutlined,
  CheckCircleFilled,
} from "@ant-design/icons";
import { navigation } from "@/config/navigation";
import {
  fetchStudio,
  fetchScope,
  type ScopeItem,
  fetchLog,
  fetchVersions,
  submitRule,
  describeError,
  explain,
  type Rule,
  type Log,
  type Studio,
} from "@/api/notificationStudio";
import {
  getNotificationTargets,
  getNotificationRules,
  type StoredNotificationRule,
} from "@/api/notificationRulesApi";
import NotificationRulesPanel from "./NotificationRulesPanel";
import NotificationPilotPanel from "./NotificationPilotPanel";
import { randomId } from "./safeUuid";
import "./NotificationStudio.css";

import {
  saveBusinessConnector,
  type BusinessConnector,
} from "@/api/businessConnectorsApi";

type Robots = {
  connectors: BusinessConnector[];
  onCreated: (row: BusinessConnector) => void;
};
function AddRobot({ created }: { created: (row: BusinessConnector) => void }) {
  const [show, toggle] = useState(false),
    [name, setName] = useState(""),
    [url, setUrl] = useState(""),
    [secret, setSecret] = useState(""),
    [busy, wait] = useState(false),
    [error, fail] = useState("");
  function reset() {
    toggle(false);
    setName("");
    setUrl("");
    setSecret("");
    fail("");
  }
  async function save() {
    if (busy) return;
    wait(true);
    try {
      const row = await saveBusinessConnector({
        kind: "feishu_webhook",
        name: name.trim(),
        enabled: true,
        endpoint: url.trim(),
        signing_secret: secret.trim() || undefined,
        daily_limit: 100,
        monthly_budget_usd: 0,
        max_output_tokens: 1024,
        input_price_per_million: 0,
        output_price_per_million: 0,
      });
      created(row);
      reset();
    } catch (e) {
      fail(describeError(e));
    } finally {
      wait(false);
    }
  }
  return show ? (
    <div style={{ display: "grid", gap: 10, marginTop: 14 }}>
      <label>机器人名称</label>
      <Input
        value={name}
        maxLength={60}
        placeholder="例如：仓库预警群"
        onChange={(e) => setName(e.target.value)}
      />
      <label>飞书群机器人 Webhook</label>
      <Input.Password
        autoComplete="new-password"
        visibilityToggle={false}
        placeholder="粘贴飞书机器人 Webhook 地址"
        value={url}
        onChange={(e) => setUrl(e.target.value)}
      />
      <Input.Password
        autoComplete="new-password"
        visibilityToggle={false}
        placeholder="签名校验密钥（未开启可留空）"
        value={secret}
        onChange={(e) => setSecret(e.target.value)}
      />
      <span className="hint">
        保存到集成配置并选中，每日上限 100 条。保存不会发送消息。
      </span>
      {error && <Alert type="error" message={error} />}
      <div>
        <Button
          loading={busy}
          type="primary"
          onClick={save}
          disabled={name.trim().length < 2 || !url.trim()}
        >
          保存并选用
        </Button>{" "}
        <Button disabled={busy} onClick={reset}>
          取消新增
        </Button>
      </div>
    </div>
  ) : (
    <Button type="link" onClick={() => toggle(true)}>
      ＋ 新增群聊机器人
    </Button>
  );
}
const scopeTitles: Record<string, string> = {
  all: "全部有权限的数据",
  store: "指定店铺",
  owner: "指定负责人",
  sku: "指定 SKU",
};
function scopeTitle(rule: Rule) {
  if (rule.scope && rule.scope !== "all")
    return (
      scopeTitles[rule.scope] +
      " · " +
      rule.selections.map((item) => item.label).join("、")
    );
  return typeof rule.account === "string" ? "沿用原规则范围" : scopeTitles.all;
}
const scopeKey = (item: ScopeItem) => JSON.stringify([item.ref, item.code]);
function ScopeChoices({
  rule,
  change,
}: {
  rule: Rule;
  change: (items: ScopeItem[]) => void;
}) {
  const [term, search] = useState("");
  const [results, show] = useState<ScopeItem[]>([]);
  const [error, fail] = useState(false);
  const [busy, wait] = useState(true);
  const [retry, reload] = useState(0);
  const { k, scope, account, selections } = rule;
  useEffect(() => {
    let active = true;
    const timer = setTimeout(() => {
      fetchScope(k, scope, term)
        .then((items) => {
          if (active) show(items);
        })
        .catch(() => {
          if (active) fail(true);
        })
        .finally(() => {
          if (active) wait(false);
        });
    }, 180);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [k, scope, term, retry]);
  const allowed = results.filter(
    (x) =>
      !account ||
      (typeof account === "string"
        ? account === x.ref
        : account.includes(x.ref)),
  );
  const items = new Map(
    [...selections, ...allowed].map((item) => [scopeKey(item), item]),
  );
  const choices = Array.from(items.values());
  const empty = busy
    ? "正在读取…"
    : error
      ? "暂时无法读取范围"
      : term
        ? "没有匹配结果"
        : scope === "owner"
          ? "暂无已匹配的负责人，请检查产品归属信息"
          : "当前页面暂无可选数据";
  return (
    <div style={{ marginTop: 8 }}>
      <Select
        mode="multiple"
        aria-label="范围明细"
        id="notice-selection"
        showSearch
        allowClear
        filterOption={false}
        loading={busy}
        maxCount={100}
        placeholder={"搜索并多选" + scopeTitles[scope].slice(2)}
        value={selections.map(scopeKey)}
        onSearch={(value) => {
          if (value === term) return;
          search(value);
          show([]);
          wait(true);
          fail(false);
        }}
        onChange={(keys: string[]) =>
          change(keys.map((key) => items.get(key)!))
        }
        options={choices.map((item) => ({
          value: scopeKey(item),
          label:
            item.label +
            (choices.some(
              (other) => other !== item && other.label === item.label,
            )
              ? " · " +
                item.code +
                " / 来源 " +
                (Array.from(new Set(choices.map((c) => c.ref))).indexOf(
                  item.ref,
                ) +
                  1)
              : ""),
        }))}
        notFoundContent={empty}
      />
      {error ? (
        <Button
          type="link"
          onClick={() => {
            fail(false);
            wait(true);
            reload(retry + 1);
          }}
        >
          读取失败，重试
        </Button>
      ) : !busy && !allowed.length ? (
        <div className="hint">{empty}</div>
      ) : results.length > 100 ? (
        <div className="hint">结果较多，输入关键词缩小范围</div>
      ) : null}
    </div>
  );
}
const opts = (a: string[]) => a.map((value) => ({ value, label: value }));
const display = (v: number | string[]) => (Array.isArray(v) ? v.join("、") : v);
const group = (k: string) =>
  navigation.find((g) => g.children.some((p) => p.key === k))!;
const page = (k: string) => group(k).children.find((p) => p.key === k)!;
export default function NotificationStudio({
  canManage, allowed = () => canManage,
  connectors,
  onCreated,
}: Robots & {
  canManage: boolean;
  allowed?: (key:string)=>boolean;
}) {
  const hasStudio = ["notice-edit","notice-trial","notice-send","notice-deliveries"].some(allowed);
  const [data, update] = useState<Studio>();
  const [failure, error] = useState("");
  const [legacy, toggle] = useState(false);
  const [pilotOpen, showPilot] = useState(false);
  const [pilot, old] = useState<StoredNotificationRule[]>([]);
  const load = useCallback(async () => {
    try {
      update(await fetchStudio());
      error("");
    } catch (e) {
      error(describeError(e));
    }
  }, []);
  useEffect(() => {
    if (!hasStudio) return;
    let active = true;
    fetchStudio()
      .then((value) => {
        if (active) {
          update(value);
          error("");
        }
      })
      .catch((e) => {
        if (active) error(describeError(e));
      });
    return () => {
      active = false;
    };
  }, [hasStudio]);
  if (!hasStudio && !allowed("notice-dispatch")) return <NotificationRulesPanel canManage={allowed("notice-legacy")} />;
  return (
    <>
      {(allowed("notice-legacy") || allowed("notice-dispatch")) && <div className="notice-mode">
        <Button
          size="small"
          onClick={() => {
            showPilot(false);
            toggle(!legacy);
          }}
        >
          {legacy ? "返回通知规则" : "旧版草稿与采购计划试点"}
        </Button>
      </div>}
      {(legacy || !hasStudio) && (allowed("notice-legacy") || allowed("notice-dispatch")) ? (
        <>
          <NotificationRulesPanel canManage={allowed("notice-legacy")} />
          {allowed("notice-dispatch") && <Button
            onClick={() => {
              void getNotificationRules()
                .then((items) => {
                  old(items);
                  showPilot(true);
                })
                .catch(() => message.error("旧规则加载失败"));
            }}
          >
            管理采购计划试点
          </Button>}
          {pilotOpen && <NotificationPilotPanel rules={pilot} />}
        </>
      ) : failure ? (
        <Alert
          message={failure}
          type="error"
          action={<Button onClick={load}>重试</Button>}
        />
      ) : data ? (
        <Editor
          connectors={connectors}
          onCreated={onCreated}
          allowed={allowed} root={allowed("notice-channel")} data={data}
          reload={load}
        />
      ) : (
        <Spin />
      )}
    </>
  );
}

function Editor({
  allowed, root,
  data,
  reload,
  connectors,
  onCreated,
}: Robots & {
  allowed: (key:string)=>boolean;
  root: boolean;
  data: Studio;
  reload: () => Promise<void>;
}) {
  const canEdit = allowed("notice-edit");
  const canSend = canEdit && allowed("notice-send");
  const canTrial = allowed("notice-trial");
  const trialEnabled = data.trial_enabled ?? data.outbound;
  const autoEnabled = data.auto_enabled ?? data.outbound;
  const groups = navigation
    .map((g) => ({
      ...g,
      children: g.children.filter((p) => data.pages[p.key]),
    }))
    .filter((g) => g.children.length);
  const sources = Object.fromEntries(
    Object.entries(data.pages).map(([key, values]) => [
      key,
      [
        page(key).title + "提醒",
        "示例记录 001",
        Object.fromEntries(
          Object.entries(values).map(([id, f]) => [
            id,
            { ...f, choices: Object.values(f.choices) },
          ]),
        ),
      ] as const,
    ]),
  );
  const fields = (key: string) => Object.keys(data.pages[key]);
  function condition(key: string, id: string): Rule["conditions"][number] {
    const f = sources[key][2][id];
    return {
      key: id,
      op: f.op,
      value: f.choices.length
        ? f.choices.slice(0, id === "stage_code" ? 3 : 1)
        : f.initial,
    };
  }
  function draft(key: string, id: string): Rule {
    return {
      id,
      k: key,
      name: "",
      account: null,
      scope: "all",
      selections: [],
      maxAge: 1440,
      status: "草稿",
      match: "全部满足",
      conditions: fields(key)
        .slice(0, 2)
        .map((x) => condition(key, x)),
      to: [],
      timing: "立即发送",
      time: "09:00",
      cooldown: "24 小时",
      body: "请及时跟进，详情见{页面}。",
      version: 0,
      limit: 20,
      quiet: false,
      trigger: "首次满足时",
    };
  }
  const [toast, holder] = message.useMessage({ maxCount: 1 });
  const rows = data.rules;
  const [logs, setLogs] = useState<Log[]>([]);
  const [view, setView] = useState("规则列表");
  const [r, set] = useState<Rule>(() =>
    draft("pmc_purchase_board", randomId()),
  );
  const [directoryRows, populate] = useState<
    { label: string; value: string }[]
  >([]);
  const robots = connectors
    .filter((x) => x.enabled && x.kind === "feishu_webhook")
    .map((x) => ({ label: x.name, value: "webhook:" + x.id }));
  const targets = [
    ...robots,
    ...directoryRows,
    ...Object.entries(data.people ?? {})
      .filter(([id]) => !directoryRows.some((x) => x.value === id))
      .map(([value, label]) => ({ value, label })),
  ];
  const [loading, wait] = useState(false);
  const busy = useRef(false);
  const nameOf = (id: string) =>
    id === "owner"
      ? "当前记录负责人"
      : (targets.find((t) => t.value === id)?.label ??
        (id.startsWith("webhook:")
          ? "机器人不可用"
          : id.startsWith("oc_")
            ? "群聊"
            : "人员") +
          " · " +
          id.slice(-6));
  function recipientPicker(prefix: string, title: string, placeholder: string) {
    const selected = r.to.filter((id) => id.startsWith(prefix));
    const others = r.to.filter((id) => !id.startsWith(prefix));
    return (
      <div data-recipient={prefix} style={{ marginTop: 12 }}>
        <label>
          {title} · 已选 {selected.length}
        </label>
        <Select
          aria-label={title}
          mode="multiple"
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder={placeholder}
          maxCount={10 - others.length}
          disabled={others.length >= 10}
          value={selected}
          options={targets.filter((t) => t.value.startsWith(prefix))}
          notFoundContent={
            prefix === "webhook:"
              ? "暂无可选机器人，可在下方新增"
              : "暂无匹配项，可点击上方「读取飞书目录」"
          }
          labelRender={({ value }) => nameOf(String(value))}
          onChange={(ids) =>
            patch({
              to: [
                ...r.to.filter(
                  (id) => !id.startsWith(prefix) || ids.includes(id),
                ),
                ...ids.filter((id) => !r.to.includes(id)),
              ],
            })
          }
        />
      </div>
    );
  }
  async function directory() {
    wait(true);
    try {
      const t = await getNotificationTargets();
      const rows = [...t.groups, ...t.people]
        .filter((x) => x.enabled && /^o[cu]_/.test(x.id))
        .map((x) => ({ value: x.id, label: x.name }));
      populate(rows);
      if (rows.length)
        toast.success(
          "已读取 " + rows.length + " 个飞书群和人员，请在下方选择",
        );
      else
        toast.info(
          "当前应用没有可见群聊或人员，请检查应用可用范围。群机器人可单独添加。",
        );
    } catch (e) {
      toast.error(describeError(e));
    } finally {
      wait(false);
    }
  }
  const [modal, context] = Modal.useModal();
  const [query, search] = useState("");
  const patch = (x: Partial<Rule>) => set({ ...r, ...(x.to ? {groupFields:null} : {}), ...x });
  const k = r.k,
    g = groups.find((a) => a.children.some((c) => c.key === k))!,
    p = page(k),
    [, example, defs] = sources[k];
  const line = (i: number, x: Partial<Rule["conditions"][number]>) =>
    patch({
      conditions: r.conditions.map((c, j) => (i === j ? { ...c, ...x } : c)),
    });
  const [sample, fill] = useState<Record<string, string | number>>({});
  const [step, go] = useState("条件设置");
  const [category, select] = useState("");
  const [status, filter] = useState("全部");
  const [history, inspect] = useState<string | null>(null);
  const [versions, archive] = useState<Rule[]>([]);
  const tabs = ["条件设置", "通知对象", "发送策略", "通知内容", "模拟验证"];
  const hits = r.conditions.map((c) => {
    const s = sample[c.key] ?? defs[c.key].sample,
      v = c.value;
    if (Array.isArray(v)) return (c.op === "属于") === v.includes(String(s));
    if (typeof s !== "number") return false;
    return c.op === "大于"
      ? s > v
      : c.op === "小于"
        ? s < v
        : c.op === "等于"
          ? s === v
          : c.op === "大于等于"
            ? s >= v
            : s <= v;
  });
  const hit = r.match === "全部满足" ? hits.every(Boolean) : hits.some(Boolean);
  function changeSource(next: string) {
    if (next === k) return;
    if (!sources[next]) {
      toast.warning("这个页面还没有接入通知数据源");
      return;
    }
    const change = () => {
      fill({});
      set({
        ...draft(next, r.id),
        version: r.version,
        account: r.account,
        status: r.status,
        to: [],
        name: r.name === sources[k][0] || !r.name ? sources[next][0] : r.name,
      });
    };
    modal.confirm({
      zIndex: 1200,
      title: "切换至「" + page(next).title + "」？",
      content:
        "监控范围、条件、收件人、消息和发送策略将恢复为新页面的默认设置。已保存的版本不受影响。",
      okText: "切换页面",
      cancelText: "取消",
      onOk: change,
    });
  }

  async function submit(x: Rule, kind: string, requestId: string) {
    if (busy.current) return;
    busy.current = true;
    try {
      const result = await submitRule(x, kind, requestId);
      if ("count" in result) {
        toast.success(result.count + " 条试发消息已入队，请到发送记录核对回执");
        return;
      }
      setView("规则列表");
      search("");
      filter("全部");
      select("");
      toast.success("规则已保存 · " + result.status);
      await reload();
    } catch (e) {
      toast.error(describeError(e));
    } finally {
      busy.current = false;
    }
  }
  function action(x: Rule, kind: string) {
    if (!(kind === "试发" ? canTrial : kind === "上线" ? canSend : canEdit)) {
      toast.warning("请在角色管理中申请对应的通知功能权限");
      return;
    }
    function locate(message: string, field: string, tab = "条件设置") {
      if (!editing) edit(x);
      go(tab);
      toast.warning({ key: "rule-validation", content: message });
      requestAnimationFrame(() => {
        const target = document.querySelector<HTMLElement>(
          ".nr-editor " + field,
        );
        const details = target?.closest("details");
        if (details) details.open = true;
        target?.scrollIntoView({ block: "center" });
        target?.focus({ preventScroll: true });
      });
    }
    if (!x.name.trim()) return locate("请填写规则名称", "#notice-name");
    if (!data.accounts.length) {
      toast.warning("没有可监控的数据，请联系管理员检查数据权限");
      return;
    }
    if (x.scope && x.scope !== "all" && !x.selections.length)
      return locate(
        "请先选择" + scopeTitles[x.scope].slice(2),
        "#notice-selection",
      );
    const missing = x.conditions.findIndex(
      (c) => Array.isArray(c.value) && !c.value.length,
    );
    if (missing >= 0)
      return locate(
        "请选择第" +
          (missing + 1) +
          "条条件「" +
          data.pages[x.k][x.conditions[missing].key].label +
          "」的值",
        "#notice-condition-" + missing,
      );
    const allowed = new Set([
      "业务对象",
      "规则名称",
      "页面",
      ...Object.values(data.pages[x.k]).map((f) => f.label),
    ]);
    const invalid = Array.from(x.body.matchAll(/{([^{}]+)}/g)).find(
      (m) => !allowed.has(m[1]),
    );
    if (invalid && kind !== "暂停") {
      locate(
        "当前页面不支持变量 " + invalid[0] + "，请从通知内容下拉框重新选择",
        "textarea",
        "通知内容",
      );
      return;
    }
    const requestId = randomId();
    if (
      kind === "保存草稿" &&
      rows.find((a) => a.id === x.id)?.status !== "运行中"
    ) {
      void submit(x, kind, requestId);
      return;
    }
    if (!x.to.length && kind !== "保存草稿" && kind !== "暂停") {
      go("通知对象");
      toast.warning("请先选择通知对象");
      return;
    }
    if (kind === "试发" && !trialEnabled) {
      toast.warning("试发已暂停，请使用模拟验证。");
      return;
    }
    if (kind === "上线" && !autoEnabled) {
      toast.warning("自动发送已暂停，请先保存草稿。");
      return;
    }
    if (kind === "试发" && x.to.includes("owner")) {
      toast.warning(
        "试发请仅选择固定的机器人、群或人员，取消动态负责人后再试。",
      );
      return;
    }
    if (kind === "上线" && !x.maxAge) {
      locate("请填写数据有效期", "#notice-age");
      return;
    }
    modal.confirm({
      title:
        kind === "保存草稿" ? "转为草稿并暂停运行？" : kind + " · " + x.name,
      content: (
        <div className="confirm">
          数据源：{page(x.k).title} / {scopeTitle(x)}
          <br />
          通知对象：{x.to.map(nameOf).join("、")}
          <br />
          {kind === "试发"
            ? "将向以上 " +
              x.to.length +
              " 个对象各发送一条标有【试发】的示例消息，不会保存或上线规则。"
            : kind === "上线"
              ? "保存后将按条件自动向所选对象发送飞书消息。"
              : "未发送的排队消息将被阻止。"}
        </div>
      ),
      okText: "确认" + kind,
      cancelText: "取消",
      onOk: () => submit(x, kind, requestId),
    });
  }
  async function revisions(id: string) {
    try {
      archive(await fetchVersions(id));
      inspect(id);
    } catch (e) {
      toast.error(describeError(e));
    }
  }
  async function deliveries() {
    try {
      setLogs(await fetchLog());
      setView("发送记录");
    } catch (e) {
      toast.error(describeError(e));
    }
  }
  const edit = (x: Rule) => {
    fill({});
    go(tabs[0]);
    set(x);
    setView(rows.some((a) => a.id === x.id) ? "编辑规则" : "新建规则");
    window.scrollTo(0, 0);
  };
  const editing = view.endsWith("规则") && view !== "规则列表";
  const pool = rows.filter(
    (x) =>
      (!category || category === x.k) &&
      [x.name, page(x.k).title, ...x.to.map(nameOf)]
        .join(" ")
        .toLowerCase()
        .includes(query.toLowerCase().trim()),
  );
  const matches = pool.filter((x) => status === "全部" || x.status === status);
  const labels = ["全部", "运行中", "已暂停", "草稿"];
  const choose = (key: string) => {
    select(key);
    filter("全部");
    search("");
  };
  const close = () => setView("规则列表");

  const statusTag = (s: string) => (
    <span className={"badge b" + s}>
      <em />
      {s}
    </span>
  );
  const idx = tabs.indexOf(step);
  const isLive = rows.find((x) => x.id === r.id)?.status === "运行中";
  const messageFields =
    r.messageFields ?? Array.from(new Set(r.conditions.map((c) => c.key)));
  const variables: Record<string, string> = {
    业务对象: example,
    页面: p.title,
    规则名称: r.name,
    ...Object.fromEntries(
      fields(k).map((id) => [
        defs[id].label,
        String(sample[id] ?? defs[id].sample) + defs[id].unit,
      ]),
    ),
  };
  const exampleText = r.body.replace(/{([^{}]+)}/g, (token, v) =>
    Object.hasOwn(variables, v) ? variables[v] : token,
  );
  const simulationFields = Array.from(
    new Set([
      ...r.conditions.map((c) => c.key),
      ...messageFields,
      ...fields(k).filter((id) => r.body.includes("{" + defs[id].label + "}")),
    ]),
  );
  const input = useRef<React.ComponentRef<typeof Input.TextArea>>(null);
  function insert(v: string) {
    const el = input.current?.resizableTextArea?.textArea;
    const start = el?.selectionStart ?? r.body.length,
      end = el?.selectionEnd ?? start;
    const body = r.body.slice(0, start) + "{" + v + "}" + r.body.slice(end);
    if (body.length > 600) {
      toast.warning("消息最多 600 字");
      return;
    }
    patch({ body });
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(start + v.length + 2, start + v.length + 2);
    });
  }
  return (
    <>
      {holder}
      {context}
      <div className="notice-studio">
        {!data.installed ? (
          <Alert
            showIcon
            type="warning"
            message="当前数据库缺少通知规则迁移 0125，暂不能保存规则。"
          />
        ) : !data.accounts.length ? (
          <Alert
            type="warning"
            message="没有可监控的数据，请联系管理员检查数据权限。"
          />
        ) : !trialEnabled || !autoEnabled ? (
          <Alert
            showIcon
            type="info"
            message={
              trialEnabled
                ? "自动发送已暂停，仍可试发或保存草稿。"
                : autoEnabled
                  ? "试发已暂停，已上线的规则仍会自动发送。"
                  : "通知发送已暂停，仍可保存草稿或模拟验证。"
            }
          />
        ) : null}
        <div className="nr-panel board">
          <div className="bar">
            <h2>
              <BellOutlined />
              通知规则
            </h2>
            <div className="actions">
              <Button icon={<ReloadOutlined />} onClick={reload}>
                刷新
              </Button>
              <Button disabled={!allowed("notice-deliveries")} icon={<HistoryOutlined />} onClick={() => deliveries()}>
                发送记录
              </Button>
              <Button
                type="primary"
                icon={<PlusOutlined />}
                onClick={() =>
                  edit({
                    ...draft(
                      category || "pmc_purchase_board",
                      randomId(),
                    ),
                    name: "",
                    to: [],
                  })
                }
              >
                新增规则
              </Button>
            </div>
          </div>
          <div className="workspace">
            <div className="tree">
              <div className="treehead">业务数据源</div>
              <button
                className={category ? "" : "chosen"}
                onClick={() => choose("")}
              >
                <AppstoreOutlined />
                全部页面<small>{rows.length}</small>
              </button>
              {groups.map((a) => (
                <div key={a.key}>
                  <div className="branch">
                    {a.icon}
                    {a.title}
                  </div>
                  {a.children.map((c) => (
                    <button
                      key={c.key}
                      className={category === c.key ? "chosen" : ""}
                      onClick={() => choose(c.key)}
                    >
                      {c.title}
                      <small>{rows.filter((x) => x.k === c.key).length}</small>
                    </button>
                  ))}
                </div>
              ))}
            </div>
            <div className="results">
              <div className="filters">
                <div className="pills">
                  {labels.map((s) => (
                    <button
                      className={s === status ? "picked" : ""}
                      key={s}
                      onClick={() => filter(s)}
                    >
                      {s}{" "}
                      <span>
                        {s === "全部"
                          ? pool.length
                          : pool.filter((x) => x.status === s).length}
                      </span>
                    </button>
                  ))}
                </div>
                <Input
                  allowClear
                  prefix={<SearchOutlined />}
                  placeholder="规则名称、页面、通知对象"
                  value={query}
                  onChange={(e) => search(e.target.value)}
                />
              </div>
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      {[
                        "规则名称 / 数据源",
                        "触发条件",
                        "通知对象",
                        "发送策略",
                        "状态",
                        "操作",
                      ].map((x) => (
                        <th key={x}>{x}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {matches.map((x) => (
                      <tr key={x.id}>
                        <td>
                          <button className="ruleName" onClick={() => edit(x)}>
                            {x.name}
                          </button>
                          <div className="sub">
                            {group(x.k).title} / {page(x.k).title}{" "}
                            <span>V{x.version}</span>
                          </div>
                          <div className="sub" title={scopeTitle(x)}>
                            {x.scope && x.scope !== "all"
                              ? scopeTitles[x.scope] +
                                " · " +
                                x.selections.length +
                                " 项"
                              : scopeTitle(x)}
                          </div>
                        </td>
                        <td>
                          {x.conditions.slice(0, 2).map((c, i) => (
                            <div className="expr" key={i}>
                              {i > 0 && (
                                <small>
                                  {x.match === "全部满足" ? "且" : "或"}{" "}
                                </small>
                              )}
                              {data.pages[x.k][c.key].label} {c.op}{" "}
                              {display(c.value)}
                              {sources[x.k][2][c.key].unit}
                            </div>
                          ))}
                          {x.conditions.length > 2 && (
                            <small>另有 {x.conditions.length - 2} 条</small>
                          )}
                        </td>
                        <td>
                          <Tooltip title={x.to.map(nameOf).join("、")}>
                            <span>
                              {x.to.length ? nameOf(x.to[0]) : "未设置"}{" "}
                              {x.to.length > 1 && <Tag>+{x.to.length - 1}</Tag>}
                            </span>
                          </Tooltip>
                        </td>
                        <td>
                          {x.timing}
                          {x.timing === "每日定时" && (
                            <div className="sub">{x.time}</div>
                          )}
                        </td>
                        <td>
                          {statusTag(x.status)}
                          {x.error_code && (
                            <div className="sub">{explain(x.error_code)}</div>
                          )}
                          {x.checked_at && (
                            <div className="sub">
                              检查于{" "}
                              {new Date(x.checked_at).toLocaleTimeString(
                                "zh-CN",
                                { timeZone: "Asia/Taipei" },
                              )}
                            </div>
                          )}
                        </td>
                        <td>
                          <div className="ops">
                            <button onClick={() => edit(x)}>编辑</button>
                            <button disabled={x.status === "运行中" ? !canEdit : !canSend}
                              onClick={() =>
                                action(
                                  x,
                                  x.status === "运行中" ? "暂停" : "上线",
                                )
                              }
                            >
                              {x.status === "运行中"
                                ? "暂停"
                                : x.status === "已暂停"
                                  ? "恢复"
                                  : "上线"}
                            </button>
                            <Dropdown
                              trigger={["click"]}
                              menu={{
                                items: [
                                  {
                                    key: "试发", disabled: !canTrial,
                                    icon: <SendOutlined />,
                                    label: "试发",
                                  },
                                  {
                                    key: "复制",
                                    icon: <CopyOutlined />,
                                    label: "复制规则",
                                  },
                                  {
                                    key: "版本",
                                    icon: <HistoryOutlined />,
                                    label: "版本记录",
                                  },
                                ],
                                onClick: ({ key }) =>
                                  key === "复制"
                                    ? edit({
                                        ...x,
                                        id: randomId(),
                                        name: x.name.slice(0, 75) + "（副本）",
                                        status: "草稿",
                                        version: 0,
                                      })
                                    : key === "版本"
                                      ? revisions(x.id)
                                      : action(x, "试发"),
                              }}
                            >
                              <Button
                                type="text"
                                size="small"
                                aria-label="更多操作"
                                icon={<MoreOutlined />}
                              />
                            </Dropdown>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!matches.length && <Empty description="没有匹配的通知规则" />}
              <div className="count">共 {matches.length} 条规则</div>
            </div>
          </div>
        </div>
      </div>
      <Modal
        className="notice-studio"
        open={history !== null}
        title="版本记录"
        onCancel={() => inspect(null)}
        footer={null}
      >
        {versions
          .filter((x) => x.id === history)
          .map((x) => (
            <div className="revision" key={x.version}>
              <b>
                V{x.version} · {x.name}
              </b>
              {statusTag(x.status)}
              <Button
                size="small"
                onClick={() => {
                  inspect(null);
                  edit({
                    ...x,
                    version: rows.find((a) => a.id === x.id)!.version,
                    status: "草稿",
                  });
                }}
              >
                载入编辑
              </Button>
            </div>
          ))}
      </Modal>
      <Modal
        className="notice-studio"
        open={view === "发送记录"}
        title={
          <div>
            发送记录{" "}
            <Button size="small" onClick={deliveries}>
              刷新
            </Button>
          </div>
        }
        onCancel={close}
        footer={null}
        width={940}
      >
        <div className="scroll">
          {logs.length ? (
            <table>
              <thead>
                <tr>
                  <th>入队时间</th>
                  <th>规则</th>
                  <th>通知对象</th>
                  <th>状态 / 尝试次数</th>
                  <th>回执或原因</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((x) => (
                  <tr key={x.id}>
                    <td>
                      {new Date(x.created_at).toLocaleString("zh-CN", {
                        timeZone: "Asia/Taipei",
                      })}
                    </td>
                    <td>
                      {x.title} {x.version ? "V" + x.version : "试发"}
                    </td>
                    <td>{nameOf(x.target)}</td>
                    <td>
                      {explain(x.status)} / {x.attempts}
                    </td>
                    <td>{x.receipt || x.reason || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty description="暂无发送记录" />
          )}
        </div>
      </Modal>
      <Modal
        className="nr-modal notice-studio"
        width={1100}
        centered
        open={editing}
        maskClosable={false}
        onCancel={close}
        title={
          <div className="heading">
            {view === "新建规则" ? "新增通知规则" : "编辑通知规则"}
            {statusTag(r.status)}
            <small>
              {r.scope && r.scope !== "all"
                ? scopeTitles[r.scope] + " · " + r.selections.length + " 项"
                : scopeTitle(r)}
            </small>
          </div>
        }
        footer={
          <div className="footer">
            <Button disabled={!canTrial} icon={<SendOutlined />} onClick={() => action(r, "试发")}>
              试发
            </Button>
            <Button onClick={close}>取消</Button>
            <Button disabled={!canEdit} onClick={() => action(r, "保存草稿")}>
              {isLive ? "转为草稿" : "保存草稿"}
            </Button>
            <Button disabled={!canSend} type="primary" onClick={() => action(r, "上线")}>
              {isLive ? "更新并上线" : "保存并上线"}
            </Button>
          </div>
        }
      >
        <div className="nr-editor">
          <Tabs
            activeKey={step}
            onChange={go}
            items={tabs.map((key, i) => ({
              key,
              label: key,
              icon: [
                <ThunderboltOutlined />,
                <TeamOutlined />,
                <ClockCircleOutlined />,
                <MessageOutlined />,
                <ExperimentOutlined />,
              ][i],
            }))}
          />
          <div className="columns">
            <div className="stack setup">
              {idx === 0 && (
                <>
                  {" "}
                  <section>
                    <h2>
                      <DatabaseOutlined />
                      规则与数据源
                    </h2>
                    <label htmlFor="notice-name">规则名称（必填）</label>
                    <Input
                      id="notice-name"
                      placeholder="例如：采购逾期提醒"
                      maxLength={40}
                      value={r.name}
                      onChange={(e) => patch({ name: e.target.value })}
                    />
                    <div className="pair">
                      <div>
                        <label>业务菜单</label>
                        <Select
                          aria-label="业务菜单"
                          value={g.key}
                          options={groups.map((a) => ({
                            value: a.key,
                            label: (
                              <>
                                {a.icon} {a.title}
                              </>
                            ),
                          }))}
                          onChange={(v) =>
                            changeSource(
                              groups.find((a) => a.key === v)!.children[0].key,
                            )
                          }
                        />
                      </div>
                      <div>
                        <label>数据源页面</label>
                        <Select
                          aria-label="数据源页面"
                          value={k}
                          options={g.children.map((a) => ({
                            value: a.key,
                            label: a.title,
                          }))}
                          onChange={changeSource}
                        />
                      </div>
                    </div>
                    <label>监控范围</label>
                    <Select
                      aria-label="监控范围"
                      value={r.scope || "all"}
                      options={["all", ...(data.scopes?.[k] ?? [])].map(
                        (value) => ({
                          value,
                          label:
                            value === "all" && typeof r.account === "string"
                              ? "沿用原规则范围"
                              : scopeTitles[value],
                        }),
                      )}
                      onChange={(scope) => patch({ scope, selections: [] })}
                    />
                    {r.scope && r.scope !== "all" && (
                      <ScopeChoices
                        key={r.id + k + r.scope}
                        rule={r}
                        change={(selections) => patch({ selections })}
                      />
                    )}
                    <details style={{ marginTop: 12 }}>
                      <summary
                        style={{
                          cursor: "pointer",
                          color: "#51647d",
                          fontSize: 13,
                        }}
                      >
                        高级设置
                      </summary>
                      <label htmlFor="notice-age">数据有效期</label>
                      <InputNumber
                        min={1}
                        max={10080}
                        precision={0}
                        id="notice-age"
                        placeholder="最长允许多少分钟"
                        suffix="分钟"
                        value={r.maxAge}
                        onChange={(maxAge) => patch({ maxAge })}
                      />
                      <div className="hint">
                        仅检查上线后更新的数据，超过有效期的记录会跳过。
                      </div>
                    </details>
                    <p className="hint">
                      {k === "pmc_purchase_board"
                        ? "仅评估已归店、处于 S2/S3/S4 且已逾期的采购明细。"
                        : k.startsWith("sales_")
                          ? "仅评估洛杉矶今天和昨天的 USD 明细。"
                          : k === "data_center_task_center"
                            ? "按采购计划、采购单和采购入库的每次已结束运行判断。"
                            : k === "warehouse_inventory_alert"
                              ? "按 Listing 当前快照的店铺、商品库存与销量判断。"
                              : "按页面明细判断。"}
                    </p>
                  </section>
                  <section>
                    <h2>
                      <ThunderboltOutlined />
                      触发条件
                      <Segmented
                        size="small"
                        value={r.match}
                        options={["全部满足", "任一满足"]}
                        onChange={(match) => patch({ match })}
                      />
                    </h2>
                    <div className="conditions">
                      {r.conditions.length > 1 && (
                        <div className="connector">
                          <span>{r.match === "全部满足" ? "且" : "或"}</span>
                        </div>
                      )}
                      {r.conditions.map((c, i) => (
                        <div className="row" key={i}>
                          <Select
                            aria-label="条件字段"
                            showSearch
                            optionFilterProp="label"
                            options={fields(k).map((value) => ({
                              value,
                              label: defs[value].label,
                            }))}
                            value={c.key}
                            onChange={(v) => line(i, condition(k, v))}
                          />
                          <Select
                            aria-label="运算符"
                            options={opts(
                              defs[c.key].choices.length
                                ? ["属于", "不属于"]
                                : [
                                    "大于",
                                    "大于等于",
                                    "等于",
                                    "小于",
                                    "小于等于",
                                  ],
                            )}
                            value={c.op}
                            onChange={(op) => line(i, { op })}
                          />
                          {Array.isArray(c.value) ? (
                            <Select
                              id={"notice-condition-" + i}
                              aria-label="条件值"
                              mode="multiple"
                              maxTagCount="responsive"
                              options={opts(defs[c.key].choices)}
                              value={c.value}
                              onChange={(value) => line(i, { value })}
                            />
                          ) : (
                            <InputNumber
                              aria-label="阈值"
                              value={c.value}
                              suffix={defs[c.key].unit}
                              onChange={(v) => line(i, { value: v ?? 0 })}
                            />
                          )}
                          <Button
                            type="text"
                            aria-label="移除条件"
                            icon={<DeleteOutlined />}
                            disabled={r.conditions.length === 1}
                            onClick={() =>
                              patch({
                                conditions: r.conditions.filter(
                                  (_, j) => i !== j,
                                ),
                              })
                            }
                          />
                        </div>
                      ))}
                    </div>
                    <Button
                      className="add"
                      disabled={r.conditions.length >= 12}
                      type="link"
                      icon={<PlusOutlined />}
                      onClick={() =>
                        patch({
                          conditions: [
                            ...r.conditions,
                            condition(
                              k,
                              fields(k).find(
                                (x) => !r.conditions.some((c) => c.key === x),
                              ) ?? fields(k)[0],
                            ),
                          ],
                        })
                      }
                    >
                      添加条件
                    </Button>
                  </section>
                </>
              )}
              {idx === 1 && (
                <section>
                  <h2>
                    通知对象
                    <Button size="small" loading={loading} onClick={directory}>
                      读取飞书目录
                    </Button>
                  </h2>
                  <p className="hint">
                    群和人员可同时多选，合计已选 {r.to.length} /
                    10。群机器人无需读取目录。
                  </p>
                  {recipientPicker(
                    "webhook:",
                    "群聊机器人",
                    "选择一个或多个群机器人",
                  )}
                  {allowed("connector-edit") && r.to.length < 10 && (
                    <AddRobot
                      created={(row) => {
                        onCreated(row);
                        set((prev) =>
                          prev.id !== r.id ||
                          prev.k !== r.k ||
                          prev.to.length >= 10
                            ? prev
                            : {
                                ...prev,
                                groupFields: null, to: [...prev.to, "webhook:" + row.id],
                              },
                        );
                        toast.success("群机器人已保存");
                      }}
                    />
                  )}
                  {recipientPicker("oc_", "飞书群", "读取目录后，可多选群聊")}
                  {recipientPicker(
                    "ou_",
                    "指定人员",
                    "搜索已绑定人员或读取目录，可多选",
                  )}
                  {k === "pmc_purchase_board" && (
                    <div style={{ marginTop: 16 }}>
                      <Switch
                        checked={r.to.includes("owner")}
                        disabled={r.to.length >= 10 && !r.to.includes("owner")}
                        onChange={(checked) =>
                          patch({
                            to: checked
                              ? [...r.to, "owner"]
                              : r.to.filter((id) => id !== "owner"),
                          })
                        }
                      />{" "}
                      同时通知当前记录负责人
                    </div>
                  )}
                </section>
              )}
              {idx === 2 && (
                <section>
                  <h2>发送策略</h2>{" "}
                  <div className="pair">
                    <div>
                      <label>发送方式（台北时间）</label>
                      <Select
                        value={r.timing}
                        options={opts(["立即发送", "每日定时", "每小时汇总"])}
                        onChange={(timing) => patch({ timing })}
                      />
                      {r.timing === "每日定时" && (
                        <Input
                          type="time"
                          value={r.time}
                          onChange={(e) => patch({ time: e.target.value })}
                        />
                      )}
                    </div>
                    <div>
                      <label>同一对象重复提醒间隔</label>
                      <Select
                        value={r.cooldown}
                        options={opts([
                          "30 分钟",
                          "1 小时",
                          "6 小时",
                          "24 小时",
                          "仅首次",
                        ])}
                        onChange={(cooldown) => patch({ cooldown })}
                      />
                    </div>
                  </div>
                  <div className="pair">
                    <div>
                      <label>触发方式</label>
                      <Select
                        value={r.trigger}
                        onChange={(trigger) => patch({ trigger })}
                        options={opts(
                          k === "data_center_task_center"
                            ? ["首次满足时"]
                            : ["首次满足时", "每次满足时", "恢复正常时"],
                        )}
                      />
                    </div>
                    <div>
                      <label>每日发送上限</label>
                      <InputNumber
                        min={1}
                        max={1000}
                        suffix="次"
                        value={r.limit}
                        onChange={(limit) => patch({ limit: limit ?? 1 })}
                      />
                    </div>
                  </div>
                  <div className="channel">
                    <Switch
                      checked={r.quiet}
                      onChange={(quiet) => patch({ quiet })}
                    />{" "}
                    夜间免打扰（22:00 至次日 08:00）
                  </div>
                </section>
              )}
              {idx === 3 && (
                <section>
                  <h2>
                    <EditOutlined />
                    消息内容
                  </h2>
                  <label>消息展示字段</label>
                  <Select
                    aria-label="消息展示字段"
                    mode="multiple"
                    allowClear
                    showSearch
                    optionFilterProp="label"
                    value={messageFields}
                    onChange={(messageFields) => patch({ messageFields })}
                    options={fields(k).map((value) => ({
                      value,
                      label: defs[value].label,
                    }))}
                    placeholder="不展示数据行"
                  />
                  <p className="hint">
                    可选未参与判断的指标，按选择顺序展示。
                    <Button
                      size="small"
                      type="link"
                      onClick={() => patch({ messageFields: null })}
                    >
                      跟随触发条件
                    </Button>
                  </p>
                  <label>消息正文</label>
                  <Input.TextArea
                    ref={input}
                    maxLength={600}
                    rows={3}
                    value={r.body}
                    onChange={(e) => patch({ body: e.target.value })}
                  />
                  <div style={{ marginTop: 12 }}>
                    <label>插入变量</label>
                    <Select
                      aria-label="插入变量"
                      showSearch
                      value={null}
                      placeholder="选择页面指标或业务对象，插入到光标处"
                      options={opts(Object.keys(variables))}
                      onChange={insert}
                    />
                  </div>
                </section>
              )}
              {idx === 4 && (
                <section>
                  <h2>
                    模拟验证
                    <Button size="small" onClick={() => fill({})}>
                      重置示例
                    </Button>
                  </h2>
                  <p className="hint">
                    修改示例值，查看当前规则是否触发。不会发送消息。
                  </p>
                  <div className="np-trv2-grid">
                    {simulationFields.map((f) => (
                      <div className="np-trv2-field" key={f}>
                        <span className="np-trv2-field-title">
                          {defs[f].label}
                        </span>
                        {defs[f].choices.length ? (
                          <Select
                            value={sample[f] ?? defs[f].sample}
                            options={opts(defs[f].choices)}
                            onChange={(v) => fill({ ...sample, [f]: v })}
                          />
                        ) : (
                          <InputNumber
                            value={Number(sample[f] ?? defs[f].sample)}
                            onChange={(v) => fill({ ...sample, [f]: v ?? 0 })}
                            suffix={defs[f].unit}
                          />
                        )}
                      </div>
                    ))}
                  </div>
                  <section className="judge">
                    <h2>
                      <ExperimentOutlined />
                      条件验证
                      <small className={hit ? "yes" : ""}>
                        {hit ? "示例命中" : "示例未命中"}
                      </small>
                    </h2>
                    {r.conditions.map((c, i) => (
                      <div key={i} className="check">
                        {hits[i] ? <CheckCircleFilled /> : <span>×</span>}
                        {defs[c.key].label} {c.op} {display(c.value)}
                        {defs[c.key].unit}
                        <small>
                          当前 {sample[c.key] ?? defs[c.key].sample}
                          {defs[c.key].unit}
                        </small>
                      </div>
                    ))}
                  </section>
                </section>
              )}
              <div className="switches">
                {idx > 0 && (
                  <Button onClick={() => go(tabs[idx - 1])}>上一步</Button>
                )}
                {idx < 4 && (
                  <Button onClick={() => go(tabs[idx + 1])}>
                    下一步 · {tabs[idx + 1]}
                    <RightOutlined />
                  </Button>
                )}
              </div>
            </div>
            <aside className="stack">
              {root && r.to.some(id=>id!=="owner" && !id.startsWith("ou_")) && <section>
                <label>当前群及机器人可公开字段
                  <Select mode="multiple" style={{width:"100%"}} value={r.groupFields ?? []}
                    options={(data.public_fields?.[k] ?? []).map(value=>({value,label:data.pages[k][value].label}))}
                    onChange={groupFields=>patch({groupFields})}/>
                </label>
                <small>变更接收对象后需重新选择。请确认标题和正文不含敏感内容。</small>
              </section>}
              <section className="preview">
                <h2>
                  <EyeOutlined />
                  消息预览<small>试发使用示例值。正式发送按接收人权限过滤，条件无权则不发。群及机器人只显示获准公开的字段。</small>
                </h2>
                <div className="stage">
                  <div className="bot">
                    <i>
                      <BellFilled />
                    </i>
                    业务通知助手<span>机器人</span>
                  </div>
                  <div className="card">
                    <div className="cardTitle">
                      <b>{r.name || "未命名规则"}</b>
                    </div>
                    <div className="cardBody">
                      <strong>{example}</strong>
                      {messageFields.map((f) => (
                        <div className="fact" key={f}>
                          <span>{defs[f].label}</span>
                          <b>
                            {sample[f] ?? defs[f].sample}
                            {defs[f].unit}
                          </b>
                        </div>
                      ))}
                      <p style={{ whiteSpace: "pre-wrap" }}>{exampleText}</p>
                      <Button
                        block
                        onClick={() =>
                          modal.info({
                            title: p.title + " · 示例记录",
                            content: (
                              <>
                                {example}
                                {fields(k).map((f) => (
                                  <div key={f}>
                                    {defs[f].label}：
                                    {sample[f] ?? defs[f].sample}
                                    {defs[f].unit}
                                  </div>
                                ))}
                              </>
                            ),
                            okText: "关闭",
                          })
                        }
                      >
                        查看示例字段
                        <RightOutlined />
                      </Button>
                    </div>
                  </div>
                </div>
                <div className="meta">
                  <div>
                    <TeamOutlined />
                    发送至{" "}
                    <b
                      style={{
                        whiteSpace: "normal",
                        overflowWrap: "anywhere",
                        maxWidth: "75%",
                      }}
                    >
                      {r.to.map(nameOf).join("、") || "未选择"}
                    </b>
                  </div>
                  <div>
                    <ClockCircleOutlined />
                    发送方式{" "}
                    <b>
                      {r.timing}
                      {r.timing === "每日定时" ? " " + r.time : ""}
                    </b>
                  </div>
                </div>
              </section>
            </aside>
          </div>
        </div>
      </Modal>
    </>
  );
}
