import { useState } from 'react';
import { Alert, Input, Table, Tag } from 'antd';
import { Detail } from './ReviewSections';
import { number, signed } from './report';
import type { MarketData, PromotionStock } from './useMarket';

const missing = <span className="review-missing">缺少数据来源</span>;
function StockTable({ stocks, label }: { stocks: PromotionStock[]; label: string }) {
  const [search, setSearch] = useState(''), [page, setPage] = useState(1);
  const filtered = stocks.filter(s => `${s.name} ${s.unified_code}`.toLowerCase().includes(search.trim().toLowerCase()));
  return <div className="review-promotion-table">
    <Input.Search aria-label={`搜索${label}`} placeholder="查证券名称或代码" value={search} allowClear onChange={e => { setSearch(e.target.value); setPage(1); }} />
    <Table<PromotionStock> size="small" rowKey="unified_code" aria-label={label} dataSource={filtered}
      pagination={{ current: Math.min(page, Math.max(1, Math.ceil(filtered.length / 40))), pageSize: 40, showSizeChanger: false, onChange: setPage, hideOnSinglePage: true }}
      locale={{ emptyText: search ? '没有匹配的证券' : '当日无符合条件的证券' }} scroll={{ x: 560 }} columns={[
        { title: '证券', key: 'stock', render: (_, s) => <span>{s.name}<small>{s.unified_code}</small></span> },
        { title: '昨日高度', dataIndex: 'previous_height', render: v => `${v}板` },
        { title: '本日结果', dataIndex: 'current_height', render: v => v ? `${v}板 · 晋级` : '未续板' },
        { title: '收盘价', dataIndex: 'close', align: 'right', render: v => v == null ? missing : <span title={`${v}元`}>{number(Number(v))}</span> },
        { title: '当日涨幅', dataIndex: 'change_rate', align: 'right', render: v => v == null ? missing : <span className={Number(v) > 0 ? 'review-up' : Number(v) < 0 ? 'review-down' : ''}>{signed(Number(v))}%</span> },
      ]} />
  </div>;
}

export default function Promotion({ data, loading, error }: { data?: MarketData; loading: boolean; error: string }) {
  const p = data?.promotion;
  return <div className="review-promotion-content" aria-busy={loading}>
    {error && <Alert type="warning" showIcon title={data ? '晋级断板刷新失败，保留上次读取的同日数据' : '晋级断板查询失败'} />}
    <Tag color="blue">真实归档 · 同批次跟踪</Tag>
    {p?.issue && <p className="review-muted">{p.issue}</p>}
    {!p?.first || !p.second ? <p>{missing}</p> : <>
      <p className="review-muted">前一交易日 {p.previous_date} → 本日 {data?.date}</p>
      <div className="review-grid-two review-promotion">{[
        { key: 'second', title: '昨日2板 → 今日3板', value: p.second },
        { key: 'first', title: '昨日首板 → 今日2板', value: p.first },
      ].map(({ key, title, value }) => <div key={key}><small>{title}</small><h2>{value.promoted} / {value.total} <small>{value.rate == null ? '无适用样本' : `${number(value.rate)}%`}</small></h2><p>{value.stocks.length ? value.stocks.slice(0, 4).map(s => s.name).join('、') + (value.stocks.length > 4 ? ` 等${value.stocks.length}只` : '') : '当日无晋级证券'}</p></div>)}</div>
      <p className="review-promotion-broken">昨日连板未续板 <strong>{p.broken?.length ?? 0}</strong> 只</p>
      <Detail title="晋级名单与断板表现">
        <Detail title={`二进三 · ${p.second.promoted}只`}><StockTable stocks={p.second.stocks} label="二进三名单" /></Detail>
        <Detail title={`一进二 · ${p.first.promoted}只`}><StockTable stocks={p.first.stocks} label="一进二名单" /></Detail>
        <Detail title={`昨日连板未续板 · ${p.broken?.length ?? 0}只`} open><StockTable stocks={p.broken || []} label="真实断板名单" /></Detail>
      </Detail>
      <Detail title={`昨日高标去向 · ${p.previous_height ?? 0}板`}>
        {p.leaders?.length ? <StockTable stocks={p.leaders} label="昨日高标去向" /> : <p className="review-muted">前一交易日无2板及以上高标</p>}
      </Detail>
    </>}
    <Detail title="晋级断板计算口径"><p className="review-muted">昨日指前一交易日。以昨日完整涨停池的真实连续板高度分组，今日仍在完整涨停池才算晋级；未续板为昨日2板及以上证券今日不在涨停池，不直接判为炸板或停牌。缺池或昨日高度待核实不计算完整统计，分母为0时晋级率不适用。收盘价读当日个股日线，涨幅优先读今日涨停池，否则读当日个股资金榜原始涨幅；两项独立缺值，不用未复权收盘价推算涨幅。</p></Detail>
  </div>;
}
