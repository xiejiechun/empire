import { pct, priceAt, type Remaining, type Study } from "./enso-investment";

export function RemainingWindow({row, period}:{row:Study; period:Remaining}) {
  const data = row.history;
  if (!data) return null;
  const {typical, up, count, worst, scenarios} = data;
  const comparable = row.assessment?.comparable;
  return <section className="remaining-window" aria-label="历史剩余空间">
    <h4>从本次收盘到半年窗口末</h4>
    <small>{period.day} 至 {period.horizon??period.target_month+" 月末"} · 第 {period.season} 个海温读数，起算后第 {period.elapsed} 个交易日</small>
    <div className="remaining-numbers">
      <div><span>历史剩余收益中位数</span><strong>{pct(typical,2)}</strong>
        {typical!=null && <small>折合 {priceAt(row.stock.price,typical)}</small>}</div>
      <div><span>上涨 / 有效轮次</span><b>{up} / {count}</b></div>
      <div><span>样本中最低收益</span><b>{pct(worst,2)}</b>
        {worst!=null && <small>折合 {priceAt(row.stock.price,worst)}</small>}</div>
    </div>
    {count<3 && <p>有效历史少于 3 轮，暂不展示收益中位数。</p>}
    {comparable && data.paired_count>=3 && <div className="comparable-episodes">
      <b>同期累计涨幅达到本轮水平的 {comparable.count} 轮</b>
      {comparable.median!=null ? <p>此后 {comparable.up} 轮上涨，剩余收益中位 <strong>{pct(comparable.median,2)}</strong>，最低 {pct(comparable.worst,2)}。</p> :
        <p>可比轮次不足 3 轮，暂不计算这组中位数。</p>}
    </div>}
    {row.assessment?.conflict && <p className="scenario-conflict">两组历史方向相反。从同一参考价到厄尔尼诺同阶段中位的空间为 {pct(row.assessment.episode)}，到近五年同期限中位为 {pct(row.assessment.middle)}。需要更多经营数据验证。</p>}
    {"issue" in scenarios ? <p>情景暂缺 · {scenarios.issue}</p> :
      <p>近五年有 {scenarios.count} 个有效的 {period.holding} 交易日窗口。窗口相互重叠，极端涨跌可能超出表中范围。</p>}
    <details><summary>逐轮收益与缺数原因</summary>
      <p>从每轮同一读数覆盖月末起算。前段收益截至对齐日，剩余收益从对齐收盘算到原定半年末。前后两段均有数据、前段收益不低于本轮的轮次标为“可比”。本轮盘中计入最新成交变化，历史取收盘。</p>
      <div className="interval-table" tabIndex={0} role="region" aria-label="逐轮复权收益">
        <table aria-label="历次厄尔尼诺对齐前后的复权收益"><thead><tr><th scope="col">事件中心月</th>
          <th scope="col">起算日</th><th scope="col">对齐日</th><th scope="col">前段收益</th>
          <th scope="col">窗口终点</th><th scope="col">剩余收益</th></tr></thead>
          <tbody>{data.rows.map(r=><tr key={r.event}><th scope="row">{r.event}
            {comparable?.matches.includes(r) && <span className="episode-match">可比</span>}</th>
            <td>{r.anchor}</td><td>{r.entry??"—"}</td><td>{r.prior==null?r.prior_reason:pct(r.prior,2)}</td>
            <td>{r.end}</td><td>{r.value===null?r.reason:pct(r.value,2)}</td></tr>)}</tbody></table>
      </div>
    </details>
  </section>;
}
