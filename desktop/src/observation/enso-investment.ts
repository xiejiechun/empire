import type { Report } from "./ThemeObservation";

type Stock = Report["rows"][number];
export type LiveQuote = {latest:string; move:number|null; previous:string|null};
export type LiveFeed = {
  observed_at?:string; issue?:string;
  rows?:Record<string,{latest:string|null; previous_close:string|null; volume:string|null}>;
};

export function liveQuotes(feed:LiveFeed|undefined, now:number) {
  const quotes = new Map<string, LiveQuote>();
  const stamp = Date.parse(feed?.observed_at??"");
  if (!feed?.rows || feed.issue || !Number.isFinite(stamp) || now<stamp || now-stamp>30000) return quotes;
  for (const [code, sample] of Object.entries(feed.rows)) {
    const last = sample?.latest;
    if (!last || !Number.isFinite(Number(last)) || Number(last)<=0 || !(Number(sample.volume)>0)) continue;
    const reference = sample.previous_close;
    const previous = Number.isFinite(Number(reference)) && Number(reference)>0 ? reference : null;
    quotes.set(code, {latest:last, move:change(last,previous), previous});
  }
  return quotes;
}

type Interval = {
  event:string; anchor:string; entry:string|null; end:string; value:number|null; reason:string|null;
  prior:number|null; prior_reason:string|null;
};
type Scenarios = { issue:string } | {
  count:number; low:number; lower_quartile:number; base_low:number; middle:number;
  base_high:number; upper_quartile:number; high:number;
  recent_low:number; recent_high:number; recent_count:number;
};
type RecordHistory = {
  rows:Interval[]; count:number; up:number; typical:number|null; worst:number|null; scenarios:Scenarios;
  progress:number|null; progress_reason:string|null; paired_count:number; prior_median:number|null;
};
export type Remaining = {
  day:string; anchor:string; season:number; elapsed:number; horizon:string|null; target_month:string;
  holding:number|null; stocks:Record<string, RecordHistory>;
};

export const pct = (n:number|null, digits=1) => n == null || !Number.isFinite(n) ? "—" : (n>0?"+":"")+n.toFixed(digits)+"%";
export const priceAt = (price:string|undefined, change:number|null) =>
  Number(price)>0 && change!=null ? (Number(price)*(1+change/100)).toFixed(2)+" 元" : "—";

function change(last?:string|null, first?:string|null) {
  return last != null && Number(first)>0 ? (Number(last)/Number(first)-1)*100 : null;
}

function windowReturn(closes:(string|null)[], length:number) {
  return Number(closes.at(-1))>0 ? change(closes.at(-1), closes.at(-length)) : null;
}

function study(stock:Stock, benchmark:(string|null)[], history?:RecordHistory) {
  const windows = [20,60].map(n => {
    const move = windowReturn(stock.closes, n);
    const market = windowReturn(benchmark, n);
    const excess = move != null && market != null ? move-market : null;
    return { n, move, market, excess };
  });
  const earnings = stock.earnings;
  const growth = change(earnings?.net_profit, earnings?.previous_profit);
  const revenueGrowth = change(earnings?.revenue, earnings?.previous_revenue);
  const valuation = stock.valuation;
  const discount = valuation?.current != null && valuation.median != null && valuation.median>0
    ? (1-valuation.current/valuation.median)*100 : null;
  const quoted = Number(stock.price)>0 && Number(stock.price)===Number(stock.closes.at(-1));
  const eligible = !!history && quoted && stock.role!=="成本对照" && growth!=null && growth>0;
  const qualified = eligible && windows.every(w=>w.move!=null && w.move>0 && w.excess!=null && w.excess>0);
  const discounted = eligible && discount!=null && discount>0;
  const aligned = quoted ? history : undefined;
  const supported = aligned?.typical!=null && aligned.typical>0 && aligned.up*2>aligned.count;
  const priority = supported && (qualified || discounted);
  const trend = qualified && aligned!=null && aligned.count<3;
  const scenarios = aligned?.scenarios;
  const range = scenarios && !("issue" in scenarios) ? scenarios : null;
  return {
    stock, windows, growth, revenueGrowth, discount, quoted, qualified, discounted,
    history:aligned, range, priority, trend, candidate:priority || trend,
  };
}

type Evidence = ReturnType<typeof study>;

function comparableReturns(history:RecordHistory, progress:number|null) {
  if (progress==null || !history.paired_count) return null;
  const matches = history.rows.filter(r=>r.prior!=null && r.prior>=progress && r.value!=null);
  const values = matches.map(r=>r.value!).sort((a,b)=>a-b);
  const count = values.length;
  const midpoint = Math.floor(count/2);
  const median = count<3 ? null : (values[midpoint]+values[Math.floor((count-1)/2)])/2;
  return {
    matches, count, median, up:values.filter(v=>v>0).length,
    worst:values[0]??null, ahead:history.paired_count-count,
  };
}

