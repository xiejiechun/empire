import { useState } from "react";
import { ArrowRightOutlined, StarFilled, StarOutlined } from "@ant-design/icons";
import { Button, Modal } from "antd";
import { MinuteChart } from "./MinuteChart";
import { number } from "./OverseasCandidate";
import type { PairSelection } from "./OverseasMapping";
import { financeLabel, label, nextStep, pct, relative, tone, type Board, type DeskData, type Idea, type Metric } from "./overseas-research";

export interface Watch {
  codes:string[];
  toggle:(code:string)=>void;
}

function ReturnBar({title,value,max}:{title:string;value:Metric;max:number}) {
  const length=Math.abs(value??0)/max*49;
  return <div className="od-return">
    <span>{title}</span>
    <div aria-hidden="true"><i className={tone(value)} style={{width:length+"%",left:((value??0)<0?50-length:50)+"%"}}/></div>
    <b className={tone(value)}>{pct(value)}</b>
  </div>;
}

function History({idea:r,data}:{idea:Idea;data:DeskData}) {
  const [period,setPeriod]=useState<"session"|"five">("five");
  const {study,symbol}=r.link, stats=study[period], difference=relative(stats);
  const max=Math.max(.1, Math.abs(stats.median??0),Math.abs(stats.typical??0));
  const enough=stats.count>=10 && stats.typical_count>=10;
  const horizon=period==="five"?"第 5 日":"当日";
  return <section className="od-history" aria-label="历史传导检验">
    <header><h4>开盘后还有空间吗？</h4><div className="od-period" role="group" aria-label="持有窗口">
      <button aria-pressed={period==="session"} onClick={()=>setPeriod("session")}>当日</button>
      <button aria-pressed={period==="five"} onClick={()=>setPeriod("five")}>5 日</button>
    </div></header>
    <p>{symbol} 收涨 ≥ {data.board.limits.us_gain}% 后，A 股响应日开盘至{horizon}收盘的中位涨跌幅</p>
    <ReturnBar title={"触发 "+stats.count+" 次"} value={stats.median} max={max}/>
    <ReturnBar title={"其余 "+stats.typical_count+" 次"} value={stats.typical} max={max}/>
    {stats.count>0 && <div className="od-stats">
      <span>上涨 <b>{stats.positive}/{stats.count}</b></span><span>最差 <b>{pct(stats.worst)}</b></span>
      <span>跳空中位 <b>{pct(study.gap)}</b></span>
    </div>}
    <p className="od-conclusion">{!enough || difference==null?"可比样本不足 10 次，仅展示已有记录。":
      Math.abs(difference)<0.005?"触发日与其余配对日的中位表现接近。":
      "触发后中位表现"+(difference>0?"高于":"低于")+"其余配对日 "+Math.abs(difference).toFixed(2)+" 个百分点。"}</p>
    {!!study.recent.length && <details><summary>最近 {study.recent.length} 次触发记录</summary>
      <div className="od-events" tabIndex={0} role="region" aria-label="历史触发明细">
        <table><thead><tr>{["美东日期","美股涨幅","响应日","当日","第 5 日"].map(t=><th key={t} scope="col">{t}</th>)}</tr></thead>
          <tbody>{study.recent.map(e=><tr key={e.us_day}>
            <th scope="row">{e.us_day.slice(2)}</th><td>{pct(e.change,1)}</td><td>{e.day.slice(2)}</td>
            <td className={tone(e.session)}>{pct(e.session,1)}</td><td className={tone(e.five)}>{pct(e.five,1)}</td>
          </tr>)}</tbody></table>
      </div>
      <small>从响应日开盘算起。缺价、权息或尚未走完的 5 日窗口留空。各次观察区间可能重叠。</small>
    </details>}
  </section>;
}

