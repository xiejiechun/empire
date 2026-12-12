import { useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { ReleaseDetails, type Macro } from './ReleaseDetails';

type Props = {
  day: string;
  x: number;
  y: number;
  expiries: string[];
  releases: Macro[];
  today: string;
  buyouts: {kind:'operation'|'maturity'; notice_id:string; term_days:number; amount_yi:string}[];
};

export function IndexEventTooltip({day,x,y,expiries,buyouts,releases,today}: Props) {
  const card = useRef<HTMLDivElement>(null);
  const [size,setSize] = useState({width:300,height:130});
  useLayoutEffect(()=>{
    if (!card.current) return;
    const {width,height}=card.current.getBoundingClientRect();
    setSize({width,height});
  },[day,expiries.length,buyouts.length,releases.length]);
  const left = x+size.width+16<=window.innerWidth ? x+12 : Math.max(6,x-size.width-12);
  const top = y+size.height+16<=window.innerHeight ? y+12 : Math.max(6,y-size.height-12);
  return createPortal(<div ref={card} className="ie-event-tooltip" role="tooltip" id="ie-event-tooltip"
    style={{left,top}}>
    <header><strong>{day}</strong><span>{new Intl.DateTimeFormat('zh-CN',{weekday:'long',timeZone:'UTC'}).format(new Date(day+'T00:00:00Z'))}</span></header>
    {expiries.map(e=><section key={e}><b className="expiry">合约到期</b><strong>{e}</strong><small>按合约规则及交易日历推算</small></section>)}
    {releases.length>0 && <ReleaseDetails compact items={releases} today={today}/>}
    {buyouts.map(e=><section key={e.kind+e.notice_id+e.term_days}>
      <b className={e.kind}>买断式逆回购 · {e.kind==='operation'?'拟操作':'名义到期'}</b>
      <strong>{Number(e.amount_yi).toLocaleString('zh-CN',{maximumFractionDigits:6})} 亿元</strong>
      <small>期限 {e.term_days} 天　公告 {e.notice_id} 号</small></section>)}
    {buyouts.some(e=>e.kind==='maturity') && <footer>实际结算日以银行间安排为准</footer>}
  </div>,document.body);
}
