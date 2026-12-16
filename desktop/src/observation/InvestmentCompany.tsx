import { RemainingWindow } from "./RemainingWindow";
import { PositionReview } from "./PositionReview";
import { pct, priceAt, verdict, type Remaining, type Study } from "./enso-investment";

const amount = (n?:string|null) => n==null ? "—" : (Number(n)/1e8).toFixed(2)+" 亿元";
const multiple = (n?:number|null) => n==null ? "—" : n.toFixed(2)+" 倍";

type Props = {
  selected:Study; period?:Remaining; peer?:Study; day?:string; onSelect:(code:string)=>void;
  onPeer:(code:string)=>void; onChart:(code:string)=>void;
};

export function InvestmentCompany({selected, period, day, peer, onSelect, onPeer, onChart}:Props) {
  const {stock, windows, growth, revenueGrowth, qualified, discounted, live} = selected;
  const {earnings, valuation, checks, unified_code:code} = stock;
  const news = [stock.operating_update, stock.capital_update];
  return <article className="investment-company">
    <div className="investment-stock">
      <h3>{stock.name??code} <small>{code}　{stock.category} · {stock.role}</small></h3>
      <button className="opportunity-chart" onClick={()=>onChart(code)}>查看前复权日 K ↗</button>
    </div>
    {period && <PositionReview row={selected} period={period} onSelect={onSelect}/>}
    <div className="company-columns">
      <div>
        <p className="opportunity-reason"><b>{verdict(selected)}</b>　{stock.reason}</p>
        <dl>
          {live && <div><dt>盘中报价</dt><dd>{priceAt(live.latest,0)}　{pct(live.move,2)}
            {" · 前收 "}{priceAt(live.previous??undefined,0)}
            {valuation?.eps!=null && valuation.eps>0 && " · 盘中市盈率 "+multiple(Number(live.latest)/valuation.eps)}</dd></div>}
          {selected.history && stock.role!=="成本对照" && <div><dt>入选依据</dt>
            <dd>走势与盈利{qualified?"通过":"未通过"}，估值与盈利{discounted?"通过":"未通过"}。
              {selected.priority && "同阶段过半轮次上涨，中位收益为正。"}
              {selected.trend && "同阶段样本少，仅按趋势跟踪。"}
              {!selected.candidate && (qualified || discounted) && "同阶段证据不足，暂缓入选。"}</dd>
          </div>}
          {checks && <><div><dt>下一步核实</dt><dd>{checks[0]}</dd></div>
            <div><dt>判断失效</dt><dd>{checks[1]}</dd></div></>}
          <div><dt>收盘与估值</dt><dd>{priceAt(stock.price,0)} · 滚动市盈率 {multiple(valuation?.current)}
            {" · 三年中位 "}{multiple(valuation?.median)}</dd></div>
          {valuation?.current!=null && selected.quoted && <div><dt>上涨 10%</dt>
            <dd>折合 {priceAt(stock.price,10)}，若每股收益持平，对应市盈率 {multiple(valuation.current*1.1)}。</dd></div>}
        </dl>
        {peer && <div className="opportunity-peer"><strong>原图对照 · {peer.stock.name??peer.stock.unified_code}</strong>
          <span>60 日 {pct(peer.windows[1].move)}　净利同比 {pct(peer.growth)}</span>
          <button onClick={()=>onPeer(peer.stock.unified_code)}>查看对照股</button></div>}
      </div>
      {period && <RemainingWindow row={selected} period={period}/>}
    </div>
    <div className="investment-metrics">
      {windows.map(w=><div key={w.n}><small>{w.n} 日股价涨跌</small><strong>{pct(w.move,2)}</strong>
        <span>沪深 300　{pct(w.market,2)}</span></div>)}
      <div><small>归母净利润同比</small><strong>{pct(growth,2)}</strong><span>{amount(earnings?.net_profit)}</span></div>
      <div><small>营收同比</small><strong>{pct(revenueGrowth,2)}</strong><span>{amount(earnings?.revenue)}</span></div>
      <div><small>经营现金流</small><strong>{amount(earnings?.operating_cashflow)}</strong>
        <span>{earnings?.report_date??"缺近期财报"}</span></div>
    </div>
    {news.map(item=>item && <details className="investment-disclosure" key={item.title}>
      <summary>{item.title}　<small>{item.published_at.replace("T"," ").slice(0,16)}
        {item.published_at.slice(0,10)===day && item.published_at.slice(11,16)>="15:00" && " · 收盘后"}</small></summary>
      <p>{item.excerpt}</p><small>新浪财经归档摘录 · 仅供核实，未计入筛选</small>
    </details>)}
    {!stock.operating_update && <p className="investment-missing">近 120 天归档中未匹配到该公司具名的经营指标标题。</p>}
    <details><summary>报价、业绩与估值口径</summary>
      <p>同花顺远航不复权收盘，取各窗口首末交易日。通达信业绩报告按行情日已披露、报告期在此前 180 天内的最近一期读取。同比基数非正或缺数时留空。</p>
      <p>报告期 {earnings?.report_date??"—"}　披露日 {earnings?.announcement_date??"—"}　去年同期归母净利润 {amount(earnings?.previous_profit)}</p>
      <p>估值用当日收盘除以滚动每股收益，按当前归档的披露数据近似计算，自披露次日可用。滚动每股收益为当年累计加上年全年减上年同期，年报直接取全年。股本变化可影响可比性。近三年共有 {valuation?.samples??0} 个早于本日的有效样本，至少 252 个才展示中位数。亏损、缺报价或财报过期时市盈率留空。</p>
    </details>
  </article>;
}
