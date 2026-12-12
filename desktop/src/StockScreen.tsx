import { useState } from "react";
import { Alert, Button, Empty, Input, Modal, Popconfirm } from "antd";
import { SlidersOutlined } from "@ant-design/icons";
import { useQuery } from "./api";
import ScreenConditions from "./ScreenConditions";
import ScreenEditor from "./ScreenEditor";
import ScreenResults from "./ScreenResults";
import { WatchRecords } from "./VolumeComparison";
import { useSelectionLibrary } from "./selectionLibrary";
import { environmentLabels, marketNames, returnWindows, screenMethods, screenFactorName,
  ruleBounds, watchDate, type Definition, type Plan, type Preset, type VolumeWatch, type VolumeConditions } from "./selectionModel";
import "./selection.css";
import "./stockScreen.css";

type Props = {initialPlan?: Plan; initialDate?: string; onOpenStudy: (id: string, date?: string) => void};
type ScreenRun = {plan: Plan; date: string; title: string; method?: string; savedName?: string; revision: number};

export default function StockScreen({initialPlan, initialDate, onOpenStudy}: Props) {
  const {library, persist, message, setMessage} = useSelectionLibrary();
  const catalog = useQuery("stocks.factors", {}, null, true, "market.review.query");
  const [editor, setEditor] = useState(false), [plansOpen, setPlansOpen] = useState(false);
  const [observationsOpen, setObservationsOpen] = useState(false), [activeWatch, setActiveWatch] = useState("");
  const observations = library.observations ?? [];
  const [saveName, setSaveName] = useState<string>(), [dialogError, setDialogError] = useState("");
  const available = (plan: Plan) => [plan.sort, ...plan.rules.map(r => r.key)].every(key =>
    !key.startsWith("u_") || library.factors.some(f => f.key === key));
  const [run, setRun] = useState<ScreenRun>(() => {
    if (initialPlan && available(initialPlan)) return {plan: initialPlan, title: initialPlan.researchId ? "研究记录选股" : "因子管理选股",
      date: initialDate || "", revision: 0};
    const first = screenMethods[0];
    return {plan: first.plan, method: first.name, title: first.name, date: initialDate || "", revision: 0};
  });
  const [fallback, setFallback] = useState(() => !!initialPlan && !available(initialPlan));
  const evidence = library.studies?.find(s => s.id === run.plan.researchId);
  const frozen = evidence?.report.factor;
  const custom = library.factors.map(f => f.key === frozen?.key
    ? {key: frozen.key, name: frozen.name, unit: frozen.unit, period: frozen.period, formula: frozen.formula} : f);
  const factors: Definition[] = [...(catalog.data ?? []), ...custom.map(f => ({...f, category: "自定义"}))];

  function apply(next: Omit<ScreenRun, "revision">) {
    setRun({...next, revision: run.revision + 1});
    setEditor(false);
    setPlansOpen(false);
    setFallback(false);
  }
  function applyEdits(plan: Plan, date: string) {
    if (JSON.stringify(plan) === JSON.stringify(run.plan)) apply({...run, date});
    else apply({plan: {...plan, researchId: undefined}, title: "自选条件", date, savedName: run.savedName});
  }
  function load(p: Preset) {
    if (!available(p.plan)) { setDialogError("方案引用的本机因子已缺失，请选择其他方案。"); return; }
    apply({plan: p.plan, title: p.name, savedName: p.name, date: run.date});
  }
  function save() {
    const name = saveName?.trim();
    if (!name) return;
    if (name !== run.savedName && library.plans.some(p => p.name === name)) {
      setDialogError("已有同名方案，请换一个名称。"); return;
    }
    try {
      persist({plans: [...library.plans.filter(p => p.name !== name), {name, plan: run.plan}]});
      setRun({...run, savedName: name, title: name});
      setSaveName(undefined);
    } catch (e) { setDialogError(String(e)); }
  }
  function remove(name: string) {
    try {
      persist({plans: library.plans.filter(p => p.name !== name)});
      if (name === run.savedName) setRun({...run, savedName: undefined, title: run.method || "自选条件"});
      setDialogError("");
    } catch (e) { setDialogError(String(e)); }
  }
  function observe(conditions: VolumeConditions) {
    const created = new Date().toISOString();
    const existing = observations.find(w => watchDate(w.created) === watchDate(created)
      && w.market === conditions.market && w.environment === conditions.environment
      && w.momentum === conditions.momentum && w.volume === conditions.volume);
    try {
      const watch: VolumeWatch = existing ?? {...conditions, method: "forward_v1", created};
      if (!existing) persist({observations: [watch, ...observations]});
      setActiveWatch(watch.created);
      setObservationsOpen(true);
    } catch (e) { setMessage("观察记录保存失败：" + String(e)); }
  }
  return <section className="selection-workspace stock-screen">
    <div className="screen-inner"><header className="selection-header">
      <h2>条件选股</h2>
      <div className="screen-result-actions"><Button onClick={() => {
        setActiveWatch(observations[0]?.created ?? ""); setObservationsOpen(true);
      }}>观察记录{observations.length > 0 && "（" + observations.length + "）"}</Button>
      <Button onClick={() => {setDialogError(""); setPlansOpen(true);}}>我的方案{library.plans.length > 0 && "（" + library.plans.length + "）"}</Button></div>
    </header>
    {message && <Alert type="warning" title={message} closable onClose={() => setMessage("")}/>}
    {fallback && <Alert type="warning" title="带入的本机因子已缺失，已显示「走强且放量」。"/>}
    {catalog.error && <Alert type="warning" title={catalog.error} action={<Button onClick={catalog.refresh}>重读因子</Button>}/>}
    <section className="screen-builder"><div className="screen-methods" role="group" aria-label="选股方法">
      <strong>常用组合</strong>{screenMethods.map(m => <button key={m.name} title={m.description} aria-pressed={run.method === m.name}
        onClick={() => apply({plan: {...m.plan, market: run.plan.market, environment: run.plan.environment},
          title: m.name, method: m.name, date: run.date})}>
        {m.name}
      </button>)}</div>
    <ScreenConditions plan={run.plan} factors={factors} onChange={plan => applyEdits(plan, run.date)}/>
    <div className="screen-actions"><div><span>{run.date || "最近归档日"}</span><span>{marketNames[run.plan.market ?? "all"]}</span>
      {run.plan.environment && run.plan.environment !== "all" && <span>{environmentLabels[run.plan.environment]}</span>}</div>
      <div><Button icon={<SlidersOutlined aria-hidden="true"/>} onClick={() => setEditor(true)}>调整条件与日期</Button>
        <Button onClick={() => {setDialogError(""); setSaveName(run.savedName || "");}}>保存方案</Button></div>
    </div></section>
    {evidence && <section className="sel-panel selection-evidence">
      <header><h3>选股研究依据</h3><Button size="small" onClick={() => onOpenStudy(evidence.id, run.date || undefined)}>返回研究记录</Button></header>
      <strong>{evidence.report.factor.name}</strong><code>{evidence.report.factor.formula} · N = {evidence.report.factor.period}</code>
      <p>{evidence.note}</p><small>研究截至 {evidence.report.date_end} · {evidence.report.count} 个信号日 ·
        {environmentLabels[evidence.environment ?? "all"]} · {returnWindows[evidence.report.return_window ?? "intraday"]}</small>
    </section>}
    <ScreenResults key={run.revision} title={run.title} plan={run.plan} date={run.date} evidence={evidence}
      factors={custom} onEdit={() => setEditor(true)} onObserve={observe}/>
    </div>
    {observationsOpen && <WatchRecords observations={observations} active={activeWatch} onSelect={setActiveWatch}
      onClose={() => setObservationsOpen(false)}/>}
    {editor && <ScreenEditor plan={run.plan} date={run.date} factors={factors} onApply={applyEdits} onClose={() => setEditor(false)}/>}
    <Modal open={plansOpen} title="我的方案" footer={null} onCancel={() => setPlansOpen(false)}>
      {dialogError && <Alert type="error" title={dialogError}/>}
      {library.plans.length === 0 ? <Empty description="运行满意的条件后，点「保存方案」留在本机，下次可以直接使用。"/> :
        <div className="screen-saved">{library.plans.map(p => <article key={p.name}>
          <div><strong>{p.name}</strong><small>{marketNames[p.plan.market ?? "all"]} · {p.plan.rules.length ? p.plan.rules.map(r => {
            const f = factors.find(f => f.key === r.key);
            return (f ? screenFactorName(f) : r.key) + " " + ruleBounds(r, f?.unit ?? "");
          }).join(p.plan.match === "all" ? " 且 " : " 或 ") : "全部归档股票"}</small></div>
          <Button onClick={() => load(p)}>使用</Button>
          <Popconfirm title={"删除本机方案「" + p.name + "」？"} okText="删除" cancelText="取消" onConfirm={() => remove(p.name)}>
            <Button type="text">删除</Button></Popconfirm>
        </article>)}</div>}
    </Modal>
    <Modal open={saveName !== undefined} title="保存本机方案" okText="保存" cancelText="取消"
      okButtonProps={{disabled: !saveName?.trim()}} onOk={save} onCancel={() => setSaveName(undefined)}>
      <p>保存条件、股票范围和排序。下次使用时，按当时选择的日期筛选。</p>
      <Input aria-label="方案名称" value={saveName || ""} maxLength={40} placeholder="给这组条件起个名字"
        onChange={e => {setSaveName(e.target.value); setDialogError("");}} onPressEnter={save}/>
      {run.savedName && saveName?.trim() === run.savedName && <p>保存会更新同名方案。输入新名称可另存一份。</p>}
      {dialogError && <Alert type="error" title={dialogError}/>}
    </Modal>
  </section>;
}
