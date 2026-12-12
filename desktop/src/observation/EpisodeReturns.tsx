import { useState } from "react";
import { Alert, Button, Segmented, Select, Spin } from "antd";
import { useQuery } from "../api";
import { OniWindowGuide } from "./OniWindowGuide";
import "./episode-returns.css";

type Anchor = "onset" | "fifth" | "matched";
type Group = {name:string; n:number; change:number|null; excess:number|null};
type EpisodeRow = {
  start:string; last:string; ongoing:boolean; entry:string|null; exit:string|null; issue:string|null;
  anchor_month:string; end_month:string;
  benchmark:number|null; groups:Group[]; stocks:Record<string,{value:number|null;reason:string|null}>;
};
type Study = {
  anchor:Anchor; months:number; season:number; retrieved:string; cutoff:string; rows:EpisodeRow[];
  summary:{name:string;change:number|null;excess:number|null;up:number;count:number;beat:number;paired:number}[];
  stocks:{code:string;name:string;group:string}[];
};
const pct = (value:number|null, unit="%") => value===null ? "—" : (value>0?"+":"")+value.toFixed(1)+unit;
const fraction = (v:number,n:number) => n ? v+" / "+n : "—";

function Examples({study,rows,row,setPick,group,setGroup,open,setOpen}:{
  study:Study; rows:EpisodeRow[]; row:EpisodeRow; setPick:(v:string)=>void; group:string; setGroup:(v:string)=>void;
  open:boolean; setOpen:(v:boolean)=>void;
}) {
  const stocks=study.stocks.filter(s=>!group || s.group===group);
  return <details className="episode-examples" open={open} onToggle={e=>setOpen(e.currentTarget.open)}><summary>查看每轮事件和个股涨跌</summary>
    <div className="episode-table episode-matrix"><table><thead><tr><th>首个达标中心月</th>
      {study.summary.map(g=><th key={g.name}>{g.name.split(" · ")[0]}</th>)}<th>沪深 300</th></tr></thead>
      <tbody>{rows.map(r=><tr key={r.start}>
        <th><button onClick={()=>setPick(r.start)} aria-pressed={row.start===r.start}>{r.start}{r.ongoing?"（本轮）":""}</button></th>
        {r.issue?<td colSpan={r.groups.length+1}>{r.issue==="交易日历缺失"?"该窗口无可用交易日历":r.issue}</td>:<>
          {r.groups.map(g=><td key={g.name} title={g.name+" · 有效 "+g.n+" 只"}>{pct(g.change)} <small>({g.n}只)</small></td>)}<td>{pct(r.benchmark)}</td></>}
      </tr>)}</tbody></table></div>
    <div className="episode-controls">
      <label>查看主线<Select aria-label="查看历史主线" value={group} onChange={setGroup} options={[
        {value:"",label:"全部主线"},...study.summary.map(g=>({value:g.name,label:g.name}))]}/></label>
    </div>
    <p>{row.start} 起的暖事件　·　{row.entry??"无起点交易日"} 至 {row.exit??row.end_month.slice(0,7)+" 月末"}　·　沪深 300 {pct(row.benchmark)} {row.issue && "　·　"+row.issue}</p>
    <div className="episode-table"><table><thead><tr><th>关联股票</th><th>复权涨跌</th><th>相对指数（百分点）</th><th>数据说明</th></tr></thead>
      <tbody>{stocks.map(s=>{const result=row.stocks[s.code];return <tr key={s.code}>
        <th>{s.name} <small>{s.code}</small></th><td>{pct(result.value)}</td>
        <td>{pct(result.value!==null && row.benchmark!==null?result.value-row.benchmark:null,"")}</td>
        <td>{result.reason??s.group}</td></tr>;})}</tbody></table></div>
  </details>;
}

