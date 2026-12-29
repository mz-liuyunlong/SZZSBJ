import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Col, Empty, Flex, message, Modal, Row, Select, Space, Tag, Tooltip, Typography } from "antd";
import { DownloadOutlined, ReloadOutlined } from "@ant-design/icons";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { BackendRequestError, backendDownload, backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import PageShell from "@/components/page/PageShell";
import "./SettlementBills.css";

const base = "/api/finance/settlement-bills";
type Bill = {
  key:string; store:string; name:string; currency:string|null; day:string; start:string|null; end:string|null;
  official:string|null; lingxing:string|null; difference:string|null; complete:boolean; duplicate:boolean;
  official_count?:number|null; official_types?:Record<string,string>; official_net_gap?:string|null;
  count:number; fees:Record<string,string>; accounts:Record<string,string>; available:boolean;
};
const states={
  enabled:"已启用", disabled:"未启用", missing:"未配置", invalid:"排期异常", overdue:"计划已逾期",
};
type Plan={state:keyof typeof states; frequency:string|null; next_at:string|null};
type Schedules={environment:"staging"|"production"|"local";lingxing:Plan;walmart:Plan};
type Board = {items:Bill[]; can_download:boolean; schedules?:Schedules|null; has_scope?:boolean};
const clock=new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Taipei",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
function ScheduleNotice({schedules}:{schedules:Schedules}){
  const environment={production:"生产环境",staging:"测试环境",local:"本地环境"}[schedules.environment];
  return <Alert type="info" showIcon message={
    <Flex vertical gap={6}>
      <Flex wrap gap={12} align="center">
        <strong>{environment}同步计划（北京时间）</strong>
        <Typography.Text type="secondary">刷新会重新读取计划和账单，不会触发同步。原件归档后可下载。</Typography.Text>
      </Flex>
      {([["领星",schedules.lingxing],["沃尔玛",schedules.walmart]] as const).map(([name,plan])=>
        <Flex wrap gap={12} align="center" key={name}>
          <strong style={{minWidth:48}}>{name}</strong>
          <Tag color={plan.state==="enabled"?"green":["invalid","overdue"].includes(plan.state)?"orange":"default"}>{states[plan.state]}</Tag>
          {plan.frequency&&<span>{plan.frequency}</span>}
          {plan.next_at&&<span>{plan.state==="overdue"?"按频率推算":"下次计划"} {clock.format(new Date(plan.next_at))}</span>}
        </Flex>)}
    </Flex>
  }/>;
}
const filters = ["全部账单","有差异","一致","待核对","缺原件"];
const format = new Intl.NumberFormat("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
function money(value:string|null, sign=false){
  if(value===null) return "—";
  return (sign && Number(value)>0?"+":"")+format.format(Number(value));
}
function lineWarning(row:Bill){
  if(row.duplicate || row.official===null) return null;
  if(row.lingxing===null) return "领星明细未同步";
  if(!row.complete || row.official_count==null) return null;
  // 保证金可能只在官方账单出现。分类数并非逐行计数，笔数异常仅提示复核。
  const reserves=["Reserve","Release Reserve"].filter(k=>Object.hasOwn(row.accounts,k) && !Object.hasOwn(row.fees,k));
  return row.official_count>row.count+reserves.length ? "领星明细可能不完整" : null;
}
function status(row:Bill){
  if(lineWarning(row)) return 3;
  return row.difference===null ? 3 : Number(row.difference)===0 ? 2 : 1;
}
function sum(rows:Bill[],field:"official"|"lingxing"|"difference"){
  const amounts=rows.map(row=>row[field]).filter((v):v is string=>v!==null);
  if(!amounts.length) return "—";
  const total=amounts.reduce((acc,v)=>{
    const [whole,fraction=""]=v.split(".");
    return acc+BigInt(whole+fraction.padEnd(4,"0"));
  },0n);
  return format.format(Number(total)/10000);
}
const names:Record<string,string>={"Release Reserve":"保证金释放","Reserve":"保证金扣留","Adjustment":"调整","Sale":"销售","Refund":"退款","Commission":"佣金","Service Fee":"服务费","Product Price":"商品金额"};
function comparison(row:Bill){
  if(row.duplicate) return "日期重复";
  if(lineWarning(row)) return "待核对";
  if(row.difference===null) return row.official===null?"缺沃尔玛金额":"缺领星金额";
  const delta=Number(row.difference);
  return delta===0?"金额一致":delta>0?"沃尔玛更高":"领星更高";
}

// 仅核对官方保证金类型。其他费用可能已计入领星，不能按金额巧合归因。
function differenceReason(row:Bill){
  if(row.duplicate || row.difference===null || status(row)!==1) return null;
  if(Number(row.official_net_gap??0)!==0) return "原因待核实";
  if(!row.complete) return "明细未齐，待核实";
  const units=(amount:string)=>{
    const [whole,fraction=""]=amount.split(".");
    return BigInt(whole+fraction.padEnd(4,"0"));
  };
  const release=row.accounts["Release Reserve"]??"0";
  const held=row.accounts.Reserve??"0";
  const amounts=[release,held,row.difference];
  if(!amounts.every(v=>/^-?\d+(?:\.\d{1,4})?$/.test(v))) return "原因待核实";
  const credit=units(release), debit=units(held);
  if(credit<0n || debit>0n || credit+debit!==units(row.difference)
    || Object.hasOwn(row.fees,"Reserve") || Object.hasOwn(row.fees,"Release Reserve")) return "原因待核实";
  if(credit && debit) return "保证金净变动 "+money(row.difference,true);
  return credit?"保证金释放 "+money(release,true):"保证金扣留 "+money(held,true);
}

function Detail({item}:{item:Bill}){
  const fields=(obj:Record<string,string>)=>Object.entries(obj).map(([name,amount])=>
    <Flex key={name} justify="space-between" gap={12}><span>{names[name]??name}</span><b>{money(amount)}</b></Flex>);
  return <Row gutter={[36,16]} className="sb-detail">
    <Col span={24}>
      <strong>同店同账单日 · {item.name} · {item.day} · {item.currency}</strong>
      {item.difference===null
        ? <div>{comparison(item)}，本期不计算差额。</div>
        : <div>沃尔玛结算单应付（Total Payable） <b>{money(item.official)}</b>
            {" − "}领星账单 {item.count.toLocaleString("zh-CN")} 条有效明细合计 <b>{money(item.lingxing)}</b>
            {" = "}<b className={status(item)===1?"sb-warn":""}>{money(item.difference,true)}</b>
          </div>}
    </Col>
    {lineWarning(item)&&<Col span={24}>
      <Alert type="warning" showIcon message={lineWarning(item)}
        description={`沃尔玛 ${item.official_count??"未知"} 条，领星 ${item.count} 条。请核对交易日期是否覆盖整个账期。笔数可能受保证金或分类口径影响，本期不计入可比差额。`}/>
    </Col>}
    {Number(item.official_net_gap??0)!==0&&<Col span={24}>
      <Alert type="warning" showIcon message={"沃尔玛应付 − 沃尔玛交易明细合计 = "+money(item.official_net_gap??null,true)+" "+item.currency+"，待核实。此项不属于领星对账差额。"}/>
    </Col>}
    <Col xs={24} md={8}><h4>沃尔玛交易明细{item.official_count!=null?" · "+item.official_count.toLocaleString("zh-CN")+" 条":""}</h4>
      {item.official_types&&Object.keys(item.official_types).length?fields(item.official_types):"暂无交易分类"}
    </Col>
    <Col xs={24} md={8}><h4>领星有效明细 · 按费用类型汇总</h4>
      {Object.keys(item.fees).length?fields(item.fees):"暂无费用分类"}</Col>
    <Col xs={24} md={8}><h4>其中 · 沃尔玛账户级交易</h4>
      {!item.complete?"沃尔玛明细尚未齐全，暂不能确认差异原因。":Object.keys(item.accounts).length?fields(item.accounts):"本期没有账户级交易"}
      {item.complete && differenceReason(item) &&
        <Alert type="info" showIcon message={differenceReason(item)} />}
    </Col>
  </Row>;
}

export default function SettlementBills({page}:{page:NavigationPage}){
  const [toast,holder]=message.useMessage();
  const [month,setMonth]=useState<string>();
  const [stores,setStores]=useState<string[]>([]);
  const [filter,setFilter]=useState(0);
  const [keys,setKeys]=useState<React.Key[]>([]);
  const [busy,setBusy]=useState(false);
  const [parts,setParts]=useState<Bill[][]>([]);
  const query=useQuery({queryKey:["finance","settlement-bills"],queryFn:async()=> (await backendRequest<Board>(base)).data});
  const all=query.data?.items??[];
  const months=[...new Set(all.map(row=>row.day.slice(0,7)))].sort().reverse();
  const current=month??months[0];
  const options=Array.from(new Map(all.map(row=>[row.store,row.name])),([value,label])=>({value,label}));
  const rows=all.filter(r=>(current==="all"||r.day.startsWith(current))&&(!stores.length||stores.includes(r.store)));
  const counts=filters.map((_,i)=>rows.filter(r=>i===0||(i===4?!r.available:status(r)===i)).length);
  const visible=rows.filter(r=>filter===0||(filter===4?!r.available:status(r)===filter));
  const ready=visible.filter(r=>r.available);
  const picked=ready.filter(r=>keys.includes(r.key));
  const can=query.data?.can_download;
  const download=async (batch:Bill[],part?:number)=>{
    if(batch.length>100){
      setParts(Array.from({length:Math.ceil(batch.length/100)},(_,i)=>batch.slice(i*100,i*100+100)));
      return;
    }
    setBusy(true);
    try{
      await backendDownload(base+"/download",part?"Walmart-Settlement-"+part+".zip":"Walmart-Settlement.zip",{method:"POST",body:JSON.stringify({items:batch.map(({store,day})=>({store,day}))})});
      void toast.success("已打包 "+batch.length+" 期官方原件");
    }catch{void toast.error("下载失败，请检查文件状态和权限。文件过大时请分批下载。");}
    finally{setBusy(false);}
  };
  const columns:ProColumns<Bill>[]=[
    {title:"店铺",dataIndex:"name",width:184,ellipsis:true},
    {title:"账单日",dataIndex:"day",width:112,sorter:(a,b)=>a.day.localeCompare(b.day)},
    {title:"账期",width:148,render:(_,r)=>r.start&&r.end?r.start.slice(5)+" 至 "+r.end.slice(5):"—"},
    {title:"币种",dataIndex:"currency",width:66},
    {title:"沃尔玛结算单应付",align:"right",width:144,render:(_,r)=><b>{money(r.official)}</b>},
    {title:"领星有效明细合计",align:"right",width:144,render:(_,r)=>money(r.lingxing)},
    {title:"差额（沃尔玛 − 领星）",align:"right",width:172,render:(_,r)=><span className={status(r)===1?"sb-warn":""}>{money(r.difference,true)}</span>},
    {title:"金额对比 / 差异原因",width:198,render:(_,r)=>{
      const reason=differenceReason(r);
      return <Flex vertical align="start" gap={3}>
        <Tag color={lineWarning(r)?"orange":["","orange","green","default"][status(r)]}>{comparison(r)}</Tag>
        {Number(r.official_net_gap??0)!==0&&<span className="sb-warn">官方明细待核实</span>}
        {lineWarning(r)&&<span className="sb-warn">{lineWarning(r)}</span>}
        {reason&&<span className="sb-warn">{reason}</span>}
      </Flex>;
    }},
    {title:"官方原件",width:108,fixed:"right",render:(_,r)=>r.available?<Button type="link" size="small" disabled={!can||busy} onClick={()=>void download([r])}>下载</Button>:<Typography.Text type="secondary">{r.official_count!=null?"仅有明细":"未归档"}</Typography.Text>},
  ];

  return <PageShell page={page} headerActions={<Button type="link" href="/help/settlement-bills.html" target="_blank" rel="noopener noreferrer">? 帮助</Button>}>
    {holder}
    <Modal open={parts.length>0} title="分批下载官方原件" onCancel={()=>setParts([])} footer={null}>
      <p>共 {parts.flat().length} 期。请分别下载各批，每个压缩包按店铺和账单日整理。</p>
      <Flex vertical gap={8}>
        {parts.map((part,i)=><Button key={i} disabled={busy||!can} icon={<DownloadOutlined/>} onClick={()=>void download(part,i+1)}>
          第 {i+1} 批 · {part.length} 期（{part[0].day} 至 {part[part.length-1].day}）
        </Button>)}
      </Flex>
    </Modal>
    <div className="sb-page">
      <Flex gap={12} wrap align="center" justify="space-between">
        <Space wrap>
          <Select aria-label="账单月份" style={{width:146}} placeholder="账单月份" value={current} onChange={v=>{setMonth(v);setKeys([]);}}
            options={[{value:"all",label:"全部月份"},...months.map(value=>({value,label:value.replace("-"," 年 ")+" 月"}))]}/>
          <Select aria-label="店铺" style={{width:270}} mode="multiple" maxTagCount="responsive" optionFilterProp="label" allowClear
            placeholder="全部授权店铺" value={stores} options={options} onChange={v=>{setStores(v);setKeys([]);}}/>
          <Button icon={<ReloadOutlined/>} loading={query.isFetching} onClick={()=>{setKeys([]);void query.refetch();}}>刷新</Button>
        </Space>
        <Tooltip title={!can?"下载需具备原件下载及敏感字段权限":!ready.length?"当前范围尚无已归档的官方原件":"仅打包已归档的官方文件"}>
          <Button type="primary" loading={busy} disabled={!can||!ready.length} icon={<DownloadOutlined/>}
            onClick={()=>void download(picked.length?picked:ready)}>{picked.length?"下载已选":"批量下载原件"} ({picked.length||ready.length})</Button>
        </Tooltip>
      </Flex>
      {query.data?.schedules&&<ScheduleNotice schedules={query.data.schedules}/>}
      {query.isError?<Alert type="error" showIcon message={
        query.error instanceof BackendRequestError && query.error.status===403
          ?"没有结算账单查看权限，请联系管理员":"账单读取失败，请刷新重试。若仍失败，请联系管理员检查账单接口。"
      }/>:<>
      {[...new Set(rows.map(r=>r.currency))].map(currency=>{
        const group=rows.filter(r=>r.currency===currency);
        return <Card key={currency??"unknown"} size="small"><Row gutter={[16,12]}>
          {["沃尔玛结算单应付","领星有效明细合计","可比差额（沃尔玛 − 领星）","有差异 / 可比账单"].map((title,i)=>
            <Col xs={12} lg={6} key={title}><div className="sb-metric"><span>{title} {i<3?currency:""}</span>
              <strong className={i===2?"sb-warn":""}>{i===3?group.filter(r=>status(r)===1).length+" / "+group.filter(r=>status(r)!==3).length:sum(i===2?group.filter(r=>status(r)!==3):group,(["official","lingxing","difference"] as const)[i])}</strong>
            </div></Col>)}
        </Row></Card>;
      })}
      <Card size="small" className="sb-table">
        <Flex wrap gap={8} align="center" justify="space-between">
          <Space wrap size={2}>{filters.map((label,i)=><Button key={label} type={filter===i?"primary":"text"} size="small" onClick={()=>{setFilter(i);setKeys([]);}}>{label} {counts[i]}</Button>)}</Space>
          <Typography.Text type="secondary">同店同账单日、同币种比较，展开可看计算过程。待核对账单不计入可比差额。</Typography.Text>
        </Flex>
        <ProTable<Bill> rowKey="key" columns={columns} dataSource={visible} search={false} options={false} toolBarRender={false}
          loading={query.isPending} size="small" scroll={{x:1380}} cardBordered={false} cardProps={false}
          locale={{emptyText:<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={query.data?.has_scope===false?"当前账号没有获授权的账单店铺，请联系管理员":all.length?"当前筛选范围没有账单":"授权范围内暂无账单"}/>}}
          expandable={{expandedRowRender:item=><Detail item={item}/>}}
          rowSelection={can?{selectedRowKeys:keys,onChange:setKeys,preserveSelectedRowKeys:true,getCheckboxProps:r=>({disabled:!r.available})}:false}
          tableAlertRender={false} pagination={{defaultPageSize:20,showSizeChanger:true,showTotal:n=>"共 "+n+" 期"}}/>
        <Typography.Text type="secondary">当前 {visible.length} 期，可下载原件 {ready.length} 期。缺少原件 {visible.length-ready.length} 期，不参与打包。展开可查看官方交易和领星费用分类。</Typography.Text>
      </Card></>}
    </div>
  </PageShell>;
}
