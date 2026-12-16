import { useState } from "react";
import { assessPrice, pct, priceAt, type Remaining, type Study } from "./enso-investment";

type Props = {row:Study; period:Remaining; onSelect:(code:string)=>void};

export function positionText(position:number|null) {
  if (position==null) return "区间无价差";
  if (position<0) return "低于区间下沿";
  if (position>100) return "高于区间上沿";
  return position.toFixed(1)+"%";
}

export function PriceTrack({position}:{position:number|null}) {
  if (position==null) return null;
  return <div className="price-track" aria-hidden="true">
    <i style={{left:Math.min(100,Math.max(0,position))+"%"}}/>
  </div>;
}

function TrialPrice({row, onSelect}:{row:Study; onSelect:Props["onSelect"]}) {
  const [input,setInput] = useState("");
  const price = Number(input);
  const valid = /^\d+(\.\d{1,2})?$/.test(input) && price>0;
  const trial = valid ? assessPrice(row,price) : null;
  return <div className="price-trial">
    <label>换个价格试算
      <input inputMode="decimal" maxLength={10} value={input} placeholder="输入价格"
        aria-invalid={!!input && !valid} aria-describedby="trial-result"
        onFocus={()=>onSelect(row.stock.unified_code)} onChange={e=>setInput(e.target.value.trim())}/>元
    </label>
    <span id="trial-result" role="status">{!input ? "仅试算这只股票，榜单仍用实际行情。" :
      trial ? <><b>{trial.label}</b>　到基准中位 {pct(trial.middle)} · 到悲观下沿 {pct(trial.downside)}
        {trial.episode!=null && " · 到同阶段中位 "+pct(trial.episode)}</> : "请输入正数，最多两位小数。"}</span>
    {input && <button onClick={()=>setInput("")}>清除</button>}
  </div>;
}

export function PositionReview({row, period, onSelect}:Props) {
  const {stock,assessment,history,range,mismatch,live} = row;
  if (mismatch) return <p className="position-warning">来源前收缺失或与归档收盘不一致，请核实除权与行情日期。暂缓计算价格空间。</p>;
  if (!assessment || !history || !range) return null;
  const {label,reason,price,position,progress,discount,episode,equalPrice,downside,middle,ratio} = assessment;
  return <section className="price-review" aria-label="当前位置与价格判断">
    <div className="price-conclusion">
      <strong>{label}</strong>
      <span>{live?"实时":"收盘"} {price.toFixed(2)} 元，{reason}。</span>
      <span>到基准中位 <b>{pct(middle)}</b>，到悲观下沿 <b>{pct(downside)}</b>。
        {ratio!=null && "上行是下行的 "+ratio.toFixed(2)+" 倍。"}</span>
    </div>
    <div className="position-grid">
      <div>
        <h4>近 252 个交易日 · 前复权收盘</h4>
        <strong>区间位置 {positionText(position)}</strong>
        <PriceTrack position={position}/>
        <div className="price-extremes"><span>低 {range.recent_low.toFixed(2)}</span>
          <span>{range.recent_count} 日有价</span><span>高 {range.recent_high.toFixed(2)}</span></div>
        {discount!=null && <p>当前市盈率较三年中位{discount>=0?"低":"高"} {Math.abs(discount).toFixed(1)}%</p>}
      </div>
      <div>
        <h4>本轮进度 · {period.anchor} 起算</h4>
        <strong>累计涨跌 {pct(progress,2)}</strong>
        {progress==null ? <p>{history.progress_reason}</p> :
          <p>历史同期累计中位 {history.prior_median==null ? "样本不足" : pct(history.prior_median,2)}
            {history.prior_median!=null && assessment.comparable && "，本轮超过 "+assessment.comparable.ahead+" / "+history.paired_count+" 轮"}</p>}
        <p>{episode==null ? "同阶段仅有 "+history.count+" 轮有效样本" :
          "同阶段剩余收益中位折合 "+priceAt(stock.price,history.typical)+"，空间 "+pct(episode)}</p>
      </div>
      <div>
        <h4>何时重新评估 · 上下等幅价</h4>
        {range.middle>range.low ? <>
          <strong>约 {equalPrice.toFixed(2)} 元</strong>
          <p>从参考价到等幅价 {pct((equalPrice/price-1)*100)}</p>
          <p>该价到基准中位的上行与到悲观下沿的下行相等。仍需核对经营与估值。</p>
        </> : <p>基准中位与悲观下沿重合，无法比较。</p>}
      </div>
    </div>
    <TrialPrice row={row} onSelect={onSelect}/>
  </section>;
}
