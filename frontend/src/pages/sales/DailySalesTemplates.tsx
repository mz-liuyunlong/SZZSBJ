import { Button, Input, Modal, Popconfirm, Select, Space } from "antd";
import { useState } from "react";
import type { Template } from "./dailySalesColumnPreferences";

interface Props {
  keys: string[];
  templates: Template[];
  select: (keys: string[]) => void;
  onChange: (templates: Template[]) => boolean;
}

export function DailySalesTemplates({ keys, templates, select, onChange }: Props) {
  const [name, setName] = useState<string>();
  const trimmed = name?.trim();
  const duplicate = templates.some((item) => item.name === trimmed);
  const [chosen, setChosen] = useState<string>();
  const matching = templates.filter((item) => item.keys.length === keys.length
    && item.keys.every((key, index) => keys[index] === key));
  const selected = matching.find((item) => item.name === chosen) ?? matching[0];
  const save = () => {
    if (trimmed && !duplicate && onChange([...templates, { name: trimmed, keys }])) {
      setChosen(trimmed);
      setName(undefined);
    }
  };
  return (
    <>
      <Select
        aria-label="选择模板"
        placeholder="选择模板"
        notFoundContent="暂无模板，请先保存"
        value={selected?.name}
        options={templates.map((item) => ({ value: item.name, label: item.name }))}
        onChange={(value) => {
          const item = templates.find((t) => t.name === value);
          if (item) {
            setChosen(item.name);
            select(item.keys);
          }
        }}
      />
      <Space>
        {selected && (
          <Popconfirm title={`删除模板「${selected.name}」？`}
            onConfirm={() => onChange(templates.filter((item) => item !== selected))}>
            <Button danger>删除模板</Button>
          </Popconfirm>
        )}
        <Button onClick={() => setName("")}>保存为新模板</Button>
      </Space>
      <Modal title="保存为新模板" open={name !== undefined} onCancel={() => setName(undefined)}
        okText="保存模板" okButtonProps={{ disabled: !trimmed || duplicate }} onOk={save}>
        <p>模板仅保存在当前浏览器。要在刷新后沿用这些列，请点击「保存并应用」。</p>
        <Input aria-label="模板名称" placeholder="模板名称" value={name ?? ""} maxLength={40}
          onChange={(event) => setName(event.target.value)} onPressEnter={save} />
        {duplicate && <div role="alert">模板名称已存在</div>}
      </Modal>
    </>
  );
}
