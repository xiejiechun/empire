import type { ReactNode } from "react";

const anchors = [
  {name:"11 月海温距平", value:"+3.3°C", detail:"Niño 3.4 区域，8–10 月滑动均值 +2.96°C"},
  {name:"历史定位", value:"1950 年以来", detail:"图谱将本轮强度列为该时期最强"},
  {name:"持续概率", value:"约 100%", detail:"图谱预测持续至 2027 年 3 月，3–5 月为 80%"},
  {name:"影响时滞", value:"约半年", detail:"图谱推演的产量与价格窗口为 2027 年一至三季度"},
];
export function ClimateAnchors() {
  return <><p className="to-source">据 2026-12-05 参考图谱。原图引用世界气象组织 12 月 3–4 日通报及国家气候中心 12 月 2 日资料，以下为图谱当时的读数和推演。历史对比采用 NOAA/CPC 季节 ONI。</p>
    <dl className="climate-anchors">{anchors.map(a=><div key={a.name}><dt>{a.name}</dt><dd>{a.value}</dd><small>{a.detail}</small></div>)}</dl></>;
}
export function ReportSection({id,title,children}:{id:string;title:string;children:ReactNode}) {
  return <section id={id} className="theme-chapter"><h3>{title}</h3>{children}</section>;
}
