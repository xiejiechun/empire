import type { Spec } from "./selectionModel";

type Lesson = { method: string; example: string; reading: string };

// Match the saved expression as well as the live one. A factor may keep its name across revisions.
function lesson(formula: string, n: number): Lesson | undefined {
  switch (formula.replace(/\s+/g, "")) {
    case "V/VMA(N)": return {
      method: `取此前 ${n} 个交易日的日均成交量，再用当天成交量除以这个均量。`,
      example: "假设此前日均成交 100 万股，当天成交 150 万股。150 ÷ 100 = 1.5 倍。",
      reading: "1 倍表示与近期均量持平。1.5 倍表示成交股数多了 50%；低于 1 倍表示缩量。",
    };
    case "A/AMA(N)": return {
      method: `先求此前 ${n} 个交易日的日均成交额，再用当天成交额除以它。`,
      example: "假设此前日均成交 2 亿元，当天成交 3 亿元。3 ÷ 2 = 1.5 倍。",
      reading: "1 倍表示成交金额与近期均额相同。1.5 倍表示当天成交的钱多了 50%。",
    };
    case "(C/CREF(N)-1)*100": return {
      method: `用当天收盘价除以 ${n} 个交易日前的收盘价，减去 1，再乘以 100 得到涨跌百分比。`,
      example: `假设 ${n} 个交易日前收盘价是 10 元，当天收于 11 元。（11 ÷ 10 − 1）× 100 = 10%。`,
      reading: "正值表示这段时间价格上涨，负值表示下跌。两端使用不复权价格，除权除息也会影响读数。",
    };
    case "(C/HMAX(N)-1)*100": return {
      method: `找出此前 ${n} 个交易日中最高的盘中价，再计算当天收盘价相对这个高点的涨跌幅。`,
      example: "假设前期高点是 20 元，当天收于 19 元。（19 ÷ 20 − 1）× 100 = −5%。",
      reading: "−5% 表示收盘比前期高点低 5%。0% 表示持平，正值表示收盘已超过前期高点。",
    };
    case "(C-O)*100/O": return {
      method: "用收盘价减开盘价，再按开盘价折算成百分比。",
      example: "假设开盘 10 元，收盘 10.5 元。（10.5 − 10）÷ 10 × 100 = 5%。",
      reading: "5% 表示从开盘到收盘上涨了 5%。这个区间从当天开盘开始，隔夜跳空另算。",
    };
    case "(H-L)/O*100": return {
      method: "先用最高价减最低价，得到日内价差，再除以当天开盘价并乘以 100。",
      example: "假设开盘 10 元，最高 10.8 元，最低 9.8 元。（10.8 − 9.8）÷ 10 × 100 = 10%。",
      reading: "10% 表示当天高低价差相当于开盘价的十分之一。上涨和下跌都可能伴随大幅波动。",
    };
    case "(2*C-H-L)/(H-L)": return {
      method: "把当天最低价记为 −1、最高价记为 1，按收盘价在两者之间的位置换算分数。",
      example: "假设最低 10 元、最高 14 元，收于 13 元。（2 × 13 − 14 − 10）÷（14 − 10）= 0.5。",
      reading: "0 表示收在区间中点。越接近 1，收盘越靠近最高价。最高价等于最低价时没有可比较的区间。",
    };
    case "A/10000": return {
      method: "取当天全部成交金额，以元计，再除以 10,000 换算成万元。",
      example: "假设成交额为 2,500,000 元。2,500,000 ÷ 10,000 = 250 万元。",
      reading: "250 表示当天累计成交 250 万元。这个数衡量成交规模，买卖双方共同形成成交。",
    };
    case "V/10000": return {
      method: "取当天全部成交股数，再除以 10,000 换算成万股。",
      example: "假设成交 850,000 股。850,000 ÷ 10,000 = 85 万股。",
      reading: "85 表示当天累计成交 85 万股。比较不同股票时，股数还会受到流通股本大小的影响。",
    };
    case "(O/CREF(N)-1)*100": return {
      method: `用开盘价除以 ${n} 个交易日前的收盘价，减 1 后换算成百分比。`,
      example: "参考收盘价为 10 元、当天开盘 10.3 元，跳空幅度为 +3%。",
      reading: "正值表示高开，负值表示低开。不复权价格会受到除权除息影响。",
    };
    case "(C/(A/V)-1)*100": return {
      method: "成交额（元）除以成交量（股）得到当日成交均价，再计算收盘价相对均价的偏离百分比。",
      example: "成交额 1,000 万元、成交量 100 万股，均价为 10 元。收盘 10.2 元，偏离为 +2%。",
      reading: "正值表示尾盘收在全天成交均价上方。全天成交量或成交额为零时留空。",
    };
    case "(C/CMA(N)-1)*100": return {
      method: `将此前 ${n} 个交易日的收盘价等权平均，再计算当天收盘相对该均价的偏离百分比。`,
      example: "若此前均价为 20 元，今天收盘 19 元，均线乖离为 −5%。",
      reading: "负值表示收盘低于此前均线。跨日比较使用不复权价格。",
    };
    case "RANGEMA(N)": return {
      method: `逐日用最高价减最低价，除以同日开盘价并换算为百分比，再取此前 ${n} 个交易日的算术平均。`,
      example: "若窗口内一半交易日的振幅为 2%，另一半为 4%，平均日内振幅为 3%。",
      reading: "读数表示近期盘中波动的幅度。开盘价须为正数，最高价须不低于最低价。",
    };
    case "V/FLOAT_SHARES*100": return {
      method: "取信号日已生效的最近一次普通流通股本。用当天成交股数除以它，再换算为百分比。",
      example: "成交 500 万股、普通流通股本 1 亿股，换手率为 5%。",
      reading: "同一批股份可多次成交。最新生效记录缺少股数时留空。",
    };
    case "C*TOTAL_SHARES/100000000": return {
      method: "用 A 股收盘价乘以截至当天生效的最近一次总股本，再将元换算成亿元。",
      example: "收盘 12 元，总股本 5 亿股，估算总市值为 60 亿元。",
      reading: "读数衡量规模。公司同时有其他类别股份时，这些股份也统一按 A 股收盘价估算。",
    };
    case "PREV_FIN_BUY/PREV_AMOUNT*100": return {
      method: "取前一交易日通达信的融资买入额与成交额，两者均以万元计，相除后换算为百分比。",
      example: "融资买入 800 万元，当日成交 1 亿元，占比为 8%。",
      reading: "读数衡量融资买入参与度。前一交易日没有两融记录时留空，来源没有精确发布时间。",
    };
    case "PREV_LEND_SELL/PREV_VOLUME*100": return {
      method: "取前一交易日通达信的融券卖出量与成交量，两者均以万股计，相除后换算为百分比。",
      example: "融券卖出 2 万股，当日成交 1,000 万股，占比为 0.2%。",
      reading: "有成交且融券卖出为零时显示 0%。前一交易日没有记录时留空，来源没有精确发布时间。",
    };
  }
}

