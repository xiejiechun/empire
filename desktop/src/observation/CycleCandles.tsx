import { useMemo, useState } from "react";
import { Alert, Button, Segmented, Select, Slider, Spin } from "antd";
import { useQuery } from "../api";
import { CandlePlot, Overview, cycleBands, isCandle, percent, type Bar, type Band, type Cycle, type Span } from "./CandlePlot";
import type { Report } from "./ThemeObservation";
import { AlignedCandles } from "./AlignedCandles";

type Series={code:string; bars:Bar[]; anchor:string; verified_from:string; missing_actions:string[]; cycles:Cycle[]; through:string; retrieved:string};
type Stock=Report["rows"][number];
const titleOf=(c:Cycle)=>c.start+" 至 "+c.last+(c.ongoing?" · 本轮":"");
function extent(bars:Bar[],band:Band|undefined,after:number):Span {
  return band?[Math.max(0,band.lo-20),Math.min(bars.length-1,band.hi+after)]:[0,bars.length-1];
}
function CycleReading({bars,band}:{bars:Bar[];band:Band}) {
  const {cycle:c,lo,hi}=band, first=bars[lo], last=bars[hi];
  const value=first[0]===c.entry && last[0]===c.exit && isCandle(first) && isCandle(last)?(last[4]/first[4]-1)*100:null;
  return <div className="cycle-reading"><span><i className="shade-key"/>{c.ongoing?"本轮已观测区间":"暖事件区间"}　{c.entry} — {c.exit}</span>
    <span>期间涨跌　<b className={value==null?"":value>=0?"to-rise":"to-fall"}>{value==null?"端点缺价":percent(value)}</b></span></div>;
}
function SeriesPanel({series}:{series:Series}) {
  const {bars,cycles}=series;
  const bands=useMemo(()=>cycleBands(bars,cycles),[bars,cycles]);
  const choices=useMemo(()=>bands.slice().reverse().map(b=>({value:b.cycle.start,label:titleOf(b.cycle)})),[bands]);
  const count=useMemo(()=>bars.filter(isCandle).length,[bars]);
  const [pick,setPick]=useState(choices[0]?.value??"all");
  const [compare,setCompare]=useState("");
  const [custom,setCustom]=useState<Span|null>(null);
  const [after,setAfter]=useState(20);
  const [align,setAlign]=useState(false);
  const [requested,setRequested]=useState(60);
  const primary=bands.find(b=>b.cycle.start===pick);
  const secondary=bands.find(b=>b.cycle.start===compare);
  const canAlign=!!primary && !!secondary && bars[primary.lo][0]===primary.cycle.entry && bars[secondary.lo][0]===secondary.cycle.entry;
  const aligned=align && canAlign;
  const horizon=canAlign?Math.min(requested,bars.length-1-Math.max(primary.lo,secondary.lo)):0;
  const span:Span=aligned?[primary.lo,primary.lo+horizon]:custom?
    [Math.min(custom[0],bars.length-1),Math.min(custom[1],bars.length-1)]:extent(bars,primary,after);
  const peerSpan:Span|undefined=secondary?(aligned?[secondary.lo,secondary.lo+horizon]:extent(bars,secondary,after)):undefined;
  function choose(value:string){
    setPick(value);setCustom(null);
    if(compare===value || value==="all")setCompare("");
  }
  const secondaryChoices=choices.filter(o=>o.value!==pick);
  return <div className="series-panel">
    <div className="cycle-tools"><label>事件窗口 <Select aria-label="选择厄尔尼诺周期" value={pick} options={[{value:"all",label:"全部历史"},...choices]} onChange={choose}/></label>
      {primary && !aligned && <Select aria-label="事件后观察时长" value={after} onChange={n=>{setAfter(n);setCustom(null);}}
        options={[{value:20,label:"前后各 20 个交易日"},{value:120,label:"延伸至结束后 120 个交易日"}]}/>}
      {primary && secondaryChoices.length>0 && <Button size="small" aria-pressed={!!secondary} onClick={()=>setCompare(secondary?"":secondaryChoices[0].value)}>{secondary?"关闭对照":"对照另一轮"}</Button>}
      {secondary && <label>对照 <Select aria-label="选择对照周期" value={compare} options={secondaryChoices} onChange={setCompare}/></label>}
    </div>
    {secondary && <div className="comparison-tools">
      <Segmented aria-label="双轮比较方式" value={aligned?"aligned":"whole"} onChange={v=>setAlign(v==="aligned")}
        options={[{label:"各轮全程",value:"whole"},{label:"按交易日对齐",value:"aligned",disabled:!canAlign}]}/>
      {aligned && <Segmented aria-label="对齐交易日数" value={requested} onChange={setRequested}
        options={[20,60,120].map(n=>({value:n,label:"T+"+n}))}/>}
      {!canAlign && <small>有一轮的起点早于该股行情记录，可查看已归档的部分。</small>}
    </div>}
    {aligned && primary && secondary ? <AlignedCandles key={pick+compare+requested} bars={bars} bands={bands} primary={primary}
      secondary={secondary} horizon={horizon} requested={requested}/> : <>
    {secondary && <p className="cycle-scale">两图均前复权至 {series.anchor}，纵轴按各自价格范围显示</p>}
    <div className={secondary?"paired-candles":"single-candles"}><div>
      {primary && <CycleReading bars={bars} band={primary}/>}
      <CandlePlot key={pick} bars={bars} bands={bands} span={span} title="主图"/></div>
      {secondary && peerSpan && <section className="cycle-second"><CycleReading bars={bars} band={secondary}/>
        <CandlePlot key={compare} bars={bars} bands={bands} span={peerSpan} title="对照图"/></section>}
    </div></>}
    <section className="daily-overview"><div className="overview-title"><h4>全历史收盘概览</h4><small>{bars[0][0]} — {series.anchor}　·　{count.toLocaleString("zh-CN")} 根日 K</small>
      <button onClick={()=>choose("all")}>查看全部历史</button></div>
      <Overview bars={bars} bands={bands} span={span} comparison={peerSpan} select={b=>choose(b.cycle.start)}/>
      {!aligned && bars.length>1 && <Slider range min={0} max={bars.length-1} value={span} onChange={range=>setCustom([range[0],range[1]])}
        ariaLabelForHandle={["主图起始交易日","主图结束交易日"]} tooltip={{formatter:i=>bars[i??0]?.[0]}}/>}
      <div className="overview-ranges"><span>主图　{bars[span[0]][0]} — {bars[span[1]][0]}</span>
        {peerSpan && <span>对照　{bars[peerSpan[0]][0]} — {bars[peerSpan[1]][0]}</span>}
        {!aligned && custom && <button onClick={()=>setCustom(null)}>复位主图</button>}</div>
      <div className="overview-foot"><small>{aligned?"点金色区间切换主轮":"点金色区间定位事件，拖动两端调整主图"}</small><small>前复权基准　{series.anchor}</small></div>
    </section>
    {series.missing_actions.length>0 && <p className="cycle-gap" role="note">权息缺口 · {series.missing_actions.at(-1)} 除权日缺少归档报价，{series.verified_from} 起的日 K 可衔接到当前基准。早期区间保留空位。</p>}
    <details className="cycle-method"><summary>周期与复权口径</summary>
      <p>NOAA/CPC ONI 三个月滑动平均按中心月标记，每月更新一次。按一位小数判定，连续至少五个读数达到 +0.5°C 构成一轮。金色区间取首末达标读数各自覆盖的最后一个月的末个交易日。进行中的事件只画到已有观测。历史划分使用修订序列，实际通报可晚于标记日期。</p>
      <p>ONI 本地版本 {series.retrieved}，最新中心月 {series.through}。个股开高低收取自本地远航日线，按归档权息统一前复权至 {series.anchor}。日历上的无报价日留空。期间涨跌取金色区间两端的前复权收盘，两端均有行情才计算。</p>
    </details>
  </div>;
}
export function CycleCandles({stock,day,refresh}:{stock:Stock;day?:string;refresh:number}) {
  const code=stock.unified_code;
  const query=useQuery("observation.stockCycles",{code},null,true,"observation.query",refresh);
  const series=query.data as Series|undefined;
  const delta=stock.change_pct==null?null:Number(stock.change_pct);
  return <section className="stock-chart" aria-label="个股前复权日K">
    <header className="stock-heading"><div><small>{stock.category}</small><h3>{stock.name??code} <span>{code}</span></h3><p>{stock.reason}</p></div>
      <div className="stock-quote"><small>{day??"—"} 收盘 · 元</small><div><strong>{stock.price==null?"—":Number(stock.price).toFixed(2)}</strong>
        <b className={delta==null?"":delta>=0?"to-rise":"to-fall"}>{delta==null?"—":percent(delta)}</b></div></div></header>
    <div className="chart-caption"><h4>前复权日 K</h4><div><span className="up-key">收 ≥ 开</span><span className="down-key">收 &lt; 开</span><span><i className="shade-key"/>厄尔尼诺</span></div></div>
    {query.error?<Alert type="error" title={query.error} action={<Button onClick={query.refresh}>重读行情</Button>}/>:series?.code===code?
      series.bars.length?<SeriesPanel key={code} series={series}/>:<p>尚无已归档行情。</p>:<div className="cycle-loading"><Spin/> 正在读取完整前复权行情…</div>}
  </section>;
}
