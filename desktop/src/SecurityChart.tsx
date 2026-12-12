import { useState } from "react";
import { Alert, Button, Empty, Segmented, Spin } from "antd";
import { useQuery } from "./api";
import { label, number, type Spec } from "./selectionModel";

type Point = { invalid_price?: number; day: string; open: string | null; high: string | null; low: string | null; close: string | null; value: string | null };
type Props = { showRecent?: boolean; code: string; name?: string; date: string; factor: Spec; custom: Spec[] };
const finite = (v: string | null) => v != null && Number.isFinite(Number(v));
function scale(values: number[], top: number, bottom: number) {
  const min = Math.min(...values), max = Math.max(...values);
  const pad = (max - min) * .07 || Math.max(Math.abs(min) * .01, .01);
  return { max, min, y: (v: number) => bottom - (v - min + pad) / (max - min + 2 * pad) * (bottom - top) };
}

export default function SecurityChart({ code, name, date, factor, custom, showRecent }: Props) {
  const [length, setLength] = useState(60), [cursor, setCursor] = useState<number>();
  const q = useQuery("stocks.chart", {code, date, key:factor.key, custom}, 300000);
  const title=name||q.data?.name;
  const points: Point[] = (q.data?.rows || []).slice(-length);
  const closes = points.filter(p => !p.invalid_price).flatMap(p => [p.high, p.low].filter(finite).map(Number));
  const values = points.map(p => p.value).filter(finite).map(Number);
  const price = scale(closes, 23, 157), line = scale(values, 191, 251);
  const left = 55, width = 495, dx = width / Math.max(1, points.length), x = (i: number) => left + (i + .5) * dx;
  const index = Math.min(cursor ?? points.length - 1, points.length - 1), current = points[index];
  let path = "";
  points.forEach((p,i) => { if(finite(p.value)) path += (i && finite(points[i-1].value) ? "L" : "M") + x(i) + " " + line.y(Number(p.value)) + " "; });
  return <section className="sel-panel chart-panel" aria-label="个股走势">
    <header><div><h3>{title || code} {title && <small>{code}</small>}</h3><small>日 K · 不复权</small></div>
      <Segmented size="small" aria-label="显示交易日" options={[{label:"20 日",value:20},{label:"60 日",value:60}]} value={length} onChange={v=>{setLength(Number(v));setCursor(undefined);}}/></header>
    {showRecent && q.data && !q.error && <section className="fw-findings"><p>{date} 当日因子值 <b>{number(points.find(p => p.day === date)?.value, 6)} {factor.unit}</b></p>
      {points.length > 0 && <table><caption>最近五个交易日 · 缺值显示为 —</caption>
        <thead><tr><th>交易日</th><th>收盘价（元）</th><th>{factor.name} {factor.unit}</th></tr></thead>
        <tbody>{points.slice(-5).reverse().map(p => <tr key={p.day}><th scope="row">{p.day}</th><td>{p.invalid_price ? "价格异常" : number(p.close, 4)}</td><td>{number(p.value, 6)}</td></tr>)}</tbody></table>}</section>}
    {points.some(p => p.invalid_price) && <p role="status">开高低收异常的交易日跳过 K 线，逐日查看可核对原始价格。</p>}
    {q.error ? <Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>}/> : !q.data ? <Spin/> : !closes.length ? <Empty description="该证券在所选区间缺少日线"/> : <>
      <div className="ohlc"><strong>{current?.day}{current?.invalid_price ? " · 价格异常" : ""}</strong>{[["开",current?.open],["高",current?.high],["低",current?.low],["收",current?.close]].map(([k,v])=><span key={k}>{k} {number(v)}</span>)}</div>
      <svg className="price-plot" viewBox="0 0 565 280" tabIndex={0} role="img" aria-label="日K和因子走势，左右键逐日查看"
        onPointerMove={e=>{const rect=e.currentTarget.getBoundingClientRect();const pos=(e.clientX-rect.left)/rect.width*565;setCursor(Math.max(0,Math.min(points.length-1,Math.floor((pos-left)/dx))));}}
        onPointerLeave={()=>setCursor(undefined)} onKeyDown={e=>{if(["ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();setCursor(Math.max(0,Math.min(points.length-1,index+(e.key==="ArrowLeft"?-1:1))));}}}>
        {[price.max,(price.max+price.min)/2,price.min].map((v,i)=><g key={i}><line className="grid" x1={left} x2={550} y1={price.y(v)} y2={price.y(v)}/><text x={49} y={price.y(v)+3} textAnchor="end">{number(v)}</text></g>)}
        {points.map((p,i)=>!p.invalid_price && [p.open,p.high,p.low,p.close].every(finite) && <g key={p.day} className={Number(p.close)>=Number(p.open)?"rising":"falling"}>
          <line x1={x(i)} x2={x(i)} y1={price.y(Number(p.high))} y2={price.y(Number(p.low))}/>
          <rect x={x(i)-dx*.32} width={dx*.64} y={Math.min(price.y(Number(p.open)),price.y(Number(p.close)))} height={Math.max(1,Math.abs(price.y(Number(p.open))-price.y(Number(p.close))))}/></g>)}
        <text x={left} y={179} className="plot-label">{label(factor)}　{number(current?.value,4)}</text>
        {values.length>0 ? <>{[line.min,line.max].map((v,i)=><g key={i}><line className="grid" x1={left} x2={550} y1={line.y(v)} y2={line.y(v)}/><text x={49} y={line.y(v)+3} textAnchor="end">{number(v)}</text></g>)}<path d={path} className="factor-line"/>
          {points.map((p,i)=>finite(p.value) && (!i||!finite(points[i-1].value)) && (i===points.length-1||!finite(points[i+1].value)) && <circle key={i} cx={x(i)} cy={line.y(Number(p.value))} r={2} className="factor-dot"/>)}</> : <text x={left} y={225}>区间内无有效因子值</text>}
        {current && <line className="crosshair" x1={x(index)} x2={x(index)} y1={17} y2={254}/>}
        <text x={left} y={273}>{points[0]?.day}</text><text x={550} y={273} textAnchor="end">{points.at(-1)?.day}</text>
      </svg></>}
  </section>;
}
