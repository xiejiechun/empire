type Price=string|number|null;
export type History={days:string[];baseline:string|null};
export function windowReturn(closes: Price[], length: number) {
  if (closes.length < length) return null;
  const first = Number(closes.at(-length)), last = Number(closes.at(-1));
  return first > 0 && last > 0 ? (last / first - 1) * 100 : null;
}
export function performance(first:Price|undefined,last:Price|undefined){
  if(first==null || last==null || Number(first)<=0)return "—";
  const pct=100*(Number(last)/Number(first)-1);
  return (pct>0?"+":"")+pct.toFixed(2)+"%";
}
export function Trend({closes,days,length}:{closes:Price[];days:string[];length:number}){
  const series=closes.slice(-length),values=series.filter(p=>p!=null).map(Number);
  if(!values.length)return <>—</>;
  const low=Math.min(...values),high=Math.max(...values);
  const x=(i:number)=>3+i*96/Math.max(1,series.length-1);
  const y=(v:number)=>high===low?15:27-(v-low)*24/(high-low);
  const path=series.map((p,i)=>p==null?"":((i===0||series[i-1]==null)?"M":"L")+x(i)+" "+y(Number(p))).join(" ");
  const label=days.slice(-length)[0]+" 至 "+days.at(-1)+"，区间变动 "+performance(series[0],series.at(-1));
  return <div className="equity-trend" title={label}><svg viewBox="0 0 102 30" role="img" aria-label={label}>
    <path d={path} fill="none" stroke="currentColor" strokeWidth="1.7"/>{series.map((v,i)=>v!=null && series[i-1]==null && series[i+1]==null && <circle key={i} cx={x(i)} cy={y(Number(v))} r="1.8" fill="currentColor"/>)}</svg>
    <small>{performance(series[0],series.at(-1))}</small></div>;
}
