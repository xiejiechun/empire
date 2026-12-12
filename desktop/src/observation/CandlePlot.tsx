import { useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";

export type Bar = [string, number, number, number, number] | [string, string];
export type Cycle = {start:string; last:string; entry:string|null; exit:string|null; ongoing:boolean; peak:number};
export type Span = [number, number];
export const isCandle = (bar:Bar):bar is [string,number,number,number,number] => bar.length === 5;
export const percent = (value:number) => (value>0?"+":"")+value.toFixed(2)+"%";

export function lowerBound(bars:Bar[], day:string) {
  let lo=0, hi=bars.length;
  while(lo<hi) {
    const mid=Math.floor((lo+hi)/2);
    if(bars[mid][0]<day) lo=mid+1; else hi=mid;
  }
  return lo;
}

export function cycleBands(bars:Bar[], cycles:Cycle[]) {
  return cycles.flatMap(c=>{
    if(!c.entry || !c.exit || c.exit<bars[0][0] || c.entry>bars[bars.length-1][0]) return [];
    const lo=lowerBound(bars,c.entry);
    const hi=lowerBound(bars,c.exit+"~")-1;
    return lo<=hi?[{cycle:c,lo,hi}]:[];
  });
}
export type Band=ReturnType<typeof cycleBands>[number];

const top=16, bottom=215;
const px=(v:number)=>+v.toFixed(2);

type LinkedCursor={offset:number; select:(offset:number)=>void; dateLabels?:boolean};
export type PercentScale={base:number; min:number; max:number};

export function CandlePlot({bars,bands,span,title,linked,scale,emptyLabel="此窗口没有可核验的前复权日 K"}:{
  bars:Bar[];bands:Band[];span:Span;title:string;linked?:LinkedCursor;scale?:PercentScale;emptyLabel?:string;
}) {
  const [lo,hi]=span;
  const svgRef=useRef<SVGSVGElement>(null);
  const [width,setWidth]=useState(800);
  useLayoutEffect(()=>{
    const node=svgRef.current;
    if(!node)return;
    const resize=()=>setWidth(Math.max(120,Math.round(node.getBoundingClientRect().width)));
    resize();
    const observer=new ResizeObserver(resize);
    observer.observe(node);
    return ()=>observer.disconnect();
  },[]);
  const left=scale?57:45, right=width-10;
  const [cursor,setCursor]=useState<number|null>(null);
  const index=linked ? lo+linked.offset : cursor===null?hi:Math.min(hi,Math.max(lo,cursor));
  const bar=bars[index];
  const model=useMemo(()=>{
    const count=hi-lo+1, step=(right-left)/count;
    let min=Infinity, max=-Infinity;
    for(let i=lo;i<=hi;i++) {
      const b=bars[i];
      if(isCandle(b)){min=Math.min(min,b[3]);max=Math.max(max,b[2]);}
    }
    const valid=Number.isFinite(min);
    if(!valid){min=0;max=1;}
    if(scale){min=scale.min;max=scale.max;}
    const pad=Math.max((max-min)*.07,Math.abs(max)*.002,scale ? .1 : .001);
    min-=pad;max+=pad;
    let tickStep=(max-min)/4;
    if(scale){
      const unit=10**Math.floor(Math.log10(tickStep));
      const multiple=[1,2,2.5,5,10].find(n=>n*unit>=tickStep)??10;
      tickStep=multiple*unit;
      min=Math.floor(min/tickStep)*tickStep;
      max=Math.ceil(max/tickStep)*tickStep;
    }
    const ticks=Array.from({length:Math.round((max-min)/tickStep)+1},(_,i)=>min+tickStep*i);
    const y=(p:number)=>px(bottom-(p-min)/(max-min)*(bottom-top));
    const priceY=(p:number)=>y(scale?(p/scale.base-1)*100:p);
    const x=(i:number)=>px(left+(i-lo+.5)*step);
    const paths=[{wick:"",body:""},{wick:"",body:""}];
    const width=Math.max(.14,Math.min(step*.72,13));
    for(let i=lo;i<=hi;i++) {
      const b=bars[i];if(!isCandle(b))continue;
      const group=paths[Number(b[4]>=b[1])], cx=x(i);
      group.wick+="M"+cx+" "+priceY(b[2])+"V"+priceY(b[3]);
      const high=Math.min(priceY(b[1]),priceY(b[4])), height=px(Math.max(.9,Math.abs(priceY(b[4])-priceY(b[1]))));
      group.body+="M"+px(cx-width/2)+" "+high+"h"+px(width)+"v"+height+"h"+px(-width)+"z";
    }
    return {paths,x,y,ticks,valid,step};
  },[bars,lo,hi,left,right,scale]);
  function select(i:number) {
    const next=Math.max(lo,Math.min(hi,i));
    if(linked)linked.select(next-lo);
    else setCursor(next);
  }
  function move(event:PointerEvent<SVGSVGElement>) {
    const matrix=event.currentTarget.getScreenCTM();if(!matrix)return;
    const pos=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse());
    select(lo+Math.floor((pos.x-left)/model.step));
  }
  function key(event:KeyboardEvent) {
    const next=({ArrowLeft:index-1,ArrowRight:index+1,Home:lo,End:hi} as Record<string,number>)[event.key];
    if(next!==undefined){event.preventDefault();select(next);}
  }
  return <div className="cycle-plot">
    <div className="daily-read" aria-label={title+"逐日报价"}><b>{bar[0]}</b>
      {isCandle(bar)?["开","高","低","收"].map((key,i)=><span key={key}>{key} <strong>{Number(bar[i+1]).toFixed(2)}</strong></span>):<span>{bar[1]}</span>}</div>
    <svg ref={svgRef} viewBox={"0 0 "+width+" 244"} preserveAspectRatio="none" role="slider" tabIndex={0} aria-label={title+"日K游标"}
      aria-valuemin={lo+1} aria-valuemax={hi+1} aria-valuenow={index+1} aria-valuetext={(linked && !linked.dateLabels?"T+"+linked.offset+" ":"")+bar.join(" ")}
      onPointerMove={move} onPointerLeave={()=>{if(!linked)setCursor(null);}} onKeyDown={key}>
      {bands.filter(b=>b.hi>=lo && b.lo<=hi).map(b=><rect key={b.cycle.start} className="cycle-shade"
        x={model.x(Math.max(lo,b.lo))-model.step/2} width={(Math.min(b.hi,hi)-Math.max(b.lo,lo)+1)*model.step} y={top} height={bottom-top}/>)}
      {model.ticks.map((v,i)=>{
        return <g key={i}><line className="candle-grid" x1={left} x2={right} y1={model.y(v)} y2={model.y(v)}/>
          {model.valid && <text x={left-7} y={model.y(v)+4} textAnchor="end">{scale?v.toFixed(1)+"%":v.toFixed(2)}</text>}</g>;
      })}
      {scale && <line className="candle-zero" x1={left} x2={right} y1={model.y(0)} y2={model.y(0)}/>}
      {model.paths.map((p,i)=><g key={i} className={i?"candle-up":"candle-down"}>
        <path d={p.wick} fill="none" stroke="currentColor" strokeWidth={Math.min(1,model.step*.8)}/><path d={p.body} fill="currentColor"/></g>)}
      {(linked || cursor!==null) && <line className="candle-guide" x1={model.x(index)} x2={model.x(index)} y1={top} y2={bottom}/>}
      {Array.from(new Set([lo,Math.round((hi+lo)/2),hi])).map(i=><text key={i} x={model.x(i)} y="237" textAnchor={i===lo?"start":i===hi?"end":"middle"}>{linked && !linked.dateLabels?"T+"+(i-lo):bars[i][0]}</text>)}
      {!model.valid && <text x={(left+right)/2} y="112" textAnchor="middle">{emptyLabel}</text>}
    </svg></div>;
}

