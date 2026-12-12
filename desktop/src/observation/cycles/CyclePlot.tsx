import { useLayoutEffect, useRef, useState, type PointerEvent } from "react";

type Trace = {
  year: string; points: {change: number; close: number; date: string}[];
  events: {plotDate: string; date: string; title: string}[];
};
export const ink: Record<string,string> = {"2015":"#ffca34","2022":"#00d5e9","2026":"#ff5872"};

export default function CyclePlot({traces,day,last,seek}: {
  traces: Trace[]; day: number; last: number; seek: (day: number)=>void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [width,setWidth] = useState(900);
  const [hover,setHover] = useState<number | null>(null);
  useLayoutEffect(()=>{
    const el=box.current!;
    const resize=()=>setWidth(Math.max(1,el.clientWidth));
    resize();
    const watcher=new ResizeObserver(resize);
    watcher.observe(el);
    return ()=>watcher.disconnect();
  },[]);
  const narrow=width<600, left=narrow?43:58, right=width-20, bottom=narrow?236:306;
  const x=(i:number)=>left+i/last*(right-left);
  const y=(v:number)=>49-v/60*(bottom-49);
  function dayAtPointer(e: PointerEvent<SVGSVGElement>) {
    const offset=e.clientX-e.currentTarget.getBoundingClientRect().left;
    return Math.max(0,Math.min(last,Math.round((offset-left)/(right-left)*last)));
  }
  const events=traces.flatMap(c=>c.events.filter(e=>e.plotDate===c.points[day]?.date)
    .map(e=>({...e,year:c.year})));
  const badgeX=Math.min(width-56,Math.max(0,x(day)-28));
  return <div ref={box} className="cycle-plot">
    <svg viewBox={`0 0 ${width} ${bottom+36}`} role="img" aria-label={`高点后第 ${day} 个交易日，拖动图面定位`}
      onPointerDown={e=>{if(e.button!==0 || !e.isPrimary)return;setHover(null);e.currentTarget.setPointerCapture(e.pointerId);seek(dayAtPointer(e));}}
      onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))seek(dayAtPointer(e));
        else if(e.pointerType==="mouse")setHover(dayAtPointer(e));}}
      onPointerLeave={()=>setHover(null)} onPointerCancel={()=>setHover(null)}
      onPointerUp={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);}}>
      {[0,-15,-30,-45,-60].map(v=><g key={v}><line className={v===0?"zero":"grid"} x1={left} x2={right} y1={y(v)} y2={y(v)}/><text x={left-6} y={y(v)+4} textAnchor="end">{v}%</text></g>)}
      {(narrow?[0,60,120,180]:[0,30,60,90,120,150,180]).map(v=><g key={v}><line className="grid" x1={x(v)} x2={x(v)} y1="35" y2={bottom}/><text x={x(v)} y={bottom+22} textAnchor="middle">{v}</text></g>)}
      {traces.map(c=>{
        const coords=c.points.map((p,i)=>x(i)+","+y(p.change));
        return <g key={c.year} stroke={ink[c.year]} fill="none" strokeLinejoin="round" strokeLinecap="round">
          <polyline points={coords.join(" ")} opacity=".32" strokeWidth="1.3"/>
          <polyline points={coords.slice(0,day+1).join(" ")} strokeWidth="2.8"/>
        </g>;
      })}
      <line className="cursor" x1={x(day)} x2={x(day)} y1="27" y2={bottom}/>
      {traces.map(c=>c.points[day] && <circle key={c.year} cx={x(day)} cy={y(c.points[day].change)} r="4.4" fill="#151615" stroke={ink[c.year]} strokeWidth="2.5"/>)}
      {hover!==null && <g className="cycle-probe">
        <line x1={x(hover)} x2={x(hover)} y1="30" y2={bottom}/>
        {traces.map(c=>c.points[hover] && <circle key={c.year} cx={x(hover)} cy={y(c.points[hover].change)} r="4" fill={ink[c.year]}/>)}
      </g>}
      <rect x={badgeX} y="5" width="56" height="22" rx="3" fill="#f3f2ec"/>
      <text className="cursor-label" x={badgeX+28} y="20" textAnchor="middle">T+{day}</text>
    </svg>
    {hover!==null && <aside className="cycle-tooltip" role="tooltip"
      style={x(hover)>width/2 ? {right:width-x(hover)+12} : {left:x(hover)+12}}>
      <strong>T+{hover} · 交易日对照</strong>
      {traces.map(c=>{
        const p=c.points[hover];
        return <div key={c.year}><b style={{color:ink[c.year]}}>{c.year}</b>
          {p ? <><span>{p.date}</span><span>收盘 {p.close.toFixed(2)}</span><b>{p.change.toFixed(2)}%</b></> : <span>该轮已结束</span>}</div>;
      })}
    </aside>}
    {events.length>0 && <div className="cycle-plot-events">{events.map(e=><span key={e.year+e.title}><b style={{color:ink[e.year]}}>{e.date}</b> {e.title}</span>)}</div>}
  </div>;
}
