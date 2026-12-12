import { useLayoutEffect, useRef, useState } from "react";
import { Alert, Button, Input, Select, Space } from "antd";
import { FactorResults } from "./FactorResults";
import { environmentLabels, environmentOptions, marketNames, returnWindows, type Environment, type Report, type ReturnWindow, type Spec, type Study } from "./selectionModel";

type Assessment = Pick<Study, "direction" | "note">;
export type ResearchDraft = {
  end?: string; count: number; market: string; windowType: ReturnWindow; hypothesis: string;
  report?: Report; environment: Environment; assessments: Partial<Record<Environment, Assessment>>;
};
export const emptyResearch: ResearchDraft = {
  count: 20, market: "all", windowType: "open_to_open", hypothesis: "", environment: "all", assessments: {},
};
type Props = {
  factor: Spec; custom: Spec[]; date: string; draft: ResearchDraft;
  onChange: (patch: Partial<ResearchDraft>) => void; onSave: (record: Study) => void;
};
const localDay = () => new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date());

export default function FactorResearch({ factor, custom, date, draft, onChange, onSave }: Props) {
  const { end, count, market, windowType, hypothesis, report, environment, assessments } = draft;
  const { direction, note } = assessments[environment] ?? { direction: "observe", note: "" };
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const active = useRef("");
  const options = useRef<HTMLDetailsElement>(null);
  const cutoff = end ?? (date || localDay());
  function cancel() {
    const id = active.current;
    active.current = "";
    if (id) void window.empire.cancel(id).catch(() => {});
  }
  useLayoutEffect(() => cancel, []);
  function settings(patch: Partial<ResearchDraft>) {
    onChange({ end: cutoff, ...patch, report: undefined, environment: "all", assessments: {} });
    setError("");
  }
  function assess(patch: Partial<Assessment>) {
    onChange({ assessments: { ...assessments, [environment]: { direction, note, ...patch } } });
  }
  async function run() {
    if (active.current || !cutoff) return;
    setError("");
    onChange({ end: cutoff });
    const id = crypto.randomUUID(); active.current = id; setBusy(true);
    try {
      const result = await window.empire.read("stocks.research", {
        date_end: cutoff, count, market, key: factor.key, custom, return_window: windowType,
      }, id);
      if (active.current === id) onChange({ report: result });
    } catch (e) { if (active.current === id) setError(String(e)); }
    finally { if (active.current === id) { active.current = ""; setBusy(false); } }
  }
  const periods = environment === "all" ? report : report?.regimes?.[environment];
  const side = direction === "high" ? 4 : 0;
  const canSave = !!note.trim() && !!periods && (direction === "observe" ||
    [periods.train, periods.holdout].every(p => p.groups[side].observed > 0));
  function save() {
    if (!report || !canSave) return;
    try {
      onSave({ id: crypto.randomUUID(), saved: new Date().toISOString(), report, hypothesis: hypothesis.trim(), environment, direction, note: note.trim() });
      const remaining = { ...assessments };
      delete remaining[environment];
      onChange({ assessments: remaining });
    } catch (e) { setError(String(e)); }
  }
  return <div className="fw-stack"><section className="sel-panel fw-panel">
    <header><h3>过去数值高的股票，后来表现更好吗？</h3><small>离开因子管理后清除未保存的草稿</small></header>
    <p>用截至 {cutoff || "所选日期"} 的 {count} 个信号日，把{marketNames[market]}股票按因子值从低到高分成五组，再比较各组后来的平均涨跌。</p>
    <details className="fw-regimes" ref={options}><summary>调整日期、股票范围或填写想法</summary>
    <label className="fw-field">研究假设<Input aria-label="研究假设" placeholder="例如：过去五日跌幅较大的股票，随后是否更强？"
      value={hypothesis} disabled={busy || !!report} maxLength={300} onChange={e => settings({ hypothesis: e.target.value })} /></label>
    <div className="fw-controls">
      <label className="fw-field">行情截止日<Input aria-label="行情截止日" type="date" disabled={busy || !!report} value={cutoff}
        onChange={e => settings({ end: e.target.value })} /></label>
      <label className="fw-field">信号窗口<Select aria-label="信号窗口" disabled={busy || !!report} value={count}
        options={[20, 60, 120].map(value => ({ value, label: value + " 个交易日" }))} onChange={v => settings({ count: v })} /></label>
      <label className="fw-field">股票池<Select aria-label="研究股票池" disabled={busy || !!report} value={market}
        options={Object.entries(marketNames).map(([value, label]) => ({ value, label }))} onChange={v => settings({ market: v })} /></label>
      <label className="fw-field">收益观察区间<Select aria-label="收益观察区间" disabled={busy || !!report} value={windowType}
        options={Object.entries(returnWindows).map(([value, label]) => ({ value, label }))} onChange={v => settings({ windowType: v })} /></label>
    </div>
    <p className="fw-note">T 日收盘确定分组。前约三分之二的信号日用于研究，后段用于留出验证。按不复权报价观察涨跌，未模拟费用、涨跌停成交和持仓。</p></details>
    <Space wrap>{!report && <Button type="primary" loading={busy} disabled={!cutoff} onClick={run}>查看历史结果</Button>}
      {busy && <Button onClick={() => { cancel(); setBusy(false); }}>取消研究</Button>}
      {report && <><Button onClick={() => { settings({}); if (options.current) options.current.open = true; }}>调整研究设置</Button><small>调整后清除本次结果及各环境未保存的判断</small></>}</Space>
  </section>
    {error && <Alert type="error" title={error} />}
    {report && <><section className="sel-panel fw-panel"><header><h3>分组结果</h3>
      <Select aria-label="研究环境" value={environment} options={environmentOptions} onChange={v => onChange({ environment: v })} /></header>
      <FactorResults report={report} environment={environment} /></section>
      <section className="sel-panel fw-panel"><header><h3>记录判断</h3><small>{environmentLabels[environment]}</small></header>
        <div className="fw-controls fw-assessment"><label className="fw-field">采用方向<Select aria-label="研究判断" value={direction} onChange={v => assess({ direction: v })}
          options={[{ value: "observe", label: "仅记录观察" }, { value: "high", label: "采用高值组 ≥ P80" }, { value: "low", label: "采用低值组 ≤ P20" }]} /></label>
          <label className="fw-field fw-grow">研究结论<Input.TextArea aria-label="研究结论" value={note} maxLength={500} autoSize={{ minRows: 2, maxRows: 5 }}
            placeholder="写下这个环境中采用或放弃的依据" onChange={e => assess({ note: e.target.value })} /></label></div>
        <Button disabled={!canSave} onClick={save}>保存研究记录</Button>
      </section></>}
  </div>;
}
