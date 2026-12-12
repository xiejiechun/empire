import { useState } from "react";
import { number } from "./selectionModel";

type Histogram = { edges: string[]; counts: number[] };

function interval(edges: string[], i: number, exact = false) {
  const labels = exact ? edges : edges.map(edge => Number(edge).toLocaleString("zh-CN", { maximumSignificantDigits: 7 }));
  const last = labels.length - 1;
  if (i === 0) return "低于 " + labels[0];
  if (i === (last === 0 ? 2 : edges.length)) return "高于 " + labels[last];
  if (last === 0) return "等于 " + labels[0];
  return "[" + labels[i - 1] + ", " + labels[i] + (i === last ? "]" : ")");
}

export default function FactorDistribution({ histogram, unit }: { histogram: Histogram; unit: string }) {
  const [picked, setPicked] = useState<number>();
  const { edges, counts } = histogram;
  const peak = Math.max(0, ...counts);
  if (!edges.length || !peak) return null;
  const total = counts.reduce((sum, count) => sum + count, 0);
  const index = picked != null && picked < counts.length ? picked : counts.indexOf(peak);
  const labels = counts.map((_, i) => interval(edges, i));
  return <figure className="fw-distribution"><figcaption><h4>因子值分布</h4>
    <small>{edges.length === 1 ? "P10 与 P90 重合，等值单列" : "P10 至 P90 等宽分段，两侧尾部单列"}</small></figcaption>
    <div className="fw-histogram" role="group" aria-label="按因子原值区间查看股票数">
      {counts.map((count, i) => <button type="button" key={i} data-tail={i === 0 || i === counts.length - 1}
        title={interval(edges, i, true) + " · " + count + " 只"} aria-label={labels[i] + "，" + count + " 只"} aria-pressed={index === i}
        onMouseEnter={() => setPicked(i)} onFocus={() => setPicked(i)} onClick={() => setPicked(i)}>
        <span className="fw-bin" style={{ height: count / peak * 100 + "%", minHeight: count ? 2 : 0 }} />
      </button>)}
    </div>
    <div className="fw-hist-axis"><span>低于 P10</span><span>{edges.length === 1 ? "等于 P50" : "因子原值"}</span><span>高于 P90</span></div>
    <div className="fw-bin-readout"><span>区间 <strong>{labels[index]} {unit}</strong></span>
      <span><b>{number(counts[index])}</b> 只 · 占有效样本 {number(100 * counts[index] / total, 1)}%</span></div>
  </figure>;
}
