import { useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Empty, Spin } from 'antd';
import { CalendarOutlined, ReloadOutlined } from '@ant-design/icons';
import { chinaToday } from './model';
import { useObservation } from './useObservation';
import { positionLabels, type EventLabel } from './eventLabels';
import { IndexEventTooltip } from './IndexEventTooltip';
import { macroLabel, ReleaseDetails, type Macro } from './ReleaseDetails';
import './index-events.css';

type Value = string | number | null;
type Row = { day: string; open: Value; high: Value; low: Value; close: Value; volume: Value;
  ma: number | null; upper: number | null; lower: number | null; events: string[] };
type Buyout = {day: string; kind: 'operation'|'maturity'; notice_id: string; amount_yi: string; term_days: number};
const repoKind = {operation:'拟操作', maturity:'名义到期'};
function tranche(event: Buyout) {
  return `${repoKind[event.kind]} · ${format(event.amount_yi)} 亿元 · ${event.term_days} 天 · ${event.notice_id} 号`;
}
const indices = [
  {value:'1B0300', label:'沪深300'}, {value:'1B0016', label:'上证50'},
  {value:'1B0852', label:'中证1000'}, {value:'1B0905', label:'中证500'},
];
const format = (v: Value) => v == null ? '—' : Number(v).toLocaleString('zh-CN', {maximumFractionDigits:2});

function followingFortnight(today: string) {
  const cursor = new Date(today+'T00:00:00Z');
  return Array.from({length:14}, () => {
    cursor.setUTCDate(cursor.getUTCDate()+1);
    return cursor.toISOString().slice(0,10);
  });
}

