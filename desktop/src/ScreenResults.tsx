import { useRef, useState } from "react";
import { Alert, Button, Empty, Pagination, Select, Spin } from "antd";
import { useQuery, type Data } from "./api";
import QuoteCoverage from "./QuoteCoverage";
import SecurityChart from "./SecurityChart";
import VolumeComparison, { volumeThresholds } from "./VolumeComparison";
import { catalogEntries, environmentLabels, marketNames, number, returnWindows, ruleBounds, screenFactorName,
  type Factor, type Plan, type ReturnWindow, type Spec, type Study, type VolumeConditions } from "./selectionModel";

type Props = {
  title: string; plan: Plan; date: string; evidence?: Study; factors: Spec[];
  onEdit: () => void;
  onObserve: (conditions: VolumeConditions) => void;
};

function ChangedRanking({onRefresh}: {onRefresh: () => void}) {
  return <Alert type="info" role="status" title="归档数据已更新，请从第一页重新核对名单。"
    action={<Button onClick={onRefresh}>刷新并回到首页</Button>}/>;
}

function LaterPerformance({params, window, onRefresh}: {params: Data; window: ReturnWindow; onRefresh: () => void}) {
  const q = useQuery("stocks.screen", {...params, page: 1, outcome: true}, null, true, "market.review.query");
  const result = q.data?.outcome;
  if (q.error) return <Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>}/>;
  if (q.data?.ranking_changed) return <ChangedRanking onRefresh={onRefresh}/>;
  if (!result) return <Spin size="small"/>;
  return <section className="screen-outcome" aria-label="后续表现核对">
    <strong>{returnWindows[window]}</strong>
    <small>{result.date ?? "下一交易日未知"}{window === "open_to_open" && " → " + (result.exit_day ?? "第二个交易日未知")}</small>
    <div className="fact-stats"><span>入选组平均涨跌 <b>{number(result.average)} %</b></span>
      <span>所选市场平均涨跌 <b>{number(result.baseline)} %</b></span>
      <span>入选组上涨占比 <b>{number(result.positive)} %</b></span></div>
    {!result.valid && <p>入选股票尚无可用的后续报价。可以换一个更早的归档交易日核对。</p>}
    <small>有效入选 {number(result.valid)} / {number(q.data.total)} 只。同期市场有 {number(result.baseline_valid)} 只有效，包含入选股。
      仅观察这一批股票的不复权价格，未计费用与成交限制。</small>
  </section>;
}

