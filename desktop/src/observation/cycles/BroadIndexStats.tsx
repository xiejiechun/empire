import broadIndices from "./broadIndices.json";

export function changePct(start: number, end: number) {
  return (end / start - 1) * 100;
}

export default function BroadIndexStats() {
  return <article className="cycle-panel"><h3>宽基指数 · 2026-11-27</h3>
    <p>宽基表引用《深跌之后》固定样本。周涨跌与周振幅均以 11 月 20 日收盘为基准。周内最高、最低取 11 月 23 至 27 日盘中价格，单日涨跌与振幅以 11 月 26 日收盘为基准。</p>
    <div className="cycle-table-scroll"><table><thead><tr>{["指数","周涨跌","周振幅","单日涨跌","单日振幅","计算依据"].map(h=><th key={h}>{h}</th>)}</tr></thead>
      <tbody>{broadIndices.map(({name,code,series})=>{
        const [base,...week] = series;
        const end = week[week.length-1], previous = week[week.length-2];
        const high = week.reduce((a,b)=> a.high >= b.high ? a : b);
        const low = week.reduce((a,b)=> a.low <= b.low ? a : b);
        const stats = [changePct(base.close,end.close),(high.high-low.low)/base.close*100,
          changePct(previous.close,end.close),(end.high-end.low)/previous.close*100];
        return <tr key={code}><th>{name}<br/><small>{code}</small></th>
          {stats.map((v,i)=><td key={i}>{v.toFixed(2)}%</td>)}
          <td><details><summary>查看点位</summary><p>{base.date} 收盘 {base.close}；{previous.date} 收盘 {previous.close}；{end.date} 收盘 {end.close}、最高 {end.high}、最低 {end.low}。</p>
            <p>周内最高 {high.high}（{high.date}），最低 {low.low}（{low.date}）。</p></details></td></tr>;
      })}</tbody></table></div></article>;
}
