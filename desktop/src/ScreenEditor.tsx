import { useState } from "react";
import { Alert, Button, Input, InputNumber, Modal, Select } from "antd";
import { environmentOptions, invalid, marketNames, screenFactorName, type Plan, type Rule, type Spec } from "./selectionModel";

type Props = {
  plan: Plan; date: string; factors: Spec[];
  onApply: (plan: Plan, date: string) => void; onClose: () => void;
};

export default function ScreenEditor({plan, date, factors, onApply, onClose}: Props) {
  const [draft, setDraft] = useState(plan);
  const [signalDate, setSignalDate] = useState(date);
  const [error, setError] = useState("");
  const options = factors.map(f => ({value: f.key, label: screenFactorName(f) + (f.unit ? "（" + f.unit + "）" : "")}));
  function update(changes: Partial<Plan>) {
    setDraft({...draft, ...changes});
    setError("");
  }
  function editRule(index: number, change: Partial<Rule>) {
    update({rules: draft.rules.map((r, i) => i === index ? {...r, ...change} : r)});
  }
  function apply() {
    const issue = invalid(draft);
    if (issue) { setError(issue); return; }
    onApply(draft, signalDate);
  }
  return <Modal open title="调整条件与日期" width={740} okText="运行选股" cancelText="取消"
    onOk={apply} onCancel={onClose} styles={{body: {maxHeight: "65vh", overflowY: "auto"}}}>
    <div className="screen-editor">
      <div className="screen-fields">
        <label>信号日期<Input type="date" aria-label="信号日期" value={signalDate}
          onChange={e => setSignalDate(e.target.value)}/><small>留空使用最近归档日</small></label>
        <label>股票范围<Select aria-label="选股范围" value={draft.market ?? "all"}
          options={Object.entries(marketNames).map(([value, label]) => ({value, label}))} onChange={market => update({market})}/></label>
        <label>市场环境<Select aria-label="选股市场环境" value={draft.environment ?? "all"}
          options={environmentOptions} onChange={environment => update({environment})}/></label>
      </div>
      <div className="screen-editor-heading"><h4>入选条件</h4>
        {draft.rules.length > 1 && <Select aria-label="条件关系" value={draft.match}
          options={[{value: "all", label: "全部满足"}, {value: "any", label: "至少满足一条"}]}
          onChange={match => update({match})}/>}</div>
      {draft.rules.length === 0 && <small>没有门槛时，列出范围内全部归档股票。</small>}
      {draft.rules.map((rule, i) => {
        const rank = rule.mode === "percentile";
        const unit = rank ? "分位" : factors.find(f => f.key === rule.key)?.unit;
        return <div className="screen-editor-rule" key={i}>
          <div className="screen-editor-heading">
            <Select aria-label={"条件因子" + (i+1)} options={options} value={rule.key}
              onChange={key => editRule(i, {key, low: null, high: null})}/>
            <Button type="text" aria-label={"移除条件" + (i+1)}
              onClick={() => update({rules: draft.rules.filter((_, j) => j !== i)})}>移除</Button>
          </div>
          <div className="screen-fields">
            <label>比较方式<Select aria-label={"边界类型" + (i+1)} value={rule.mode ?? "value"}
              options={[{value: "value", label: "按实际数值"}, {value: "percentile", label: "按市场分位"}]}
              onChange={mode => editRule(i, {mode, low: null, high: null})}/></label>
            {(["low", "high"] as const).map(bound => {
              const name = bound === "low" ? "下限" : "上限";
              return <label key={bound}>{name}（含）{unit}
                <InputNumber aria-label={name + (i+1)} value={rule[bound]} placeholder="不限"
                  min={rank ? 0 : undefined} max={rank ? 100 : undefined}
                  onChange={value => editRule(i, {[bound]: value})}/></label>;
            })}
          </div>
          {rank && <small>分位从 0 到 100。下限填 90，可筛出排在当天所选市场前约 10% 的股票。</small>}
        </div>;
      })}
      <Button type="dashed" disabled={!options.length || draft.rules.length >= 16}
        onClick={() => update({rules: [...draft.rules, {key: draft.sort, low: null, high: null}]})}>添加条件</Button>
      <div className="screen-fields screen-sort">
        <label>结果排序<Select aria-label="排序因子" value={draft.sort} options={options} onChange={sort => update({sort})}/></label>
        <label>排列顺序<Select aria-label="排序方向" value={draft.descending ? "desc" : "asc"}
          options={[{value: "desc", label: "从高到低"}, {value: "asc", label: "从低到高"}]}
          onChange={v => update({descending: v === "desc"})}/></label>
      </div>
      {error && <Alert type="error" title={error} showIcon/>}
    </div>
  </Modal>;
}