export function EpisodeReturns({refresh}:{refresh:number}) {
  const [anchor,setAnchor]=useState<Anchor>("onset"), [months,setMonths]=useState(6);
  const [pick,setPick]=useState(""), [group,setGroup]=useState(""), [open,setOpen]=useState(false);
  const query=useQuery("observation.episodeReturns",{anchor,months},null,true,"observation.query",refresh);
  const data=query.data as Study|undefined;
  const study=data?.anchor===anchor && data.months===months ? data : undefined;
  const rows=study?[...study.rows].reverse():[];
  const row=rows.find(r=>r.start===pick)??rows.find(r=>r.ongoing)??rows[0];
  return <section className="episode-returns" aria-label="厄尔尼诺后的A股表现">
    <header><small>厄尔尼诺 · 历史事件研究</small><h2>暖事件发生后，哪些 A 股题材走强？</h2></header>
    <div className="episode-controls">
      <label>从何时起算<Segmented<Anchor> aria-label="事件起算点" value={anchor} onChange={setAnchor}
        options={[{value:"onset",label:"首个达标读数"},{value:"fifth",label:"连续 5 个读数达标"},{value:"matched",label:"与本轮同阶段"}]}/></label>
      <label>此后观察股票收益<Segmented aria-label="后续观察期" value={months} onChange={setMonths}
        options={[1,3,6,12].map(n=>({value:n,label:n+" 个月"}))}/></label>
    </div>
    {query.error?<Alert type="error" title={query.error} action={<Button onClick={query.refresh}>重试</Button>}/>:
      !study?<Spin/>:!row?<p>当前 ONI 参考序列缺少可比轮次。</p>:<>
      <div className="oni-pick"><label>查看单轮日期和明细 <Select aria-label="选择历史事件" value={row.start} onChange={setPick}
        options={rows.map(r=>({value:r.start,label:r.start+" 至 "+r.last+(r.ongoing?"（本轮）":"")}))}/></label><small>
          {pick && pick!==row.start?"原选的 "+pick+" 事件不足 "+study.season+" 个达标读数，现展示 "+row.start+" 起的事件。":"年份按首末达标读数的中心月标记"}</small></div>
      <OniWindowGuide start={row.start} anchorMonth={row.anchor_month} number={study.season} entry={row.entry}
        exit={row.exit} endMonth={row.end_month} cutoff={study.cutoff} months={months}/>
      <h3>已结束事件的主线表现</h3>
      <div className="episode-table"><table><thead><tr><th>专题主线</th><th>涨跌中位数</th><th>上涨 / 有效轮次</th>
        <th>相对沪深 300 中位数</th><th>跑赢 / 可比轮次</th></tr></thead><tbody>
        {study.summary.map(g=><tr key={g.name}><th>{g.name}</th><td className={g.change===null?"":g.change>0?"rc-positive":"rc-negative"}>{pct(g.change)}</td>
          <td>{fraction(g.up,g.count)}</td><td>{pct(g.excess," 个百分点")}</td><td>{fraction(g.beat,g.paired)}</td></tr>)}
      </tbody></table></div>
      <p className="episode-note">每轮至少两只有效个股才计算主线中位数，再对历次事件等权取中位数。市场基准缺失的轮次只参与绝对涨跌统计。</p>
      <Examples study={study} row={row} rows={rows} setPick={setPick} group={group} setGroup={setGroup} open={open} setOpen={setOpen}/>
      <details><summary>起算日、样本和收益口径</summary>
        <p>NOAA/CPC ONI 取自 {study.retrieved} 的本地历史序列。每个读数是连续三个月的海温距平平均值，以中间的月份标记。连续五个读数达到 +0.5°C（保留一位小数）覆盖七个自然月，才列入名录。股票从所选读数覆盖的最后一个月的末个交易日收盘起算。首个达标点是事后识别的，各机构当时发布通报的日期可能更晚。</p>
        <p>按当前图谱的 18 只股票回看，其上市状态、主营业务和代表性会随年份变化。远航版日线及权息按各窗口校验，复权考虑现金分红、送转和配股。沪深 300 使用价格指数，不含分红再投资。相对涨跌为同轮两者之差，未扣税费。缺首末报价或复权校验失败的个股留空，逐股可查原因。不同窗口有效样本可能不同。</p>
      </details>
    </>}
  </section>;
}
