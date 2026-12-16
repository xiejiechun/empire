import { useEffect, useState } from "react";
import { Alert, Button } from "antd";
import { useQuery } from "../api";
import type { Report } from "./ThemeObservation";
import { InvestmentCompany } from "./InvestmentCompany";
import { positionText, PriceTrack } from "./PositionReview";
import {
  liveQuotes, pct, priceAt, rationale, shortlist, verdict,
  type LiveFeed, type Remaining, type Study,
} from "./enso-investment";
import "./investment-board.css";

const filters = ["本轮入选","全部","走势与盈利","估值与盈利","补充观察"] as const;
type Filter = typeof filters[number];
type Props = {
  report:Report; climate?:string; bulletin?:string; query:ReturnType<typeof useQuery>; code:string; refresh:number;
  onSelect:(code:string)=>void; onChart:(code:string)=>void;
};

function matches(row:Study, filter:Filter) {
  switch (filter) {
    case "本轮入选": return row.candidate;
    case "走势与盈利": return row.qualified;
    case "估值与盈利": return row.discounted;
    case "补充观察": return row.stock.role!=="原图标的";
    case "全部": return true;
  }
}

function direction(value:number|null) {
  if (!value) return "";
  return value>0 ? "rc-positive" : "rc-negative";
}

function Scenario({row, band}:{row:Study; band:"base"|"optimistic"|"pessimistic"}) {
  const {assessment,range,stock} = row;
  if (!range || !assessment) return <td>—</td>;
  const [start,end] = assessment[band];
  const reference = {base:range.middle, optimistic:range.high, pessimistic:range.low}[band];
  const label = {base:"中位", optimistic:"上沿", pessimistic:"下沿"}[band];
  return <td className="scenario-band">
    <strong className={direction(start)}>{pct(start)}</strong> ～ <strong className={direction(end)}>{pct(end)}</strong>
    <small>{label} {priceAt(stock.price,reference)}</small>
  </td>;
}

function names(rows:Study[]) {
  const labels = rows.slice(0,2).map(r=>r.stock.name??r.stock.unified_code).join("、");
  return rows.length>2 ? labels+"等 "+rows.length+" 只" : labels;
}

function PriceJudgment({row}:{row:Study}) {
  const {assessment, mismatch, candidate} = row;
  if (mismatch) return <td><b>暂停比较</b><small>来源前收与归档未对齐</small></td>;
  if (!candidate || !assessment) return <td><b>{candidate?"缺情景数据":verdict(row)}</b><small>{rationale(row)}</small></td>;
  return <td>
    <b className={assessment.watch?"candidate":""}>{assessment.label}</b>
    {assessment.conflict && <span className="scenario-alert">历史分歧</span>}
    <small>{assessment.ratio!=null ? assessment.ratio.toFixed(2)+" 倍" : "中位 "+pct(assessment.middle)}
      {row.range && row.range.middle>row.range.low && <span> · 等幅价 {assessment.equalPrice.toFixed(2)}</span>}</small>
  </td>;
}

function Comparison({rows, selected, onSelect}:{
  rows:Study[]; selected:Study; onSelect:Props["onSelect"];
}) {
  return <div className="opportunity-roster" tabIndex={0} role="region" aria-label="观察股机会比较">
    <table aria-label="按价格与历史情景比较观察股">
      <thead><tr><th scope="col">股票 / 研究分类</th><th scope="col">参考价<small>实时优先</small></th>
        <th scope="col">价格判断<small>基准上行 / 悲观下行</small></th>
        <th scope="col">股价位置<small>近 252 日</small></th>
        <th scope="col">同阶段中位<small>上涨 / 有效轮次</small></th>
        <th scope="col">基准情景<small>40～60 分位</small></th>
        <th scope="col">乐观情景<small>75～90 分位</small></th>
        <th scope="col">悲观情景<small>10～25 分位</small></th>
      </tr></thead>
      <tbody>{rows.map((row,index)=>{
        const {stock, history, live} = row;
        return <tr key={stock.unified_code} className={selected===row?"is-selected":""}>
          <th scope="row"><button aria-pressed={selected===row} onClick={()=>onSelect(stock.unified_code)}>
            {row.candidate && <span className="opportunity-rank">{index+1}</span>}
            <b>{stock.name??stock.unified_code}</b>
            <small>{stock.unified_code.slice(0,6)} · {verdict(row)}</small>
          </button></th>
          <td className="quote-cell">{live ? <strong className={direction(live.move)}>
            {Number(live.latest).toFixed(2)}<span>{pct(live.move,2)}</span></strong> :
            <><strong>{Number(stock.price)>0 ? Number(stock.price).toFixed(2) : "—"}</strong><small>收盘价</small></>}</td>
          <PriceJudgment row={row}/>
          <td className="position-cell">{row.assessment ? <>
            <b>{positionText(row.assessment.position)}</b>
            <PriceTrack position={row.assessment.position}/>
          </> : "—"}</td>
          <td>{history ? <><strong>{history.typical==null?"样本不足":pct(history.typical)}</strong>
            <small>{history.up} / {history.count} 轮</small></> : "—"}</td>
          <Scenario row={row} band="base"/><Scenario row={row} band="optimistic"/>
          <Scenario row={row} band="pessimistic"/>
        </tr>;
      })}</tbody>
    </table>
  </div>;
}

