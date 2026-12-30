/**
 * 日记账 ·「手工录入」：现金账户的收支，或者银行 / 平台流水里没有的那笔（比如另外扣的手续费）。
 * 录进去的流水和导入的一样走分类、初审终审；录错后可授权剔除。手工账户的余额从第一笔往下累计，期初就录一笔「期初余额」。
 */
import { journalRequestId } from "./journalRequestId";
import { Button, DatePicker, Form, Input, InputNumber, Modal, Radio, Select, Typography, message } from "antd";
import dayjs, { type Dayjs } from "dayjs";
import { useEffect, useMemo, useState } from "react";
import { cashErrorText, type EditableManualLine, useLiveJournal } from "@/pages/finance/cash-flow/journalApi";
import { manualErrorText, useCreateManualLine, useEditManualLine } from "@/pages/finance/cash-flow/accountsApi";
import { accountLabel, DEFAULT_MANUAL_CURRENCY, defaultAccountKey, MANUAL_CURRENCIES, manualAccounts, manualCategoryOptions, type ManualCurrency } from "@/pages/finance/cash-flow/manualEntryOptions";
import { currencyName, currencyText } from "@/pages/finance/currencyName";
import type { CashSnapshot } from "@/pages/finance/localFinData";

const FEE_CATEGORY = "F01";

type EntryType = "normal" | "fee";
interface FormValues {
  reason?: string; type: EntryType; account_key?: string; business_date: Dayjs; direction: "in" | "out"; currency: ManualCurrency; amount: number | string;
  description: string; counterparty_name?: string; memo?: string; category_code?: string;
}

export function ManualEntryButton({ data, live }: { data: CashSnapshot; live: boolean }) {
  const [open, setOpen] = useState(false);
  if (!live) return null;
  return (
    <>
      <Button onClick={() => setOpen(true)}>手工录入</Button>
      {open && <ManualEntryModal data={data} onClose={() => setOpen(false)} />}
    </>
  );
}

