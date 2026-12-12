import { useRef, useState } from "react";
import { Alert, Segmented, Spin } from "antd";
import "./overseas.css";
import { OverseasMapping, type PairSelection } from "./OverseasMapping";
import { OpportunityBoard } from "./OpportunityBoard";
import type { Board } from "./overseas-research";
import { useQuery } from "../api";
import { LiveQuotes } from "./OverseasLive";
import { LIVE_REFRESH_MS, marketRevision, type Snapshot } from "./overseas-live";
import { performance, Trend } from "./ThemeTrend";

type Price = string | null;
interface Equity {
  symbol: string; name: string; segment: string; unified_code: string;
  closes: Price[]; warnings: string[];
}
const price = (value?: Price) => value == null ? "—" : Number(value).toFixed(2);
function movement(first?: Price, last?: Price) {
  const value = performance(first, last);
  return <span className={value.startsWith("+") ? "to-rise" : value.startsWith("-") ? "to-fall" : ""}>{value}</span>;
}

function Daily({refresh}:{refresh:number}) {
  const [length,setLength] = useState(20);
  const q = useQuery("observation.theme",{theme_id:"us-ai-core",page:1},null,true,"observation.query",refresh);
  if (q.error) return <Alert type="error" title={q.error}/>;
  if (!q.data) return <Spin/>;
  const {days,rows}: {days:string[]; rows:Equity[]} = q.data;
  const visible = days.slice(-length);
  return <><div className="trend-controls"><Segmented aria-label="美股走势区间" value={length} onChange={setLength}
    options={[{label:"20 日",value:20},{label:"60 日",value:60}]}/>
    <small>{days.length ? visible[0]+" 至 "+days.at(-1)+"（美东交易日）" : "暂无已归档美股日线"}</small></div>
    <p className="to-note">日变动按相邻两个已归档市场日期的收盘价计算。缺价留空，来源复权口径待确认。</p>
    <div className="to-grid oc-daily">{Array.from(new Set(rows.map(r=>r.segment))).map(segment=><article key={segment}>
      <h4>{segment}</h4><div className="to-scroll"><table><thead><tr><th>标的</th><th>收盘（美元）</th><th>日变动</th><th>区间走势</th></tr></thead>
      <tbody>{rows.filter(r=>r.segment===segment).map(r=><tr key={r.symbol}><th>{r.name}<small>{r.symbol}</small></th>
        <td>{price(r.closes.at(-1))}{r.warnings.filter(day=>visible.includes(day)).map(day=><small key={day}>{day} 开高低收异常，保留原值</small>)}</td>
        <td>{movement(r.closes.at(-2),r.closes.at(-1))}</td><td><Trend days={days} closes={r.closes} length={length}/></td>
      </tr>)}</tbody></table></div></article>)}</div></>;
}

const savedKey = "empire.observation.overseas.watch.v1";
const liveDependencies = ["collection.control", "us_ai.latest.query"] as const;
function savedCodes():string[] {
  try {
    const data:unknown=JSON.parse(localStorage.getItem(savedKey) || "[]");
    return Array.isArray(data) ? data.filter((v):v is string=>typeof v==="string") : [];
  } catch { return []; }
}

export function OverseasChain({refresh}:{refresh:number}) {
  const [mode,setMode] = useState("机会筛选");
  const [forecastTarget,setForecastTarget]=useState("");
  const [codes,setCodes]=useState(savedCodes);
  const [saveError,setSaveError]=useState("");
  const mast=useRef<HTMLElement>(null);
  function toggle(code:string) {
    const next=codes.includes(code)?codes.filter(id=>id!==code):[...codes,code];
    try {
      localStorage.setItem(savedKey,JSON.stringify(next));
      setCodes(next);
      setSaveError("");
    } catch { setSaveError("本机跟踪名单保存失败。"); }
  }
  const watch={codes,toggle};
  function show(view:string) {
    setMode(view);
    mast.current?.scrollIntoView({block:"nearest"});
  }
  const [jump,setJump]=useState<{pair:PairSelection;revision:number}>();
  const research=mode==="机会筛选" || mode==="跨市场对照";
  const q=useQuery("observation.theme",{theme_id:"ai-mapping",page:1},300000,research,"observation.query",refresh+marketRevision(Date.now()));
  const live=useQuery("preview.read",{ident:"ths-us-ai-live",view:"latest",filters:{}},LIVE_REFRESH_MS,
    mode==="机会筛选" || mode==="盘中快照",liveDependencies,refresh);
  const rows:Snapshot[]|undefined=live.data?.rows;
  const upcoming:Board|null=q.data?.upcoming;
  const nextTarget=upcoming?.target;
  const forecast=nextTarget===forecastTarget ? upcoming : null;
  function inspect(pair:PairSelection) {
    setJump(previous=>({pair,revision:(previous?.revision??0)+1}));
    show("跨市场对照");
  }
  return <section id="us-ai-chain"><header className="oc-mast" ref={mast}>
    <div className="oc-title"><h2>海外链</h2><p>美股 AI 产业链与 A 股机会</p></div>
    <div className="oc-modes" role="group" aria-label="海外链视图">{["机会筛选","跨市场对照","日终走势","盘中快照"].map(view=>
      <button key={view} aria-pressed={view===mode} onClick={()=>show(view)}>{view}</button>)}</div></header>
    {saveError && <Alert type="error" title={saveError}/>}
    {research && q.error && <Alert type="error" title={q.error}/>}
    {research && !q.data && !q.error && <Spin/>}
    {q.data && !q.error && <>
      {research && <div className="oc-session">
        <div role="group" aria-label="观察时点">
          <button aria-pressed={!forecast} onClick={()=>setForecastTarget("")}>
            A 股收盘复盘 · {q.data.domestic_day??"待更新"}</button>
          {nextTarget && <button aria-pressed={!!forecast} onClick={()=>setForecastTarget(nextTarget)}>
            下一交易日前瞻 · {nextTarget}</button>}
        </div>
        <span>{forecast?"美东 "+forecast.us_day+" 收盘 · A 股行情仅作前收参考":
          "截至北京时间 14:59:59 · 美东 "+(q.data.board.us_day??"—")+" 收盘"}</span>
      </div>}
      <OpportunityBoard watch={watch} active={mode==="机会筛选"}
        data={forecast?{...q.data,board:forecast}:q.data} onInspect={inspect}
        liveRows={rows} liveError={live.error} onQuotes={()=>show("盘中快照")}/>
      <OverseasMapping forecast={!!forecast} watch={watch} key={jump?.revision??0} initial={jump?.pair} data={q.data} activeView={mode==="跨市场对照"} refresh={q.stamp??refresh}/>
    </>}
    {mode==="日终走势" && <Daily refresh={refresh}/>}
    {mode==="盘中快照" && <LiveQuotes rows={rows} error={live.error}/>}</section>;
}
