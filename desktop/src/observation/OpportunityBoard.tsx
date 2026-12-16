
import { useLayoutEffect, useRef, useState } from "react";
import { Button, Checkbox, Input } from "antd";
import { ArrowDownOutlined, ArrowUpOutlined, CloseOutlined, ColumnHeightOutlined, SearchOutlined, StarFilled } from "@ant-design/icons";
import { LiveMonitor } from "./OverseasLive";
import { CompareIdeas, StudyDetail, type Watch } from "./OverseasStudy";
import { Trend } from "./ThemeTrend";
import { filters, ideaList, label, ordered, pct, tone, tailThreshold,
  type DeskData, type Filter, type Idea, type Sort } from "./overseas-research";
import type { PairSelection } from "./OverseasMapping";
import type { Snapshot } from "./overseas-live";
import "./opportunity-board.css";

interface BoardProps {
  active:boolean; data:DeskData; onInspect:(p:PairSelection)=>void;
  liveRows:Snapshot[]|undefined; liveError:string; onQuotes:()=>void; watch:Watch;
}
const phases={carried:"沿用上一美股收盘，不重复确认",pending:"等待 A 股收盘",closed:"已核对 A 股响应",overlap:"多日共用响应日",stale:"等待行情或日历更新"};
const fields:[Sort,string][]=[["stage","研究判断"],["driver","美股收盘"],["change","A 股涨跌"],["discount","估值折价"],["five","历史 5 日"]];

function MarketBrief({data,ticker,pick,forecast}:{data:DeskData;ticker:string;forecast:boolean;pick:(s:string)=>void}) {
  const [expanded,setExpanded]=useState(false);
  const b=data.board;
  const eventRows=ordered(ideaList(data,"隔夜催化",[]),b.stages);
  const joint=eventRows.filter(r=>r.financial==="priority");
  const confirmed=eventRows.filter(r=>r.link.status==="priority");
  const risks=b.rows.filter(r=>r.links.some(l=>l.stage==="risk")).length;
  const missed=b.rows.filter(r=>r.links.some(l=>l.stage==="missed")).length;
  const drivers=Object.entries(b.drivers).sort((a,b)=>Math.abs(b[1].change??0)-Math.abs(a[1].change??0));
  const strongest=confirmed.length?confirmed:joint.length?joint:eventRows;
  const names=strongest.slice(0,3).map(r=>r.stock.name).join("、")+(strongest.length>3?"等 "+strongest.length+" 只":"");
  const headline=confirmed.length?"量价确认 · "+names:joint.length?"业绩与隔夜催化重合 · "+names:
    eventRows.length?"等待 A 股响应 · "+names:b.state==="stale"?"两地行情待更新":b.state==="overlap"?"长假期间有多个美股交易日":
    b.state==="carried"?"本轮没有新增美股收盘":missed?"隔夜上涨后，"+missed+" 只 A 股量价响应不足":
    risks?"海外转弱 · "+risks+" 只 A 股需要复核":"本轮暂无通过筛选的隔夜催化";
  return <section className="od-brief" aria-label="收盘研究摘要">
    <header><div><h3>{headline}</h3>
      <p>美东 {b.us_day??"—"} 收盘　{b.state==="carried"||b.state==="stale"?"·":"→"}　A 股 {forecast?b.target:data.domestic_day??"待核对"} · {phases[b.state]}</p></div>
      <div className="od-breadth"><span>{forecast?"上日映射池":"A 股映射池"} · {data.domestic_day??"待更新"}</span>
        <b>{b.rising} / {b.quotes} 上涨　中位 <span className={tone(b.benchmark)}>{pct(b.benchmark)}</span></b></div>
    </header>
    <div className="od-drivers" role="group" aria-label="按美股驱动筛选">
      {drivers.slice(0,expanded?drivers.length:5).map(([symbol,d])=>{
        const related=b.rows.filter(r=>r.links.some(l=>l.symbol===symbol));
        const count=related.filter(r=>r.links.some(l=>l.symbol===symbol && l.commercial)).length;
        return <button key={symbol} aria-pressed={ticker===symbol} onClick={()=>pick(ticker===symbol?"":symbol)}
          aria-label={symbol+" "+data.names[symbol]+" "+pct(d.change)} title={data.names[symbol]+" · 近 5 日 "+pct(d.five)+" · 近 20 日 "+pct(d.twenty)}>
          <span><b>{symbol}</b><strong className={tone(d.change)}>{pct(d.change)}</strong></span>
          <div><small>{count?count+" 家商业关联":related.length?related.length+" 家仅供对照":"暂无映射"}</small>
            <Trend days={b.days} closes={d.closes} length={21}/></div>
          <div><small>尾盘 30 分</small><b className={tone(d.minute?.tail)}>{pct(d.minute?.tail)}</b></div>
        </button>;
      })}
      {drivers.length>5 && <button className="od-expand" onClick={()=>setExpanded(v=>!v)} aria-expanded={expanded}>{expanded?"收起":"全部 "+drivers.length}</button>}
    </div>
  </section>;
}

