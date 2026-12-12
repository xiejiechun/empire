import { useState } from "react";
import { Alert, Button, Empty, Modal, Segmented, Select, Spin } from "antd";
import { useQuery } from "./api";
import VolumeDayDetails, { type VolumeDay } from "./VolumeDayDetails";
import { environmentLabels, marketNames, number, watchDate, type Plan, type VolumeConditions, type VolumeWatch } from "./selectionModel";

export function volumeThresholds(plan: Plan) {
  if (plan.researchId || plan.match !== "all" || plan.rules.length !== 2) return;
  const lower = (key: string) => plan.rules.find(r => r.key === key && r.mode !== "percentile" && r.high == null)?.low;
  const momentum = lower("momentum"), volume = lower("volume_ratio");
  if (momentum != null && volume != null) return {momentum, volume};
}

type Report = {days: VolumeDay[]; paired: number; leading: number; average: (number | null)[]; spread: number | null;
  first?: string | null; last?: string | null; first_exit?: string | null; latest?: string | null;
  calendar_complete?: boolean; net_average?: (number | null)[]};
type Props = VolumeConditions & {date: string};
function signed(value: number | null, unit: string) {
  if (value == null) return "—";
  const display = Math.abs(value) < 0.001 ? value.toLocaleString("zh-CN", {maximumSignificantDigits: 2}) : number(value, 3);
  return (value > 0 ? "+" : "") + display + unit;
}
function dayNote(row: VolumeDay) {
  if (row.status === "no_quotes") return "无当日行情";
  if (row.status === "awaiting_signal") return "等待信号日行情归档";
  if (row.status === "awaiting_exit") return "等待后续开盘行情";
  if (row.status === "calendar_gap") return "后续交易日历待补";
  if (row.status === "environment") return "市场环境不符";
  if (row.status === "environment_unknown") return "环境数据不足";
  if (row.spread == null) return "缺少可比较样本";
  return "";
}

function ComparisonTable({report, forward, onDay}: {report: Report; forward: boolean; onDay: (day: string | null) => void}) {
  const {days, paired, leading} = report;
  const missing = days.reduce((sum, day) => sum + day.volume_missing, 0);
  return <>
    {forward && <div className="watch-progress" role="status">
      <strong>已到 {days.length} / 20 个信号日</strong>
      <p>{report.first ? "首个信号日 " + report.first : "等待交易日历确认首日"}
        {report.first_exit && "，首组涨跌最早在 " + report.first_exit + " 的日线归档后可查"}。</p>
      <small>最近已归档日线：{report.latest || "暂无"}{report.last && " · 最后一个信号日：" + report.last}</small>
      {report.calendar_complete === false && <p>后段交易日历尚未齐全，补齐后可继续核对。</p>}
      <Button className="watch-example" onClick={() => onDay(null)}>查看历史示例</Button>
    </div>}
    {(!forward || paired > 0) && <div className="volume-readout" aria-label="多日对照结果">
      <span>达到量能门槛组 <b>{signed(report.average[0], "%")}</b></span>
      <span>低于量能门槛组 <b>{signed(report.average[1], "%")}</b></span>
      <span>两组平均相差 <b>{signed(report.spread, " 个百分点")}</b></span>
    </div>}
    {days.length > 0 && <><p>{days[0].date} 至 {days[days.length - 1].date} 共 {days.length} 个信号日。
      {paired ? <>两组都有有效报价的有 <b>{paired}</b> 天，其中达到门槛组表现更好的有 <b>{leading}</b> 天。</>
        : "两组同时有有效报价的天数为零，暂无可比较的平均表现。"}</p>
    <details><summary>逐日核对两组表现</summary>
      <div className="volume-day-scroll"><table><caption>每组股数按“有完整报价 / 当日入组”列出，最新信号日在前。</caption>
        <thead><tr><th>信号日</th><th>{forward ? "开盘至开盘" : "观察日"}</th><th>达到组股数</th><th>平均涨跌</th>
          <th>低于组股数</th><th>平均涨跌</th><th>相差（百分点）</th><th>入组明细</th></tr></thead>
        <tbody>{[...days].reverse().map(row => <tr key={row.date}><th scope="row">{row.date}</th>
          <td>{row.following || "待定"}{forward && " → " + (row.exit_day || "待定")}</td>{[0, 1].map(i => <GroupCells key={i} day={row} group={i}/>)}
          <td>{dayNote(row) || signed(row.spread, "")}</td>
          <td>{row.selected.some(n => n > 0) ? <Button size="small" aria-label={row.date + " 查看股票"}
            onClick={() => onDay(row.date)}>查看股票</Button> : "—"}</td></tr>)}</tbody>
      </table></div></details>
    <small>每组先算当天入选股票的{forward ? "次日开盘至再下一交易日开盘" : "次日开盘至收盘"}平均涨跌，再对两组都有结果的日期等权平均。
      量能缺值的 {number(missing)} 股次未分组。使用不复权报价。</small></>}
    {forward && <details><summary>如果买卖各花 0.10%，结果会怎样？</summary>
      <p>{paired && report.net_average ? "按相同日期计算，达到组 " + signed(report.net_average[0], "%") +
        "，低于组 " + signed(report.net_average[1], "%") + "。" : "有两组可比报价后，这里会显示扣除假设成本的均值。"}</p>
      <small>假设按两日开盘价成交，买入支出乘以 1.001，卖出所得乘以 0.999，再计算涨跌。
        这笔固定成本用于试算。实际税费、最低佣金和滑点因交易而异，日线也无法确认排队成交。</small></details>}
    {!forward && <small>以上仅观察报价，未模拟交易费用和实际成交。</small>}
  </>;
}

