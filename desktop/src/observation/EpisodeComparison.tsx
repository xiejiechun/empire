import { useState } from "react";
import { Button, Checkbox, Input, Segmented, Select } from "antd";


import { Trajectory, period, type Episode } from "./EpisodeTrajectory";
import { oniWindow } from "./model";
export type Catalog={first:string;through:string;retrieved:string;source:string;seasons:number;events:Episode[];stocks:{code:string;name:string;group:string}[]};
const rate=(n:number|undefined)=>n===undefined?"—":(n>0?"+":"")+n.toFixed(2)+"%";
export function nearestEpisodes(events:Episode[],anchor:Episode){
  return events.filter(e=>e.last<anchor.start && e.values.length>=anchor.values.length)
    .map(e=>({event:e,distance:Math.sqrt(anchor.values.reduce((sum,v,i)=>sum+(v-e.values[i])**2,0)/anchor.values.length)}))
    .sort((one,two)=>one.distance-two.distance).slice(0,3);
}
export function EpisodeComparison({catalog:c,initialRight}:{catalog:Catalog;initialRight?:string}){
  const [left,setLeft]=useState(""),[right,setRight]=useState(initialRight??"");
  const [aligned,setAligned]=useState(true),[filter,setFilter]=useState(""),[both,setBoth]=useState(false);
  const events=[...c.events].reverse();
  if(events.length<2)return <p>归档内可比事件不足两轮。</p>;
  const a=events.find(e=>e.start===left)??events[0];
  const b=events.find(e=>e.start===right && e!==a)??events.find(e=>e.start==="2014-10" && e!==a)??events.find(e=>e!==a)!;
  const shared=Math.min(a.values.length,b.values.length);
  const windowIndex=(e:Episode)=>(aligned?shared:e.values.length)-1;
  const aw=a.windows[windowIndex(a)],bw=b.windows[windowIndex(b)];
  const comparable=c.stocks.filter(s=>aw.returns[s.code]!=null && bw.returns[s.code]!=null);
  const visible=events.filter(e=>e.months.some(m=>m.includes(filter.trim())));
  const nearest=nearestEpisodes(events,a);
  function picker(label:string,current:Episode,other:Episode,change:(s:string)=>void){
    return <div><label>{label}</label><Select aria-label={label} value={current.start} onChange={change}
      options={events.map(e=>({value:e.start,label:period(e),disabled:e===other}))}/>
      <p>{aligned?"阶段峰值":"已观测峰值"} <strong>+{Math.max(...current.values.slice(0,windowIndex(current)+1)).toFixed(2)}°C</strong>　读数 {windowIndex(current)+1} · {oniWindow(current.months[windowIndex(current)])}</p></div>;
  }
  return <div className="enso-history"><header><h3>历次暖事件对照</h3><small>{c.first} 至 {c.through} · {c.seasons} 个月度读数 · {events.length} 轮</small></header>
    <p>采用 NOAA/CPC 海洋尼诺指数（ONI）。三个月滑动平均按中心月标记，每月更新一次，连续至少五个读数达到 +0.5°C（按一位小数）列入名录。末端仍达标的轮次标为“截至”。</p>
    <div className="enso-horizon"><Segmented aria-label="对照口径" value={aligned?"aligned":"all"} onChange={v=>setAligned(v==="aligned")} options={[{label:"同阶段",value:"aligned"},{label:"各轮全程",value:"all"}]}/>
      <span>{aligned?"两轮均取前 "+shared+" 个月度读数，股价区间同步截取。":"各轮取全部已观测读数；仍在持续的事件只算到最新中心月。"}</span></div>
    <div className="enso-compare-picks">{picker("观察轮次",a,b,setLeft)}{picker("对照轮次",b,a,setRight)}</div>
    <div className="enso-nearest"><strong>相似历史轮次</strong><small>比较前 {a.values.length} 个 ONI 读数，均方根差越小越接近。</small>
      {nearest.map(({event,distance})=><Button size="small" key={event.start} onClick={()=>{setRight(event.start);setAligned(true);}}>{event.start} 起 · {distance.toFixed(2)}°C</Button>)}
      {!nearest.length && <small>此前没有具备相同观测长度的完整轮次。</small>}</div>
    <div className="enso-compare-grid"><Trajectory key={a.start+b.start+aligned} a={a} b={b} aligned={aligned}/><div className="enso-ledger"><div className="enso-ledger-tools"><h4>事件名录 <small>{visible.length} / {events.length}</small></h4><Input size="small" allowClear aria-label="按年份筛选事件" placeholder="输入年份" value={filter} onChange={e=>setFilter(e.target.value)}/></div><div><table><thead><tr><th>起止中心月</th><th>峰值 °C</th><th>达标读数</th></tr></thead><tbody>
      {visible.map(e=><tr key={e.start}><td><button aria-pressed={e===a} onClick={()=>{if(e===b)setRight(a.start);setLeft(e.start);}}>{period(e)}</button></td><td>{e.peak.toFixed(2)}</td><td>{e.values.length}</td></tr>)}{!visible.length && <tr><td colSpan={3}>该时段无匹配事件</td></tr>}</tbody></table></div></div></div>
    <details className="enso-equity-pair"><summary>对照两轮期间的专题个股行情</summary>
      <p>按各轮首个中心月首个交易日到末个中心月最后交易日的不复权收盘计算。使用今日专题名单回看，仅作同期比较；任一端缺报价显示“—”。</p>
      <p>观察轮次 {a.first_session??"无日历"} 至 {aw.last_session??"无日历"}　·　对照轮次 {b.first_session??"无日历"} 至 {bw.last_session??"无日历"}</p>
      <Checkbox checked={both} onChange={e=>setBoth(e.target.checked)}>只看两轮均有报价（{comparable.length} / {c.stocks.length}）</Checkbox>
      <table><thead><tr><th>关联股票</th><th>观察主线</th><th>{a.start} 起</th><th>{b.start} 起</th><th>观察减对照（百分点）</th></tr></thead><tbody>
      {(both?comparable:c.stocks).map(s=><tr key={s.code}><th>{s.name} <small>{s.code}</small></th><td>{s.group}</td><td>{rate(aw.returns[s.code])}</td><td>{rate(bw.returns[s.code])}</td><td>{aw.returns[s.code]!=null && bw.returns[s.code]!=null?(aw.returns[s.code]-bw.returns[s.code]).toFixed(2):"—"}</td></tr>)}
      {both && !comparable.length && <tr><td colSpan={5}>该组合没有两轮均具备首末报价的股票。</td></tr>}</tbody></table></details>
    <small>NOAA/CPC 历史参考版本取于 {c.retrieved}。峰值和曲线保留原序列两位小数。历史修订与第五个达标读数的确认都可能晚于事件起点，不能将回溯日期作为当时的交易信号。来源：{c.source}</small>
  </div>;
}
