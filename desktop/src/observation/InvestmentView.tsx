import { useState } from "react";
import { RemainingWindow, pct } from "./RemainingWindow";
import "./investment-board.css";
import type { Report } from "./ThemeObservation";
import { windowReturn } from "./ThemeTrend";

const horizons = [20, 60] as const;
const signed = (n: number, unit: string) => (n > 0 ? "+" : "") + n.toFixed(2) + unit;
const amount = (n: string | null | undefined) => n == null ? "—" : (Number(n) / 1e8).toFixed(2) + " 亿元";

function study(report: Report) {
  const benchmark = report.investment?.benchmark ?? [];
  return report.rows.map(stock => {
    const windows = horizons.map(n => {
      const change = windowReturn(stock.closes ?? [], n);
      const market = windowReturn(benchmark, n);
      const excess = change !== null && market !== null ? change - market : null;
      return { n, change, market, excess };
    });
    const earnings = stock.earnings;
    const profit = earnings?.net_profit, prior = earnings?.previous_profit;
    const growth = profit != null && Number(prior) > 0 ? (Number(profit) / Number(prior) - 1) * 100 : null;
    const qualified = growth !== null && growth > 0 && windows.every(
      w => w.change !== null && w.change > 0 && w.excess !== null && w.excess > 0);
    const v=stock.valuation;
    const discounted=growth!==null && growth>0 && v?.current!=null && v.median!=null && v.current<v.median;
    const eligible=stock.role!=="成本对照";
    return { stock, windows, growth, qualified:eligible && qualified, discounted:eligible && discounted };
  });
}