export function InvestmentView({report, climate, bulletin, query, code, onSelect, onChart, refresh}:Props) {
  const live = useQuery("observation.themeLive",{},3000,true,"observation.query",refresh);
  const feed:LiveFeed|undefined = live.error ? undefined : live.data;
  const [, expire] = useState(0);
  useEffect(()=>{
    const expires = Date.parse(feed?.observed_at??"")+30001;
    if (!feed?.rows || !Number.isFinite(expires)) return;
    const timer = window.setTimeout(()=>expire(expires), Math.max(expires-Date.now(),0));
    return ()=>window.clearTimeout(timer);
  },[feed]);
  const quotes = liveQuotes(feed,Date.now());
  const sampling = live.error ? "盘中报价读取失败" : !feed ? "正在读取盘中报价" :
    feed.issue ?? (quotes.size ? "远航五档 · "+quotes.size+" 只有效报价" : "暂无有效盘中成交价");
  const [filter,setFilter] = useState<Filter|null>(null);
  const [line,setLine] = useState("");
  const [search,setSearch] = useState("");
  const current = !!report.date && report.date===report.investment?.expected_day;
  const snapshot = query.data as Remaining | {issue:string} | undefined;
  const status = climate==="已结束" ? "本轮已结束" : !current ? "等待最新收盘行情" :
    !climate ? "核对气候通报中" : climate!=="持续中" ? "等待气候通报确认" :
    query.error ? "历史数据读取失败" : !snapshot ? "正在核对历次表现与涨跌情景…" :
    "issue" in snapshot ? snapshot.issue : snapshot.day!==report.date ? "行情日期已变化，请刷新专题" : "";
  const period = !status && snapshot && !("issue" in snapshot) ? snapshot : undefined;
  const rows = shortlist(report,period,quotes);
  const candidates = rows.filter(r=>r.candidate);
  const comparable = candidates.filter(r=>r.assessment && (r.live || !quotes.size));
  const priority = comparable.filter(r=>r.assessment?.watch);
  const leading = comparable[0];
  const groups = [...new Set(report.rows.map(stock=>stock.category??"其他"))];
  const term = search.trim().toLowerCase();
  const scoped = rows.filter(r=>(!line || r.stock.category===line) &&
    ((r.stock.name??"")+" "+r.stock.unified_code).toLowerCase().includes(term));
  const enabled = (f:Filter)=>!!period || f==="全部" || f==="补充观察";
  const initial = candidates.length && (!code || candidates.some(r=>r.stock.unified_code===code)) ? "本轮入选" : "全部";
  const active = filter && enabled(filter) ? filter : initial;
  const visible = scoped.filter(r=>matches(r,active));
  const selected = visible.find(r=>r.stock.unified_code===code)??visible[0];
  const peer = rows.find(r=>r.stock.unified_code===selected?.stock.peer);

  return <section className="investment-view" aria-label="厄尔尼诺投资机会">
    <header>
      <div>
        <small>五条主线 · 原图 {rows.filter(r=>!r.stock.peer).length} 只 · 补充观察 {rows.filter(r=>r.stock.peer).length} 只</small>
        <h2 aria-live="polite">{status || (candidates.length ? <>
          <span>{quotes.size?"盘中判断":"收盘参考"} <b>{priority.length?"重点关注 "+names(priority):
            leading?"暂无重点关注股":"等待可比报价与情景"}</b></span>
          {!priority.length && leading && <span>排名首位 <b>{leading.stock.name??leading.stock.unified_code}</b>
            {" · "+leading.assessment?.label}</span>}
        </> : "本轮暂无入选股票")}</h2>
      </div>
      <div className="investment-date">行情收盘 {report.date??"暂无"}　气候通报 · {climate??"核对中"}
        {period && <b>观察至 {period.horizon??period.target_month+" 月末"}{period.holding && " · 剩余 "+period.holding+" 个交易日"}</b>}
      </div>
    </header>
    {query.error && <Alert type="error" title={query.error} action={<Button onClick={query.refresh}>重试</Button>}/>}
    {bulletin && <p className="climate-headline">{bulletin}</p>}
    <nav aria-label="选择观察主线" className="opportunity-lines">
      {["",...groups].map(name=><button key={name} aria-pressed={line===name}
        onClick={()=>{setLine(name); if (active==="本轮入选") setFilter("全部");}}>
        {name?name.split(" · ")[0]:"全部主线"}</button>)}
      <input type="search" aria-label="搜索观察股" value={search} placeholder="搜索股票名称或代码"
        onChange={e=>{setSearch(e.target.value); if (active==="本轮入选") setFilter("全部");}}/>
    </nav>
    <div className="opportunity-filters" aria-label="筛选观察股">
      {filters.map(f=><button key={f} aria-pressed={active===f} disabled={!enabled(f)} onClick={()=>setFilter(f)}>
        {f} <b>{enabled(f)?scoped.filter(r=>matches(r,f)).length:"—"}</b></button>)}
    </div>
    <div className="quote-strip" data-active={quotes.size>0}>
      <b>{sampling}</b>
      {feed?.observed_at && <span>采样 {feed.observed_at.slice(0,19).replace("T"," ")} 北京时间</span>}
      <span>每 3 秒刷新</span>
    </div>
    {period && <p className="scenario-note">三种情景按近五年同期限复权收益折算。股价位置从区间最低到最高计为 0%～100%。等幅价是基准中位与悲观下沿的均价。点股票看依据并试算。</p>}
    {selected ? <Comparison rows={visible} selected={selected} onSelect={onSelect}/> :
      <p className="opportunity-empty">当前条件下没有匹配的股票。<Button type="link"
        onClick={()=>{setLine("");setFilter("全部");setSearch("");}}>查看全部观察股</Button></p>}
    <details className="investment-rules">
      <summary>为什么入选？如何计算涨跌情景？</summary>
      <p>盘中价格来自同花顺远航版 A 股五档采样。时间取本轮请求起点，实际成交时间未知。超过 30 秒、无成交或盘中任务未取得完整专题数据时，使用归档收盘价。涨跌幅按来源前收计算，前收缺失或与归档收盘不同（如除权日）时暂停比较。</p>
      <p>两组都要求归母净利润同比增长且上年同期盈利。走势组要求近 20、60 日均上涨且跑赢沪深 300，估值组要求滚动市盈率低于自身近三年中位数。成本对照股只用于核对下游影响。</p>
      <p>通过任一组且同阶段至少 3 轮、过半上涨、中位收益为正，列为优先研究。少于 3 轮且通过走势组，列为趋势候选。两组可重合。仅凭估值入选时，当前市盈率仍须低于三年中位。</p>
      <p>按剩余交易日数在近五年逐日滚动，取表头标注的复权收益分位。情景折算价 = 收盘价 ×（1 + 对应收益率）。停牌日仍计时，端点缺价剔除。少于 252 个有效窗口或未来交易日历不完整时留空。历史区间没有对应的预测概率。</p>
      <p>基准中位价高于参考价、悲观下沿低于参考价时，比较上行和下行的幅度。比值至少 1 倍且同阶段折合价仍有上行的优先研究股列为重点关注。趋势候选最多列为跟踪趋势。跌至悲观下沿时先核查异动。</p>
      <p>入选股按筛选范围内的报价时效、价格判断、上行与下行比值、研究类别和净利增幅排序。混合报价时，收盘参考股排在实时报价之后，页首只列实时结果。</p>
    </details>
    {selected && <InvestmentCompany key={selected.stock.unified_code} selected={selected} period={period}
      day={report.date} peer={peer} onChart={onChart} onSelect={onSelect}
      onPeer={value=>{setFilter("全部");setSearch("");onSelect(value);}}/>}
  </section>;
}
