import { StarFilled, StarOutlined } from "@ant-design/icons";
import { Button } from "antd";

type Value = number | string | null;
export interface Evidence { kind:string; role:string; commercial:boolean; theme:string; parent:string|null; category:string; reason:string; source_date:string|null }
export interface Candidate {
  unified_code:string; name:string; evidence:Evidence[]; price?:Value; change_pct?:Value;
  earnings?:{report_date:string; announcement_date:string; net_profit:Value; previous_profit:Value; operating_cashflow:Value; revenue:Value};
  valuation?:{current:Value; median:Value};
}
export const number = (v:Value|undefined, unit="", scale=1) =>
  v == null ? "—" : (Number(v)/scale).toFixed(2)+unit;

export function CandidateDetail({stock,watched,onToggle}:{stock:Candidate;watched:boolean;onToggle:()=>void}) {
  const {earnings,valuation}=stock;
  return <aside className="oc-panel oc-detail" aria-label="候选研究详情">
    <header className="oc-detail-head"><div><small>A 股研究详情</small><h3>{stock.name}</h3>
      <code>{stock.unified_code}</code></div>
      <Button size="small" aria-pressed={watched} onClick={onToggle} icon={watched?<StarFilled/>:<StarOutlined/>}>
        {watched?"移出跟踪":"加入跟踪"}</Button></header>
    <section><h4>关联依据</h4>{stock.evidence.map((e,i)=><div className="oc-evidence" key={i}>
      <strong>{e.kind} · {e.role}</strong><blockquote>{e.reason}</blockquote>
      <small>开盘啦 · {[e.theme,e.parent,e.category].filter(Boolean).join(" › ")}<br/>{e.source_date?.slice(0,10) ?? "资料日期未提供"}</small>
    </div>)}</section>
    <section><h4>盈利与估值</h4><dl className="oc-fundamentals">
      <div><dt>归母净利润</dt><dd>{number(earnings?.net_profit," 亿元",1e8)}</dd></div>
      <div><dt>上年同期</dt><dd>{number(earnings?.previous_profit," 亿元",1e8)}</dd></div>
      <div><dt>市盈率（TTM）</dt><dd>{number(valuation?.current," 倍")}</dd></div>
      <div><dt>近三年市盈率中位数</dt><dd>{number(valuation?.median," 倍")}</dd></div>
    </dl><small>报告期 {earnings?.report_date ?? "—"}　公告日 {earnings?.announcement_date ?? "—"}</small></section>
  </aside>;
}
