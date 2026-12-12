import { useState } from "react";
import { oniWindow } from "./model";

export type Episode = {
  start:string; last:string; open:boolean; peak:number; months:string[]; values:number[];
  following:{month:string;value:number}[]; first_session:string|null; windows:{last_session:string|null; returns:Record<string,number>}[];
};
export const period=(e:Episode)=>e.start+" — "+e.last+(e.open?"（截至）":"");
const oni=(v:number|undefined)=>v===undefined?"—":"+"+v.toFixed(2)+"°C";

export function Trajectory({a,b,aligned}:{a:Episode;b:Episode;aligned:boolean}){
  const count=(aligned?Math.min:Math.max)(a.values.length,b.values.length);
  const [cursor,setCursor]=useState<number|null>(null);
  const i=Math.min(cursor??count-1,count-1);
  const x=(index:number)=>44+500*index/(count-1),y=(v:number)=>149-v*41;
  const read=(e:Episode)=>e.months[i]?oniWindow(e.months[i])+"　"+oni(e.values[i]):"该轮已无对应读数";
  return <figure className="enso-plot"><figcaption>海温距平轨迹 <small>从首个达标读数起，每月一个点 · °C</small></figcaption>
    <div className="enso-legend"><span>观察 · {a.start} 起</span><span>对照 · {b.start} 起</span></div>
    <svg viewBox="0 0 574 185" preserveAspectRatio="none" role="slider" tabIndex={0} aria-label="逐月比对海温读数" aria-valuemin={1} aria-valuemax={count} aria-valuenow={i+1}
      aria-valuetext={"第 "+(i+1)+" 个读数，观察 "+read(a)+"，对照 "+read(b)}
      onPointerMove={event=>{const rect=event.currentTarget.getBoundingClientRect();
        const pos=(event.clientX-rect.left)/rect.width*574;
        setCursor(Math.max(0,Math.min(count-1,Math.round((pos-44)/500*(count-1)))));}}
      onKeyDown={event=>{const next={ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:count-1}[event.key];
        if(next!==undefined){event.preventDefault();setCursor(Math.max(0,Math.min(count-1,next)));}}}>
      {[0.5,1,2,3].map(v=><g key={v}><line x1="44" x2="546" y1={y(v)} y2={y(v)} stroke="var(--border-strong)" strokeDasharray={v===0.5?"4 3":undefined}/><text x="36" y={y(v)+4} textAnchor="end">{v.toFixed(1)}</text></g>)}
      <line x1={x(i)} x2={x(i)} y1="15" y2="149" stroke="var(--muted)" strokeDasharray="2 4"/>
      {[a,b].map((e,n)=><g key={n}><polyline points={e.values.slice(0,count).map((v,j)=>x(j)+","+y(v)).join(" ")} fill="none" stroke={n?"#ad7730":"var(--ocean)"} strokeWidth="2.8" strokeDasharray={n?"6 3":undefined}/>
        {e.values[i]!=null && <circle cx={x(i)} cy={y(e.values[i])} r="4" fill={n?"#ad7730":"var(--ocean)"}/>}</g>)}
      {[0,Math.floor((count-1)/2),count-1].map(j=><text key={j} x={x(j)} y="172" textAnchor="middle">读数 {j+1}</text>)}
    </svg>
    <div className="enso-reading"><b>读数 {i+1}</b><span>观察　{read(a)}</span><span>对照　{read(b)}</span></div>
    <details><summary>查看逐月读数</summary><table><thead><tr><th>序号</th><th>观察覆盖月份</th><th>ONI</th><th>对照覆盖月份</th><th>ONI</th></tr></thead><tbody>
    {Array.from({length:count},(_,j)=><tr key={j}><td>{j+1}</td><td>{a.months[j]?oniWindow(a.months[j]):"—"}</td><td>{oni(a.values[j])}</td><td>{b.months[j]?oniWindow(b.months[j]):"—"}</td><td>{oni(b.values[j])}</td></tr>)}</tbody></table></details>
  </figure>;
}
