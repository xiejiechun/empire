import { Checkbox, Tag } from 'antd';
import type { ReactNode } from 'react';
import type { ReviewReport } from './report';

export function Detail({ title, children, open = false }: { title: string; children: ReactNode; open?: boolean }) {
  return <details className="review-detail" open={open || undefined}><summary>{title}</summary><div>{children}</div></details>;
}

export function Judgments({ report }: { report: ReviewReport }) {
  return <div className="review-judgments">{report.judgments.map(j => <div key={j.label}><span>{j.label}</span><div><strong>{j.title}</strong><p>{j.evidence}</p></div></div>)}</div>;
}

export function Plans({ report, selected, onChange }: { report: ReviewReport; selected: string[]; onChange: (id: string, value: boolean) => void }) {
  return <><div className="review-plan-hint"><Tag>虚拟预案</Tag><span>勾选后保存在本机，用于后续逐项完善。</span></div>{report.plans.map((p, i) => <article className="review-plan" key={p.id}>
    <span className="review-plan-number">{String(i + 1).padStart(2, '0')}</span><div><div className="review-plan-heading"><h3>{p.title}</h3><Checkbox checked={selected.includes(p.id)} onChange={e => onChange(p.id, e.target.checked)} aria-label={`将${p.title}列入预案`}>列入预案</Checkbox></div><p>{p.target}</p><div className="review-conditions"><span>确认</span><p>{p.confirm}</p><span>转弱</span><p>{p.weaken}</p></div></div>
  </article>)}</>;
}
