import { useMemo, useState } from "react";
import { Alert, Button, DatePicker, Empty, Radio, Segmented, Spin } from "antd";
import { useQuery } from "../api";
import { CandlePlot, percent, type Bar, type PercentScale } from "./CandlePlot";

interface Quote {day:string; ohlc:(number|null)[]|null; valid:boolean; change:number|null;gap:number|null;session_move:number|null}
interface Slot {us:Quote|null; cn:Quote|null; target:string|null; paired:boolean}
interface Windows {following:Slot[]; same:Slot[]; pending:Slot[]}
type Alignment="following"|"same";
type Side="us"|"cn";
type Props={forecast:boolean;symbol:string; code:string; name:string; refresh:number};

function candle(slot:Slot, side:Side):Bar {
  const q=slot[side];
  if (!q) return ["—",side==="us"?"无对应美股日线":slot.target?"同一休市窗口，A 股见 "+slot.target:"暂无对应 A 股日线"];
  const v=q.ohlc;
  if (!v) return [q.day,"行情缺失"];
  if (!q.valid) return [q.day,"异常原值（开高低收）"+v.map(n=>n??"—").join(" / ")];
  return [q.day,v[0]!,v[1]!,v[2]!,v[3]!];
}

function compare(rows:Slot[]) {
  const pairs=rows.filter(r=>r.paired && r.us?.change!=null && r.cn?.change!=null);
  const moving=pairs.filter(r=>r.us!.change!==0 && r.cn!.change!==0);
  const agree=moving.filter(r=>r.us!.change!*r.cn!.change!>0).length;
  const n=pairs.length;
  const mean=(key:Side)=>pairs.reduce((sum,r)=>sum+r[key]!.change!,0)/n;
  const a=mean("us"), b=mean("cn");
  let cov=0, vx=0, vy=0;
  for(const p of pairs){const x=p.us!.change!-a,y=p.cn!.change!-b;cov+=x*y;vx+=x*x;vy+=y*y;}
  return {n,agree,moving:moving.length, corr:n>=3 && vx>0 && vy>0 ? cov/Math.sqrt(vx*vy):null};
}

function sharedScales(rows:Slot[]):Record<Side,PercentScale>|null {
  const first=rows.find(r=>r.us?.valid && r.cn?.valid);
  if(!first) return null;
  const bases={us:first.us!.ohlc![3]!,cn:first.cn!.ohlc![3]!};
  let min=0,max=0;
  for(const r of rows) for(const side of ["us","cn"] as const){
    const q=r[side];
    if(q?.valid){min=Math.min(min,(q.ohlc![2]!/bases[side]-1)*100);max=Math.max(max,(q.ohlc![1]!/bases[side]-1)*100);}
  }
  if(max===min){max+=1;min-=1;}
  return {us:{min,max,base:bases.us},cn:{min,max,base:bases.cn}};
}

function EventDays({rows,select}:{rows:Slot[];select:(i:number)=>void}) {
  const events=useMemo(()=>rows.flatMap((r,i)=>r.us?.change==null?[]:[{i,us:r.us,move:r.us.change,cn:r.cn,paired:r.paired}])
    .sort((a,b)=>Math.abs(b.move)-Math.abs(a.move)||b.i-a.i).slice(0,5),[rows]);
  return <details className="op-events"><summary>复盘窗口内美股涨跌幅最大的交易日</summary>
    {events.length ? <div className="oc-scroll"><table><thead><tr><th>美股交易日</th><th>美股涨跌</th><th>A 股交易日</th><th>开盘较前收</th><th>A 股收盘涨跌</th></tr></thead>
      <tbody>{events.map(e=><tr key={e.i}><th><button onClick={()=>select(e.i)}>{e.us.day}</button></th>
        <td>{percent(e.move)}</td><td>{e.cn?.day??"—"}{!e.paired && "（未单独配对）"}</td>
        <td>{e.cn?.gap!=null?percent(e.cn.gap):"—"}</td><td>{e.cn?.change!=null?percent(e.cn.change):"—"}</td></tr>)}</tbody></table></div> :
      <p>本窗口缺少有效的美股日涨跌。</p>}</details>;
}

