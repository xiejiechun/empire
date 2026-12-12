import type { Mapping, PairSelection } from "./OverseasMapping";

type Price = string | number | null;
export interface Snapshot {
  symbol: string; name: string; unified_code: string; latest: Price; reference_price: Price;
  high: Price; low: Price; volume: Price; observed_at: string;
}
export interface LiveContext {
  archive_day: string | null;
  closes: Record<string, Price>;
  calendar: Record<string, number>;
}
export const LIVE_REFRESH_MS = 20000;
const DAY_MS = 86400000;
const nyClock = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "America/New_York", year: "numeric", month: "2-digit",
  day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function session(ms: number) {
  const p = Object.fromEntries(nyClock.formatToParts(ms).map(({type,value}) => [type,value]));
  const date = p.year+"-"+p.month+"-"+p.day;
  const minute = Number(p.hour)*60+Number(p.minute);
  const weekday = new Date(date).getUTCDay();
  return {date, regular: weekday>=1 && weekday<=5 && minute>=570 && minute<960};
}

export function marketRevision(now: number) {
  const market = session(now);
  return market.regular ? Date.parse(market.date) : 0;
}

export function quoteChange(row: Snapshot) {
  const current = Number(row.latest), reference = Number(row.reference_price);
  if (!(current>0 && reference>0 && Number.isFinite(current) && Number.isFinite(reference))) return null;
  return 100*(current-reference)/reference;
}

function nextTradeDay(date: string, calendar: LiveContext["calendar"]) {
  for (let instant=Date.parse(date)+DAY_MS; ; instant+=DAY_MS) {
    const day = new Date(instant).toISOString().slice(0,10);
    if (calendar[day]===1) return day;
    if (calendar[day]!==0) return null;
  }
}

interface SignalSet {
  stamp: string | undefined; sessionDay: string; state: "empty"|"stale"|"outside"|"unchecked"|"active";
  signals: {row:Snapshot; change:number}[]; checked:number; target:string|null;
}

export function liveSignals(rows: Snapshot[], context: LiveContext, threshold: number, now: number): SignalSet {
  const stamp = rows[0]?.observed_at;
  const result: SignalSet = {stamp, sessionDay:"", state:"empty", signals:[], checked:0, target:null};
  if (!stamp) return result;
  const sample = Date.parse(stamp), age = now-sample;
  if (!Number.isFinite(age) || age<0 || age>180000 || rows.some(r=>r.observed_at!==stamp)) {
    return {...result, state:"stale"};
  }
  const market = session(now), captured = session(sample);
  result.sessionDay = market.date;
  if (!market.regular || !captured.regular || captured.date!==market.date) {
    return {...result, state:"outside"};
  }
  const prior = (Date.parse(market.date)-Date.parse(context.archive_day??""))/DAY_MS;
  if (!(prior>=1 && prior<=7)) return {...result, state:"unchecked"};
  result.target = nextTradeDay(market.date,context.calendar);
  for (const row of rows) {
    const close = Number(context.closes[row.symbol]);
    const change = quoteChange(row);
    // Quotes without a verified previous close can be carryovers from another session.
    if (change===null || !Number.isFinite(close) || close<=0 ||
        Math.abs(Number(row.reference_price)-close)>0.010001 || !(Number(row.volume)>0)) continue;
    result.checked++;
    if (Math.abs(change)>=threshold) result.signals.push({row,change});
  }
  result.signals.sort((a,b)=>Math.abs(b.change)-Math.abs(a.change) || a.row.symbol.localeCompare(b.row.symbol));
  return {...result, state:result.checked?"active":"unchecked"};
}

export function liveLinks(symbol: string, mapping: Mapping) {
  const picked = new Map<string, PairSelection & {name: string; kind: string; role: string; commercial: boolean}>();
  for (const path of mapping.paths) {
    for (const [code,evidence] of Object.entries(path.members[symbol]??{})) {
      const stock = mapping.stocks[code], best = evidence.find(e=>e.commercial) ?? evidence[0];
      if (!stock || !best || (picked.has(code) && (picked.get(code)?.commercial || !best.commercial))) continue;
      picked.set(code,{path:path.name,symbol,code,name:stock.name,kind:best.kind,role:best.role,commercial:best.commercial});
    }
  }
  return [...picked.values()].sort((a,b)=>Number(b.commercial)-Number(a.commercial));
}
