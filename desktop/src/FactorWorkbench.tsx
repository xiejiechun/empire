import { useState } from "react";
import { Alert, Button, Spin } from "antd";
import { ArrowLeftOutlined } from "@ant-design/icons";
import { useQuery } from "./api";
import FactorCatalog from "./FactorCatalog";
import FactorExplanation from "./FactorExplanation";
import { factorGuide } from "./factorGuide";
import FactorObservation, { MarketBreadth } from "./FactorObservation";
import FactorResearch, { emptyResearch, type ResearchDraft } from "./FactorResearch";
import { FactorRecords } from "./FactorResults";
import { useSelectionLibrary } from "./selectionLibrary";
import { type Definition, type Plan, type Spec } from "./selectionModel";
import "./selection.css";
import "./factor-workbench.css";

const favoriteKey = "empire.selection.favorite-factors.v1";
const sections = ["看股票", "查一只股票", "验证历史表现", "我的记录"] as const;
type Section = typeof sections[number];
const definitionId = (f: Spec) => JSON.stringify([f.key, f.formula, f.period, f.unit, f.name]);

function favorites(): string[] {
  try {
    const saved = JSON.parse(localStorage.getItem(favoriteKey) || "[]");
    return Array.isArray(saved) ? saved.filter(key => typeof key === "string") : [];
  } catch { return []; }
}

export default function FactorWorkbench({ origin, onUse }: { origin?: { studyId: string; date?: string }; onUse: (plan: Plan, date?: string) => void }) {
  const { library, persist, message, setMessage } = useSelectionLibrary();
  const catalog = useQuery("stocks.factors", {}, 300000, true, "market.review.query");
  const factors: Definition[] = [...(catalog.data ?? []), ...library.factors.map(spec => ({ ...spec, category: "自定义" }))];
  const original = library.studies?.find(record => record.id === origin?.studyId);
  const [key, setKey] = useState(original?.report.factor.key ?? "");
  const [section, setSection] = useState<Section>(original ? "我的记录" : "看股票");
  const [date, setDate] = useState(origin?.date ?? "");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("全部");
  const [pinned, setPinned] = useState(favorites);
  const [opened, setOpened] = useState(original?.id ?? "");
  const [drafts, setDrafts] = useState<Record<string, { definition: string; draft: ResearchDraft }>>({});
  const factor = factors.find(item => item.key === key);
  const definition = factor ? definitionId(factor) : "";
  const draft = drafts[key]?.definition === definition ? drafts[key].draft : emptyResearch;
  const studies = (library.studies ?? []).filter(record => record.report.factor.key === key);
  const custom = library.factors.filter(f => f.key === key);
  function selectFactor(id: string) {
    if (id === key) return;
    setKey(id);
    setOpened("");
    setSection("看股票");
  }
  function updateDraft(patch: Partial<ResearchDraft>) {
    setDrafts(previous => {
      const current = previous[key]?.definition === definition ? previous[key].draft : emptyResearch;
      return { ...previous, [key]: { definition, draft: { ...current, ...patch } } };
    });
  }
  function toggleStar(id: string) {
    const next = pinned.includes(id) ? pinned.filter(k => k !== id) : [...pinned, id];
    try { localStorage.setItem(favoriteKey, JSON.stringify(next)); setPinned(next); }
    catch (error) { setMessage(String(error)); }
  }
  return <section className="selection-workspace factor-workspace">
    <header className="fg-page-head">{key ? <Button aria-label="返回全部问题" icon={<ArrowLeftOutlined aria-hidden="true" />} onClick={() => selectFactor("")}>返回全部问题</Button> : <h2>因子管理</h2>}</header>
    {message && <Alert type="warning" title={message} closable onClose={() => setMessage("")} />}
    {catalog.error && <Alert type="error" title={catalog.error} action={<Button onClick={catalog.refresh}>重试</Button>} />}
    {!key ? <FactorCatalog factors={factors} pinned={pinned} loading={!catalog.data && !catalog.error}
      filter={filter} search={search} onFilter={setFilter} onSearch={setSearch} onSelect={selectFactor} onStar={toggleStar} /> :
      key === "breadth" ? <MarketBreadth date={date} onDate={setDate} /> : factor ? <main className="fw-main">
      <section className="fg-heading"><small>{factor.name} · {factor.category}</small><h2>{factorGuide(factor).question}</h2>
        <p>{factorGuide(factor).meaning}</p>
        <FactorExplanation factor={factor} /></section>
      <nav className="fw-tabs" aria-label="使用因子">{sections.map(tab =>
        <button key={tab} aria-pressed={tab === section} onClick={() => setSection(tab)}>{tab}{tab === "我的记录" && <small>{studies.length}</small>}</button>)}</nav>
      {(section === "看股票" || section === "查一只股票") &&
        <FactorObservation key={key} factor={factor} custom={custom} single={section === "查一只股票"} date={date} onDate={setDate}
          onUse={onUse} onSingle={() => setSection("查一只股票")} onResearch={() => setSection("验证历史表现")} />}
      {section === "验证历史表现" && <FactorResearch key={definition} factor={factor} custom={custom}
        date={date} draft={draft} onChange={updateDraft} onSave={record => {
          persist({ studies: [record, ...(library.studies ?? [])] });
          setOpened(record.id); setSection("我的记录");
        }} />}
      {section === "我的记录" && <FactorRecords studies={studies} factor={factor} opened={opened} onOpen={setOpened}
        onResearch={() => setSection("验证历史表现")} onUse={plan => onUse(plan, date || undefined)} />}
    </main> : !catalog.data && !catalog.error ? <Spin /> : <p>这个因子暂不可用，请返回选择其他问题。</p>}
  </section>;
}
