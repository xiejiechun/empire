import { useState } from "react";
import FactorExplanation from "./FactorExplanation";
import { Button, Empty, Input } from "antd";
import { environmentLabels, environmentOptions, marketNames, number, returnWindows, studyPlan, type Environment, type Plan, type Report, type Segment, type Spec, type Study } from "./selectionModel";

const bands = ["低值组", "较低组", "中间组", "较高组", "高值组"];
const directions = { high: "采用高值组", low: "采用低值组", observe: "仅记录观察" };
const pct = (value: number | null | undefined, unit: string) => value == null ? "—" : (value > 0 ? "+" : "") + number(value, 3) + unit;

function GroupComparison({ periods, windowLabel }: { periods: Segment[]; windowLabel: string }) {
  const peak = Math.max(0, ...periods.flatMap(p => p.groups.map(g => Math.abs(g.average ?? 0))));
  return <figure className="fw-returns"><figcaption><h4>五组日均价格收益</h4><small>{windowLabel}</small></figcaption>
    <table><thead><tr><th scope="col">分组</th><th scope="col"><div className="fw-return-axis" aria-label="两期共用收益刻度">
      {peak > 0 && <small>−{number(peak, 3)}%</small>}<small>0</small>{peak > 0 && <small>+{number(peak, 3)}%</small>}</div></th>
      <th scope="col"><i className="fw-legend train" />研究期</th><th scope="col"><i className="fw-legend holdout" />留出期</th></tr></thead>
      <tbody>{bands.map((band, i) => <tr key={band}><th scope="row">{band}</th><td aria-hidden="true"><div className="fw-pair-bars">
        {periods.map((p, j) => {
          const v = p.groups[i].average;
          return <div className="fw-bar-track" key={j}>{v != null && <i className={j ? "holdout" : "train"} data-zero={v === 0}
            style={{ width: (peak ? Math.abs(v) / peak * 50 : 0) + "%", [v < 0 ? "right" : "left"]: "50%" }} />}</div>;
        })}</div></td>
        {periods.map((p, j) => <td key={j}>{pct(p.groups[i].average, "%")}</td>)}</tr>)}</tbody></table>
  </figure>;
}

export function FactorResults({ report, environment }: { report: Report; environment: Environment }) {
  const pair = environment === "all" ? report : report.regimes?.[environment];
  if (!pair) return <Empty description="该记录没有此环境的统计" />;
  const parts = [pair.train, pair.holdout];
  return <div className="fw-findings">
    <p className="fg-reading">{pair.holdout.spread != null && pair.holdout.paired_days ?
      `后段有 ${pair.holdout.paired_days} 个可比交易日，高值组平均${pair.holdout.spread === 0 ? "与低值组持平" : (pair.holdout.spread > 0 ? "收益比低值组高 " : "收益比低值组低 ") + number(Math.abs(pair.holdout.spread), 3) + " 个百分点"}。` :
      "后段样本不足，暂时无法比较高值与低值组。"} 这里比较历史价格变化，未扣除交易费用。</p>
    <div className="fw-periods">{parts.map((part, i) => <section key={i}><h4>{i === 0 ? "研究期" : "留出验证期"}</h4>
      <strong>{pct(part.spread, " 个百分点")}</strong><small>高值减低值 · 可比 {number(part.paired_days)} 日</small>
      <p>{part.start ? part.start + " 至 " + part.end : "没有符合条件的信号日"}</p>
      <small>可分组 {part.grouped_days} / {part.days} 日 · 有效 {number(part.valid)} / {number(part.sample)} 股次</small>
    </section>)}</div>
    {report.gap_day && <p className="fw-note">{report.gap_day} 留作两段之间的间隔，确保前段收益在留出期首个收盘信号前已可观察。</p>}
    <GroupComparison periods={parts} windowLabel={returnWindows[report.return_window ?? "intraday"]} />
    <details className="fw-regimes"><summary>查看分组明细与样本覆盖</summary><div className="fw-table-scroll"><table><caption>组内可观察股次、入组股次和有效天数</caption>
      <thead><tr><th>分组</th><th>研究期</th><th>可观察 / 入组</th><th>留出期</th><th>可观察 / 入组</th></tr></thead>
      <tbody>{bands.map((band, i) => <tr key={band}><th>{band}</th>{parts.map((part, j) => {
        const group = part.groups[i];
        return <ResultCells key={j} value={group.average} observed={group.observed} selected={group.selected} days={group.days} />;
      })}</tr>)}</tbody>
    </table></div></details>
    {report.regimes && <details className="fw-regimes"><summary>比较市场参与面</summary><div className="fw-table-scroll"><table>
      <caption>每日高值减低值的均值（百分点）及可比天数</caption>
      <thead><tr><th>信号日环境</th><th>研究期</th><th>留出期</th></tr></thead>
      <tbody>{environmentOptions.map(({ value, label }) => {
        const result = value === "all" ? report : report.regimes![value];
        return <tr key={value}><th>{label}</th>{[result.train, result.holdout].map((p, i) =>
          <td key={i}>{pct(p.spread, "")} · {number(p.paired_days)} 日</td>)}</tr>;
      })}</tbody></table></div><small>环境按沪深京归档样本计算。环境缺失 {number(report.unknown_days)} 日，仅计入所有交易日。</small></details>}
  </div>;
}

