import { Alert, Button, Spin } from "antd";
import { useQuery } from "../api";

type Interval = { event:string; entry:string|null; end:string; value:number|null; reason:string|null };
type Remaining = {
  issue?:string; day:string; season:number; elapsed:number; anchor:string; horizon:string|null; target_month:string;
  count:number; up:number; typical:number|null; worst:number|null; rows:Interval[];
};
export const pct = (n:number|null) => n == null ? "—" : (n>0?"+":"")+n.toFixed(1)+"%";

export function RemainingWindow({code,day,refresh}:{code:string;day?:string;refresh:number}) {
  const q=useQuery("observation.remainingReturns",{code},null,true,"observation.query",refresh);
  const data=q.data as Remaining|undefined;
  return <section className="remaining-window" aria-label="历史剩余空间">
    <h4>从本次收盘到半年窗口末</h4>
    {q.error?<Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>}/>:
      !data?<Spin size="small"/>:data.issue?<p>{data.issue}</p>:data.day!==day?<p>行情日期已变化，请刷新专题。</p>:<>
      <small>{day} 至 {data.horizon??data.target_month+" 月末"} · 第 {data.season} 个海温读数，起算后第 {data.elapsed} 个交易日</small>
      <div className="remaining-numbers">
        <div><span>历史剩余收益中位数</span><strong>{pct(data.typical)}</strong></div>
        <div><span>上涨 / 有效轮次</span><b>{data.up} / {data.count}</b></div>
        <div><span>样本中最低收益</span><b>{pct(data.worst)}</b></div>
      </div>
      {data.count<3 && <p>有效历史少于 3 轮，暂不展示收益中位数。</p>}
      <details><summary>逐轮收益与缺数原因</summary>
        <p>对齐历次事件同一读数和已过交易日，从该日收盘算到各轮原定半年末。按权息复权。样本最低值只描述已发生的结果。</p>
        <table><thead><tr><th>事件中心月</th><th>对齐收盘</th><th>窗口终点</th><th>复权收益</th></tr></thead>
          <tbody>{data.rows.map(r=><tr key={r.event}><td>{r.event}</td><td>{r.entry??"—"}</td>
            <td>{r.end}</td><td>{r.value===null?r.reason:pct(r.value)}</td></tr>)}</tbody></table>
      </details></>}
  </section>;
}