function GroupCells({day, group}: {day: VolumeDay; group: number}) {
  if (day.status !== "ok" && day.status !== "awaiting_exit" && day.status !== "calendar_gap")
    return <><td>—</td><td>—</td></>;
  if (day.status !== "ok") return <><td>待观察 / {number(day.selected[group])}</td><td>—</td></>;
  return <><td>{number(day.observed[group])} / {number(day.selected[group])}</td><td>{signed(day.average[group], "%")}</td></>;
}

function ReadComparison({date, market, environment, momentum, volume, count, forward = false}: Props & {count: number; forward?: boolean}) {
  const [detail, setDetail] = useState<string | null>();
  const params = {date, market, environment, count, momentum_min: momentum, volume_cut: volume,
    ...(forward ? {mode: "forward_v1" as const} : {})};
  const {data: report, error, refresh} = useQuery("stocks.compare_volume", params, null, true, "market.review.query");
  if (error) return <Alert type="error" title={error} action={<Button onClick={refresh}>重试</Button>}/>;
  if (!report) return <div role="status"><Spin size="small"/> 正在逐日核对，收起可取消。</div>;
  return <><ComparisonTable report={report} forward={forward} onDay={setDetail}/>
    {detail !== undefined && <VolumeDayDetails signal={detail} params={params} onClose={() => setDetail(undefined)}/>}</>;
}

function conditionText(c: VolumeConditions) {
  return marketNames[c.market] + " · " + environmentLabels[c.environment] + " · 20 日动量 ≥ " + c.momentum + "% · 量比门槛 " + c.volume + " 倍";
}

export function WatchRecords({observations, active, onSelect, onClose}: {
  observations: VolumeWatch[]; active: string; onSelect: (id: string) => void; onClose: () => void;
}) {
  const watch = observations.find(w => w.created === active);
  return <Modal open title="观察记录" width={820} footer={null} onCancel={onClose}>
    {watch ? <section className="volume-comparison" aria-label="已保存的放量观察">
      {observations.length > 1 && <Select aria-label="选择观察记录" value={active} onChange={onSelect}
        options={observations.map(w => ({value: w.created, label: watchDate(w.created) + " · " + conditionText(w)}))}/>}
      <h4>走强后，放量的一组表现更好吗？</h4>
      <p>{conditionText(watch)}</p>
      <small>{watchDate(watch.created)} 固定条件。从下一个交易日起，连续跟踪 20 个信号日。
        以信号后两个交易日的开盘价比较两组表现，每次打开按已归档日线更新。</small>
      <ReadComparison key={watch.created} {...watch} date={watchDate(watch.created)} count={20} forward/>
    </section> : <Empty description="在「走强且放量」的多日对照中点「开始 20 日观察」，以后在这里看进度。"/>}
  </Modal>;
}

export default function VolumeComparison({onObserve, date, ...conditions}: Props & {onObserve: (c: VolumeConditions) => void}) {
  const [count, setCount] = useState(20);
  return <section className="volume-comparison" aria-label="多日放量对照"><header>
    <h4>同样满足价格条件，放量后表现更好吗？</h4>
    <Segmented aria-label="对照天数" value={count} onChange={setCount}
      options={[{label: "近 20 个信号日", value: 20}, {label: "近 60 个信号日", value: 60}]}/></header>
    <p>两组都要求 20 日价格动量 ≥ {conditions.momentum}%。当天成交量达到前 5 日均量 {conditions.volume} 倍（含）进第一组，低于门槛进第二组。</p>
    <small>行情截至 {date} · {marketNames[conditions.market]} · {environmentLabels[conditions.environment]} · 只使用截止日及以前的次日报价</small>
    <ReadComparison key={count} {...conditions} date={date} count={count}/>
    <div className="watch-start"><div><strong>用接下来的行情检验这组条件</strong>
      <p>固定今天的门槛，从下一个交易日起观察 20 天。之后从「观察记录」回来查看。</p></div>
      <Button onClick={() => onObserve(conditions)}>开始 20 日观察</Button></div>
  </section>;
}