function ResultCells({ value, observed, selected, days }: { value: number | null; observed: number; selected: number; days: number }) {
  return <><td>{pct(value, "%")}</td><td>{number(observed)} / {number(selected)}<small> · {days} 日</small></td></>;
}

type RecordProps = { studies: Study[]; factor: Spec; opened: string; onOpen: (id: string) => void; onResearch: () => void; onUse: (p: Plan) => void };
export function FactorRecords({ studies, factor, opened, onOpen, onResearch, onUse }: RecordProps) {
  const [term, setTerm] = useState("");
  const shown = studies.filter(s => [s.note, s.hypothesis, s.report.date_end, marketNames[s.report.market],
    directions[s.direction], environmentLabels[s.environment ?? "all"]].some(value => value?.includes(term.trim())));
  return <section className="sel-panel fw-panel"><header><h3>研究记录</h3><small>本机保存 · {term.trim() ? shown.length + " / " : ""}{studies.length} 条</small></header>
    {studies.length > 1 && <Input aria-label="搜索研究记录" allowClear placeholder="搜索结论、假设、市场或截止日" value={term} onChange={e => setTerm(e.target.value)} />}
    {!!studies.length && !shown.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的研究记录"><Button onClick={() => setTerm("")}>清除搜索</Button></Empty>}
    {!studies.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个因子还没有已保存的研究"><Button onClick={onResearch}>开始分组研究</Button></Empty>}
    {shown.map(study => {
      const r = study.report, original = r.factor;
      const current = original.formula === factor.formula && original.period === factor.period && original.unit === factor.unit;
      const expanded = opened === study.id;
      return <article key={study.id} className="fw-record">
        <button aria-expanded={expanded} onClick={() => onOpen(expanded ? "" : study.id)}>
          <strong>{study.note}</strong><small>{r.date_end} · {marketNames[r.market] || r.market} · {r.count} 日 · {directions[study.direction]} · {returnWindows[r.return_window ?? "intraday"]}</small>
        </button>
        {expanded && <div className="fw-record-body">
          {study.hypothesis && <p>研究假设　{study.hypothesis}</p>}
          <p>{original.name} · 方法 v{r.method} · {environmentLabels[study.environment ?? "all"]}</p>
          <FactorExplanation factor={original} saved />
          {study.direction !== "observe" && <div className="fw-actions">
            <Button type="primary" disabled={!current} onClick={() => onUse(studyPlan(study))}>按研究{study.direction === "high" ? "高" : "低"}值组选股</Button>
            {!current && <small>当前因子定义已修改，请按新定义重新研究。</small>}</div>}
          <FactorResults report={r} environment={study.environment ?? "all"} />
        </div>}
      </article>;
    })}
  </section>;
}