function describeInputs(formula: string, n: number) {
  const names: Record<string,string> = {
    O: "开盘价", H: "最高价", L: "最低价", C: "收盘价", V: "成交股数", A: "成交额（元）", N: String(n),
    VMA: `前 ${n} 日均量`, AMA: `前 ${n} 日均额`, HMAX: `前 ${n} 日最高价`, CREF: `${n} 个交易日前的收盘价`,
    CMA: `前 ${n} 日平均收盘价`, RANGEMA: `前 ${n} 日平均日内振幅（%）`,
    FLOAT_SHARES: "生效的普通流通股本（股）", TOTAL_SHARES: "生效的总股本（股）",
    PREV_FIN_BUY: "上一交易日融资买入额", PREV_AMOUNT: "上一交易日成交额",
    PREV_LEND_SELL: "上一交易日融券卖出量", PREV_VOLUME: "上一交易日成交量",
  };
  return formula.replace(/\b([A-Z_]+)\s*\(\s*N\s*\)|\b([A-Z_]+)\b/g,
    (token, fn: string | undefined, field: string) => names[fn ?? field] ?? token).replaceAll("*", " × ").replaceAll("/", " ÷ ");
}

export default function FactorExplanation({ factor, saved = false }: { factor: Spec; saved?: boolean }) {
  const { formula, period, unit } = factor;
  const guide = lesson(formula, period);
  const rolling = /\b(VMA|AMA|HMAX|CMA|RANGEMA)\s*\(/.test(formula);
  return <details className="fg-algorithm"><summary>{saved ? "查看记录当时的算法" : "查看算法（只读）"}</summary>
    <div className="fg-lesson"><div><h4>怎么算</h4><p>{guide?.method ?? describeInputs(formula, period)}</p>
      {guide && <><h4>怎么读</h4><p>{guide.reading}</p></>}</div>
      {guide && <aside><h4>举个例子</h4><p>{guide.example}</p></aside>}
      <footer><strong>计算公式</strong> <code>{formula}</code>
        {guide && <span className="fg-expression">{describeInputs(formula, period)}</span>}
        <small>{/\bN\b/.test(formula) && `N = ${period} 个交易日 · `}单位：{unit || "无量纲"}</small>
        <p>{rolling && `回看窗口取当天之前的 ${period} 个交易日，窗口内所需数据必须齐全。`}
          所需行情缺失{formula.includes("/") && "或分母为零"}时显示“—”。</p></footer></div>
  </details>;
}
