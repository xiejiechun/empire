import { oniWindow, shiftMonth } from "./model";

export function OniWindowGuide({start,anchorMonth,number,entry,exit,endMonth,cutoff,months}:{
  start:string;anchorMonth:string;number:number;entry:string|null;exit:string|null;endMonth:string;cutoff:string;months:number;
}) {
  const labels=[-1,0,1,2].map(offset=>shiftMonth(start,offset));
  const center=shiftMonth(anchorMonth.slice(0,7),-1);
  const pending=endMonth.slice(0,7)>cutoff.slice(0,7) || (!!exit && exit>cutoff);
  return <section className="oni-guide" aria-label="海温读数与股票观察期">
    <div><h4>一个海温读数覆盖三个月</h4>
      <div className="oni-grid" aria-label="前两个滑动窗口">
        <span/>{labels.map(month=><small key={month}>{month}</small>)}
        {[0,1].map(i=><div className="oni-grid-row" key={i}>
          <b>读数 {i+1}</b><span className="oni-band" style={{gridColumn:(2+i)+" / span 3"}}>中心月 {labels[i+1]}</span>
        </div>)}
      </div><small>每月滚动一次，相邻读数重叠两个月。{number>1 && "前 "+number+" 个读数共覆盖 "+(number+2)+" 个自然月。"}</small></div>
    <div className="oni-dates"><h4>本次起算与收益区间</h4>
      <div><span>第 {number} 个达标读数</span><b>{oniWindow(center)}</b></div>
      <div><span>股票起算收盘</span><b>{entry??"无可用交易日历"}</b></div>
      <div><span>{months} 个月后{pending?"的目标日":"的月末收盘"}</span><b>{exit??(pending?endMonth.slice(0,7)+" 月末":"无可用交易日历")}{pending?"（待到期）":""}</b></div>
    </div></section>;
}
