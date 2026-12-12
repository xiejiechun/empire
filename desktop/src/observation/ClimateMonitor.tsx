import { useState } from "react";
import { Button } from "antd";


type Bulletin={title:string;content:string;news_id:number;published_at:string;state:string|null;matched:string|null};
export type ClimateResult={state:string;evidence:Bulletin|null;reports:Bulletin[];outlook:{text:string;published_at:string;title:string}|null};

export function ClimateMonitor({report}:{report:ClimateResult}){
  const [expanded,setExpanded]=useState(false);
  const {state,evidence,reports,outlook}=report;
  return <div className="climate-monitor"><header><strong>本地通报记录</strong><b>{state}</b></header>
    <p>{evidence?"状态依据 · "+evidence.published_at.slice(0,10)+"　"+evidence.title:"尚未找到明确确认事件状态的报道。"}</p>
    {evidence?.matched && <blockquote><strong>触发状态的原句</strong><p>{evidence.matched}</p></blockquote>}
    <details className="enso-rules"><summary>这个锚点如何判定？</summary>
      <ol><li>从 2026-09-01 起读取本地新浪财经归档。标题须含“厄尔尼诺”或“ENSO”，并点名世界气象组织、国家气候中心、中国气象局或美国气候预测中心。</li>
      <li>在标题和正文前 1,600 字内匹配明确的持续或结束措辞，排除规则识别到的预测、否定和历史比较。未命中显示“待确认”。</li>
      <li>采用最近的持续确认，超过 45 天无新确认显示“待更新”。一旦识别到本轮首次明确结束，保留该报道和时间。日期取新闻发布时间。</li></ol>
      <p>概率预报单列。历史名录另按三个月海温指数识别，因此两种起止日期可以不同。</p></details>
    {outlook && state!=="已结束" && <blockquote><strong>最近收录的概率预报 · {outlook.published_at.slice(0,10)}</strong><p>{outlook.text}。</p></blockquote>}
    {(expanded?reports:reports.slice(0,2)).map(r=><details key={r.news_id}><summary>{r.published_at.slice(0,10)}　{r.title}</summary><p>{r.content}</p></details>)}
    {reports.length>2 && <Button size="small" type="link" onClick={()=>setExpanded(!expanded)}>{expanded?"收起记录":"查看更多 · "+reports.length+" 条通报"}</Button>}
  </div>;
}
