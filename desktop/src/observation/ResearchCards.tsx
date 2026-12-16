import { useState, type ReactNode } from "react";
import { Alert, Button, Drawer, Spin } from "antd";
import { useQuery } from "../api";
import { ClimateMonitor, type ClimateResult } from "./ClimateMonitor";
import { EpisodeComparison, type Catalog } from "./EpisodeComparison";
import { ClimateAnchors } from "./ThemeReportSections";
import type { Report } from "./ThemeObservation";
import { AnalogStudy } from "./AnalogStudy";
import { InvestmentView } from "./InvestmentView";
import { EpisodeReturns } from "./EpisodeReturns";
import { CycleCandles } from "./CycleCandles";
import { percent } from "./CandlePlot";
import "./research-cards.css";
import "./stock-cycles.css";

type Stock=Report["rows"][number];
const sections=["投资机会","个股日 K","历史研究","传导图谱"] as const;
type Section=typeof sections[number];
function History({refresh}:{refresh:number}) {
  const q=useQuery("observation.episodes",{},null,true,"observation.query",refresh);
  const catalog=q.data as Catalog|undefined;
  const [compare,setCompare]=useState("");
  return <div className="historical-reader"><EpisodeReturns refresh={refresh}/>
    {q.error?<Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>}/>:catalog?<AnalogStudy catalog={catalog} onCompare={setCompare}/>:<Spin/>}
    <Drawer title="历史事件对照" open={!!compare} onClose={()=>setCompare("")} size="large" styles={{wrapper:{width:"min(1040px,95vw)"}}}>
      {catalog && compare && <div className="theme-observe rc-detail"><EpisodeComparison catalog={catalog} key={compare} initialRight={compare}/></div>}</Drawer></div>;
}
type ResearchProps = {report:Report; refresh:number; articles:ReactNode; remaining:ReturnType<typeof useQuery>};
function Current({report,refresh,articles,remaining,code,onSelect,onChart}:ResearchProps & {
  code:string; onSelect:(s:string)=>void; onChart:(s:string)=>void;
}) {
  const q=useQuery("observation.climate",{},3600000,true,"observation.query",refresh);
  const bulletin=q.data as ClimateResult|undefined;
  const evidence = q.error ? null : bulletin?.evidence;
  return <div className="historical-reader"><InvestmentView report={report} query={remaining} code={code} refresh={refresh}
    onSelect={onSelect} onChart={onChart} climate={q.error?"读取失败":bulletin?.state}
    bulletin={evidence ? evidence.published_at.slice(0,10)+"　"+evidence.title : undefined}/>
    {q.error?<Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重读通报</Button>}/>:bulletin?<ClimateMonitor report={bulletin}/>:<Spin/>}
    <section className="theme-chapter"><h3>近期相关新闻</h3>{articles}</section></div>;
}

export function ResearchCards({report,refresh,articles,remaining}:ResearchProps) {
  const groups=new Map<string,Stock[]>();
  report.rows.forEach(s=>{const name=s.category??"其他";if(!groups.has(name))groups.set(name,[]);groups.get(name)!.push(s);});
  const [section,setSection]=useState<Section>("投资机会");
  const [code,setCode]=useState("");
  const stock=report.rows.find(s=>s.unified_code===code)??report.rows[0];
  function select(value:string){setCode(value);setSection("个股日 K");}
  return <div className="equity-map"><header className="map-heading">
    <div><h2>厄尔尼诺题材 <span>· 相关个股</span></h2><p>气候变化 <i>→</i> 商品供需 <i>→</i> 企业利润</p></div>
    <dl><div><dt>参考图谱</dt><dd>{report.head.source_date}</dd></div><div><dt>行情归档</dt><dd>{report.date??"—"}</dd></div></dl>
  </header>
  <nav className="map-tabs" aria-label="厄尔尼诺专题视图">{sections.map(s=><button type="button" key={s}
    aria-pressed={section===s} onClick={()=>setSection(s)}>{s}</button>)}</nav>
  {section==="个股日 K" && <div className="map-desk"><aside className="map-universe" aria-label="五条主线选股">
    <header><h3>五条主线</h3><small>{report.total} 只股票</small></header>
    <div className="map-list">{[...groups].map(([group,members])=><section key={group}><h4>{group}</h4>{members.map(s=>{
      const delta=s.change_pct==null?null:Number(s.change_pct);
      return <button type="button" key={s.unified_code} aria-pressed={stock?.unified_code===s.unified_code} onClick={()=>select(s.unified_code)}>
        <span><b>{s.name??s.unified_code}</b><small>{s.unified_code}{s.peer && " · "+s.role}</small></span><span>
          <b>{s.price==null?"—":Number(s.price).toFixed(2)}</b><small className={delta==null?"":delta>=0?"to-rise":"to-fall"}>{delta==null?"—":percent(delta)}</small></span></button>;
    })}</section>)}</div></aside>
    <div className="map-focus">{stock?<CycleCandles key={stock.unified_code} stock={stock} day={report.date} refresh={refresh}/>:<p>图谱尚无关联股票。</p>}</div>
  </div>}
  {section==="传导图谱" && <div className="map-reference"><section><h3>事件锚点</h3><ClimateAnchors/></section>
    <section><h3>传导逻辑链</h3><ol className="to-chain">{report.head.chain?.map(s=><li key={s}>{s}</li>)}</ol><p className="to-branch"><strong>电力支链</strong>{report.head.branch}</p></section>
    <section><h3>五条主线与关联标的</h3><div className="map-groups">{[...groups].map(([group,rows])=><article key={group}><h4>{group}</h4><p>{rows[0].logic}</p>
      <div>{rows.map(s=><button type="button" key={s.unified_code} onClick={()=>select(s.unified_code)}>{s.name??s.unified_code}{s.peer && " · "+s.role} ↗</button>)}</div></article>)}</div></section></div>}
  {section==="历史研究" && <History refresh={refresh}/>}
  {section==="投资机会" && <Current code={code} onSelect={setCode} onChart={select} report={report} refresh={refresh} articles={articles} remaining={remaining}/>}
  </div>;
}