// Reprice fixed historical endpoints. The return up to the aligned day is already
// reflected in the close, so it must not be deducted from the remaining return.
export function assessPrice(row:Evidence, price:number) {
  const {stock, range, history} = row;
  const close = Number(stock.price);
  if (!range || !history || !Number.isFinite(price) || price<=0 || !(close>0)) return null;
  const distance = (value:number) => ((1+value/100)*close/price-1)*100;
  const middle = distance(range.middle);
  const downside = distance(range.low);
  const episode = history.typical==null ? null : distance(history.typical);
  const conflict = episode!=null && episode*middle<0;
  const ratio = middle>0 && downside<0 ? middle/(-downside) : null;
  const equalPrice = close*(1+(range.low+range.middle)/200);
  let progress = history.progress;
  if (progress!=null && price!==close) progress = ((1+progress/100)*price/close-1)*100;
  const span = range.recent_high-range.recent_low;
  const position = span>0 ? (price-range.recent_low)/span*100 : null;
  const valuation = stock.valuation;
  const pe = valuation?.eps && valuation.eps>0 ? price/valuation.eps : null;
  const discount = pe!=null && valuation?.median && valuation.median>0 ? (1-pe/valuation.median)*100 : null;
  const assessment = judge(row, middle, downside, episode, price<=equalPrice, discount);
  return {
    price, middle, downside, episode, conflict, ratio, equalPrice, progress, position, discount,
    comparable:comparableReturns(history,progress),
    base:[distance(range.base_low),distance(range.base_high)],
    optimistic:[distance(range.upper_quartile),distance(range.high)],
    pessimistic:[downside,distance(range.lower_quartile)],
    ...assessment,
  };
}

function judge(row:Evidence, middle:number, downside:number, episode:number|null, balanced:boolean, discount:number|null) {
  if (!row.candidate) return {label:"未入选", reason:"仅对比价格与历史区间", watch:false};
  if (downside>=0) return {label:"核查异动", reason:"已触及或跌破悲观下沿", watch:false};
  if (middle<=0) return {label:"等待回落", reason:"价格已达或超过基准中位", watch:false};
  if (episode!=null && episode<=0) return {label:"等待确认", reason:"同阶段中位已无上行空间", watch:false};
  if (!row.qualified && (discount==null || discount<=0)) {
    return {label:"复核估值", reason:"当前估值折价未获确认", watch:false};
  }
  if (!balanced) return {label:"上行不足", reason:"基准上行小于悲观下行", watch:false, rank:2};
  if (row.trend) return {label:"跟踪趋势", reason:"空间达标，同阶段少于 3 轮", watch:false, rank:1};
  return {label:"重点关注", reason:"空间达标，同阶段支持", watch:true, rank:0};
}

function evaluate(row:Evidence, live?:LiveQuote) {
  const mismatch = !!live && Number(live.previous)!==Number(row.stock.price);
  const price = Number(live?.latest??row.stock.price);
  const assessment = mismatch ? null : assessPrice(row,price);
  return {...row, live, mismatch, assessment};
}

export type Study = ReturnType<typeof evaluate>;

function tier(row:Study) {
  if (!row.candidate) {
    if (row.qualified || row.discounted) return 5;
    return row.stock.role==="成本对照" ? 7 : 6;
  }
  return row.assessment ? row.assessment.rank??3 : 4;
}

export function shortlist(report:Report, remaining?:Remaining, quotes=new Map<string,LiveQuote>()) {
  const benchmark = report.investment?.benchmark ?? [];
  const aligned = report.date && report.date===report.investment?.expected_day && remaining?.day===report.date;
  return report.rows.map(stock=>{
    const evidence = study(stock,benchmark,aligned ? remaining.stocks[stock.unified_code] : undefined);
    return evaluate(evidence,quotes.get(stock.unified_code));
  }).sort((a,b)=>{
    if (a.candidate && b.candidate) {
      const basis = Number(!!b.live)-Number(!!a.live);
      if (basis) return basis;
      const rank = tier(a)-tier(b) || (b.assessment?.ratio??0)-(a.assessment?.ratio??0);
      if (rank) return rank;
    }
    return tier(a)-tier(b) || Number(b.priority)-Number(a.priority) ||
      (b.growth??-Infinity)-(a.growth??-Infinity) || a.stock.unified_code.localeCompare(b.stock.unified_code);
  });
}

export function verdict(row:Evidence) {
  if (row.stock.role==="成本对照") return "成本对照";
  if (!row.quoted) return "缺收盘价";
  if (!row.history) return "待核对";
  if (row.priority) return "优先研究";
  if (row.trend) return "趋势候选";
  if (row.discounted || row.qualified) return "等待验证";
  return "暂未入选";
}

export function rationale(row:Study) {
  if (row.stock.role==="成本对照") return "跟踪下游成本";
  if (!row.quoted) return "缺少当日有效报价";
  if (row.growth==null) return "缺可比盈利数据";
  if (row.growth<=0 || !row.history) return "净利同比 "+pct(row.growth);
  if (!row.qualified && !row.discounted) return "走势和估值均未通过";
  if (!row.candidate) return row.history.count<3 ? "样本少，走势未通过" : "同阶段表现偏弱";
  const support = row.discounted ? "市盈率低于中位 "+row.discount!.toFixed(1)+"%" : "20、60 日均跑赢";
  return "净利 "+pct(row.growth)+" · "+support;
}