function EventPlot({quotes, buyouts, macro, layers, indexName, start, end, outlook}: {
  quotes: Row[]; buyouts: Buyout[]; macro: Macro[]; layers: string[]; indexName: string; start: string; end: string; outlook: string[];
}) {
  const repos = new Map<string, Buyout[]>();
  const showRepo = layers.includes('买断式逆回购'), showExpiry = layers.includes('到期标记');
  if (showRepo) for (const event of buyouts) {
    const day = repos.get(event.day) ?? [];
    day.push(event);
    repos.set(event.day, day);
  }
  const releases = new Map<string, Macro[]>();
  for (const item of macro) {
    if (!layers.includes(item.layer)) continue;
    const items = releases.get(item.day) ?? [];
    items.push(item);
    releases.set(item.day,items);
  }
  const today = chinaToday();
  const byDay = new Map(quotes.map(r => [r.day,r]));
  const rows = [...new Set([...byDay.keys(), ...repos.keys(), ...releases.keys(), ...outlook])].sort().map(day =>
    byDay.get(day) ?? {day, open:null, high:null, low:null, close:null, volume:null,
      ma:null, upper:null, lower:null, events:[]});
  const [hover, setHover] = useState<string>();
  const [tip,setTip] = useState<{x:number;y:number}|null>(null);
  const plot = useRef<HTMLDivElement>(null);
  const [available, setAvailable] = useState(820);
  useLayoutEffect(() => {
    const node = plot.current;
    if (!node) return;
    const measure = () => setAvailable(node.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [rows.length]);
  useLayoutEffect(() => {
    if (outlook.length && plot.current) plot.current.scrollLeft = plot.current.scrollWidth;
  }, [start, end, available, outlook.length]);
  const selected = rows.find(r => r.day === hover) ?? [...rows].reverse().find(r => r.close != null) ?? rows[rows.length-1];
  const prices = rows.flatMap(r => [r.low, r.high, ...(layers.includes('布林带') ? [r.upper, r.lower] : []),
    ...(layers.includes('均线') ? [r.ma] : [])].filter(v => v != null).map(Number));
  const min = Math.min(...prices), max = Math.max(...prices), span = max-min || 1;
  const slot = new Map(rows.map((r,i)=>[r.day,i]));
  const width = Math.max(560, available, Math.ceil(rows.length*3)+86), left = 64, dx = (width-left-22)/rows.length;
  const x = (i: number) => left+(i+.5)*dx;
  const outlookX = outlook.length ? x(slot.get(outlook[0])!) - dx/2 : 0;
  const outlookWidth = outlook.length*dx;
  const upcoming = outlook.map(day => ({
    day,
    items: [
      ...(showExpiry ? byDay.get(day)?.events ?? [] : []),
      ...(repos.get(day) ?? []).map(tranche),
      ...new Set((releases.get(day) ?? []).map(macroLabel)),
    ],
  })).filter(e=>e.items.length);
  function locate(day: string) {
    setTip(null);
    setHover(day);
    if (plot.current) plot.current.scrollLeft = x(slot.get(day)!)-plot.current.clientWidth/2;
  }
  const y = (v: Value) => 332-(Number(v)-min)/span*257;
  const maxVolume = Math.max(1, ...rows.map(r => Number(r.volume)));
  function line(key: 'ma'|'upper'|'lower') {
    const positions = new Map(rows.map((r,i)=>[r.day,x(i)]));
    return quotes.map((r,i) => r[key] == null ? '' :
      ((i && quotes[i-1][key] != null ? 'L' : 'M')+positions.get(r.day)+' '+y(r[key]))).join(' ');
  }
  const events = rows.filter(r => (showExpiry && r.events.length) || repos.has(r.day) || releases.has(r.day));
  const annotations: EventLabel[] = [];
  const candles = rows.map((r,index) => {
    if (showExpiry && r.events.length) {
      const etf = r.events.includes('ETF期权到期');
      annotations.push({index,kind:etf?'etf':'expiry', label:etf?'ETF期权到期':r.events.length > 1 ? r.events.map(e=>e.split(' ')[0]).join('/')+'到期' : r.events[0].replace(' 期货',''),detail:r.events.join(' / ')});
    }
    const items = releases.get(r.day);
    if (items?.length) annotations.push({index,kind:'macro',label:[...new Set(items.map(macroLabel))].join('/'),
      detail:items.map(e=>e.title).join('；')});
    const entries = repos.get(r.day) ?? [];
    for (const kind of ['operation','maturity'] as const) {
      const items = entries.filter(e => e.kind === kind);
      if (!items.length) continue;
      const amount = items.reduce((sum,e) => sum + Number(e.amount_yi), 0);
      const label = amount >= 10000 && amount % 100 === 0 ? `${amount/10000}万亿` : `${amount}亿`;
      annotations.push({index,kind,label,detail:items.map(tranche).join('；')});
    }
    // A date without a candle uses the time axis, including weekend maturities.
    return r.high == null || r.low == null ? null : {top:y(r.high), bottom:y(r.low)};
  });
  const markers = positionLabels(annotations,candles,left,width,dx,385);
  if (!selected) return <Empty description="所选区间没有已确认交易日或已归档行情"/>;
  const expiries = showExpiry ? selected.events : [];
  const dayBuyouts = repos.get(selected.day) ?? [];
  const dayReleases=releases.get(selected.day) ?? [];
  const showTip = tip && (expiries.length + dayBuyouts.length + dayReleases.length > 0);
  return <div className={showRepo || showExpiry || releases.size ? 'ie-layout has-events' : 'ie-layout'}>
    <article className="ie-chart"><header className="ie-chart-heading"><h3>{indexName} <small>日K</small></h3>
      <span>{start} — {end}</span></header>
    <div className="ie-readout"><strong>{selected.day}</strong>
      {(['open','high','low','close','volume'] as const).map((k,i)=><span key={k}><small>{['开','高','低','收','量'][i]}</small>{' '}{format(selected[k])}</span>)}</div>
    {showRepo && <div className="ie-repo-legend"><span className="operation">拟操作</span><span className="maturity">名义到期</span></div>}
    <div ref={plot} className="ie-scroll" onScroll={()=>setTip(null)}>
      <svg viewBox={`0 0 ${width} 460`} style={{minWidth:width}} role="img" tabIndex={0}
        aria-label="指数日K、到期事件与成交量，左右方向键逐日查看"
        aria-describedby={showTip ? 'ie-event-tooltip' : undefined}
        onPointerLeave={()=>setTip(null)} onBlur={()=>setTip(null)}
        onPointerMove={e=>{
          const box=e.currentTarget.getBoundingClientRect();
          const i=Math.floor(((e.clientX-box.left)/box.width*width-left)/dx);
          const marked=(e.target as Element).closest('[data-event-day]')?.getAttribute('data-event-day');
          const day=marked ?? rows[i]?.day;
          if (!day) {setTip(null);return;}
          setHover(day);
          setTip({x:e.clientX,y:e.clientY});
        }}
        onKeyDown={e=>{
          if (e.key==='Escape') setTip(null);
          if (['ArrowLeft','ArrowRight'].includes(e.key)) {
            e.preventDefault();
            const i=Math.max(0,Math.min(rows.length-1,rows.indexOf(selected)+(e.key==='ArrowLeft'?-1:1)));
            const box=e.currentTarget.getBoundingClientRect();
            const node=plot.current;
            if (node && (x(i)<node.scrollLeft || x(i)>node.scrollLeft+node.clientWidth)) node.scrollLeft=x(i)-node.clientWidth/2;
            setHover(rows[i].day);
            setTip({x:Math.max(8,Math.min(window.innerWidth-8,e.currentTarget.getBoundingClientRect().left+x(i))),y:box.top+box.height/2});
          }
        }}>
        {outlook.length>0 && <g className="ie-future-band">
          
          <rect x={outlookX} y={17} width={outlookWidth} height={416}/>
          <line x1={outlookX} x2={outlookX} y1={17} y2={433}/>
          {outlookWidth>=42 && <text x={outlookX+outlookWidth/2} y={14} textAnchor="middle">展望</text>}
        </g>}
        {prices.length ? [0,.25,.5,.75,1].map(t=><g key={t}><path className="ie-grid" d={`M${left} ${332-t*257}H${width-12}`}/>
          <text x={left-8} y={336-t*257} textAnchor="end">{format(min+t*span)}</text></g>) :
          <text x={left} y={170}>区间暂无归档日K</text>}
        <text x={12} y={414}>成交量</text>
        <path className="ie-axis" d={`M${left} 387H${width-12}`}/>
        {rows.map((r,i)=>{
          const color= r.open == null ? '#7c8999' : Number(r.close)>=Number(r.open) ? '#de5160' : '#179984';
          const monthTick = rows.length <= 24 ? i % 5 === 0 : !i || rows[i-1].day.slice(0,7)!==r.day.slice(0,7);
          return <g key={r.day}>
            {r.close != null && <g stroke={color} fill={color}><line x1={x(i)} x2={x(i)} y1={y(r.high)} y2={y(r.low)}/>
              <rect x={x(i)-Math.min(12,dx*.58)/2} width={Math.min(12,dx*.58)} y={Math.min(y(r.close),y(r.open))} height={Math.max(1,Math.abs(y(r.close)-y(r.open)))}/></g>}
            {r.volume != null && <rect fill={color} opacity=".72" x={x(i)-Math.min(12,dx*.58)/2} width={Math.min(12,dx*.58)}
              y={432-Number(r.volume)/maxVolume*35} height={Number(r.volume)/maxVolume*35}/>}
            {monthTick && <text x={Math.min(x(i),width-46)} y={454}>{rows.length <= 24 ? r.day.slice(5) : r.day.slice(0,7)}</text>}
          </g>;})}
        {layers.includes('布林带') && (['upper','lower'] as const).map(k=><path key={k} d={line(k)} fill="none" stroke="#8896a8" strokeDasharray="4 3"/>)}
        {layers.includes('均线') && <path d={line('ma')} fill="none" stroke="#dd3777" strokeWidth="2"/>}
        {markers.map(m => {
          const repo = m.kind==='operation' || m.kind==='maturity';
          return <g key={m.index+m.kind} data-event-day={rows[m.index].day} className={`ie-annotation ${repo?'ie-repo':'ie-expiry'} ${m.kind}`}>
            <circle cx={m.cx} cy={m.cy} r="6" fill="transparent"/>
            {m.labelY != null && Math.abs(m.cy-m.labelY)>25 && <line x1={m.cx} x2={m.tx}
              y1={m.cy} y2={m.labelY + (m.labelY<m.cy?3:-10)} stroke="currentColor" opacity=".32"/>}
            {repo ? <rect x={m.cx-2.8} y={m.cy-2.8} width="5.6" height="5.6"/> :
              <path d={`M${m.cx-4} ${m.cy-6}h8l-4 6z`}/>}
            {m.labelY != null && <text x={m.tx} y={m.labelY} textAnchor="middle">{m.label}</text>}
          </g>;
        })}
        <line pointerEvents="none" x1={x(rows.indexOf(selected))} x2={x(rows.indexOf(selected))} y1="18" y2="432" stroke="currentColor" opacity=".25"/>
      </svg>
    </div>
    <div className="ie-repo-readout" aria-label="当日事件"><strong>{selected.day}</strong>
      {showExpiry && selected.events.map(e=><span key={e}>{e}</span>)}
      {repos.get(selected.day)?.map(e=><span key={e.kind+e.notice_id+e.term_days} className={e.kind}>{tranche(e)}</span>)}
      {dayReleases.length>0 && <ReleaseDetails items={dayReleases} today={today}/>}
      {!dayReleases.length && !(showExpiry && selected.events.length) && !repos.has(selected.day) && <span>当日无所选金融事件</span>}
    </div>
    {showTip && tip && <IndexEventTooltip day={selected.day} {...tip} expiries={expiries} buyouts={dayBuyouts} releases={dayReleases} today={today}/>}
    </article>
    {outlook.length>0 && <section className="ie-outlook" aria-label="未来事件展望">
      <header><CalendarOutlined/><strong>{outlook.length===14?'未来两周':'区间内展望'}</strong>
        <time>{outlook[0]} — {outlook[outlook.length-1]}</time></header>
      {upcoming.length ? <div className="ie-upcoming">{upcoming.map(({day,items})=>
        <button key={day} onClick={()=>locate(day)} aria-pressed={selected.day===day}><time dateTime={day}>{day.slice(5)} <small>{new Intl.DateTimeFormat('zh-CN',{weekday:'short',timeZone:'UTC'}).format(new Date(day))}</small></time><strong>{items.join(' · ')}</strong></button>)}</div>
        : <p>按当前图层和已知数据，区间内暂无已知事件。</p>}
    </section>}
    {(showRepo || showExpiry || releases.size > 0) && <details className="ie-dates"><summary><CalendarOutlined/> 区间事件明细 <small>{events.length} 天</small></summary>
      <div className="ie-agenda">{events.length ? [...events].reverse().map(r=><button key={r.day}
        className={r.events.includes('ETF期权到期')?'etf':'index'} aria-pressed={selected.day===r.day}
        onClick={()=>locate(r.day)}><time>{r.day}</time>{showExpiry && r.events.length>0 && <span>{r.events.join(' / ')}</span>}{[...new Set((releases.get(r.day) ?? []).map(macroLabel))].map(label=><span key={label}>{label}</span>)}{repos.get(r.day)?.map(e=><span className={'ie-agenda-repo '+e.kind} key={e.kind+e.notice_id+e.term_days}>{tranche(e)}</span>)}</button>) : <p>区间内暂无所选事件</p>}</div>
    </details>}
  </div>;
}

function recentRange(end: string, months: number) {
  const first = new Date(end+'T00:00:00Z');
  const day = first.getUTCDate();
  first.setUTCDate(1);
  first.setUTCMonth(first.getUTCMonth()-months);
  const monthEnd = new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth()+1,0)).getUTCDate();
  first.setUTCDate(Math.min(day,monthEnd)+1);
  return {start:first.toISOString().slice(0,10), end};
}

