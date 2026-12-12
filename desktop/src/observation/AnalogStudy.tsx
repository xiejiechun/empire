import { useState } from "react";
import { nearestEpisodes, type Catalog } from "./EpisodeComparison";
import type { Episode } from "./EpisodeTrajectory";
import { oniWindow } from "./model";

const degrees=(n:number)=> (n>0?"+":"")+n.toFixed(2)+"°C";
const years=(event:Episode)=>event.start.slice(0,4)===event.last.slice(0,4)?event.start.slice(0,4):event.start.slice(0,4)+"–"+event.last.slice(0,4);

function AnalogPlot({current,past}:{current:Episode;past:Episode}){
  const [cursor,setCursor]=useState<number|null>(null);
  const n=current.values.length;
  const values=past.values.concat(past.following.map(p=>p.value));
  const months=past.months.concat(past.following.map(p=>p.month));
  const max=Math.ceil(Math.max(...current.values,...values)),min=Math.min(0,Math.floor(Math.min(...values)));
  const x=(i:number)=>48+i*604/(values.length-1);
  const y=(v:number)=>177-(v-min)*150/(max-min);
  const i=Math.min(cursor??n-1,values.length-1);
  const path=(sequence:number[])=>sequence.map((v,j)=>x(j)+","+y(v)).join(" ");
  const keys=(ev:React.KeyboardEvent)=>{let next=i;
    if(ev.key==="ArrowLeft")next--;else if(ev.key==="ArrowRight")next++;
    else if(ev.key==="Home")next=0;else if(ev.key==="End")next=values.length-1;else return;
    ev.preventDefault();setCursor(Math.max(0,Math.min(values.length-1,next)));
  };
  return <figure className="analog-plot"><figcaption>{years(past)} 年的海温演变 <small>海洋尼诺指数 · °C</small></figcaption>
    <div className="analog-key"><span>本轮 {current.start} 起</span><span>历史 {past.start} 起</span></div>
    <svg viewBox="0 0 680 207" role="slider" aria-label="历史后续轨迹" aria-valuemin={1} aria-valuemax={values.length}
      aria-valuenow={i+1} aria-valuetext={oniWindow(months[i])+" 历史 "+degrees(values[i])+(current.values[i]!=null?"，本轮 "+oniWindow(current.months[i])+" "+degrees(current.values[i]):"，本轮尚无对应观测")}
      tabIndex={0} onKeyDown={keys} onPointerMove={ev=>{
        const svg=ev.currentTarget, matrix=svg.getScreenCTM();if(!matrix)return;
        const pos=new DOMPoint(ev.clientX,ev.clientY).matrixTransform(matrix.inverse());
        setCursor(Math.max(0,Math.min(values.length-1,Math.round((pos.x-48)/604*(values.length-1)))));
      }} onPointerLeave={()=>setCursor(null)}>
      <rect x={x(n-1)} y="18" width={652-x(n-1)} height="160" fill="#b6a277" opacity=".10"/>
      {Array.from({length:max-min+1},(_,k)=>min+k).map(t=><g key={t}><line x1="48" x2="652" y1={y(t)} y2={y(t)} className="analog-grid"/><text x="37" y={y(t)+4} textAnchor="end">{t.toFixed(1)}</text></g>)}
      <line x1={x(n-1)} x2={x(n-1)} y1="17" y2="178" stroke="#927e56" strokeDasharray="4 4"/>
      <text x={x(n-1)} y="13" textAnchor="middle">同阶段分界</text>
      <polyline points={path(values)} fill="none" stroke="#ad8134" strokeDasharray="6 3" strokeWidth="2.6"/>
      <polyline points={path(current.values)} fill="none" stroke="var(--analog-line)" strokeWidth="3.2"/>
      <circle cx={x(i)} cy={y(values[i])} r="4" fill="#ad8134"/>
      {current.values[i]!=null && <circle cx={x(i)} cy={y(current.values[i])} r="4" fill="var(--analog-line)"/>}
      {[...new Set([0,n-1,values.length-1])].map(j=><text key={j} x={x(j)} y="199" textAnchor="middle">读数 {j+1}</text>)}
    </svg><div className="analog-read"><b>读数 {i+1}</b><span>历史 {oniWindow(months[i])}　{degrees(values[i])}</span><span>{current.values[i]!=null?"本轮 "+oniWindow(current.months[i])+"　"+degrees(current.values[i]):"本轮尚无对应观测"}</span></div>
  </figure>;
}

export function AnalogStudy({catalog,onCompare}:{catalog:Catalog;onCompare:(start:string)=>void}){
  const [selection,setSelection]=useState("");
  const current=catalog.events.at(-1);
  if(!current)return <p>暂无可比事件。</p>;
  const candidates=nearestEpisodes(catalog.events,current);
  const chosen=candidates.find(c=>c.event.start===selection)??candidates[0];
  if(!chosen)return <p>此前未找到具有相同观测长度的完整事件。</p>;
  const past=chosen.event, n=current.values.length, cut=n-1,peak=past.values.indexOf(past.peak),exit=past.following[0];
  const later=past.values.length-n;
  return <section className="analog-study" aria-label="历史相似事件研究">
    <div className="analog-lead"><div><p>厄尔尼诺历史研究　/　首个达标中心月 {current.start}</p><h2>{chosen===candidates[0]?"最相似的历史事件":"当前对照事件"} <em>{years(past)}</em> 年</h2></div>
      <div className="analog-latest"><small>最近一轮 ONI · {oniWindow(current.last)}</small><strong>{degrees(current.values[cut])}</strong></div></div>
    <div className="analog-body"><div className="analog-selector"><h3>最相似的历史事件</h3>
      <p>按前 {n} 个三个月滑动平均读数排序，每月一个。</p>
      {candidates.map(({event,distance},rank)=><button key={event.start} aria-pressed={past===event} onClick={()=>setSelection(event.start)}>
        <small>第 {rank+1} 位</small><b>{years(event)}</b><span>均方根差 {distance.toFixed(2)}°C</span></button>)}
      <button className="analog-more" onClick={()=>onCompare(past.start)}>全部 {catalog.events.length} 轮对照 ↗</button></div>
      <div className="analog-focus"><AnalogPlot key={past.start} current={current} past={past}/>
      <section className="analog-after"><h3>{years(past)} 后来怎样演变？</h3>
        <ol><li><small>{oniWindow(past.months[cut])} · 对齐点</small><strong>{degrees(past.values[cut])}</strong><p>同为第 {n} 个读数</p></li>
        <li><small>{oniWindow(past.months[peak])} · 首次达到全程峰值</small><strong>{degrees(past.peak)}</strong><p>{peak===cut?"峰值位于对齐点":peak>cut?"对齐后 "+(peak-cut)+" 个月见顶":"对齐前 "+(cut-peak)+" 个月已见顶"}</p></li>
        <li><small>{exit?oniWindow(exit.month):"—"} · 首个未达标读数</small><strong>{exit?degrees(exit.value):"—"}</strong><p>{later?"对齐后又有 "+later+" 个读数达标":"对齐点是最后一个达标读数"}</p></li></ol>
      </section></div></div>
    <footer>NOAA/CPC ONI · 本地版本 {catalog.retrieved} · 分界右侧展示历史事件的实测路径，并延伸至首个未达标读数及其后最多两个月。</footer>
  </section>;
}
