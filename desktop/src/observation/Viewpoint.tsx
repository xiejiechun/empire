import { useState } from "react";
import { Alert, Button, Spin } from "antd";
import { useQuery } from "../api";
import "./viewpoint.css";

type Result = {dates?:string[]; partial?:boolean; problem?:string; missing?:string[]; closes?:number[]; returnPct?:number; drawdown?:number};
type Period = {industry:{end:string|null; baseline:number|null; latest:Record<string,string|null>};start:string;end:string;claim:string;status:string;dates:string[];results:Record<string,Result>};
type Index = {name:string;code:string;mapping:string};
type Report = {hkLatest:string|null; through:string;indices:Index[];periods:Period[]};
const fmt=(v:number|undefined)=>v===undefined?"—":v.toFixed(2)+"%";
const sign=(v:number|undefined)=>v===undefined?"":v>0?"vp-up":v<0?"vp-down":"";

export default function Viewpoint() {
  const q=useQuery("observation.viewpoint",{},3600000,true,"observation.query");
  const data=q.data as Report|undefined;
  const [picked,setPicked]=useState<number|null>(null),[code,setCode]=useState("HSZS");
  const active=data?.periods.findIndex(p=>p.status==="进行中")??-1;
  const i=picked??(active>=0?active:data?.periods.every(p=>p.status==="已结束")?11:0);
  const p=data?.periods[i], idx=data?.indices.find(x=>x.code===code), result=p?.results[code];
  const closes=result?.closes??[], base=closes[0];
  const dates=result?.dates??p?.dates??[];
  const rets=closes.map(v=>(v/base-1)*100);
  const low=Math.min(0,...rets), high=Math.max(0,...rets), y=(v:number)=>96-(v-low)/(high-low||1)*82;
  const prior=data?.periods[i-1]?.results[code]?.returnPct;
  const ranks=data?.periods.filter(t=>t.status==="已结束" && !t.results[code]?.partial).map(t=>t.results[code]?.returnPct)??[];
  function select(period:number,which:string){setPicked(period);setCode(which);}
  return <main className="vp-page"><header><div><h2>里昂马年指南对照</h2><p>中信里昂 2026 马年指南 · 恒生指数与 A 股实测</p></div><Button onClick={q.refresh}>刷新归档行情</Button></header>
    {q.error?<Alert type="error" title={q.error}/>:!data?<Spin/>:p&&<>
    <section className="vp-block"><h3>原文的十二个观察窗口</h3><p>这份趣味指南讨论香港恒生指数。恒指最新归档收盘 {data.hkLatest??"暂无"}，A 股交易日历核对至 {data.through}。</p>
      <nav aria-label="观察窗口">{data.periods.map((t,n)=><button key={t.start} aria-pressed={n===i} onClick={()=>setPicked(n)}>{t.start.slice(5)}<small>{t.status}</small></button>)}</nav></section>
    <section className="vp-block"><h3>恒指与 A 股指数实测</h3><div className="vp-scroll"><table><thead><tr><th>原文窗口</th><th>恒指观点摘要</th>{data.indices.filter(x=>!x.mapping).map(x=><th key={x.code}>{x.name}</th>)}</tr></thead><tbody>
      {data.periods.map((t,n)=><tr key={t.start} className={n===i?"vp-picked":""}><th>{t.start} 至 {t.end}</th><td>{t.claim}</td>{data.indices.filter(x=>!x.mapping).map(x=><td key={x.code}><button className={sign(t.results[x.code]?.returnPct)} onClick={()=>select(n,x.code)} aria-label={t.start+" "+x.name+" 明细"}>{t.results[x.code]?.missing||t.results[x.code]?.problem?"缺行情":fmt(t.results[x.code]?.returnPct)}{t.results[x.code]?.partial?" *":""}</button></td>)}</tr>)}</tbody></table></div>{data.periods.some(t=>t.results.HSZS?.partial)&&<small>* 恒指只计算到已核验归档日期；明细列出实际首末交易日。</small>}</section>
    <section className="vp-block"><h3>{idx?.name} · {p.start} 至 {p.end}</h3><p>原文观点「{p.claim}」 · {p.status}</p>
      {result?.problem?<p>{result.problem}</p>:result?.missing?<p>缺少有效收盘价：{result.missing.join("、")}</p>:closes.length>0?<><p>基准 {dates[0]} 收盘 {base.toFixed(2)} → {dates[dates.length-1]} 收盘 {closes[closes.length-1].toFixed(2)}　区间收益 <b>{fmt(result?.returnPct)}</b>　最大回撤 <b>{fmt(result?.drawdown)}</b></p>
        {i===4 && p.status==="已结束" && !result?.partial && ranks.length>0 && ranks.every(v=>v!==undefined) && <p>已结束窗口收益排名：第 {1+ranks.filter(v=>v!>result!.returnPct!).length} / {ranks.length}。</p>}
        {i===5 && <p>{prior===undefined?"上段行情不足，无法核对回吐。":prior<=0?"上一窗口没有上涨，“回吐上段涨幅”不适用。":"前一窗口上涨 "+fmt(prior)+"，本段收益 "+fmt(result?.returnPct)+"。"}</p>}
        <svg viewBox="0 0 600 110" role="img" aria-label="相对基准收盘的逐日收益走势"><line x1="2" x2="598" y1={y(0)} y2={y(0)}/><polyline points={rets.map((v,n)=>(2+n/(rets.length-1)*596)+","+y(v)).join(" ")}/></svg>
        <details><summary>逐日收盘依据（含基准日）</summary>{dates.map((d,n)=><div key={d}>{d}　{closes[n].toFixed(2)}　{fmt(rets[n])}</div>)}</details></>:<p>{p.status==="未开始"?"等待窗口开始":"等待窗口交易日收盘及归档"}</p>}</section>
    <section className="vp-block"><h3>行业相对表现 · {p.start} 至 {p.end}</h3><p>{p.industry.end ? "收益计算截至 "+p.industry.end+"，同期沪深300 "+fmt(p.industry.baseline??undefined) : p.status==="未开始"?"等待窗口开始后归档":"等待行业与沪深300的共同归档日"}</p><div className="vp-scroll"><table><thead><tr><th>原文行业映射</th><th>A 股观察指数</th><th>窗口内最新归档</th><th>区间收益</th><th>较沪深300（百分点）</th></tr></thead><tbody>{data.indices.filter(x=>x.mapping).map(x=>{
      const v=p.results[x.code]?.returnPct,b=p.industry.baseline??undefined;return <tr key={x.code}><td>{x.mapping}</td><td><button onClick={()=>setCode(x.code)}>{x.name} · {x.code}</button></td><td>{p.industry.latest[x.code]??"—"}</td><td>{p.results[x.code]?.missing?"缺行情":fmt(v)}</td><td>{v!==undefined&&b!==undefined?(v-b).toFixed(2):"—"}</td></tr>;
    })}</tbody></table></div><p>映射仅代表表列指数。航运暂缺已核实的对应指数。</p></section>
    <details className="vp-block"><summary>来源与计算口径</summary><p>窗口取自中信里昂 2026 风水指数中文原文，东方财富转载财联社于 2026-02-04 18:55 发布的解读。首窗包含发布日行情，仅作回顾。窗口收益以开始前最后一个交易日收盘为基准，最大回撤按含基准日的逐日收盘计算。恒指采用本机远航环球指数日 K 及年度核验进度，按香港来源交易日取前收。A 股采用远航指数日 K 和巨潮交易日历。</p>
      <p>原文 https://www.clsa.com/special/FSI/2026/cn/?section=feng-shui-index</p><p>转载 https://finance.eastmoney.com/a/202602043641560841.html</p></details>
    </>}</main>;
}
