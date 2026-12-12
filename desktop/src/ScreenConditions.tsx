import { useState } from "react";
import { Button, Empty, Input, Modal, Segmented, Select } from "antd";
import { CloseOutlined, PlusOutlined, SearchOutlined } from "@ant-design/icons";
import { factorGuide } from "./factorGuide";
import { commonScreenRules, ruleBounds, screenFactorName, type Definition, type Plan, type Rule } from "./selectionModel";

type Props = {plan: Plan; factors: Definition[]; onChange: (plan: Plan) => void};

export default function ScreenConditions({plan, factors, onChange}: Props) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [percent, setPercent] = useState(20);
  const term = search.trim().toLowerCase();
  const find = (key: string) => factors.find(f => f.key === key);
  const visible = factors.filter(f => {
    const guide = factorGuide(f);
    return [screenFactorName(f), f.category, guide.question, guide.meaning].join(" ").toLowerCase().includes(term);
  });
  const limit = plan.rules.length >= 16;
  const includes = (rule: Rule) => plan.rules.some(r => r.key === rule.key &&
    (r.mode ?? "value") === (rule.mode ?? "value") && r.low === rule.low && r.high === rule.high);
  function describe(rule: Rule) {
    const f = find(rule.key);
    return f ? screenFactorName(f) + " " + ruleBounds(rule, f.unit) : rule.key;
  }
  const quick = Object.values(commonScreenRules).filter(r => find(r.key) &&
    describe(r).replaceAll(" ", "").includes(term.replaceAll(" ", "")));
  function add(rule: Rule) {
    if (limit || includes(rule)) return;
    onChange({...plan, rules: [...plan.rules, rule]});
    setOpen(false);
  }
  return <section className="screen-combine" aria-label="组合筛选条件">
    <strong>筛选条件</strong>
    {plan.rules.length > 1 && <Select size="small" aria-label="组合条件关系" value={plan.match}
      options={[{value: "all", label: "全部满足"}, {value: "any", label: "满足任一"}]}
      onChange={match => onChange({...plan, match})}/>}
    {plan.rules.map((rule, index) => <span className="screen-chip" key={index}>
      {describe(rule)}<button type="button" aria-label={"移除 " + describe(rule)}
        onClick={() => onChange({...plan, rules: plan.rules.filter((_, i) => i !== index)})}><CloseOutlined/></button>
    </span>)}
    {!plan.rules.length && <span className="screen-no-rules">不限条件</span>}
    <Button size="small" icon={<PlusOutlined aria-hidden="true"/>} disabled={limit || !factors.length}
      onClick={() => {setSearch(""); setOpen(true);}}>添加条件</Button>
    {limit && <small>已到 16 条上限</small>}
    <Modal open={open} title="添加筛选条件" footer={null} width={510} onCancel={() => setOpen(false)}>
      <Input aria-label="搜索筛选条件" prefix={<SearchOutlined/>} value={search} allowClear
        placeholder="搜因子或关键词，如均线、成交额" onChange={e => setSearch(e.target.value)}/>
      {quick.length > 0 && <div className="screen-quick-picks"><h4>常用门槛</h4>
        {quick.map(r =>
          <Button key={r.key} size="small" disabled={includes(r)} onClick={() => add(r)}>{describe(r)}</Button>)}
      </div>}
      <div className="screen-picker-title"><h4>按当天市场排名</h4><Segmented size="small" aria-label="排名比例"
        value={percent} options={[5,10,20,30].map(n => ({value:n, label:n+"%"}))} onChange={setPercent}/></div>
      <div className="screen-factor-list">{visible.map(f => <div key={f.key}>
        <span>{screenFactorName(f)}</span>
        {(["前", "后"] as const).map(side => {
          const rule: Rule = {key: f.key, mode: "percentile", low: side === "前" ? 100-percent : null, high: side === "后" ? percent : null};
          const label = side + " " + percent + "%";
          return <Button key={side} size="small" aria-label={screenFactorName(f) + " " + label}
            disabled={includes(rule)} onClick={() => add(rule)}>{label}</Button>;
        })}
      </div>)}
        {!visible.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的因子"/>}
      </div>
    </Modal>
  </section>;
}
