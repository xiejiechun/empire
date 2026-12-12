import { useState } from "react";
import { Alert, Button, Empty, Input, Select, Spin } from "antd";
import { useQuery, type Data } from "./api";
import FactorDistribution from "./FactorDistribution";
import QuoteCoverage from "./QuoteCoverage";
import SecurityChart from "./SecurityChart";
import { emptyPlan, number, type Definition, type Plan, type Spec } from "./selectionModel";

type Dated = { date: string; onDate: (day: string) => void };
function SignalDate({ date, onDate }: Dated) {
  return <label className="fw-field">观察日期<Input aria-label="观察日期" type="date" value={date} onChange={e => onDate(e.target.value)} /></label>;
}

export function MarketBreadth({ date, onDate }: Dated) {
  const q = useQuery("stocks.screen", { date: date || undefined, requested_only: true, show_environment: true }, 300000, true, "market.review.query");
  const b = q.data?.breadth;
  return <section className="sel-panel fw-panel"><header><h3>市场参与面</h3><SignalDate date={date} onDate={onDate} /></header>
    <p>沪深京当日归档股票中，收盘高于自身 20 日均线的比例。</p>
    {q.error ? <Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>} /> : !q.data ? <Spin /> :
      <><QuoteCoverage data={q.data}/><div className="fw-metrics"><div><small>站上均线</small><b>{b?.percent == null ? "—" : number(b.percent, 1) + "%"}</b></div>
        <div><small>站上 / 有效</small><b>{number(b?.above)} / {number(b?.valid)}</b></div><div><small>当日报价</small><b>{number(b?.quoted)}</b></div></div>
        <p>{q.data.date || "暂无归档日期"} · {b?.state === "broad" ? "至少半数站上均线" : b?.state === "narrow" ? "不足半数站上均线" : "缺少有效样本"}</p></>}
  </section>;
}

type Props = Dated & { factor: Definition; custom: Spec[]; single: boolean; onUse: (plan: Plan, date: string) => void; onResearch: () => void; onSingle: () => void };
const bands = {
  high: { label: "前 10%", low: 90, high: null, descending: true },
  middle: { label: "中间 80%", low: 10, high: 90, descending: true },
  low: { label: "后 10%", low: null, high: 10, descending: false },
} as const;
type Band = keyof typeof bands;

export default function FactorObservation({ factor, custom, single, date, onDate, onUse, onResearch, onSingle }: Props) {
  const [band, setBand] = useState<Band>("high");
  const [code, setCode] = useState("");
  const [entry, setEntry] = useState(code);
  const [error, setError] = useState("");
  const range = bands[band];
  const plan: Plan = { ...emptyPlan(factor.key), descending: range.descending,
    rules: [{ key: factor.key, mode: "percentile", low: range.low, high: range.high }] };
  const q = useQuery("stocks.screen", { ...plan, date: date || undefined, custom, requested_only: true, show_histogram: true }, 300000, true, "market.review.query");
  const data = q.data;
  const measured = data?.factors.find((f: Spec) => f.key === factor.key);
  const rows: Data[] = data?.rows ?? [];
  const firstStock = rows.find(r => r[measured?.column] != null)?.unified_code;
  const activeStock = code || firstStock;
  function choose(raw: string) {
    const value = raw.trim().toUpperCase();
    if (!/^\d{6}\.(SH|SZ|BJ)$/.test(value)) { setError("请输入完整证券代码，例如 300567.SZ。"); return; }
    setCode(value); setEntry(value); setError("");
  }
  return <section className="sel-panel fw-panel"><header><div><h3>{single ? "查看一只股票的走势" : "按因子数值找股票"}</h3>
    <small>{data?.date || "最近归档日"} · 不复权日线</small></div><SignalDate date={date} onDate={onDate} /></header>
    {data && !q.error && <QuoteCoverage data={data} valid={measured?.valid}/>}
    {!single && <div className="fg-band" role="group" aria-label="选择排名范围"><span>排名范围</span>{(Object.keys(bands) as Band[]).map(k =>
      <Button key={k} type={band === k ? "primary" : "default"} aria-pressed={band === k} onClick={() => setBand(k)}>{bands[k].label}</Button>)}</div>}
    {q.error ? <Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>} /> : !data ? <Spin /> :
      single ? <><div className="fw-controls"><label className="fw-field">股票代码<Input.Search placeholder="例如 300567.SZ" aria-label="股票代码" value={entry}
        onChange={e => setEntry(e.target.value)} enterButton="查看走势" onSearch={choose} /></label>
        <label className="fw-field">从{range.label}名单中选股<Select aria-label="从当日排名选择" placeholder="选择股票" value={undefined}
          options={rows.filter(r => r[measured?.column] != null).map(r => ({ value: r.unified_code,
            label: (r.name || r.unified_code) + " · " + number(r[measured.column], 4) }))} onChange={choose} /></label></div>
        {error && <Alert type="warning" title={error} />}
        {data.date && activeStock ? <SecurityChart showRecent key={activeStock + data.date} code={activeStock} name={rows.find(r => r.unified_code === activeStock)?.name}
          date={data.date} factor={factor} custom={custom} /> : <Empty description="输入股票代码可查看该股走势" />}</> :
      <><div className="fg-overview"><section className="fw-leaders"><header><h4>{range.label}名单 · {range.descending ? "从高到低" : "从低到高"}</h4><small>最多展示五只，点击查看走势</small></header>
        {rows.slice(0, 5).filter(r => r[measured?.column] != null).map((r, index) =>
          <button key={r.unified_code} onClick={() => { choose(r.unified_code); onSingle(); }} aria-label={"查看 " + r.unified_code}>
            <span><small>{index + 1}</small><strong>{r.name || r.unified_code}</strong>{r.name && <small>{r.unified_code}</small>}</span>
            <span>{number(r[measured.column], 4)} {factor.unit} ›</span></button>)}
        {!measured?.valid && <p className="fw-note">这一天没有有效数值，请更换观察日期。</p>}
        {!!measured?.valid && !rows.length && <p className="fw-note">这个范围没有符合条件的股票，可切换排名范围。</p>}
      </section>
      <section className="fg-screen"><h4>符合条件：{number(data.total)} 只</h4>
        <p>当日有 {number(data.sample)} 只股票有报价，其中 {number(measured?.valid)} 只有可比较的因子值。</p>
        <small>{band === "high" ? "取值 ≥ " + number(data.distribution?.p90, 4) : band === "low" ? "取值 ≤ " + number(data.distribution?.p10, 4) :
          number(data.distribution?.p10, 4) + " 至 " + number(data.distribution?.p90, 4)} {factor.unit}，边界同值一并入选。</small>
        <Button type="primary" disabled={!data.total || !data.date} onClick={() => onUse(plan, data.date)}>查看符合条件的股票</Button>
      </section></div>
      {!!measured?.valid && data.distribution?.histogram && <details className="fw-regimes"><summary>查看全部股票的数值分布</summary>
        <p className="fw-note">当天的中间值为 {number(data.distribution.p50, 4)} {factor.unit}。指向各柱可查看范围和股数。</p>
        <FactorDistribution key={data.date} histogram={data.distribution.histogram} unit={factor.unit} /></details>}
      {factor.formula.includes("CREF") && <p className="fw-note">跨日价格按不复权日线计算，除权除息可能造成跳变。</p>}
      <div className="fw-actions"><span>想知道数值高的股票后来表现如何？</span><Button onClick={onResearch}>看看过去的表现</Button></div></>}
  </section>;
}