type Filter = "全部"|"走势与盈利"|"估值与盈利"|"补充观察";
type Props = {
  report:Report; climate?:string; refresh:number; code:string;
  onSelect:(code:string)=>void; onChart:(code:string)=>void;
};
export function InvestmentView({ report, climate, refresh, code, onSelect, onChart }:Props) {
  const [filter,setFilter]=useState<Filter>("全部");
  const [line,setLine]=useState("");
  const [search,setSearch]=useState("");
  const current=!!report.date && report.date===report.investment?.expected_day;
  const active=current && climate==="持续中";
  const rows=study(report);
  const groups=[...new Set(rows.map(r=>r.stock.category??"其他"))];
  const inLine=rows.filter(r=>!line || r.stock.category===line);
  const filters:Filter[]=["全部","走势与盈利","估值与盈利","补充观察"];
  const matches=(r:typeof rows[number], f:Filter) => f==="全部" ||
    (f==="补充观察"?r.stock.role!=="原图标的":active && (f==="走势与盈利"?r.qualified:r.discounted));
  const priority=(r:typeof rows[number])=> active && r.qualified?0:active && r.discounted?1:2;
  const term=search.trim().toLowerCase();
  const visible=inLine.filter(r=>matches(r,filter) &&
    (r.stock.name+" "+r.stock.unified_code).toLowerCase().includes(term)).sort((a,b)=>priority(a)-priority(b) ||
    (b.windows[1].excess??-Infinity)-(a.windows[1].excess??-Infinity) || a.stock.unified_code.localeCompare(b.stock.unified_code));
  const selected=visible.find(r=>r.stock.unified_code===code)??visible[0];
  const peer=rows.find(r=>r.stock.unified_code===selected?.stock.peer);
  const valuation=selected?.stock.valuation;
  const signal=(r:typeof rows[number])=>r.stock.role==="成本对照"?"成本对照":
    active && r.qualified?"走势与盈利":active && r.discounted?"估值与盈利":"跟踪";
  const status=climate==="已结束"?"本轮已结束":!current?"等待最新收盘行情":
    !climate?"核对气候通报中":!active?"等待气候通报确认":"";
  return <section className="investment-view" aria-label="厄尔尼诺投资机会">
    <header><div><small>五条主线 · 原图 {rows.filter(r=>!r.stock.peer).length} 只 · 补充观察 {rows.filter(r=>r.stock.peer).length} 只</small><h2>投资机会观察</h2></div>
      <div className="investment-date">行情收盘 {report.date??"暂无"}<br/>气候通报 · {climate??"核对中"}</div></header>
    <nav aria-label="选择观察主线" className="opportunity-lines">
      {["",...groups].map(name=><button key={name} aria-pressed={line===name} onClick={()=>setLine(name)}>
        {name?name.split(" · ")[0]:"全部主线"}</button>)}</nav>
    {status && <p className="opportunity-status">{status}，可查已归档行情与经营资料。</p>}
    <div className="investment-body">
      <aside className="investment-list">
        <div className="opportunity-filters" aria-label="筛选观察股">{filters.map(f=><button key={f} aria-pressed={filter===f}
          disabled={!active && (f==="走势与盈利" || f==="估值与盈利")} onClick={()=>setFilter(f)}>
          {f} <b>{inLine.filter(r=>matches(r,f)).length}</b></button>)}</div>
        <input type="search" aria-label="搜索观察股" value={search} placeholder="搜索股票名称或代码" onChange={e=>setSearch(e.target.value)}/>
        <div className="opportunity-roster">{visible.map(r=><button key={r.stock.unified_code}
          aria-pressed={selected?.stock===r.stock} onClick={()=>onSelect(r.stock.unified_code)}>
          <div><b>{r.stock.name??r.stock.unified_code}</b><small>{r.stock.unified_code} · {r.stock.role}</small></div>
          <div><span>{signal(r)}</span><small>60 日 {pct(r.windows[1].change)}</small></div></button>)}
          {!visible.length && <p>这条主线暂无符合当前条件的股票。</p>}</div>
        <small>走势与盈利要求近 20、60 日均上涨并跑赢沪深 300，且归母净利润同比增长。估值与盈利要求利润同比增长、滚动市盈率低于自身近三年中位数。两类可重合，成本对照股单列观察。</small>
      </aside>
      {selected ? <div className="investment-company">
        <div className="investment-stock"><div><small>{selected.stock.category} · {selected.stock.role}</small>
          <h3>{selected.stock.name || selected.stock.unified_code} <small>{selected.stock.unified_code}</small></h3></div>
          <button className="opportunity-chart" onClick={()=>onChart(selected.stock.unified_code)}>查看前复权日 K ↗</button></div>
        <p className="opportunity-reason">{selected.stock.reason}</p>
        {active && (selected.stock.price==null?<p>该股在本次行情日缺少收盘价。</p>:
          <RemainingWindow key={selected.stock.unified_code} code={selected.stock.unified_code} day={report.date} refresh={refresh}/>)}
        <div className="investment-metrics">{selected.windows.map(w=><div key={w.n} title={report.history.days.at(-w.n)+" 至 "+report.date}>
          <small>{w.n} 日股价涨跌</small><strong>{w.change===null?"—":signed(w.change,"%")}</strong>
          <span>沪深 300　{w.market===null?"—":signed(w.market,"%")}</span></div>)}
          <div><small>累计归母净利润同比</small><strong>{selected.growth===null?"—":signed(selected.growth,"%")}</strong>
            <span>{selected.stock.earnings?.report_date ?? "缺少近期已披露报告"}</span></div></div>
        {peer && <div className="opportunity-peer"><strong>原图对照 · {peer.stock.name??peer.stock.unified_code}</strong>
          <span>近 60 日 {pct(peer.windows[1].change)}　归母同比 {pct(peer.growth)}</span>
          <button onClick={()=>{setFilter("全部");setSearch("");onSelect(peer.stock.unified_code);}}>查看对照股</button></div>}
        {selected.stock.operating_update ? <details className="investment-disclosure" key={selected.stock.unified_code}>
          <summary>{selected.stock.operating_update.title}</summary>
          <p>{selected.stock.operating_update.excerpt}</p>
          <small>新浪财经归档摘录 · {selected.stock.operating_update.published_at.slice(0,10)}</small>
        </details> : <p className="investment-missing">近 120 天归档中未匹配到该公司具名的经营指标标题。</p>}
        <dl><div><dt>现价估值</dt><dd>{selected.stock.price == null ? "—" : Number(selected.stock.price).toFixed(2) + " 元"}
          {" · 滚动市盈率 "}{valuation?.current == null ? "—" : valuation.current.toFixed(2) + " 倍"}
          {" · 近三年中位 "}{valuation?.median == null ? "—" : valuation.median.toFixed(2) + " 倍"}</dd></div>
          {valuation?.current!=null && selected.stock.price!=null && <div><dt>上涨 10% 的条件</dt>
            <dd>以收盘价计为 {(Number(selected.stock.price)*1.1).toFixed(2)} 元。若滚动每股收益持平，对应市盈率 {(valuation.current*1.1).toFixed(1)} 倍。</dd></div>}
          {selected.stock.checks && <><div><dt>考虑买入前</dt><dd>{selected.stock.checks[0]} 结合现价估值复核预期收益。</dd></div>
          <div><dt>撤销题材判断</dt><dd>{selected.stock.checks[1]}</dd></div></>}</dl>
        <details><summary>报价、业绩与筛选口径</summary>
          <p>同花顺远航不复权收盘，取各窗口首末交易日。通达信业绩报告按行情日已披露、报告期在此前 180 天内的最近一期读取。同期亏损、零基数或缺数时留空。同组按 60 日领先幅度排序。</p>
          <p>披露日 {selected.stock.earnings?.announcement_date ?? "—"}　归母净利润 {amount(selected.stock.earnings?.net_profit)}　去年同期 {amount(selected.stock.earnings?.previous_profit)}</p>
          <p>估值用当日收盘除以滚动每股收益，按当前归档的披露数据近似计算，自披露次日可用。滚动每股收益为当年累计加上年全年减上年同期，年报直接取全年。股本变化可影响可比性。近三年共有 {valuation?.samples ?? 0} 个早于本日的有效样本，至少 252 个才展示中位数。亏损、缺报价或财报过期时市盈率留空。</p>
          <p>筛选使用当前专题名单，经营传导和估值仍须核实。历史海温相似度未计入筛选。</p>
        </details>
      </div>:<div className="investment-company"><p>切换主线或选择「全部」查看其他股票。</p></div>}
    </div>
  </section>;
}