interface DetailProps {
  idea:Idea; data:DeskData; watch:Watch;
  onInspect:(pair:PairSelection)=>void;
  onSelectLink:(linkIndex:number)=>void;
}
export function StudyDetail({idea:r,data,watch,onInspect,onSelectLink}:DetailProps) {
  const {link,stock,accounts,cn}=r, {board:b}=data;
  const path=data.paths.find(p=>p.name===link.path);
  const evidence=path?.members[link.symbol]?.[r.code]?.find(e=>e.kind===link.kind);
  const watched=watch.codes.includes(r.code);
  const metrics=[
    ["营收同比",pct(accounts.sales)],["归母利润同比",pct(accounts.profit)],["经营现金流 / 归母",number(accounts.cash," 倍")],
    ["滚动市盈率",number(stock.valuation?.current," 倍")],["近三年中位",number(stock.valuation?.median," 倍")],
    ["收盘量 / 前 20 日中位",number(cn.volume," 倍")],
  ];
  return <article className="od-study" aria-label="个股研究">
    <header className="od-stock-head"><div><h3>{stock.name} <code>{r.code}</code></h3>
      <span>{data.domestic_day} 收盘　{number(stock.price," 元")}　<b className={tone(cn.change)}>{pct(cn.change)}</b></span></div>
      <Button size="small" type="text" aria-pressed={watched} onClick={()=>watch.toggle(r.code)}
        icon={watched?<StarFilled/>:<StarOutlined/>}>{watched?"移出跟踪":"加入跟踪"}</Button>
    </header>
    <div className="od-path"><div><b>{link.symbol} <span className={tone(link.us_change)}>{pct(link.us_change)}</span></b>
      <ArrowRightOutlined aria-hidden/><span>{link.role}</span></div>
      <small>{link.path} · {link.kind}</small>
      {r.links.length>1 && <div className="od-alternate" role="group" aria-label="该股其他关联">
        {r.links.map((l,i)=><button key={l.path+l.symbol} aria-pressed={l===link} title={l.role} onClick={()=>onSelectLink(i)}>{l.symbol}</button>)}
      </div>}
    </div>
    <div className="od-plan">
      <h4>{label(r)} · 下一步</h4><p>{nextStep(r,b)}</p>
      {b.state==="closed" && link.commercial && cn.change!=null && b.benchmark!=null &&
        <small>响应日较映射池中位 {number(cn.change-b.benchmark," 个百分点")} · 成交量比 {number(cn.volume," 倍")}</small>}
      {(link.status==="watch" || link.status==="priority") && r.financial!=="priority" && <p>{r.note}</p>}
      <p className="od-risk"><strong>风险</strong> {path?.invalidate}</p>
      {link.commercial && link.study.session.count>=10 && link.study.five.count>=10 &&
        <p className="od-glance">美股涨 ≥ {b.limits.us_gain}% 后的中位数 <span>当日 <b className={tone(link.study.session.median)}>{pct(link.study.session.median)}</b></span>
          <span>5 日 <b className={tone(link.study.five.median)}>{pct(link.study.five.median)}</b></span>
          <span>最差 5 日 <b>{pct(link.study.five.worst)}</b></span></p>}
    </div>
    <MinuteChart board={b} symbol={link.symbol}/>
    <div className="od-inspect"><Button type="primary" onClick={()=>onInspect({code:r.code,symbol:link.symbol,path:link.path})}>
      对照日 K 与原文 <ArrowRightOutlined/></Button>
      <details><summary>关联依据</summary>
        <p>{evidence?.reason}</p><small>开盘啦 · {evidence?.source_date?.slice(0,10)??"资料日期未知"}</small>
      </details>
    </div>
    <History idea={r} data={data}/>
    <section className="od-accounts"><header><h4>业绩与估值</h4><small>{financeLabel[r.financial]}</small></header>
      <dl>{metrics.map(([title,value])=><div key={title}><dt>{title}</dt><dd>{value}</dd></div>)}</dl>
      <small>报告期 {stock.earnings?.report_date??"—"} · 公告 {stock.earnings?.announcement_date??"—"}</small>
      <p>{r.note}</p><p>{path?.confirm}</p>
    </section>
  </article>;
}

export function CompareIdeas({ideas,board,domesticDay,open,onClose}:{ideas:Idea[];board:Board;domesticDay:string|null;open:boolean;onClose:()=>void}) {
  const lines:[string,(r:Idea)=>string][]=[
    ["研究判断",label],["美东 "+(board.us_day??"—"),r=>r.link.symbol+" "+pct(r.link.us_change)],["尾盘 30 分 / 距分时高点",r=>{
      const minute=board.drivers[r.link.symbol]?.minute;
      return pct(minute?.tail)+" / "+pct(minute?.drawdown);
    }],["业务关系",r=>r.link.kind+" · "+r.link.role],
    [(board.target && domesticDay && board.target>domesticDay?"前收 ":"A 股 ")+(domesticDay??"—"),r=>number(r.stock.price)+"  "+pct(r.cn.change)],
    ["美股涨 ≥ "+board.limits.us_gain+"% 后当日 / 5 日中位",r=>pct(r.link.study.session.median)+" / "+pct(r.link.study.five.median)],
    ["5 日上涨次数",r=>r.link.study.five.count?r.link.study.five.positive+" / "+r.link.study.five.count:"—"],
    ["其余配对日 5 日中位",r=>pct(r.link.study.five.typical)],
    ["最差 5 日",r=>pct(r.link.study.five.worst)],
    ["报告期",r=>r.stock.earnings?.report_date??"—"],["营收同比",r=>pct(r.accounts.sales)],["归母利润同比",r=>pct(r.accounts.profit)],
    ["经营现金流 / 归母",r=>number(r.accounts.cash," 倍")],["当前 PE / 历史中位",r=>number(r.stock.valuation?.current)+" / "+number(r.stock.valuation?.median)],
    ["估值折价",r=>number(r.accounts.discount,"%")],["下一步",r=>nextStep(r,board)],["业绩复核",r=>r.note],
  ];
  return <Modal title="候选对比" open={open} onCancel={onClose} footer={null} width={890}>
    <div className="od-compare" role="region" aria-label="候选对比数据" tabIndex={0}>
      <table><thead><tr><th scope="col">对比项</th>{ideas.map(r=><th key={r.code} scope="col">{r.stock.name}</th>)}</tr></thead>
        <tbody>{lines.map(([name,read])=><tr key={name}><th scope="row">{name}</th>{ideas.map(r=><td key={r.code}>{read(r)}</td>)}</tr>)}</tbody></table>
    </div>
    <p>历史表现按各自美股收涨至少 {board.limits.us_gain}% 后的 A 股开盘价起算。不同公司的触发日期和样本数可能不同。</p>
  </Modal>;
}
