import type { Mapping, PairSelection } from "./OverseasMapping";
import type { LiveContext } from "./overseas-live";

export const stageNames = {
  confirmed:"量价已确认", dual:"双重线索", event:"待看量价", quality:"业绩支撑",
  cash:"回款待核", risk:"海外转弱", missed:"响应不足", related:"关联待核",
  outside:"暂未入选", missing:"资料不足",
};
export const filters = ["研究重点","隔夜催化","尾盘走强","业绩支撑","风险复核","我的跟踪","全池"] as const;
export type Filter = typeof filters[number];
type Status = "priority" | "watch" | "outside" | "missing";
type Stage = keyof typeof stageNames;
export type Metric = number | null;
export interface Distribution {
  count:number; positive:number; median:Metric; worst:Metric; typical:Metric; typical_count:number;
}
interface Study {
  session:Distribution; five:Distribution; gap:Metric;
  recent:{us_day:string; day:string; change:number; gap:Metric; session:number; five:Metric}[];
}
export interface Link extends Omit<PairSelection,"code"> {
  kind:string; role:string; commercial:boolean; us_change:Metric; trigger:string;
  status:Status; stage:Stage; study:Study;
}
export interface Issuer {
  code:string; links:Link[]; note:string; financial:Status;
  accounts:{sales:Metric; profit:Metric; discount:Metric; cash:Metric};
  cn:{change?:Metric; volume?:Metric; next_volume?:Metric; ex_date?:boolean; valid?:boolean};
}
export const tailThreshold = 0.5;
export interface MinuteProfile {
  tail:number; drawdown:number; curve:number[];
}
export interface Board {
  rows:Issuer[]; stages:Stage[]; expected:string|null; us_day:string|null; target:string|null;
  state:"closed"|"pending"|"stale"|"overlap"|"carried"; benchmark:Metric; quotes:number; rising:number;
  limits:{us_gain:number; excess:number; volume:number; discount:number; cash:number};
  drivers:Record<string,{change:Metric; five:Metric; twenty:Metric; minute:MinuteProfile|null; closes:(string|null)[]}>;
  days:string[]; study_start:string|null;
}
export type DeskData = Mapping & {board:Board; live_context:LiveContext};
export interface Idea extends Issuer {
  link:Link;
  stock:Mapping["stocks"][string];
}
export type Sort = "stage"|"driver"|"change"|"discount"|"five";
export const pct=(n?:Metric,digits=2)=>n==null?"—":(n>0?"+":"")+n.toFixed(digits)+"%";
export const tone=(n?:Metric)=>n==null?"":n>0?"to-rise":n<0?"to-fall":"";
export const label=(r:Idea)=>r.link.stage==="related"?r.link.kind:stageNames[r.link.stage];
export const relative=(s:Distribution)=>s.median==null || s.typical==null ? null : s.median-s.typical;
export const isEvent=(l:Link)=>l.status==="priority" || l.status==="watch";
export const hasRisk=(l:Link)=>l.stage==="risk" || l.stage==="missed";
export const financeLabel={priority:"业绩支撑",watch:"回款待核",outside:"条件未齐",missing:"资料不足"};

export function ideaList(data:DeskData,filter:Filter,watch:string[],ticker="",query="") {
  const {board,stocks,names}=data;
  const term=query.toUpperCase().replaceAll(/\s/g,"");
  const rows:Idea[]=[];
  for(const row of board.rows) {
    const stock=stocks[row.code];
    const link=row.links.find(l=>{
      if(ticker && l.symbol!==ticker) return false;
      if(term && ![stock.name,row.code,l.symbol,names[l.symbol],l.path,l.role,l.kind]
        .some(field=>field?.toUpperCase().replaceAll(/\s/g,"").includes(term))) return false;
      switch(filter) {
        case "研究重点": return ["dual","event","confirmed","quality","cash","risk","missed"].includes(l.stage);
        case "隔夜催化": return isEvent(l);
        case "尾盘走强": return isEvent(l) && (board.drivers[l.symbol]?.minute?.tail ?? -Infinity)>=tailThreshold;
        case "业绩支撑": return row.financial==="priority" && l.commercial;
        case "风险复核": return hasRisk(l) || row.financial==="watch" && l.commercial;
        case "我的跟踪": return watch.includes(row.code);
        case "全池": return true;
      }
    });
    if(link) rows.push({...row,stock,link});
  }
  return rows;
}

export function ordered(ideas:Idea[],stages:Stage[],sort:Sort="stage",ascending=false):Idea[] {
  function value(r:Idea) {
    switch(sort) {
      case "stage": return -stages.indexOf(r.link.stage);
      case "change": return r.cn.change;
      case "driver": return r.link.us_change;
      case "discount": return r.accounts.discount;
      case "five": return r.link.study.five.median;
    }
  }
  return [...ideas].sort((a,b)=>{
    const first=value(a), second=value(b);
    if((first==null)!==(second==null)) return first==null?1:-1;
    if(first!=null && second!=null && first!==second) return ascending?first-second:second-first;
    return (b.accounts.discount??-Infinity)-(a.accounts.discount??-Infinity) || a.code.localeCompare(b.code);
  });
}

export function nextStep(r:Idea,b:Board) {
  const {link,cn}=r, {target,limits}=b;
  if(link.status==="missing" || b.state==="carried" || b.state==="overlap") return link.trigger;
  if(link.stage==="risk") return link.symbol+" 收盘涨跌幅 "+pct(link.us_change)+"，先复核客户需求和订单变化。";
  if(link.stage==="missed") {
    const gaps=[];
    if(cn.change!=null && cn.change<=0) gaps.push("收盘未涨");
    if(cn.change!=null && b.benchmark!=null && cn.change-b.benchmark<limits.excess-1e-10) gaps.push("超额不足 "+limits.excess+" 个百分点");
    if(cn.volume!=null && cn.volume<limits.volume) gaps.push("成交量低于 "+limits.volume+" 倍");
    return gaps.length?gaps.join("、")+"。等待新一轮催化。":link.trigger;
  }
  if(link.status==="watch") {
    const volume=cn.next_volume==null?"前 20 日中位的 "+limits.volume+" 倍":(cn.next_volume/10000).toFixed(1)+" 万股";
    const price=r.stock.price==null?"收涨":"收盘高于 "+Number(r.stock.price).toFixed(2)+" 元";
    return (target??"下一交易日")+" "+price+"，跑赢映射池中位至少 "+limits.excess+" 个百分点，成交量达到 "+volume+"。";
  }
  if(!link.commercial || link.status==="priority") return link.trigger;
  if(link.stage==="quality" && link.us_change!=null && link.us_change<limits.us_gain) {
    return "留意 "+link.symbol+" 收涨至少 "+limits.us_gain+"% 的交易日，继续核对业务贡献和回款。";
  }
  return r.note;
}
