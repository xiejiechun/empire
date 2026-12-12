import { useMemo, useState } from "react";
import { CandlePlot, isCandle, percent, type Band, type Bar, type PercentScale } from "./CandlePlot";

function commonScales(bars:Bar[], starts:number[], horizon:number):PercentScale[]|undefined {
  const bases=starts.map(i=>bars[i]).filter(isCandle).map(bar=>bar[4]);
  if(bases.length!==starts.length || bases.some(base=>base<=0))return;
  let min=0, max=0;
  starts.forEach((start,j)=>{
    for(let offset=0;offset<=horizon;offset++){
      const bar=bars[start+offset];
      if(!isCandle(bar))continue;
      min=Math.min(min,(bar[3]/bases[j]-1)*100);
      max=Math.max(max,(bar[2]/bases[j]-1)*100);
    }
  });
  return bases.map(base=>({base,min,max}));
}

function change(start:Bar, at:Bar) {
  if(!isCandle(start) || !isCandle(at))return null;
  return (at[4]/start[4]-1)*100;
}

export function AlignedCandles({bars,bands,primary,secondary,horizon,requested}:{
  bars:Bar[];bands:Band[];primary:Band;secondary:Band;horizon:number;requested:number;
}) {
  const [selected,setSelected]=useState<number|null>(null);
  const offset=Math.min(selected??horizon,horizon);
  const scales=useMemo(()=>commonScales(bars,[primary.lo,secondary.lo],horizon),[bars,primary.lo,secondary.lo,horizon]);
  const gains=[primary,secondary].map(b=>change(bars[b.lo],bars[b.lo+offset]));
  const difference=gains[0]!==null && gains[1]!==null?gains[0]-gains[1]:null;
  return <section className="aligned-study" aria-label="同交易日涨跌对照">
    <div className="stage-summary"><strong>T+{offset}</strong><span>主轮减对照</span>
      <b>{difference===null?"端点缺价":(difference>0?"+":"")+difference.toFixed(2)+" 个百分点"}</b></div>
    <p className="cycle-scale">{scales?"两图共用涨跌幅刻度，0% 为各轮起点收盘。":"起点收盘缺失，两图分别按前复权价格（元）显示。"}移动任一游标可同步查价。
      {horizon<requested && "所选 T+"+requested+" 超出共同归档范围，显示至 T+"+horizon+"。"}</p>
    <div className="paired-candles">{[primary,secondary].map((band,i)=>{
      const start=bars[band.lo], current=bars[band.lo+offset], value=gains[i];
      return <section key={band.cycle.start} className={i?"cycle-second":"cycle-first"}>
        <header className="aligned-heading"><div><span>{i?"对照":"主轮"} · {band.cycle.start} 起</span>
          <small>T+0 收盘　{start[0]}</small></div>
          <b className={value===null?"":value>0?"to-rise":value<0?"to-fall":""}>
            {value!==null?percent(value):!isCandle(start)?"起点缺价":!isCandle(current)?current[1]:"—"}</b></header>
        <CandlePlot bars={bars} bands={bands} span={[band.lo,band.lo+horizon]} title={i?"对照图":"主图"}
          linked={{offset,select:setSelected}} scale={scales?.[i]}/>
      </section>;
    })}</div>
  </section>;
}
