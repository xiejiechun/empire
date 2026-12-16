import { useState } from "react";
import { Alert, Button, Checkbox, Empty, Select } from "antd";
import { ArrowRightOutlined, RightOutlined, StarOutlined } from "@ant-design/icons";
import { CandidateDetail, number, type Candidate, type Evidence } from "./OverseasCandidate";
import { MinuteChart } from "./MinuteChart";
import type { Board } from "./overseas-research";
import { PairCandles } from "./PairCandles";
import type { Watch } from "./OverseasStudy";
import "./overseas-pair.css";

interface Path {
  name:string; symbols:string[]; logic:string; confirm:string; invalidate:string;
  members:Record<string,Record<string,Evidence[]>>; pending:Record<string,number>;
}
export interface Mapping {paths:Path[]; stocks:Record<string,Omit<Candidate,"evidence">>; domestic_day:string|null; names:Record<string,string>}
export interface PairSelection {path:string; symbol:string; code:string}
export function OverseasMapping({refresh,activeView,data,initial,watch,forecast}:{forecast:boolean;watch:Watch;refresh:number;activeView:boolean;data:Mapping & {board:Board; upcoming:Board|null};initial?:PairSelection}) {
  const [selected,setSelected]=useState(initial?.path ?? "CPU 与封测"), [code,setCode]=useState(initial?.code ?? "");
  const [us,setUs]=useState(initial?.symbol ?? "");
  const [onlyWatch,setOnlyWatch]=useState(false);
  const [onlyNamed,setOnlyNamed]=useState(false);
  if(!activeView) return null;
  const {paths,stocks,domestic_day,names}=data;
  function visibleMembers(path:Path, symbol:string) {
    return Object.entries(path.members[symbol]??{}).filter(([id])=>!onlyWatch || watch.codes.includes(id));
  }
  const visiblePaths=paths.filter(p=>!onlyWatch || p.symbols.some(s=>visibleMembers(p,s).length));
  const path=visiblePaths.find(p=>p.name===selected) ?? visiblePaths[0];
  const symbols=path?.symbols.filter(s=>!onlyWatch || visibleMembers(path,s).length) ?? [];
  const symbol=symbols.includes(us)?us:symbols[0];
  const entries=path && symbol ? visibleMembers(path,symbol) : [];
  const matches=(e:Evidence[])=>!onlyNamed || e.some(r=>r.kind!=="产业对照");
  const rows=entries.filter(([,e])=>matches(e)).map(([id,evidence])=>({...stocks[id],evidence}));
  const current=rows.find(s=>s.unified_code===code) ?? rows[0];
  const options=visiblePaths.flatMap(p=>p.symbols.flatMap(s=>visibleMembers(p,s).filter(([,e])=>matches(e)).map(([id,e])=>({
    value:[p.name,s,id].join("|"),path:p.name,symbol:s,code:id,
    label:s+" · "+names[s]+" → "+stocks[id].name+" "+id+"　"+p.name+" · "+e[0].role,
  }))));
  return <section className="oc-map">
    <div className="op-find"><Select showSearch={{optionFilterProp:"label"}} aria-label="跨路径检索映射"
      value={null} placeholder="搜索美股、A 股名称 / 代码或产品" options={options} popupMatchSelectWidth={false}
      onSelect={(_,o)=>{setSelected(o.path);setUs(o.symbol);setCode(o.code);}}/>
      <Checkbox checked={onlyNamed} onChange={e=>setOnlyNamed(e.target.checked)}>仅看来源点名</Checkbox>
      <Button size="small" icon={<StarOutlined/>} aria-pressed={onlyWatch} onClick={()=>setOnlyWatch(v=>!v)}>{onlyWatch?"退出跟踪筛选":"我的跟踪"}</Button></div>
    <div className="op-pair-picker">
      <label>产业传导路径<Select aria-label="产业传导路径" value={path?.name} options={visiblePaths.map(p=>({value:p.name}))}
        onChange={v=>{setSelected(v);setUs("");setCode("");}}/></label>
      <label>美股观察标的<Select aria-label="美股观察标的" value={symbol} options={symbols.map(v=>({value:v,label:v+" · "+names[v]}))} onChange={v=>{setUs(v);setCode("");}}/></label>
      <ArrowRightOutlined aria-hidden/>
      <label>A 股映射标的<Select aria-label="A 股映射标的" value={current?.unified_code}
        options={rows.map(r=>({value:r.unified_code,label:r.name+" · "+r.unified_code}))} onChange={setCode}/></label>
    </div>
    {!path ? <Empty description={onlyWatch?"暂无跟踪标的，可从候选详情加入跟踪。":"暂无传导路径"}/> : <>
      {symbol && path.pending[symbol]>0 && <Alert type="warning" title={path.pending[symbol]+" 条关联原文缺失或有修订，等待复核"}/>}
      {current && <div className="op-thesis"><strong>{current.evidence[0].kind} · {current.evidence[0].role}</strong><span>{path.logic}</span></div>}
      {symbol && <MinuteChart board={forecast && data.upcoming ? data.upcoming : data.board} symbol={symbol}/>}
      {current && symbol && <PairCandles forecast={forecast} symbol={symbol} code={current.unified_code} name={current.name} refresh={refresh}/>}
      <div className="oc-workspace"><div className="oc-panel oc-analysis">
        <section className="oc-candidates"><header className="oc-section-title"><h3>{symbol} 对应 A 股 · {rows.length} 只</h3>
          <small>境内收盘 {domestic_day ?? "暂无归档"}</small></header>
          {rows.length===0 ? <Empty description={onlyNamed && entries.length?"此美股在该路径暂无来源点名的候选，取消筛选可查看产业对照。":"当前归档缺少已核对的配对原文"}/> :
          <div className="oc-scroll"><table><thead><tr><th>标的</th><th>映射依据</th><th>收盘 / 元</th><th>日变动</th><th>市盈率 TTM</th></tr></thead>
            <tbody>{rows.map(s=><tr key={s.unified_code} data-selected={current===s} onClick={()=>setCode(s.unified_code)}>
              <th><button aria-pressed={current===s} onClick={()=>setCode(s.unified_code)}>{s.name}<RightOutlined/></button>
                <code>{s.unified_code}</code></th><td>{Array.from(new Set(s.evidence.map(e=>e.role))).join("、")}</td>
              <td>{number(s.price)}</td><td className={Number(s.change_pct)>0?"to-rise":Number(s.change_pct)<0?"to-fall":""}>
                {Number(s.change_pct)>0?"+":""}{number(s.change_pct,"%")}</td><td>{number(s.valuation?.current)}</td></tr>)}</tbody></table></div>}
        </section>
        <section className="oc-tests"><h4>判断条件</h4><dl><div><dt>验证信号</dt><dd>{path.confirm}</dd></div>
          <div><dt>削弱信号</dt><dd>{path.invalidate}</dd></div></dl></section>
      </div>{current && <CandidateDetail stock={current} watched={watch.codes.includes(current.unified_code)} onToggle={()=>watch.toggle(current.unified_code)}/>}</div></>}
  </section>;
}
