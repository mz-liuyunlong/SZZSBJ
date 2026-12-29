import { Alert, Button, Card, Descriptions, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useState } from "react";
import { BackendRequestError } from "@/api/backendApi";
import { bindWoo, loadSettings, saveShop, testShop, type Credentials, type ShopifySettings } from "@/api/shopifyConfigApi";
import type { WooCommerceStore } from "@/api/woocommerceConfigApi";

function date(value?: string | null) {
  return value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Taipei" }) : "尚未执行";
}
export default function ShopifyPanel({ stores }: {stores: WooCommerceStore[]}) {
  const [settings, setSettings] = useState<ShopifySettings>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [editing, setEditing] = useState(false);
  const [target, setTarget] = useState<string | null>(null);
  const shop = settings?.shops[0];
  const selected = stores.find(w => w.id === target);
  const run = useCallback(async (action?: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      if (action) {
        await action();
        setEditing(false);
      }
      const next = await loadSettings();
      setSettings(next);
      setTarget(next.woo_id);
    } catch (e) {
      setError(e instanceof BackendRequestError && e.code ? e.code : "读取或保存失败，请刷新后重试");
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => {
    let active = true;
    void loadSettings().then(next => {
      if (!active) return;
      setSettings(next);
      setTarget(next.woo_id);
    }).catch(() => {
      if (active) setError("读取双平台配置失败，请刷新后重试");
    }).finally(() => {
      if (active) setBusy(false);
    });
    return () => { active = false; };
  }, []);
  const schedule = (key: string) => settings?.schedules[key] ? "定时已开启" : "定时已关闭";
  return (
    <Card title="LYLHZRMDGC · Shopify 与 WooCommerce 配置" extra={<Button loading={busy} onClick={() => void run()}>刷新状态</Button>}>
      <Space direction="vertical" size="middle" style={{width: "100%"}}>
        {error && <Alert type="error" showIcon message={error} />}
        {settings && <>
          <Typography.Text strong>WooCommerce 上架目标</Typography.Text>
          <Space wrap>
            <Select aria-label="WooCommerce 品牌绑定" style={{minWidth: 300}}
              placeholder="选择上方已测试的 WooCommerce 店铺" allowClear
              value={target} disabled={busy} onChange={v => setTarget(v ?? null)}
              options={stores.filter(w => w.last_test_ok || w.id === settings.woo_id)
                .map(w => ({ value: w.id, label: w.store_url + (w.enabled ? " · 已启用" : " · 已停用") }))} />
            <Popconfirm title={selected ? "绑定 " + selected.store_url + "？" : "解除 WooCommerce 品牌绑定？"}
              description="绑定后，已启用的站点将参与 WooCommerce 自动上架。"
              onConfirm={() => run(() => bindWoo(settings.woo_id, target, selected?.store_url ?? null))}>
              <Button disabled={busy || target === settings.woo_id}>保存绑定</Button>
            </Popconfirm>
          </Space>
          <Typography.Text type="secondary">请在上方新增并测试真实 WooCommerce 地址。原域名 lylhzrmdgc.com 已用于 Shopify，不能绑定为 Woo 目标。</Typography.Text>
          <Space wrap>
            <Typography.Text strong>Shopify · Online Store</Typography.Text>
            <Tag color={shop?.enabled ? "green" : "default"}>{shop ? shop.enabled ? "连接已启用" : "连接已停用" : "未配置"}</Tag>
            <Button disabled={busy || shop?.enabled} onClick={() => setEditing(true)}>{shop ? "编辑 Shopify" : "新增 Shopify"}</Button>
            {shop && <>
              <Button disabled={busy || shop.enabled} onClick={() => void run(() => testShop(shop.id))}>测试 Shopify 连接</Button>
              <Popconfirm title={(shop.enabled ? "停用 " : "启用 ") + shop.host + "？"}
                description={shop.enabled ? "将同时关闭 Shopify 同步与上架任务。" : "首次只读同步。正式上架按 Listing 售价 + 2 美元，需单独启用任务。"}
                onConfirm={() => run(() => saveShop(shop, {host: shop.host}, !shop.enabled))}>
                <Button disabled={busy || (!shop.enabled && shop.last_test_code !== "OK")}>{shop.enabled ? "停用 Shopify" : "启用 Shopify"}</Button>
              </Popconfirm>
            </>}
          </Space>
          {shop && <Descriptions size="small" bordered column={{xs:1, sm:1, md:2}}>
            <Descriptions.Item label="API 域名">{shop.host}</Descriptions.Item>
            <Descriptions.Item label="前台域名">{shop.domain ?? "待验证"}</Descriptions.Item>
            <Descriptions.Item label="连接测试">{shop.last_test_code ?? "未测试"} · {date(shop.tested_at)}</Descriptions.Item>
            <Descriptions.Item label="Online Store">{shop.publication ?? "待验证"}</Descriptions.Item>
            <Descriptions.Item label="上次对账">{date(shop.synced_at)} · {settings.count} 件</Descriptions.Item>
            <Descriptions.Item label="Shopify 调度">同步{schedule("shopifyProducts")}，上架{schedule("shopifyAutoPublish")}</Descriptions.Item>
          </Descriptions>}
          <Alert type="info" showIcon message="启用连接后，在任务中心先执行「Shopify 商品同步」，完成对账后再开启「Shopify 自动上架」。"
            description="新商品按唯一美元售价加 2 美元。多价冲突转复核，历史商品保持原价。更换凭据请先停用并重新测试。"/>
          {settings.reviews.length > 0 && <Table size="small" dataSource={settings.reviews} rowKey="item_id" pagination={{ pageSize: 10 }}
            columns={[{title:"待复核 Item ID", dataIndex:"item_id"},{title:"原因", dataIndex:"state"}]} />}
        </>}
      </Space>
      <Modal open={editing} title="Shopify 应用凭据" onCancel={() => setEditing(false)} footer={null} destroyOnHidden>
        <Form<Credentials> layout="vertical" initialValues={{host:shop?.host}} autoComplete="off"
          onFinish={values => void run(() => saveShop(shop, values))}>
          <Form.Item name="host" label="店铺 API 域名" rules={[{required:true,pattern:/^[a-z0-9-]+\.myshopify\.com$/i,message:"请输入完整的 myshopify.com 域名"}]}>
            <Input placeholder="your-store.myshopify.com"/>
          </Form.Item>
          <Form.Item name="client_id" label="客户端 ID" rules={[{required:!shop}]}><Input.Password autoComplete="new-password"/></Form.Item>
          <Form.Item name="client_secret" label="客户端加密密钥" rules={[{required:!shop}]}><Input.Password autoComplete="new-password"/></Form.Item>
          {shop && <p>留空保留原凭据。更换域名须同时填写两项凭据，并验证为同一店铺。</p>}
          {error && <Alert type="error" message={error} />}
          <Button type="primary" htmlType="submit" loading={busy}>保存 Shopify 配置</Button>
        </Form>
      </Modal>
    </Card>
  );
}
