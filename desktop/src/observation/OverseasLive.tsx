import { RightOutlined } from "@ant-design/icons";
import { Alert, Spin } from "antd";
import { time } from "../api";
import type { Mapping, PairSelection } from "./OverseasMapping";
import { liveLinks, liveSignals, quoteChange, type LiveContext, type Snapshot } from "./overseas-live";

const price = (value: Snapshot["latest"]) => value==null ? "—" : Number(value).toFixed(2);
function Move({value}:{value:number|null}) {
  return <strong className={value==null?"":value>0?"to-rise":value<0?"to-fall":""}>
    {value==null?"—":(value>0?"+":"")+value.toFixed(2)+"%"}</strong>;
}

interface Feed {rows:Snapshot[]|undefined; error:string}
interface MonitorProps extends Feed {
  data:Mapping & {live_context:LiveContext}; threshold:number; selected:string; onSelect:(symbol:string)=>void;
  onInspect:(pair:PairSelection)=>void; onQuotes:()=>void;
}
export function LiveMonitor({rows,error,data,threshold,selected,onSelect,onInspect,onQuotes}:MonitorProps) {
  const pulse = liveSignals(rows??[],data.live_context,threshold,Date.now());
  const item = pulse.signals.find(s=>s.row.symbol===selected) ?? pulse.signals[0];
  const links = item ? liveLinks(item.row.symbol,data) : [];
  const state = error ? "快照读取失败" : rows===undefined ? "正在读取快照" : {
    empty:"暂无快照", stale:"采样过期或时间异常", outside:"常规时段外",
    unchecked:"缺少可核对的基准价", active:pulse.checked+" / "+rows.length+" 只已核对参考价",
  }[pulse.state];
  return <section className="oi-live" aria-label="美股盘中异动">
    <header><div><h3>美股盘中异动</h3><small>{state}{pulse.stamp && " · 北京时间采样 "+time(pulse.stamp)}</small></div>
      <button className="oi-live-all" onClick={onQuotes}>行情明细 <RightOutlined/></button></header>
    {!error && pulse.state==="active" && <div className="oi-live-body">
      {item ? <>
        <div className="oi-tickers" role="group" aria-label="异动美股">{pulse.signals.map(({row,change})=><button key={row.symbol}
          aria-pressed={item.row.symbol===row.symbol} onClick={()=>onSelect(row.symbol)}><b>{row.symbol}</b> <Move value={change}/></button>)}</div>
        <div className="oi-live-caption"><p><b>{item.row.name}</b> · {item.change>=0?"关注正向传导":"关注下行风险"}<span>美东 {pulse.sessionDay} → A 股 {pulse.target??"待核对交易日"}</span></p>
          <small>收盘后复核美股涨跌，再看 A 股响应。采样时刻与成交时刻可能不同。</small></div>
        {links.length ? <ul className="oi-live-links">{links.map(link=><li key={link.code}><button onClick={()=>onInspect(link)}>
          <b>{link.name}</b><small>{link.kind} · {link.role}</small><RightOutlined/>
        </button></li>)}</ul> : <p className="oi-live-empty">该美股暂无可核对的 A 股配对资料。</p>}
      </> : <p className="oi-live-empty">已核对的报价中，暂无涨跌幅达到 ±{threshold}% 的标的。</p>}
    </div>}
  </section>;
}

export function LiveQuotes({rows,error}:Feed) {
  if (error) return <Alert type="error" title={error}/>;
  if (!rows) return <Spin/>;
  if (!rows.length) return <p>暂无盘中快照，可在「美股AI核心股行情（盘中）」任务中查看采集状态。</p>;
  return <section className="oc-panel oc-live"><h3>盘中快照</h3><p>最近采样（北京时间）{time(rows[0].observed_at)}</p>
    <p className="to-note">涨跌幅按来源参考价计算。休市时可保留上次报价，采样时间与交易所报价时间可能不同。</p>
    <div className="oc-scroll"><table><thead><tr><th>标的</th><th>最新（美元）</th><th>参考价</th><th>涨跌幅</th><th>最高</th><th>最低</th></tr></thead>
    <tbody>{rows.map(r=><tr key={r.unified_code}><th>{r.name}<small>{r.symbol}</small></th><td>{price(r.latest)}</td>
      <td>{price(r.reference_price)}</td><td><Move value={quoteChange(r)}/></td><td>{price(r.high)}</td><td>{price(r.low)}</td></tr>)}</tbody></table></div></section>;
}
