export type Spec = { key: string; name: string; unit: string; period: number; formula: string };
export type ReturnWindow = "intraday" | "open_to_open";
export const returnWindows = { open_to_open: "T+1 开盘 → T+2 开盘", intraday: "T+1 开盘 → 当日收盘" };
export const marketNames: Record<string, string> = { all: "沪深京", SH: "沪市", SZ: "深市", BJ: "京市" };
export type Definition = Spec & { category: string };
export type Factor = Definition & { parameterized: boolean; rolling: boolean; valid: number | null; category: string; column: string };
export type Rule = { key: string; mode?: "value" | "percentile"; low: number | null; high: number | null };
export type Environment = "all" | "broad" | "narrow";
export const environmentLabels = {all:"所有交易日", broad:"至少半数站上均线", narrow:"不足半数站上均线"};
export const environmentOptions = (Object.keys(environmentLabels) as Environment[]).map(value=>({value,label:environmentLabels[value]}));
export type Plan = { environment?: Environment; researchId?: string; market?: string; rules: Rule[]; match: "all" | "any"; sort: string; descending: boolean };
export type Preset = { name: string; plan: Plan };
export type ResearchGroup = { selected: number; observed: number; days: number; average: number | null };
export type Segment = { paired_days?: number; spread?: number | null; start: string | null; end: string | null; days: number; sample: number; valid: number; grouped_days: number; groups: ResearchGroup[] };
export type Periods = { train: Segment; holdout: Segment };
export type Report = Periods & { return_window?: ReturnWindow; gap_day?: string | null; regimes?: Record<"broad"|"narrow",Periods>; unknown_days?:number; method: number; factor: Spec; date_end: string; market: string; count: number; train: Segment; holdout: Segment };
export type Study = { hypothesis?: string; environment?:Environment; id: string; saved: string; report: Report; note: string; direction: "high" | "low" | "observe" };
export function studyPlan(s: Study): Plan {
  const high = s.direction === "high";
  return { ...emptyPlan(s.report.factor.key), market: s.report.market, environment:s.environment??"all", descending: high, researchId: s.id,
    rules: [{ key: s.report.factor.key, mode: "percentile", low: high ? 80 : null, high: high ? null : 20 }] };
}
export type VolumeConditions = {market: string; environment: Environment; momentum: number; volume: number};
export type VolumeWatch = VolumeConditions & {method: "forward_v1"; created: string};
export const watchDate = (created: string) => new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
}).format(new Date(created));
export type Library = { studies?: Study[]; observations?: VolumeWatch[]; factors: Spec[]; plans: Preset[] };
export const emptyPlan = (sort: string): Plan => ({ rules: [], match: "all", sort, descending: true });
export const commonScreenRules = {
  liquid: {key: "amount", low: 10000, high: null},
  rising: {key: "momentum", low: 0, high: null},
  volume: {key: "volume_ratio", low: 1.5, high: null},
  belowMean: {key: "ma_deviation", mode: "percentile", low: null, high: 20},
} satisfies Record<string, Rule>;
export const screenMethods: {name: string; description: string; plan: Plan}[] = [
  {
    name: "走强且放量", description: "收盘不低于 20 个交易日前，成交量至少为前 5 日均量的 1.5 倍。",
    plan: {...emptyPlan("volume_ratio"), rules: [commonScreenRules.rising, commonScreenRules.volume]},
  },
  {
    name: "放量强收盘", description: "成交额至少 1 亿元，放量至少 1.5 倍，收盘位于全天价格区间顶部 20%。",
    plan: {...emptyPlan("volume_ratio"), rules: [
      commonScreenRules.liquid, commonScreenRules.volume,
      {key: "clv", low: 0.6, high: null},
    ]},
  },
  {
    name: "均线偏低且成交活跃", description: "20 日均线乖离排在后 20%，当日成交额至少 1 亿元。",
    plan: {...emptyPlan("ma_deviation"), descending: false, rules: [commonScreenRules.belowMean, commonScreenRules.liquid]},
  },
  {
    name: "全部股票", description: "按成交额查看所选市场的归档股票，也可以从这里添加自己的条件。",
    plan: emptyPlan("amount"),
  },
];

export function screenFactorName(f: Spec) {
  return f.name.replace(/\bN\b/g, String(f.period));
}

export function ruleBounds(rule: Pick<Rule, "low" | "high" | "mode">, unit: string) {
  if (rule.mode === "percentile") {
    if (rule.high == null && rule.low != null && rule.low > 0 && rule.low < 100) return "排名前 " + number(100-rule.low, 6) + "%";
    if (rule.low == null && rule.high != null && rule.high > 0 && rule.high < 100) return "排名后 " + number(rule.high, 6) + "%";
  }
  const display = (v: number) => rule.mode === "percentile" ? "P" + v
    : unit === "万元" && Math.abs(v) >= 10000 ? number(v / 10000, 8) + " 亿元" : number(v, 6) + unit;
  if (rule.low != null && rule.high != null) return display(rule.low) + " 至 " + display(rule.high) + "（含）";
  if (rule.low != null) return "至少 " + display(rule.low);
  if (rule.high != null) return "至多 " + display(rule.high);
  return "尚无门槛";
}
export const number = (v: unknown, digits = 2) => v == null ? "—" : Number(v).toLocaleString("zh-CN", { maximumFractionDigits: digits });
export function catalogEntries(measured: Factor[], saved: Spec[]) {
  const keys = new Set(measured.map(f=>f.key));
  return [...measured,...saved.filter(f=>!keys.has(f.key)).map(f=>({...f,category:"自定义"}))];
}
export const label = (f: Spec) => f.unit ? f.name + "（" + f.unit + "）" : f.name;
export const libraryKey = "empire.selection.library.v1";
export function readLibrary(): Library {
  const raw = localStorage.getItem(libraryKey);
  if (!raw) return { factors: [], plans: [] };
  const value = JSON.parse(raw);
  if (!Array.isArray(value.factors) || !Array.isArray(value.plans)) throw Error("本机选股设置格式异常");
  if (value.observations !== undefined && (!Array.isArray(value.observations) || value.observations.some((w: VolumeWatch) =>
    !w || w.method !== "forward_v1" || typeof w.created !== "string" || !Number.isFinite(Date.parse(w.created))
    || !Object.hasOwn(marketNames, w.market) || !Object.hasOwn(environmentLabels, w.environment)
    || !Number.isFinite(w.momentum) || !Number.isFinite(w.volume)))) throw Error("本机观察记录格式异常");
  return value;
}
export function invalid(plan: Plan) {
  if (plan.rules.some(r => r.low == null && r.high == null)) return "每条条件至少填写一个边界";
  if (plan.rules.some(r => r.low != null && r.high != null && r.low > r.high)) return "条件的下限高于上限";
  if (plan.rules.some(r => r.mode === "percentile" && [r.low,r.high].some(v => v != null && (v < 0 || v > 100)))) return "分位数须在 0～100 之间";
  return "";
}