export function ManualEntryModal({ data, onClose, line, can }: {
  data: CashSnapshot; onClose: () => void; line?: EditableManualLine; can?: (action: string) => boolean;
}) {
  const update = useEditManualLine();
  const [modal, confirmHolder] = Modal.useModal();
  const textLocked = Boolean(line && !can?.("edit-text"));
  const category = line?.cat_src === "人工" ? line.cat : undefined;
  const [form] = Form.useForm<FormValues>();
  const [messageApi, holder] = message.useMessage();
  const [requestKey, setRequestKey] = useState(() => journalRequestId());
  const accounts = useLiveJournal(true);
  const create = useCreateManualLine();
  const type = Form.useWatch("type", form) ?? "normal";
  const currency = Form.useWatch("currency", form) ?? DEFAULT_MANUAL_CURRENCY;
  const accountKey = Form.useWatch("account_key", form);
  const active = useMemo(() => manualAccounts((accounts.data?.accounts ?? []).filter((row) => row.is_active), currency), [accounts.data, currency]);
  /* 账户读到后默认选现金；财务已经选过就不动。 */
  useEffect(() => {
    if (!line && !form.getFieldValue("account_key")) form.setFieldsValue({ account_key: defaultAccountKey(active) });
  }, [active, form, line]);
  const clearField = (name: "account_key" | "amount") => ({
    name, value: undefined, touched: false,
    ...(form.getFieldError(name).length ? { errors: [] } : {}),
  });
  /* 编辑时换币种必须重选账户、重填金额；新增仍沿用原默认账户。 */
  const pickCurrency = (next: ManualCurrency) => {
    if (line) {
      form.setFields([clearField("account_key"), clearField("amount")]);
      return;
    }
    form.setFieldsValue({ account_key: defaultAccountKey(manualAccounts(accounts.data?.accounts.filter((row) => row.is_active) ?? [], next)) });
  };
  const pickAccount = (next: string) => {
    // 人民币列表包含 CNY 和 CNH，切换账户也可能跨币种。
    const previous = active.find((row) => row.account_key === accountKey);
    if (line && previous?.currency_code !== active.find((row) => row.account_key === next)?.currency_code) {
      form.setFields([clearField("amount")]);
    }
  };
  const catOptions = useMemo(() => manualCategoryOptions(data.cats), [data.cats]);

  const pickType = (next: EntryType) => {
    if (next === "fee") form.setFieldsValue({ direction: "out", category_code: FEE_CATEGORY, description: form.getFieldValue("description") || "手续费" });
  };

  const submit = async (keepOpen: boolean) => {
    // 校验未通过时由表单显示字段提示，不发请求。
    const values = await form.validateFields().catch(() => undefined);
    if (!values) return;
    try {
      const body = {
        account_key: values.account_key as string,
        business_date: values.business_date.format("YYYY-MM-DD"),
        direction: values.direction,
        amount: String(values.amount),
        description: values.description.trim(),
        counterparty_name: values.counterparty_name?.trim() ?? "",
        memo: values.memo?.trim() ?? "",
        category_code: values.category_code || null,
        idempotency_key: requestKey,
      };
      if (line) {
        const target = active.find((row) => row.account_key === body.account_key);
        if (!target) {
          form.setFields([{ name: "account_key", errors: ["请重新选择当前币种下的可用账户"] }]);
          return;
        }
        const describeAccount = (key: string) => {
          const row = accounts.data?.accounts.find((item) => item.account_key === key);
          return row ? accountLabel(currencyText(row.display_name), row.currency_code, row.account_no_last4) + " (" + key + ")" : key;
        };
        const amount = line.originalAmount.replace(/^-/, "");
        const money = (text: string) => {
          const [integer, cents = ""] = text.split(".");
          return integer + "." + cents.padEnd(2, "0").slice(0, 2);
        };
        const changes = [
          ["账户", describeAccount(line.acct), describeAccount(body.account_key)],
          ["币种", line.cur, target.currency_code],
          ["日期", line.date, body.business_date],
          ["方向", line.amt > 0 ? "收入" : "支出", body.direction === "in" ? "收入" : "支出"],
          line.cur === target.currency_code ? ["金额", money(amount), money(body.amount)]
            : ["金额", line.cur + " " + money(amount), target.currency_code + " " + money(body.amount)],
          ["摘要", line.sum, body.description], ["对方", line.party, body.counterparty_name],
          ["备注", line.memo, body.memo], ["类别", category, body.category_code],
        ].filter(([name, before, after]) =>
          (name === "金额" && line.acct !== body.account_key) || (before || "") !== (after || ""));
        if (!changes.length) { void messageApi.info("没有修改内容"); return; }
        const confirmed = await modal.confirm({
          title: "确认修改手工流水", okText: "确认修改", cancelText: "返回核对",
          content: changes.map(([name, before, after]) => <div key={name}>{name}：{before || "—"} → {after || "—"}</div>),
        });
        if (!confirmed) return;
        await update.mutateAsync({ ...body, currency_code: target.currency_code, uid: line.uid, expected_version: line.version, reason: values.reason?.trim() ?? "" });
        onClose();
        return;
      }
      await create.mutateAsync(body);
      setRequestKey(journalRequestId());
      if (keepOpen) {
        void messageApi.success("已录入，可以接着录下一笔");
        form.setFieldsValue({ amount: undefined, description: type === "fee" ? "手续费" : "", counterparty_name: "", memo: "" });
      } else {
        void messageApi.success("已录入，在日记账里等初审");
        onClose();
      }
    } catch (error) {
      void messageApi.error(line ? cashErrorText(error) : manualErrorText(error));
    }
  };

  return (
    <Modal open title={line ? "编辑手工流水" : "手工录入流水"} width={560} onCancel={onClose} destroyOnHidden
      footer={[
        <Button key="cancel" onClick={onClose}>取消</Button>,
        !line && <Button key="more" loading={create.isPending} onClick={() => void submit(true)}>保存并录下一笔</Button>,
        <Button key="ok" type="primary" loading={create.isPending || update.isPending} onClick={() => void submit(false)}>{line ? "保存修改" : "保存"}</Button>,
      ]}>
      {holder}{confirmHolder}
      <Typography.Paragraph type="secondary">
        {line ? "更换币种后，请重新选择账户并填写金额。系统不会自动换算。修改后保留原流水号和修改记录。" : "用于现金账户，或者银行 / 平台流水里没有的那笔（比如另外扣的手续费）。现金只记人民币。录完和导入的流水一样走初审、终审；录错后请保留流水号和凭据，由有剔除权限的人员在流水详情中剔除。"}
      </Typography.Paragraph>
      <Form<FormValues> form={form} layout="vertical" requiredMark="optional"
        initialValues={line ? {
          account_key: line.acct, currency: line.cur === "USD" ? "USD" : "CNY", business_date: dayjs(line.date),
          amount: line.originalAmount.replace(/^-/, ""), direction: line.amt > 0 ? "in" : "out",
          description: line.sum, memo: line.memo, counterparty_name: line.party, category_code: category,
        } : { type: "normal", direction: "out", business_date: dayjs(), currency: DEFAULT_MANUAL_CURRENCY }}>
        <Form.Item hidden={Boolean(line)} name="type" label="类型">
          <Radio.Group optionType="button" onChange={(event) => pickType(event.target.value as EntryType)}
            options={[{ value: "normal", label: "普通收支" }, { value: "fee", label: "手续费（流水里没有）" }]} />
        </Form.Item>
        <Form.Item name="currency" label="币种">
          <Radio.Group options={MANUAL_CURRENCIES} onChange={(event) => pickCurrency(event.target.value as ManualCurrency)} />
        </Form.Item>
        <Form.Item name="account_key" label="账户" rules={[{ required: true, message: "选一个账户" }]}>
          <Select onChange={pickAccount} showSearch optionFilterProp="label" placeholder={accounts.isPending ? "读取中" : "选账户"} loading={accounts.isPending}
            options={active.map((row) => ({ value: row.account_key, label: accountLabel(currencyText(row.display_name), currencyName(row.currency_code), row.account_no_last4) }))} />
        </Form.Item>
        <Form.Item name="business_date" label="日期" rules={[{ required: true, message: "选日期" }]}>
          <DatePicker style={{ width: "100%" }} disabledDate={(day) => day.isAfter(dayjs(), "day")} />
        </Form.Item>
        <Form.Item name="direction" label="收入 / 支出">
          <Radio.Group options={[{ value: "in", label: "收入" }, { value: "out", label: "支出" }]} />
        </Form.Item>
        <Form.Item name="amount" label={`金额（${currencyName(currency)}）`} rules={[{ required: true, message: "填金额" }]}>
          <InputNumber<string> disabled={Boolean(line && !accountKey)} stringMode min="0.01" precision={2} style={{ width: "100%" }} placeholder="正数，方向看上面" />
        </Form.Item>
        <Form.Item name="description" label="摘要" rules={[{ required: true, whitespace: true, message: "写摘要" }]}>
          <Input disabled={textLocked} maxLength={500} placeholder="例如：期初余额、买办公用品、中行年费" />
        </Form.Item>
        <Form.Item name="counterparty_name" label="对方">
          <Input maxLength={200} placeholder="收款人 / 付款人，可不填" />
        </Form.Item>
        <Form.Item name="category_code" label="类别">
          <Select disabled={Boolean(line && !can?.("edit-category"))} allowClear showSearch optionFilterProp="label" placeholder="不选就按规则自动分类" options={catOptions} />
        </Form.Item>
        <Form.Item name="memo" label="备注">
          <Input.TextArea disabled={textLocked} rows={2} maxLength={500} />
        </Form.Item>
        {line && <Form.Item name="reason" label="修改原因" rules={[{ required: true, whitespace: true, message: "请填写修改原因" }]}>
          <Input maxLength={500} placeholder="填写修改原因" />
        </Form.Item>}
      </Form>
    </Modal>
  );
}