function Rules({data}:{data:DeskData}) {
  const b=data.board, t=b.limits;
  return <details className="od-rules"><summary>研究顺序、筛选条件与样本口径</summary>
    <p>复盘按最近已归档 A 股交易日北京时间 14:59:59 前最近的美股常规收盘对齐。周末沿用周五复盘，后续美股收盘进入下一交易日前瞻。盘中采样只提示异动。美股休市时沿用的旧收盘仅作参考。</p>
    <p>先看量价已确认、业绩与隔夜催化重合的双重线索，再看单项线索、回款和风险。每只 A 股列一次，同档按估值折价从高到低排列。点击美股可查看该公司的全部配对。原文只提认证、适配、分销、上游或同业时，单独展示关系类型。</p>
    <p>尾盘走强从隔夜催化中筛出美东 15:30 至 16:00 分时价上涨至少 {tailThreshold}% 的关联。缺价或尾盘累计量未增加时显示 —。日涨幅独立取正式日 K，历史样本仍按日涨幅统计。</p>
    <p>隔夜催化要求原文有订单、供货、客户、产品应用、封测合作或间接供应等商业关联，且美股收涨至少 {t.us_gain}%。随后首个 A 股交易日要收涨、跑赢映射池中位至少 {t.excess} 个百分点、成交量达到前 20 个交易日中位的 {t.volume} 倍，才算量价确认。至少半数池内股票有可比行情才计算中位。长假多对一、缺价、已知权息日或过期时暂停确认。</p>
    <p>业绩支撑要求有商业关联，营收和归母利润均在正基数上同比增长，正滚动市盈率较自身近三年历史中位折价至少 {t.discount}%（至少 252 个历史有效值），经营现金流至少达到同期归母利润的 {t.cash} 倍。仅现金流不足列为回款待核。公司业绩涵盖全部业务。</p>
    <p>美股走势线展示最近 20 日收盘走势。历史检验自 {b.study_start??"可用起点"} 起，最多取近 252 个美股交易日。按当前配对，比较美股涨幅达到 {t.us_gain}% 与其余交易日之后的 A 股表现，按响应日开盘至当日或第 5 个交易日收盘计算。开盘跳空另按前收统计。排除一字开盘且全天无波动、跨假期多对一、已知权息、缺价及未走完的窗口。A 股不复权，美股复权口径待确认。样本可重叠，未计交易成本，结果仅供历史对照。</p>
  </details>;
}

function rowKey(r:Idea) {
  return [r.code,r.link.symbol,r.link.path].join("|");
}

