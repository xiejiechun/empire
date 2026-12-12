import { useState } from "react";
import { Alert, Button, Modal, Segmented, Spin } from "antd";
import { useQuery } from "./api";
import { environmentLabels, marketNames, number, type Environment } from "./selectionModel";

export type VolumeDay = {
  date: string; following: string | null; exit_day?: string | null;
  status: "ok" | "no_quotes" | "environment" | "environment_unknown" | "awaiting_signal" | "awaiting_exit" | "calendar_gap";
  selected: number[]; observed: number[]; average: (number | null)[]; spread: number | null; volume_missing: number;
};
type Params = {date: string; market: string; environment: Environment; count: number; momentum_min: number; volume_cut: number; mode?: "forward_v1"};
type Group = "reached" | "below";
type View = {group: Group; page: number; example_end?: string};
type Member = {code: string; name: string | null; momentum: number | string; ratio: number | string;
  entry: number | string | null; exit: number | string | null; entry_volume: number | string | null; exit_volume: number | string | null;
  invalid_entry?: boolean; invalid_exit?: boolean;
  gain: number | string | null; net: number | null};
type Response = {day: VolumeDay; members: Member[]; page: number; page_size: number; latest: string};
const percent = (v: Member["gain"]) => v == null ? "—" : (Number(v) > 0 ? "+" : "") + number(v, 3) + "%";

function missingQuote(m: Member, d: VolumeDay, latest: string) {
  if (!d.following || !d.exit_day) return "后续交易日历待补";
  if (d.following > latest) return "等待起始日行情";
  if (m.invalid_entry) return "起始日开高低收异常";
  if (m.entry == null || Number(m.entry) <= 0) return "缺有效起始价";
  if (!(Number(m.entry_volume) > 0)) return "起始日缺有效成交量";
  if (d.exit_day > latest) return "等待结束日行情";
  if (m.invalid_exit) return "结束日开高低收异常";
  if (m.exit == null || Number(m.exit) <= 0) return "缺有效结束价";
  return "结束日缺有效成交量";
}

function Members({params, signal, view, onChange}: {
  params: Params; signal: string | null; view: View; onChange: (v: View) => void;
}) {
  const {group, page} = view;
  const {data, error, refresh} = useQuery("stocks.compare_volume", {...params, detail: {signal, ...view}}, null, true, "market.review.query");
  if (error) return <Alert type="error" title={error} action={<Button onClick={refresh}>重试</Button>}/>;
  if (!data) return <div role="status"><Spin size="small"/> 正在读取当日入组股票…</div>;
  const {day, members, latest, page_size} = data as Response;
  const index = group === "reached" ? 0 : 1, total = day.selected[index];
  const openToOpen = !!params.mode, endPrice = openToOpen ? "开盘" : "收盘";
  const sample = members.find(m => m.gain != null);
  const pages = Math.max(1, Math.ceil(total / page_size));
  const change = (nextGroup: Group, nextPage: number) => onChange({group: nextGroup, page: nextPage,
    ...(signal === null ? {example_end: latest} : {})});
  const empty = {environment: "当天市场环境不符合保存的条件。", environment_unknown: "当天缺少判断市场环境所需的行情。",
    no_quotes: "所选市场缺少信号日行情。", awaiting_signal: "正在等待信号日行情归档。"} as Partial<Record<VolumeDay["status"], string>>;
  return <>
    <div className="volume-day-facts"><strong>{day.date} 收盘分组</strong>
      <span>{day.following ?? "待定"} 开盘 → {day.exit_day ?? "待定"} {endPrice}</span></div>
    <div className="volume-readout" aria-label="当日两组报价涨跌">
      <span>达到组平均 <b>{percent(day.average[0])}</b></span><span>低于组平均 <b>{percent(day.average[1])}</b></span>
      <span>达到组减低于组 <b>{day.spread == null ? "—" : number(day.spread, 3) + " 个百分点"}</b></span>
    </div>
    <Segmented<Group> aria-label="选择量能组" value={group} options={[
      {label: "达到 " + params.volume_cut + " 倍（含）", value:"reached"}, {label:"低于 " + params.volume_cut + " 倍", value:"below"},
    ]} onChange={value => change(value, 1)}/>
    <p>本组入选 <b>{number(total)}</b> 只，其中 <b>{number(day.observed[index])}</b> 只有完整报价并计入平均。</p>
    {members.length > 0 ? <div className="volume-day-scroll"><table aria-label="入组股票名单">
      <caption>按证券代码排列 · 简称取自当前目录 · 报价单位为元</caption>
      <thead><tr><th>股票</th><th>20 日动量</th><th>相对成交量</th><th>起始开盘价</th><th>结束{endPrice}价</th>
        <th>报价涨跌</th>{openToOpen && <th>成本试算后</th>}</tr></thead>
      <tbody>{members.map(m => <tr key={m.code}><th scope="row">{m.name || m.code}{m.name && <small>{m.code}</small>}</th>
        <td title={String(m.momentum) + "%"}>{percent(m.momentum)}</td><td title={String(m.ratio) + " 倍"}>{number(m.ratio, 6)} 倍</td>
        <td>{number(m.entry, 4)}</td><td>{number(m.exit, 4)}</td>
        <td>{m.gain == null ? missingQuote(m, day, latest) : percent(m.gain)}</td>{openToOpen && <td>{percent(m.net)}</td>}</tr>)}</tbody>
    </table></div> : <p>{page > pages ? "行情更新后，本页已没有股票。" : empty[day.status] || "当天没有股票满足这一组的条件。"}</p>}
    {(pages > 1 || page > pages) && <div className="volume-pages">
      <Button size="small" disabled={page === 1} onClick={() => change(group, Math.min(pages, page - 1))}>上一页</Button>
      <span>第 {page} 页 · 共 {pages} 页</span>
      <Button size="small" disabled={page >= pages} onClick={() => change(group, page + 1)}>下一页</Button></div>}
    {sample && <p className="volume-worked">以{sample.name || sample.code}为例，报价从 {number(sample.entry, 4)} 元到 {number(sample.exit, 4)} 元，
      涨跌为（结束价 ÷ 起始价 − 1）× 100% = <b>{percent(sample.gain)}</b>。</p>}
    {openToOpen && <small>成本试算假设按开盘价成交，买入支出乘以 1.001，卖出所得乘以 0.999。日线无法确认实际成交。</small>}
  </>;
}

export default function VolumeDayDetails({params, signal, onClose}: {params: Params; signal: string | null; onClose: () => void}) {
  const [view, setView] = useState<View>({group:"reached", page:1});
  return <Modal open width={960} title={signal ? "当日入组明细" : "历史示例"} footer={null} onCancel={onClose}>
    <section className="volume-comparison volume-members" aria-label="逐股核对">
      {signal === null && <p>用创建日之前的历史行情演练相同条件。观察进度只统计创建后的交易日。</p>}
      <small>{marketNames[params.market]} · {environmentLabels[params.environment]} · 两组都要求 20 日动量 ≥ {number(params.momentum_min, 6)}%</small>
      <Members key={view.group + view.page} params={params} signal={signal} view={view} onChange={setView}/>
    </section>
  </Modal>;
}
