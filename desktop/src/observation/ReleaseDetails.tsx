export type Macro = {
  day: string; layer: string; category: string; clock: string; region: string; title: string;
  period: string | null; unit: string | null; previous: string | null;
  forecast: string | null; actual: string | null;
};

export function macroLabel(e: Macro) {
  if (e.layer !== '利率') return e.layer;
  if (e.region === '美国') return '美联储议息';
  return /LPR|贷款市场报价利率/.test(e.title) ? 'LPR' : '政策利率';
}

export function ReleaseDetails({items,today,compact=false}: {items:Macro[];today:string;compact?:boolean}) {
  const groups = new Map<string,Macro[]>();
  const visible = compact ? items.slice(0,4) : items;
  for (const item of visible) {
    const key = [item.region,item.clock,macroLabel(item)].join(' · ');
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key,[item]);
  }
  return <div className="ie-releases">{Array.from(groups,([key,group])=>{
    const values=group.filter(e=>e.category==='data');
    return <div className="ie-release" key={key}>
      <div className="ie-release-heading"><strong>{macroLabel(group[0])}</strong><span>{group[0].region} · {group[0].clock}</span></div>
      {group.filter(e=>e.category!=='data').map((e,i)=><p key={i}>{e.title}</p>)}
      {values.length>0 && <table><thead><tr><th>指标</th><th>前值</th><th>预期</th><th>公布</th></tr></thead>
        <tbody>{values.map((e,i)=><tr key={i}><th scope="row">{[e.period,e.title,e.unit].filter(Boolean).join(' ')}</th>
          <td>{e.previous ?? '—'}</td><td>{e.forecast ?? '—'}</td>
          <td>{e.actual ?? (e.day>=today?'待公布':'未提供')}</td></tr>)}</tbody>
      </table>}
    </div>;
  })}{visible.length<items.length && <small>另有 {items.length-visible.length} 条，图下可查看全部</small>}</div>;
}
