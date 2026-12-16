import { useState } from "react";
import { Alert, Button, Pagination, Segmented, Select, Spin } from "antd";
import { useQuery } from "../api";
import { OverseasChain } from "./OverseasChain";
import { ReportSection } from "./ThemeReportSections";
import { ResearchCards } from "./ResearchCards";
import { Trend, performance, type History } from "./ThemeTrend";
import { featuredTopics } from "./ObservationMenu";
import "./thematic.css";

interface Topic { id: string; name: string }
interface Entry { theme_id: string; parent_id: string | null; name: string }
interface IssuerNews { title:string; published_at:string; excerpt:string }
interface Stock {
  unified_code: string; category?: string; category_id?: string; parent?: string; name?: string;
  earnings?: {
    report_date:string; announcement_date:string; net_profit:string|null; previous_profit:string|null;
    revenue:string|null; previous_revenue:string|null; operating_cashflow:string|null;
  } | null;
  checks?: [string, string];
  role?: "原图标的" | "同业观察" | "成本对照"; peer?: string | null;
  operating_update?: IssuerNews | null;
  capital_update?: IssuerNews | null;
  valuation?: {current:number|null; eps:number|null; median:number|null; samples:number};
  closes:(string|null)[]; base_close?:string|null; price?: string; change_pct?: string; limit_up?: boolean; reason: string; logic?: string;
}
export interface Report {
  investment?: {benchmark:(string|null)[]; expected_day:string|null};
  head: { name: string; source: string; source_date?: string; observed_at?: string; brief: string; chain?: string[]; branch?: string };
  date?: string; history:History; news: {title: string; published_at: string}[]; rows: Stock[]; total: number;
}
const seed = featuredTopics[0];
const pref = "empire.observation.themes.v1";
function saved(): Topic[] {
  try {
    const items = JSON.parse(localStorage.getItem(pref) ?? "null");
    if (Array.isArray(items)) return items.filter(t => t && typeof t.name === "string" && typeof t.id === "string" && (featuredTopics.some(f=>f.id===t.id) || /^\d{1,32}$/.test(t.id)));
  } catch { /* Restore the starter topic on invalid preferences. */ }
  return [seed];
}
const stamp = (s?:string) => s?.replace("T"," ").slice(0,19) || "未提供";
function EquityLines({rows,history}:{rows:Stock[];history:History}) {
  const [length,setLength]=useState(20);
  const groups = new Map<string,Stock[]>();
  for (const row of rows) {
    const key = row.category_id || row.category || "";
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key)!.push(row);
  }
  return <><div className="trend-controls"><Segmented aria-label="历史走势区间" options={[{label:"20 日",value:20},{label:"60 日",value:60}]} value={length} onChange={setLength}/>
    <small>{history.days.slice(-length)[0] ?? "—"} 至 {history.days.at(-1) ?? "—"} · 不复权收盘，缺行情留断点{history.baseline && " · 图谱基准收盘 "+history.baseline}</small></div><div className="to-grid">{[...groups].map(([key,stocks]) => {
    const first = stocks[0];
    return <article key={key}><h4>{first.parent && first.parent+" › "}{first.category || "未分类"}</h4>
      {first.logic && <p>{first.logic}</p>}
      <div className="to-scroll"><table><thead><tr><th>标的 / 代码</th><th>收盘（元）</th><th>日变动</th><th>区间走势</th>{history.baseline && <th>图谱以来</th>}<th>关联要点</th></tr></thead>
        <tbody>{stocks.map((s,i) => <tr key={s.unified_code+"-"+i}><th>{s.name || "名称未归档"}<small>{s.unified_code}</small></th>
          <td>{s.price == null ? "—" : Number(s.price).toFixed(2)}</td><td className={Number(s.change_pct)>0?"to-rise":Number(s.change_pct)<0?"to-fall":""}>
          {s.change_pct==null?"—":(Number(s.change_pct)>0?"+":"")+Number(s.change_pct).toFixed(2)+"%"}{Boolean(s.limit_up) && <small>涨停</small>}</td>
          <td><Trend closes={s.closes || []} days={history.days} length={length}/></td>{history.baseline && <td>{performance(s.base_close,s.price)}</td>}
          <td>{s.reason || "来源未提供"}</td></tr>)}</tbody></table></div></article>;
  })}</div></>;
}
function TopicReport({topic,refresh}:{topic:Topic;refresh:number}) {
  const [page,setPage]=useState(1);
  const [domesticOpen,setDomesticOpen]=useState(false);
  if(topic.id==="ai-overseas") return <><OverseasChain refresh={refresh}/>
    <details className="oc-domestic" onToggle={e=>setDomesticOpen(e.currentTarget.open)}><summary>境内供货关联 · 开盘啦</summary>
      {domesticOpen && <ReportPage refresh={refresh} topic={topic} page={page} setPage={setPage}/>}</details></>;
  return <ReportPage key={page} refresh={refresh} topic={topic} page={page} setPage={setPage}/>;
}
function ReportPage({topic,page,setPage,refresh}:{refresh:number;topic:Topic; page:number; setPage:(n:number)=>void}) {
  const q=useQuery("observation.theme",{theme_id:topic.id,page},null,true,"observation.query",refresh);
  const remaining=useQuery("observation.remainingReturns",{},3600000,topic.id==="el-nino","observation.query",refresh);
  if(q.error) return <Alert type="error" title={q.error}/>;
  if(q.data===undefined) return <Spin/>;
  if(!q.data) return <p>此题材的详情尚未归档。</p>;
  const {head,date,news,rows,total,history}=q.data as Report;
  const equityPanel=<ReportSection id="theme-equities" title={(head.chain?"五条观察主线":"题材分类与相关个股")+" · "+total+" 条关联"}>
      <p className="to-note">同花顺远航版不复权收盘价。日变动按相邻交易日收盘计算，除权除息日可能与行情软件涨跌幅不同。缺行情显示“—”。</p>
      {rows.length ? <EquityLines rows={rows} history={history}/> : <p>暂无已归档的个股关联。</p>}
      {total>50 && <Pagination current={page} pageSize={50} total={total} showSizeChanger={false} onChange={setPage}/>}</ReportSection>;
  const articles=<>{news.map((n,i)=><div key={i} className="to-anchor"><small>新浪财经 · {stamp(n.published_at)}</small><div>{n.title}</div></div>)}
      {!news.length && <small>本地最近 1,000 条新浪财经新闻中，暂无标题含“{head.name}”的记录。</small>}</>;
  if(head.chain) return <ResearchCards report={q.data as Report} refresh={refresh} articles={articles} remaining={remaining}/>;
  return <><header className="to-head"><div><h2>{topic.id==="ai-overseas"?"境内供货关联":head.name}</h2><p>{head.brief || "来源未提供题材简介"}</p>
    <small>{head.source} · 资料日期 {stamp(head.source_date)}　{head.observed_at && "归档观测 "+stamp(head.observed_at)}　行情交易日 {date || "暂无"}</small></div></header>
    <ReportSection id="theme-events" title="事件锚点">{articles}</ReportSection>{equityPanel}</>;
}
export default function ThemeObservation({featured,openFeatured}:{featured?:Topic;openFeatured:(id:string)=>void}) {
  const [pins,setPins]=useState(saved);
  const [topic,setTopic]=useState<Topic|null>(()=>featured ?? null);
  const [refresh,setRefresh]=useState(0),[error,setError]=useState("");
  const directory=useQuery("observation.themeDirectory",{},null,!featured,"observation.query");
  const entries:Entry[]=directory.data?.rows || [];
  const roots=new Map(entries.filter(e=>!e.parent_id).map(e=>[e.theme_id,e.name]));
  const options=[...featuredTopics.map(t=>({value:t.id,label:t.name,topic:t})),...entries.map(e=>{
    const id=e.parent_id || e.theme_id, name=roots.get(id) || e.name;
    return {value:e.theme_id,label:e.parent_id?name+" › "+e.name:name,topic:{id,name}};
  })];
  function selectTopic(next:Topic) {
    if(featuredTopics.some(t=>t.id===next.id)) openFeatured(next.id);
    else setTopic(next);
  }
  function toggle() {
    if(!topic) return;
    const next=pins.some(t=>t.id===topic.id)?pins.filter(t=>t.id!==topic.id):[...pins,topic];
    try { localStorage.setItem(pref,JSON.stringify(next)); setPins(next); setError(""); }
    catch { setError("本机自选保存失败，请重试。"); }
  }
  return <main className="theme-observe"><div className="to-bar">{featured?<span className="to-path">市场观察　/　题材观察</span>:<h2>题材观察</h2>}
    {featured && <Button onClick={toggle}>{pins.some(t=>t.id===featured.id)?"移出自选":"加入自选"}</Button>}
    {!featured && <Select aria-label="搜索全部题材" showSearch={{optionFilterProp:"label"}} value={null} placeholder="搜索全部题材或子题材" options={options}
      onSelect={(_,option)=>selectTopic(option.topic)} loading={!directory.data && !directory.error}/>}
    <Button onClick={()=>{directory.refresh();setRefresh(x=>x+1);}}>刷新</Button></div>
    {!featured && <nav aria-label="自选专题"><strong>自选专题</strong>{pins.map(t=><Button key={t.id} type={topic?.id===t.id?"primary":"default"} onClick={()=>selectTopic(t)}>{t.name}</Button>)}
      {topic && <Button type="link" onClick={toggle}>{pins.some(t=>t.id===topic.id)?"移出自选":"加入自选"}</Button>}</nav>}
    {(error || directory.error) && <Alert type="error" title={error || directory.error}/>}
    {topic ? <TopicReport key={topic.id} topic={topic} refresh={refresh}/> : <p>选择自选专题或搜索全部题材。移出自选的题材仍可搜索，厄尔尼诺和海外链也可从左侧子菜单打开。</p>}</main>;
}
