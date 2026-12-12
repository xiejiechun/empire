import { useEffect, useState } from "react";
import { Alert, Button, Checkbox, Slider, Spin } from "antd";
import BroadIndexStats, { changePct } from "./BroadIndexStats";
import CyclePlot, { ink } from "./CyclePlot";
import { PauseOutlined, CaretRightOutlined, LineChartOutlined, FileTextOutlined } from "@ant-design/icons";
import { useQuery } from "../../api";
import samples from "./samples.json";
import "./cycles.css";

const colors = ["#a97509", "#008b9c", "#db4967"];
type WindowData = {year:string; rows:{date:string;close:number}[]; missing:string[]};

function buildCycle(sample: typeof samples[number], rows: WindowData["rows"], index: number) {
  const first = rows[0].close;
  const points = rows.map(row => ({ ...row, change: changePct(first, row.close) }));
  let low = points.findIndex(row => row.date === sample.trough);
  let rebound = points.findIndex(row => row.date === sample.recovery);
  if (sample.year === "2026") {
    low = 0;
    for (let i=1; i<points.length; i++) if (points[i].close < points[low].close) low=i;
    rebound = low;
    for (let i=low+1; i<points.length; i++) if (points[i].close > points[rebound].close) rebound=i;
  }
  return { ...sample, points, low, rebound, color: colors[index] };
}
const percent = (v: number) => (v > 0 ? "+" : "") + v.toFixed(1) + "%";

export default function CycleComparison() {
  const query = useQuery("observation.cycles", {}, 60 * 60 * 1000, true, "observation.query");
  const data = query.data as {windows:WindowData[];notice:string} | undefined;
  const cycles: ReturnType<typeof buildCycle>[] = [];
  const warnings: string[] = [];
  if(data && !query.error) for(const [index,sample] of samples.entries()) {
    const w=data.windows.find(item=>item.year===sample.year);
    const anchors=[sample.trough,sample.recovery,...sample.events.map(e=>e.plotDate)];
    if(sample.year==="2026") anchors.push("2026-11-03","2026-11-11");
    if(!w || !w.rows.length || w.missing.length || anchors.some(date=>!w.rows.some(p=>p.date===date))){
      warnings.push(sample.year+" 年未绘制："+(w?.missing.join("、") || "缺少必要交易日行情"));
    } else cycles.push(buildCycle(sample,w.rows,index));
  }
  const current=cycles.find(c=>c.year==="2026");
  return <section className="cycle-page"><header><h2>产业行情对照</h2>
    <p>创业板指（399006.SZ） · 本机归档日 K · 本轮归档截至 {current?.points[current.points.length-1].date ?? "待确认"}</p>
    <Button size="small" onClick={query.refresh}>刷新归档行情</Button></header>
    {!data && !query.error && <Spin/>}
    {query.error && <Alert type="error" title={"行情查询失败："+query.error}/>}
    {data?.notice && <p>{data.notice}</p>}
    {warnings.map(message=><details key={message.slice(0,4)}><summary>{message.slice(0,4)} 年归档不完整，查看缺项</summary><p>{message}</p></details>)}
    {cycles.length>0 && <ComparisonBody cycles={cycles}/>}
  </section>;
}

