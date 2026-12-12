import { Button, Empty, Input, Segmented, Spin } from "antd";
import { ArrowRightOutlined, BarChartOutlined, SearchOutlined, StarFilled, StarOutlined } from "@ant-design/icons";
import { factorGuide } from "./factorGuide";
import type { Definition } from "./selectionModel";

type Props = {
  factors: Definition[]; pinned: string[]; loading: boolean; search: string; filter: string;
  onSearch: (s: string) => void; onFilter: (s: string) => void; onSelect: (key: string) => void; onStar: (key: string) => void;
};
const order = ["volume_ratio", "momentum", "breakout", "clv", "range", "return", "amount_ratio", "amount", "volume"];
const rank = (f: Definition) => order.includes(f.key) ? order.indexOf(f.key) : order.length;
export default function FactorCatalog({ factors, pinned, loading, search, filter, onSearch, onFilter, onSelect, onStar }: Props) {
  const term = search.trim().toLowerCase();
  const shown = factors.filter(f => (filter !== "常用" || pinned.includes(f.key)) &&
    (f.name + f.category + factorGuide(f).question + factorGuide(f).meaning).toLowerCase().includes(term)).sort((a,b) => rank(a)-rank(b));
  return <section aria-label="选择观察问题" className="fg-catalog">
    <header className="fg-intro"><h2>你想观察什么？</h2><p>选一个问题，先看哪些股票符合，再看它们过去的表现。</p></header>
    <div className="fg-tools"><Segmented aria-label="因子范围" options={["全部", "常用"]} value={filter} onChange={onFilter} />
      <Input prefix={<SearchOutlined />} aria-label="搜索因子" placeholder="搜索问题或因子，如放量" value={search} onChange={e => onSearch(e.target.value)} allowClear /></div>
    {loading && !shown.length ? <Spin /> : !shown.length ? <Empty description={term ? "没有找到相关问题" : filter === "常用" ? "点击问题卡片上的星标，加入常用" : "暂时没有可用因子"}>
      {(term || filter !== "全部") && <Button onClick={() => { onFilter("全部"); onSearch(""); }}>查看全部问题</Button>}</Empty> :
      <div className="fg-cards">{shown.map(f => <article key={f.key}>
        <button className="fg-pick" onClick={() => onSelect(f.key)}><small>{f.category} · {f.name}</small>
          <strong>{factorGuide(f).question}</strong><ArrowRightOutlined aria-hidden="true" /></button>
        <Button className="fg-star" type="text" size="small" aria-label={"常用 " + f.name} aria-pressed={pinned.includes(f.key)}
          icon={pinned.includes(f.key) ? <StarFilled /> : <StarOutlined />} onClick={() => onStar(f.key)} />
      </article>)}</div>}
    <button className="fg-market" onClick={() => onSelect("breadth")}><BarChartOutlined /> 看整个市场：有多少股票站上均线？<ArrowRightOutlined /></button>
  </section>;
}