function LinkedCharts({rows,symbol,name,relative,align}:{rows:Slot[];align:Alignment;symbol:string;name:string;relative:boolean}){
  const [cursor,setCursor]=useState<number|null>(null);
  const latestPair=rows.map(r=>Boolean(r.us?.valid && r.cn?.valid)).lastIndexOf(true);
  const index=Math.min(rows.length-1,cursor??(rows.length-1));
  const data=useMemo(()=>({us:rows.map(r=>candle(r,"us")),cn:rows.map(r=>candle(r,"cn")),
    stats:compare(rows),scales:sharedScales(rows)}),[rows]);
  if(!rows.length) return <Empty description="所选日期范围没有归档日线"/>;
  const {n,agree,moving,corr}=data.stats;
  const {cn,us}=rows[index];
  const link={offset:index,select:setCursor,dateLabels:true};
  return <><div className="op-plots">{(["us","cn"] as const).map(side=>{
    const isUS=side==="us",title=isUS?symbol:name,q=rows[index][side];
    return <article key={side}><header><div><small>{isUS?"美股 · 美东交易日":"A 股 · 北京交易日"}</small><h3>{title}</h3></div>
      <div><strong>{q?.change!=null?percent(q.change):"—"}</strong><small>收盘日变动</small></div></header>
      <CandlePlot title={title} bars={data[side]} bands={[]} span={[0,rows.length-1]} linked={link}
        scale={relative && data.scales?data.scales[side]:undefined} emptyLabel="该区间没有有效日 K"/>
      <small>{relative && data.scales?"共同基准日收盘变动（%）":isUS?"纵轴 · 美元":"纵轴 · 人民币元"}</small>
    </article>;
  })}</div><div className="op-response"><strong>美东 {us?.day??"—"} {align==="same"?"·":"→"} A 股 {cn?.day??"未配对"}</strong>
      <span>开盘较前收 <b>{cn?.gap!=null?percent(cn.gap):"—"}</b></span>
      <span>收盘较开盘 <b>{cn?.session_move!=null?percent(cn.session_move):"—"}</b></span>
      <Button size="small" disabled={latestPair<0 || index===latestPair} onClick={()=>setCursor(latestPair)}>最近双方有价</Button>
      <Button size="small" disabled={index===rows.length-1} onClick={()=>setCursor(rows.length-1)}>最新一列</Button></div><div className="op-stats"><span>有效配对 <b>{n}</b> / {rows.length} 列</span>
      <span>同向 <b>{moving?Math.round(100*agree/moving)+"%":"—"}</b>（{agree}/{moving}）</span>
      <span>涨跌幅相关系数 <b>{corr==null?"—":corr.toFixed(2)}</b></span>
      {relative && !data.scales && <span>缺共同基准，显示原价</span>}</div><EventDays rows={rows} select={setCursor}/></>;
}

function ChartData({symbol,code,name,end,refresh,length,align,relative,forecast}:Props & {end:string;length:number;align:Alignment;relative:boolean}){
  const q=useQuery("observation.overseasPair",{symbol,code,end},null,true,"observation.query",refresh);
  const rows=useMemo(()=>{
    const windows:Windows|undefined=q.data;
    if(!windows) return [];
    const includePending=forecast && !end && align==="following";
    const slots=includePending ? [...windows.following,...windows.pending] : windows[align];
    return slots.slice(-length);
  },[q.data,align,length,forecast,end]);
  if(q.error) return <Alert type="error" title={q.error}/>;
  if(!q.data) return <Spin/>;
  return <LinkedCharts align={align} key={align+length+forecast} rows={rows} symbol={symbol} name={name} relative={relative}/>;
}

export function PairCandles(props:Props) {
  const [length,setLength]=useState(60),[align,setAlign]=useState<Alignment>("following");
  const [relative,setRelative]=useState(false),[end,setEnd]=useState("");
  return <section className="op-chart" aria-label="跨市场日 K 对照">
    <div className="op-chart-tools"><h3>联动日 K</h3>
      <Segmented aria-label="配对方式" options={[{value:"following",label:"美股 → 下一 A 股交易日"},{value:"same",label:"同日历日期"}]}
        value={align} onChange={v=>setAlign(v as Alignment)}/>
      <Segmented aria-label="观察窗口" options={[20,60,120].map(v=>({value:v,label:v+" 列"}))} value={length} onChange={setLength}/>
      <Radio.Group size="small" aria-label="纵轴" value={relative} onChange={e=>setRelative(e.target.value)}
        options={[{label:"原价",value:false},{label:"同尺度 %",value:true}]} optionType="button"/>
      <DatePicker aria-label="观察截止日期" placeholder="截至最新" onChange={v=>setEnd(v?.format("YYYY-MM-DD")??"")}/></div>
    {align==="same" && <p className="op-asof">同日历日期下 A 股先收盘，美股随后收盘。此处仅作日期对照。</p>}
    {end && <p className="op-asof">行情截至 {end}，产业映射与下方财务资料按当前归档展示。</p>}
    {align==="following" && props.forecast && !end && <p className="op-asof">前瞻列仅显示 A 股收盘后新增的美股日线，A 股响应待收盘。</p>}
    <ChartData key={props.symbol+props.code+end} {...props} end={end} align={align} length={length} relative={relative}/>
    <details><summary>对齐与统计口径</summary><p>两图游标联动，支持鼠标和左右方向键。次日模式将美股收盘对照随后首个 A 股交易日。收盘复盘与历史截止日期按该 A 股交易日北京时间 14:59:59 截断美股日线。长假期间美股逐根显示，A 股只在最后一列显示一次。同日期模式下，A 股先收盘。境内日历缺失时保留未配对列。美股交易日取核心池有日线的日期。</p>
      <p>同尺度以窗口首个双方有效收盘为基准。统计使用相邻本市场有效交易日的收盘涨跌，只计一对一配对；同向比例排除平盘，相关系数至少需要三组且双方有波动。A 股为不复权行情，美股复权口径待核实，拆股和除权可能影响结果。历史窗口沿用当前产业映射。</p></details>
  </section>;
}