export function Overview({bars,bands,span,comparison,select}:{bars:Bar[];bands:Band[];span:Span;comparison?:Span;select:(band:Band)=>void}) {
  const plot=useMemo(()=>{
    const candles=bars.filter(isCandle);
    const min=Math.min(...candles.map(b=>b[4])),max=Math.max(...candles.map(b=>b[4]));
    let path="", pen=false;
    bars.forEach((b,i)=>{
      if(isCandle(b)){
        path+=(pen?"L":"M")+px((i+.5)*1000/bars.length)+" "+px(46-(b[4]-min)/Math.max(.001,max-min)*40);
        pen=true;
      } else pen=false;
    });
    return path;
  },[bars]);
  const width=100/bars.length;
  return <div className="cycle-overview" aria-label="全历史收盘概览">
    <svg viewBox="0 0 1000 50" preserveAspectRatio="none" aria-hidden="true">
      <path d={plot} fill="none" stroke="var(--sea)" strokeWidth="1" vectorEffect="non-scaling-stroke"/></svg>
    <div className="overview-selection" style={{left:span[0]*width+"%",width:(span[1]-span[0]+1)*width+"%"}}/>
    {comparison && <div className="overview-comparison" style={{left:comparison[0]*width+"%",width:(comparison[1]-comparison[0]+1)*width+"%"}}/>}
    {bands.map(b=><button key={b.cycle.start} type="button" aria-label={"定位 "+b.cycle.start+" 暖事件"}
      title={b.cycle.entry+" 至 "+b.cycle.exit} onClick={()=>select(b)} style={{left:b.lo*width+"%",width:(b.hi-b.lo+1)*width+"%"}}/>)}</div>;
}