export default function ScreenResults({title, plan, date, evidence, factors: saved, onEdit, onObserve}: Props) {
  const [pinned, setPinned] = useState<{date: string; ranking_id: string; page: number}>();
  const [selected, setSelected] = useState("");
  const [chart, setChart] = useState(false), [chartKey, setChartKey] = useState(plan.sort);
  const [outcomeDate, setOutcomeDate] = useState("");
  const [comparisonDate, setComparisonDate] = useState("");
  const detail = useRef<HTMLElement>(null);
  const {researchId: _id, ...conditions} = plan;
  const needed = new Set([plan.sort, ...plan.rules.map(r => r.key)]);
  const window = evidence?.report.return_window ?? "intraday";
  const params = {...conditions, requested_only: true, custom: saved.filter(f => needed.has(f.key)), research_group: !!evidence,
    return_window: window, date: date || undefined};
  const page = pinned?.page ?? 1;
  const query = useQuery("stocks.screen", {...params, page, ...pinned}, null, true, "market.review.query");
  const data = query.data;
  function refreshList() {
    setOutcomeDate("");
    setComparisonDate("");
    setPinned(undefined);
    query.refresh();
  }
  if (data?.ranking_changed) return <ChangedRanking onRefresh={refreshList}/>;
  if (!data) return query.error
    ? <Alert type="error" title={query.error} action={<Button onClick={query.refresh}>重试</Button>}/>
    : <div className="screen-loading" role="status"><Spin size="small"/> 正在读取归档行情…</div>;

  const factors: Factor[] = data.factors;
  const rows: Data[] = data.rows;
  const active = rows.find(r => r.unified_code === selected) ?? rows[0];
  const outcome = !!data.date && outcomeDate === data.date;
  const comparison = !!data.date && comparisonDate === data.date;
  const cutoffs = volumeThresholds(plan);
  const columns = [...needed].flatMap(key => factors.filter(f => f.key === key));
  const options = catalogEntries(factors, saved);
  const plotted = options.find(f => f.key === chartKey);
  const reason = !data.sample ? "该日没有所选市场的归档日线，可换一个交易日或市场。"
    : data.environment_ok === false ? "当天市场环境不符或环境数据不足，可调整市场环境。"
    : data.eligible === false ? "当天有效股票不足五只，或研究的高低组门槛重合，可换一个交易日。"
    : "没有股票满足本次条件，可参考各条件的命中数，调整门槛再运行。";
  function select(code: string) {
    setSelected(code);
    if (detail.current && detail.current.getBoundingClientRect().top >= globalThis.innerHeight)
      detail.current.scrollIntoView({block: "start"});
  }
  return <section className="screen-results" aria-label="选股结果">
    {query.error && <Alert type="warning" title={"刷新失败，显示上次结果。" + query.error} action={<Button onClick={query.refresh}>重试</Button>}/>}
    <header className="screen-result-head"><div><h3>{title} <span>· 入选 <b>{number(data.total)}</b> 只</span></h3>
      <small>{data.date || "暂无归档日期"} · {marketNames[plan.market ?? "all"]}共 {number(data.sample)} 只归档股票
        {columns[0] && " · 按" + screenFactorName(columns[0]) + (plan.descending ? "从高到低" : "从低到高")}</small></div>
      <div className="screen-result-actions">
        <Button onClick={refreshList}>刷新名单</Button>
        {cutoffs && data.date && <Button type={comparison ? "default" : "primary"}
        aria-expanded={comparison} onClick={() => setComparisonDate(comparison ? "" : data.date)}>
        {comparison ? "收起多日对照" : "多日对照放量效果"}</Button>}
        {!!data.sample && <Button aria-expanded={outcome} onClick={() => setOutcomeDate(outcome ? "" : data.date)}>
          {outcome ? "收起后续表现" : "核对后续表现"}</Button>}</div></header>
    <QuoteCoverage data={data} valid={columns[0]?.valid}/>
    {comparison && cutoffs && <VolumeComparison key={data.date} date={data.date} market={plan.market || "all"}
      environment={plan.environment || "all"} {...cutoffs} onObserve={c => {setComparisonDate(""); onObserve(c);}}/>}
    {plan.environment && plan.environment !== "all" && <p className="screen-environment">
      {environmentLabels[plan.environment]} · 全市场站上 20 日均线的比例 {number(data.breadth?.percent, 1)}%
      （{number(data.breadth?.above)} / {number(data.breadth?.valid)} 只）· {data.environment_ok ? "符合" : "未通过"}</p>}
    {evidence && data.date && data.date <= evidence.report.date_end && <small className="selection-history-note">当前信号日在研究截止日内，属于历史回看。</small>}
    {outcome && <LaterPerformance key={data.ranking_id} params={{...params, date: data.date, ranking_id: data.ranking_id}}
      window={window} onRefresh={refreshList}/>}
    {!active && plan.rules.length > 0 && <section className="screen-limits" aria-label="各条件命中数量">
      <strong>{plan.rules.length > 1 ? plan.match === "all" ? "同时满足" : "满足任一" : "入选条件"}</strong>
      {plan.rules.map((r, i) => {
        const f = factors.find(item => item.key === r.key);
        if (!f) return null;
        const tested = data.environment_ok !== false && data.eligible !== false;
        return <span key={i}>{screenFactorName(f)} {ruleBounds(r, f.unit)}
          {tested && data.thresholds?.[i] && <small>单项 {number(data.thresholds[i].hits)} 只</small>}</span>;
      })}
    </section>}
    {!active ? <Empty description={reason}><Button onClick={onEdit}>重新选择条件</Button></Empty> :
      <div className="screen-result-grid">
        <section className="sel-panel candidate-panel" aria-label="候选证券">
          <div className="candidate-scroll"><table><caption>入选名单 <small>选择股票，查看入选依据</small></caption>
            <thead><tr><th>股票</th><th>收盘价（元）</th>{columns.map(f =>
              <th key={f.key}>{screenFactorName(f)}{f.unit && "（" + f.unit + "）"}</th>)}</tr></thead>
            <tbody>{rows.map(r => <tr key={r.unified_code} className={r === active ? "active" : ""}
              onClick={() => select(r.unified_code)}><td><button className="screen-stock" aria-pressed={r === active}
                onClick={e => {e.stopPropagation(); select(r.unified_code);}}>
                <strong>{r.name || r.unified_code}</strong>{r.name && <small>{r.unified_code}</small>}</button></td>
              <td>{r.invalid_price ? "价格异常" : number(r.close)}</td>{columns.map(f => <td key={f.key}>{number(r[f.column], 4)}</td>)}</tr>)}</tbody>
          </table></div>
          {data.total > 50 && <Pagination size="small" simple current={page} pageSize={50} total={data.total}
            showSizeChanger={false} onChange={n => setPinned({date: data.date, ranking_id: data.ranking_id, page: n})}/>}
        </section>
        <section ref={detail} className="sel-panel screen-detail" aria-label="已选股票详情"><header>
          <div><small>当前股票</small><h3>{active.name || active.unified_code} {active.name && <small>{active.unified_code}</small>}</h3></div>
        </header>
          <h4>入选条件核对</h4>
          {!plan.rules.length && <p>所选范围内有当日归档行情即可入选。</p>}
          {plan.rules.map((r, i) => {
            const f = factors.find(v => v.key === r.key), boundary = data.thresholds?.[i];
            if (!f || !boundary) return null;
            const actual = active[f.column], passed = !!active.checks[i];
            return <div className="check-rule" key={i}><div><strong>{screenFactorName(f)}</strong>
              <small>门槛 {ruleBounds(r, f.unit)}</small>
              <small>单项命中 {number(boundary.hits)} 只</small>
              {r.mode === "percentile" && <small>当日门槛 {ruleBounds(boundary, f.unit)} · {number(f.valid)} 个有效值</small>}</div>
              <div className="screen-reading"><b>{actual == null ? "缺值" : number(actual, 6) + f.unit}</b>
                <small className={passed ? "screen-pass" : ""}>{passed ? "满足" : "未满足"}</small></div></div>;
          })}
          <Button aria-expanded={chart} onClick={() => setChart(!chart)}>{chart ? "收起个股走势" : "查看个股走势"}</Button>
          {chart && plotted && <div className="screen-chart"><Select aria-label="图表因子" value={chartKey}
            options={options.map(f => ({value: f.key, label: screenFactorName(f)}))} onChange={setChartKey}/>
            <SecurityChart key={active.unified_code + data.date + chartKey} code={active.unified_code} name={active.name}
              date={data.date} factor={plotted} custom={saved.filter(f => f.key === chartKey)}/></div>}
        </section>
      </div>}
  </section>;
}