function ComparisonBody({cycles}:{cycles:ReturnType<typeof buildCycle>[]}) {
  const last = Math.max(...cycles.map(c=>c.points.length-1));
  const [day, setDay] = useState(0);
  const [playing, play] = useState(false);
  const [years, setYears] = useState(cycles.map(c => c.year));
  const visible = cycles.filter(c => years.includes(c.year));
  function seek(next: number) { play(false); setDay(next); }
  useEffect(() => {
    if (!playing) return;
    if (day >= last) { play(false); return; }
    const timer = window.setTimeout(() => setDay(day + 1), 150);
    return () => clearTimeout(timer);
  }, [day, playing, last]);
  return <>
    <article className="cycle-panel cycle-comparison">
      <div className="cycle-stage">
        <div className="cycle-chart-heading"><div><h3>创业板指 · 高点回撤对照</h3><span>399006.SZ　/　日 K 收盘</span></div>
          <details className="cycle-data-source"><summary>折线数据来源</summary>
            <p>从本机 MySQL 读取同花顺远航创业板指归档日 K（399006），按巨潮交易日历核对。缺失或异常时列出缺项，暂停绘制该轮。</p>
            {cycles.map(c=><p key={c.year}>{c.year} · {c.points.length} 个收盘点 · {c.points[0].date} 至 {c.points[c.points.length-1].date}</p>)}
            <p>每个点＝（当日收盘 ÷ 该轮起点收盘 − 1）× 100%。</p>
          </details></div>
        <div className="cycle-controls">{cycles.map(c => <Checkbox key={c.year}
          checked={years.includes(c.year)} disabled={years.length === 1 && years[0] === c.year}
          onChange={e => setYears(e.target.checked ? [...years, c.year] : years.filter(v => v !== c.year))}>
          <span className="cycle-swatch" style={{background:ink[c.year]}}/>{c.year}</Checkbox>)}
          <small>纵轴为较高点涨跌幅 · 横轴为交易日</small></div>
        <CyclePlot traces={visible} day={day} last={last} seek={seek}/>
      </div>
      <div className="cycle-player"><Button icon={playing ? <PauseOutlined/> : <CaretRightOutlined/>} onClick={() => { if (day === last) setDay(0); play(!playing); }}>{playing ? "暂停" : day===last ? "重播" : "播放"}</Button>
        <Slider ariaLabelForHandle="对照交易日" min={0} max={last} value={day} onChange={seek}/>
        <strong>T+{day} / {last}</strong></div>
      <div className="cycle-cards">{visible.map(c => {
        const p = c.points[day];
        const low = c.points[c.low], high = c.points[c.rebound];
        const windows = c.year === "2026"
          ? [{label:"首次修复尝试",start:"2026-11-03",end:"2026-11-11"}, {label:"最新修复",start:low.date,end:high.date}]
          : [{label:"反弹",start:low.date,end:high.date}];
        return <section key={c.year} className="cycle-readout" style={{borderTopColor:c.color}}><h3 style={{color:c.color}}>{c.year}</h3>
          <small>{c.name}</small>
          <strong>{p ? percent(p.change) : "样本已结束"}</strong>
          <p>{p ? p.date + " · 收盘 " + p.close.toFixed(2) : "截止 " + c.points[c.points.length-1].date}</p>
          <details><summary>区间与修复统计</summary><p>阶段高点 {c.points[0].date}</p>
            <p>阶段高点收盘 {c.points[0].close}；低点 {low.date} 收盘 {low.close}。下跌 {percent(low.change)}，共 {c.low+1} 个交易日。</p>
            {windows.map(w => {
              const start=c.points.findIndex(p=>p.date===w.start), end=c.points.findIndex(p=>p.date===w.end);
              const before=c.points[start].close, after=c.points[end].close;
              return <p key={w.start}>{w.label} {w.start} 至 {w.end} · 收盘 {before} → {after} · {percent(changePct(before,after))} · {end-start+1} 个交易日（含首尾）</p>;
            })}
            <p>曲线截止 {c.points[c.points.length-1].date}</p></details>
        </section>;
      })}</div>
    </article>
    <article className="cycle-panel"><h3>政策与行情节点</h3><p>26 条节点一次性摘自《深跌之后》公开复盘数据，沿用原站标注的研报、媒体或日 K 计算出处。点击节点定位交易日。</p><div className="cycle-cards">{visible.map(c =>
      <section key={c.year}><h4>{c.year}</h4>{c.events.map(e => {
        const at = c.points.findIndex(p => p.date === e.plotDate);
        const derived = e.source.includes("本站计算");
        return <div key={e.date+e.title} className="cycle-node">
          <button className="cycle-event" aria-pressed={at===day} onClick={() => seek(at)}>
            <small>{derived ? <LineChartOutlined/> : <FileTextOutlined/>} {e.date} · T+{at}</small>{e.title}
          </button>
          <small>{derived ? e.source.replace("；本站计算", " · 复盘站据收盘价计算") : "复盘站引自 " + e.source}</small>
          {e.url ? <details><summary>{derived ? "背景研报地址" : "引用地址"}</summary>
            <code tabIndex={0}>{e.url}</code></details> : <small>原站未附逐条链接</small>}
        </div>;
      })}</section>)}</div></article>
    <article className="cycle-panel"><h3>题材与代表股</h3><p>代表股按题材选取，使用前复权收盘价，起点归一为 100。2026 年首次修复与 11 月 27 日反攻的个股窗口分别从 11 月 3 日、11 月 20 日开始。</p>
      <div className="cycle-cards">{visible.map(c => <section key={c.year}><h4>{c.year}</h4>
        {c.stocks.map(s => <p key={s.code+s.startDate}><b>{s.name}</b> · {s.theme}<br/><small>{s.startDate} 至 {s.endDate} · {c.points[Math.min(day,c.points.length-1)].date >= s.endDate ? `收盘 ${s.startClose} → ${s.endClose} · 归一值 100 → ${(100*s.endClose/s.startClose).toFixed(2)} · 涨跌 ${percent(changePct(s.startClose,s.endClose))}` : "窗口未结束"}</small></p>)}</section>)}</div>
      <p>代表股来源：《深跌之后》公开复盘样本（Wind、iFinD 日 K 及原站事件整理）。代表股为固定窗口复盘。</p></article>
    <BroadIndexStats />
    <article className="cycle-panel"><h3>口径、边界与数据来源</h3>
      <p>指数用创业板指日 K 收盘价。下跌幅度＝阶段低点收盘 ÷ 阶段高点收盘 − 1；反弹幅度＝窗口终点收盘 ÷ 起点收盘 − 1。交易日计数含首尾，播放轴从 T+0 开始。</p>
      <p>2015、2022 年按阶段收盘高点和后续反弹收盘高点统计。2026 年绘制至最新已收盘且已归档的交易日，阶段低点及其后反弹收盘高点随本轮行情重新计算。</p>
      <p>20 日均线偏离度引用广发证券 2026-11-01 研报原值：{cycles.map(c=>c.year+" 年 "+c.reportedDeviation+"%").join("、")}。2026 年的研报数值对应当时观察窗口，单独列示。</p>
      <p>三轮创业板指曲线读取本机指数日 K 归档。代表股统计仅覆盖所列证券和日期。</p></article>
  </>;
}
