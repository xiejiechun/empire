import { Alert, Tag } from 'antd';
import { Detail } from './ReviewSections';
import type { MarketData } from './useMarket';

export default function Judgments({ data, loading, error }: { data?: MarketData; loading: boolean; error: string }) {
  const value = data?.judgments;
  return <div className="review-judgments-content" aria-busy={loading}>
    {error && <Alert type="warning" showIcon title={data ? '核心判断刷新失败，保留上次读取的同日结果' : '核心判断查询失败'} />}
    <Tag color="blue">规则归纳 · 真实数据</Tag>
    {!value?.items.length ? <p className="review-missing">{loading ? '正在读取所选日期…' : '缺少数据来源'}</p> : <div className="review-judgments">{value.items.map(item => <article key={item.id}>
      <span>{item.label}</span><div><strong>{item.title}</strong>
        {item.evidence.slice(0, 2).map((line, i) => <p key={i}>{line}</p>)}
        {!!item.missing.length && <p className="review-missing">缺少数据来源：{item.missing.join('、')}</p>}
      </div>
    </article>)}</div>}
    {value?.issue && <p className="review-muted">{value.issue}</p>}
    <Detail title="判断依据与规则">
      <p className="review-muted">{data?.date} · {value?.version || '收盘规则 v1'} · 基于当日已归档事实归纳</p>
      {value?.items.map(item => <div className="review-judgment-rule" key={item.id}><strong>{item.label}：{item.title}</strong><p>{item.rule}</p>{item.evidence.map((line, i) => <p key={i}>{line}</p>)}</div>)}
      {value?.limits.map(line => <p className="review-muted" key={line}>{line}</p>)}
    </Detail>
  </div>;
}