export function OpportunityBoard({active,data,onInspect,liveRows,liveError,onQuotes,watch}:BoardProps) {
  const [filter,setFilter]=useState<Filter>("研究重点");
  const [query,setQuery]=useState(""), [ticker,setTicker]=useState("");
  const [order,setOrder]=useState<{key:Sort;asc:boolean}>({key:"stage",asc:false});
  const [selected,setSelected]=useState("");
  const [specific,setSpecific]=useState("");
  const [picks,setPicks]=useState<string[]>([]), [compare,setCompare]=useState(false);
  const [liveTicker,setLiveTicker]=useState("");
  const table=useRef<HTMLDivElement>(null), scrollTop=useRef(0);
  useLayoutEffect(()=>{
    if(active && table.current) table.current.scrollTop=scrollTop.current;
  },[active]);
  useLayoutEffect(()=>{
    scrollTop.current=0;
    if(table.current) table.current.scrollTop=0;
  },[filter,ticker,query,order,data.board.us_day,data.domestic_day]);
  if(!active) return null;
  const b=data.board, all=ideaList(data,"全池",watch.codes);
  const forecast=!!(b.target && data.domestic_day && b.target>data.domestic_day);
  const rows=ordered(ideaList(data,filter,watch.codes,ticker,query),b.stages,order.key,order.asc);
  const selectedRow=rows.find(r=>r.code===selected)??rows[0];
  const current=selectedRow && {
    ...selectedRow,
    link:selectedRow.links.find(link=>rowKey({...selectedRow,link})===specific)??selectedRow.link,
  };
  const comparisons=picks.flatMap(key=>{
    const stock=all.find(r=>r.code===key.split("|")[0]);
    const link=stock?.links.find(l=>rowKey({...stock,link:l})===key);
    return stock && link?[{...stock,link}]:[];
  });
  const pending=data.paths.reduce((n,p)=>n+Object.values(p.pending).reduce((a,x)=>a+x,0),0);
  function chooseFilter(next:Filter,symbol="") {
    setFilter(next);setTicker(symbol);setQuery("");setSpecific("");setSelected("");
    setOrder({key:"stage",asc:false});
  }
  function toggleCompare(r:Idea) {
    const saved=comparisons.find(c=>c.code===r.code);
    const retained=comparisons.filter(c=>c.code!==r.code).map(rowKey);
    setPicks(saved?retained:[...retained,rowKey(r)]);
  }
  function choose(r:Idea) {
    setSelected(r.code);setSpecific("");
  }
  return <section className="od-board" aria-label="海外链机会研究">
    <MarketBrief data={data} forecast={forecast} ticker={ticker} pick={symbol=>chooseFilter(symbol?"全池":"研究重点",symbol)}/>
    <LiveMonitor rows={liveRows} error={liveError} data={data} threshold={b.limits.us_gain}
      selected={liveTicker} onSelect={setLiveTicker} onInspect={onInspect} onQuotes={onQuotes}/>
    {pending>0 && <p className="od-notice">{pending} 条关联原文已修订或缺失，等待复核。</p>}
    <div className="od-filters">
      <div role="group" aria-label="筛选研究名单">{filters.map(f=><button key={f} aria-pressed={filter===f} onClick={()=>chooseFilter(f)}>
        {f} <span>{ideaList(data,f,watch.codes).length}</span></button>)}</div>
      <Input aria-label="搜索研究名单" placeholder="股票、代码或业务" prefix={<SearchOutlined/>} value={query} allowClear
        onChange={e=>{setQuery(e.target.value);setSpecific("");if(e.target.value){setFilter("全池");setTicker("");}}}/>
    </div>
    <div className="od-desk">
      <section className="od-roster" aria-label="研究名单">
        <header><h3>{ticker?ticker+" 映射":query?"搜索结果":"A 股候选"} <small>{rows.length} 只</small></h3>
          {ticker && <button className="od-clear" onClick={()=>chooseFilter("研究重点")}>清除筛选 <CloseOutlined/></button>}
          <div className="od-compare-tools">
            {comparisons.length>0 && <button className="od-clear" onClick={()=>setPicks([])}>清空</button>}
            <Button size="small" disabled={comparisons.length<2} onClick={()=>setCompare(true)}>{comparisons.length?"对比 "+comparisons.length+"/3":"勾选 2–3 只对比"}</Button>
          </div>
        </header>
        {rows.length?<div ref={table} onScroll={e=>{scrollTop.current=e.currentTarget.scrollTop;}} className="od-table" tabIndex={0} role="region" aria-label="候选排序与选择">
          <table><caption>海外链 A 股候选</caption><thead><tr><th scope="col">选</th><th scope="col">A 股标的</th>
            {fields.map(([key,title])=><th key={key} scope="col" aria-sort={order.key===key?(order.asc?"ascending":"descending"):undefined}>
              <button type="button" aria-description="可排序" onClick={()=>setOrder({key,asc:order.key===key?!order.asc:false})}>
                {key==="change" && forecast?"上日涨跌":title}{order.key!==key?<ColumnHeightOutlined aria-hidden/>:order.asc?<ArrowUpOutlined aria-hidden/>:<ArrowDownOutlined aria-hidden/>}
              </button></th>)}
          </tr></thead><tbody>{rows.map(r=>{
            const checked=comparisons.some(c=>c.code===r.code), link=r.link;
            return <tr key={r.code} data-selected={r.code===current?.code} onClick={()=>choose(r)}>
              <td onClick={e=>e.stopPropagation()}><Checkbox aria-label={"对比"+r.stock.name} checked={checked}
                disabled={!checked && comparisons.length>=3} onChange={()=>toggleCompare(current?.code===r.code?current:r)}/></td>
              <th scope="row"><button aria-pressed={r.code===current?.code} onClick={()=>choose(r)}>
                {r.stock.name}{watch.codes.includes(r.code) && <StarFilled aria-label="跟踪中"/>}</button><code>{r.code}</code></th>
              <td><span className="od-tag" data-stage={link.stage}>{label(r)}</span>
                {link.commercial && <small>{link.kind}</small>}</td>
              <td>{link.symbol} <b className={tone(link.us_change)}>{pct(link.us_change)}</b><small>尾盘 {pct(b.drivers[link.symbol]?.minute?.tail)}</small></td>
              <td className={tone(r.cn.change)}>{pct(r.cn.change)}</td>
              <td>{r.accounts.discount==null?"—":r.accounts.discount.toFixed(1)+"%"}</td>
              <td><b className={tone(link.study.five.median)}>{pct(link.study.five.median)}</b><small>{link.study.five.count<10?"仅 ":""}{link.study.five.count} 次</small></td>
            </tr>;
          })}</tbody></table>
        </div>:<div className="od-empty"><h4>{filter==="我的跟踪"?"尚未跟踪已映射的股票":"当前范围没有符合条件的标的"}</h4>
          <Button onClick={()=>chooseFilter("全池")}>查看全池</Button></div>}
        <footer>历史 5 日为美股收涨 ≥ {b.limits.us_gain}% 后，A 股响应日开盘至第 5 日收盘的涨跌幅中位数。负折价表示估值高于自身历史中位。</footer>
        {comparisons.length>0 && <div className="od-chosen">{comparisons.map(r=><button key={r.code} onClick={()=>toggleCompare(r)}>
          {r.stock.name} · {r.link.symbol} <CloseOutlined/></button>)}</div>}
      </section>
      {current?<StudyDetail key={rowKey(current)} idea={current} data={data} watch={watch} onInspect={onInspect}
        onSelectLink={i=>{
          const next={...current,link:current.links[i]};
          setSelected(next.code);
          setSpecific(rowKey(next));
          setPicks(keys=>keys.map(key=>key.split("|")[0]===next.code?rowKey(next):key));
        }}/>:
        <div className="od-empty"><h4>{phases[b.state]}</h4><p>已核对 {all.length} 只 A 股的产业关联，可从上方切换筛选范围。</p></div>}
    </div>
    <Rules data={data}/>
    <CompareIdeas ideas={comparisons} board={b} domesticDay={data.domestic_day} open={compare} onClose={()=>setCompare(false)}/>
  </section>;
}