export default function IndexEvents() {
  const [index,setIndex]=useState(indices[0].value);
  const today=chinaToday();
  const fortnight=followingFortnight(today);
  const horizon=fortnight[fortnight.length-1];
  const [range,setRange]=useState(() => ({...recentRange(today,12),end:horizon}));
  const [draft,setDraft]=useState(range);
  const [layers,setLayers]=useState(['均线','布林带','到期标记','买断式逆回购','利率']);
  const q=useObservation<{rows:Row[]; buyouts: Buyout[]; macro?:Macro[]; calendar_gaps:number}>('observation.events',{index,...range});
  return <section className="ie-page"><div className="ie-heading"><h2>指数事件图</h2>
    <div className="ie-controls">
      <form className="ie-controls" onSubmit={e=>{e.preventDefault();
        if (range.start===draft.start && range.end===draft.end) q.refresh();
        else setRange(draft);
      }}>
        <label>开始日期 <input type="date" required min="2000-01-01" max={draft.end || '2099-12-31'}
          value={draft.start} onChange={e=>setDraft({...draft,start:e.target.value})}/></label>
        <label>结束日期 <input type="date" required min={draft.start || '2000-01-01'} max="2099-12-31"
          value={draft.end} onChange={e=>setDraft({...draft,end:e.target.value})}/></label>
        <Button htmlType="submit" icon={<ReloadOutlined/>}>{draft.start===range.start && draft.end===range.end?'刷新':'应用日期'}</Button>
      </form></div></div>
    <nav className="ie-index-tabs" aria-label="指数">{indices.map(i=><button key={i.value} aria-pressed={index===i.value} onClick={()=>setIndex(i.value)}>{i.label}</button>)}</nav>
    <div className="ie-toolbar"><div className="ie-periods" aria-label="快捷日期区间">{[1,3,6,12].map(months=>{
      const next={...recentRange(range.end===horizon?today:range.end,months),end:range.end};
      return <button key={months} disabled={next.start<'2000-01-01'} aria-pressed={next.start===range.start}
        onClick={()=>{setRange(next);setDraft(next);}}>{months===12?'近1年':`近${months}个月`}</button>;
    })}</div>
    <div className="ie-layers"><Checkbox.Group options={[
      ...['利率','CPI','非农'].map(value=>({value,label:<span>{value}</span>})),
      {value:'均线', label:<span className="ie-key ma">20日均线</span>},
      {value:'布林带', label:<span className="ie-key band">布林带</span>},
      {value:'到期标记', label:<span className="ie-key expiry">到期标记</span>},
      {value:'买断式逆回购', label:<span className="ie-key buyout">买断式逆回购</span>},
    ]} value={layers} onChange={setLayers}/></div></div>
    {q.error ? <Alert type="error" title={q.error} action={<Button onClick={q.refresh}>重试</Button>}/> :
      q.data ? <>{q.data.calendar_gaps>0 && <Alert type="warning" title="交易日历有缺日，受影响的到期标记和均线留空"/>}
        <EventPlot key={q.identity} outlook={fortnight.filter(d=>d>=range.start && d<=range.end)} quotes={q.data.rows} buyouts={q.data.buyouts} macro={q.data.macro ?? []} layers={layers} start={range.start} end={range.end} indexName={indices.find(i=>i.value===index)!.label}/></> : <Spin/>}
    <details className="ie-notes"><summary>图层与日期口径</summary>
      <p>买断式逆回购取央行已归档招标公告。蓝色为拟操作，紫色为名义到期；同日同类金额合计，区间事件列出各笔期限。名义到期日按拟操作日加公告期限天数计算，节假日实际结算以银行间安排为准。</p>
      <p>布林带取20日均线加减两倍总体标准差。到期日期按合约规则和巨潮 A 股交易日历推算。股指期货、股指期权取第三个星期五，相关 ETF 期权取第四个星期三，休市顺延。临时调整以交易所公告为准。</p></details>
  </section>;
}
