import { Input, Radio, Table, Tag } from 'antd';
import { useState } from 'react';
import type { EtfEstimate, EtfFlow, EtfLedger } from './useMarket';

function Ledger({ row }: { row: EtfLedger }) {
  const rounding: Record<string, string> = { exact: '无舍入', ceiling: '向上取整', floor: '舍去小数', nearest: '四舍五入', unknown: '未确认' };
  if (row.reason) return <p>{row.reason}</p>;
  return <div>
    <p>上日份额 {row.previous_shares} → 折算后基准 {row.baseline_shares}；本日份额 {row.current_shares}；可比净增份额 {row.net_shares}。</p>
    <p>估算金额 = {row.net_shares} × {row.unit_nav} ÷ {row.nav_basis_shares} = {row.amount_yuan} 元。</p>
    {row.basis_url && <p><a href={row.basis_url} target="_blank" rel="noreferrer">人民币每份净值依据 · {row.basis_notice_id}</a></p>}
    {row.events?.map(event => <p key={event.event_key}>{event.effective_date} · 新/旧比例 {event.ratio_new ?? '现金分红不变份额'}/{event.ratio_old ?? '1'}；实际前/后总份额 {event.pre_shares ?? '不适用'}/{event.post_shares ?? '不适用'}；舍入 {rounding[event.rounding_rule] ?? event.rounding_rule}。<a href={event.evidence_url} target="_blank" rel="noreferrer">查看来源</a></p>)}
  </div>;
}

function Summary({ item, title }: { item?: EtfEstimate | null; title: string }) {
  if (!item) return null;
  return <p className="review-muted">{title}：两日份额和单位净值具备 {item.candidate_count}/{item.target_count} 只；有效覆盖 {item.covered_count}，发生折算并校正 {item.adjusted_count ?? 0}。缺份额 {item.missing.missing_shares}、缺净值 {item.missing.missing_nav}、收益口径 {item.missing.income_only}、币种或每份单位未核实 {item.missing.unknown_currency}、事件依据待核实 {item.missing.event_review}；后两项可能重叠。</p>;
}

export default function EtfDetails({ flow }: { flow?: EtfFlow | null }) {
  const [day, setDay] = useState<'current' | 'previous'>('current');
  const [search, setSearch] = useState('');
  const item = flow?.[day];
  const rows = item?.details?.filter(row => `${row.code} ${row.name ?? ''} ${row.reason}`.includes(search.trim())) ?? [];
  return <div>
    <p className="review-muted">{flow?.basis || '按当前ETF目录回看'}。先把上日份额按已实施折算及逐户舍入转为本日单位，再用可比净增份额乘本日人民币每份净值。金额为申赎估算，不等同现金到账额；收益值不作为净值。</p>
    {flow?.issue && <p className="review-muted">{flow.issue}</p>}
    <Summary title="本日" item={flow?.current} /><Summary title="前一交易日" item={flow?.previous} />
    <p className="review-muted">缺失不填0；未收盘、休市不套用上日值。旧历史来源份额存在显示精度限制；公告当前修订不代表当时已可获取。</p>
    <Radio.Group value={day} onChange={e => setDay(e.target.value)} options={[{ label: '本日底稿', value: 'current' }, { label: '前一交易日底稿', value: 'previous' }]} />
    <Input value={search} onChange={e => setSearch(e.target.value)} placeholder="查代码、名称或排除原因" allowClear style={{ maxWidth: 320, margin: '8px' }} />
    <Table size="small" rowKey="code" dataSource={rows} scroll={{ x: 640 }} pagination={{ pageSize: 10, showSizeChanger: false }}
      expandable={{ expandedRowRender: row => <Ledger row={row} /> }}
      columns={[
        { title: 'ETF', dataIndex: 'code', render: (code, row) => <span>{row.name ?? code}<small style={{ display: 'block' }}>{code}</small></span> },
        { title: '估算（元）', dataIndex: 'amount_yuan', render: value => value ?? '缺少数据来源' },
        { title: '核验结果', render: (_, row) => row.reason || <Tag color="green">{row.adjusted ? '已校正折算' : '事件已核验'}</Tag> },
      ]} />
  </div>;
}
