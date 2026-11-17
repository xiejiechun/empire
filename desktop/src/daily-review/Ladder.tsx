import { useState } from 'react';
import { Alert, Button, Descriptions, Input, Modal, Pagination, Tag } from 'antd';
import { Detail } from './ReviewSections';
import { number, signed } from './report';
import type { LadderStock, MarketData } from './useMarket';

const missing = <span className="review-missing">缺少数据来源</span>;
function Stocks({ stocks, onSelect, searchable = false }: { stocks: LadderStock[]; onSelect: (code: string) => void; searchable?: boolean }) {
  const [search, setSearch] = useState(''), [page, setPage] = useState(1);
  const filtered = stocks.filter(s => `${s.name} ${s.unified_code}`.toLowerCase().includes(search.trim().toLowerCase()));
  const current = Math.min(page, Math.max(1, Math.ceil(filtered.length / 40)));
  return <div className="review-ladder-stocks">
    {searchable && <Input.Search aria-label="搜索梯队证券" placeholder="查证券名称或代码" value={search} allowClear onChange={e => { setSearch(e.target.value); setPage(1); }} />}
    <div className="review-ladder-names">{filtered.slice((current - 1) * 40, current * 40).map(s => <button key={s.unified_code} className="review-stock" title={s.unified_code} onClick={() => onSelect(s.unified_code)}>{s.name || s.unified_code}</button>)}</div>
    {!filtered.length && <span className="review-muted">{search ? '没有匹配的证券' : '无'}</span>}
    {filtered.length > 40 && <Pagination size="small" current={current} pageSize={40} total={filtered.length} showSizeChanger={false} onChange={setPage} />}
  </div>;
}

export default function Ladder(props: { data?: MarketData; loading: boolean; error: string }) {
  return <Content key={props.data?.date || 'loading'} {...props} />;
}

function Content({ data, loading, error }: { data?: MarketData; loading: boolean; error: string }) {
  const [selected, setSelected] = useState<string>();
  const ladder = data?.ladder;
  const stocks = [...(ladder?.groups?.flatMap(g => g.stocks) || []), ...(ladder?.first_boards || []), ...(ladder?.unverified || [])];
  const stock = stocks.find(s => s.unified_code === selected);
  const known = ladder?.groups != null;
  function eventTime(value: string | null) { return value ? value.slice(11, 19) : missing; }
  function money(value: number | string | null) {
    if (value == null) return missing;
    const n = Number(value);
    return <span title={`${value}元`}>{n >= 100000000 ? `${number(n / 100000000)}亿` : `${number(n / 10000)}万`}</span>;
  }
  return <div className="review-ladder" aria-busy={loading}>
    <div className="review-market-status"><Tag color="blue">真实归档 · 自行计算</Tag><span>{loading ? '正在读取所选日期…' : data?.status === 'closed' ? '按连续交易日涨停计算' : '日终梯队尚未就绪'}</span></div>
    {error && <Alert type="error" title={data ? '梯队刷新失败，保留上次读取的同日数据' : '连板梯队读取失败，请重试'} description={error} />}
    {ladder?.issue && <Alert type="warning" title={ladder.issue} />}
    {!known ? missing : <>
      <div className="review-ladder-summary"><span>最高 <strong>{ladder.height == null ? '待核实' : `${ladder.height}板`}</strong></span><span>连板 <strong>{ladder.chain == null ? '待核实' : `${ladder.chain}只`}</strong></span><span>首板 <strong>{ladder.unverified?.length ? '待核实' : `${ladder.first_boards?.length ?? 0}只`}</strong></span><span>涨停 {ladder.total}只</span></div>
      {ladder.groups!.map(group => <div className="review-ladder-level" key={group.height}><div><span className="review-board">{group.height}板</span><small>{group.stocks.length}只</small></div><Stocks stocks={group.stocks} onSelect={setSelected} /></div>)}
      {!ladder.groups!.length && <p className="review-muted">{ladder.unverified?.length ? '暂无已核实的连板证券' : '当日无连板证券'}</p>}
      <Detail title={`首板名单 · ${ladder.first_boards?.length ?? 0}只${ladder.unverified?.length ? '已核实' : ''}`}><Stocks stocks={ladder.first_boards || []} onSelect={setSelected} searchable /></Detail>
      {!!ladder.unverified?.length && <Detail title={`连板待核实 · ${ladder.unverified.length}只`}><Stocks stocks={ladder.unverified} onSelect={setSelected} searchable /></Detail>}
    </>}
    <Detail title="连板计算口径"><p className="review-muted">按正式交易日历和远航每日完整涨停池自行计算，前推30自然日预热；缺池或连续涨停起点不足时保留待核实。“N天M板”仅为来源标签，不等于连续涨停。范围沿用原涨停池，未增加盘中推算或当前股票筛选。</p>{ladder?.observed_at && <p className="review-muted">涨停池归档时间：{ladder.observed_at.replace('T', ' ')}</p>}</Detail>
    <Modal open={!!stock} onCancel={() => setSelected(undefined)} footer={<Button onClick={() => setSelected(undefined)}>关闭详情</Button>} title={<span>{stock?.name || stock?.unified_code} <Tag color="blue">真实归档</Tag></span>} className="daily-review-stock-modal" width={640}>
      {stock && <><p className="review-modal-caption">{data?.date} · {stock.unified_code} · 时间为北京时间</p><Descriptions column={2} bordered size="small" items={[
        { key: 'streak', label: '连续涨停', children: stock.streak == null ? '连板待核实' : `${stock.streak}板` },
        { key: 'high', label: '来源N天M板', children: stock.high_days || missing },
        { key: 'first', label: '首次封板', children: eventTime(stock.first_limit_up_time) },
        { key: 'last', label: '最后封板', children: eventTime(stock.last_limit_up_time) },
        { key: 'order', label: '封单额', children: money(stock.order_amount) },
        { key: 'open', label: '开板次数', children: stock.open_num ?? missing },
        { key: 'change', label: '当日涨幅', children: stock.change_rate == null ? missing : `${signed(Number(stock.change_rate))}%` },
        { key: 'type', label: '来源涨停状态', children: stock.limit_up_type || missing },
        { key: 'reason', label: '涨停原因摘要', children: stock.reason_type || missing, span: 2 },
        { key: 'concept', label: '来源概念', children: stock.top_concept || missing, span: 2 },
      ]} /></>}
    </Modal>
  </div>;
}
