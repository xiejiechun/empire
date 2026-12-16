import { useState } from "react";
import { pct, tone, type Board } from "./overseas-research";

function clock(index:number) {
  const minutes=570+index;
  return [Math.floor(minutes/60),minutes%60].map(n=>String(n).padStart(2,"0")).join(":");
}

export function MinuteChart({board,symbol}:{board:Board;symbol:string}) {
  const [index,setIndex]=useState(390);
  const minute=board.drivers[symbol]?.minute;
  const title=symbol+" · 美东 "+(board.us_day??"—");
  if(!minute) return <p className="od-minute-empty">{title} · 暂无可核验的完整分时</p>;
  const {curve,tail,drawdown}=minute;
  const top=Math.max(0,...curve), bottom=Math.min(0,...curve);
  const y=(value:number)=>5+78*(top-value)/(top-bottom || 1);
  const points=curve.map((value,i)=>i+","+y(value).toFixed(2)).join(" ");
  const current=clock(index)+" "+pct(curve[index]);
  return <figure className="od-minute">
    <figcaption><b>{title}</b><span>较前收 <strong className={tone(curve[index])}>{current}</strong></span></figcaption>
    <svg viewBox="0 0 390 88" preserveAspectRatio="none" role="slider" tabIndex={0}
      aria-label={title+" 分时涨跌幅，方向键逐分钟查看"} aria-valuemin={0} aria-valuemax={390}
      aria-valuenow={index} aria-valuetext={current}
      onPointerMove={event=>{
        const rect=event.currentTarget.getBoundingClientRect();
        setIndex(Math.max(0,Math.min(390,Math.round(390*(event.clientX-rect.left)/rect.width))));
      }}
      onKeyDown={event=>{
        const steps:Record<string,number>={ArrowLeft:-1,ArrowRight:1,ArrowUp:1,ArrowDown:-1,Home:-390,End:390,PageUp:30,PageDown:-30};
        if(!Object.hasOwn(steps,event.key)) return;
        event.preventDefault();
        setIndex(i=>Math.max(0,Math.min(390,i+steps[event.key])));
      }}>
      <rect x="360" width="30" height="88" fill="var(--oc-tint)"/>
      <path d={"M0 "+y(0)+"h390"} stroke="var(--muted)" strokeDasharray="3 4"/>
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.5" vectorEffect="non-scaling-stroke"/>
      <path d={"M"+index+" 0v88"} stroke="currentColor" opacity=".6"/>
      <circle cx={index} cy={y(curve[index])} r="3" fill="currentColor"/>
    </svg>
    <div><span>09:30</span><span>12:45</span><span>16:00</span></div>
    <div><span>尾盘 30 分 <b className={tone(tail)}>{pct(tail)}</b></span>
      <span>距分时高点 <b>{pct(drawdown)}</b></span></div>
  </figure>;
}
