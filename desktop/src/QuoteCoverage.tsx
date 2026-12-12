import type { Data } from "./api";
import { number } from "./selectionModel";

export default function QuoteCoverage({ data, valid }: { data: Data; valid?: number | null }) {
  const quality = data.coverage;
  if (!quality) return null;
  const missing = quality.reference - quality.retained;
  return <div className="screen-environment" role="status">
    {quality.reference ? <>
      前一交易日（{quality.previous}）有报价的 {number(quality.reference)} 只中，当日仍有报价 {number(quality.retained)} 只
      （{number(quality.percent, 2)}%）{quality.extra > 0 && <>，另有 {number(quality.extra)} 只当日新增报价</>}。
      {missing > 0 && <strong> {number(missing)} 只缺报价，可能停牌或仍在归档，排名可能变化。</strong>}
    </> : <>前一交易日报价不足，覆盖率未知。</>}
    {valid != null && valid < data.sample && <> 排序因子缺值 {number(data.sample - valid)} 只，缺值不参与分位计算。</>}
    {quality.invalid > 0 && <strong> {number(quality.invalid)} 只开高低收异常，相关价格指标留空。</strong>}
  </div>;
}
