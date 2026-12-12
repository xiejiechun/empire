import type { Definition } from "./selectionModel";

type Guide = { question: string; meaning: string };
export function factorGuide(f: Definition): Guide {
  const n = f.period;
  switch (f.key) {
    case "volume_ratio": return { question: "哪些股票比平时放量？", meaning: `量比用当天成交量除以此前 ${n} 个交易日的均量。例如 2 倍表示当天成交量是平时的两倍。` };
    case "amount_ratio": return { question: "哪些股票的交易金额明显放大？", meaning: `用当天成交额与此前 ${n} 个交易日的均额比较。大于 1 倍表示比近期更活跃。` };
    case "momentum": return { question: "哪些股票近期涨得多？", meaning: `比较收盘价与 ${n} 个交易日前的收盘价。正数表示上涨，负数表示下跌。` };
    case "breakout": return { question: "哪些股票接近或突破前期高点？", meaning: `比较收盘价与此前 ${n} 个交易日的最高价。0% 表示持平，正数表示已经超过。` };
    case "range": return { question: "哪些股票盘中波动大？", meaning: "用当天最高价与最低价的差额除以开盘价。数值越大，当天价格上下波动的幅度越大。" };
    case "return": return { question: "哪些股票从开盘到收盘走强？", meaning: "从当天开盘价算到收盘价。正数表示收盘高于开盘，负数表示收盘低于开盘。" };
    case "clv": return { question: "哪些股票收在当天高位？", meaning: "看收盘价落在当天价格区间的哪里。越接近 1 越靠近最高价，越接近 −1 越靠近最低价。" };
    case "amount": return { question: "哪些股票成交的钱最多？", meaning: "按当天成交金额比较股票。数值越大，当天买卖成交的总金额越多。" };
    case "volume": return { question: "哪些股票成交股数最多？", meaning: "按当天成交股数比较股票。1 万股等于 10,000 股。" };
    case "opening_gap": return { question: "哪些股票今天跳空高开或低开？", meaning: "比较开盘价与上一交易日的不复权收盘价。正数表示高开，除权除息也会造成跳空。" };
    case "vwap_deviation": return { question: "哪些股票收盘高于全天成交均价？", meaning: "把全天成交额除以成交股数，得到每股平均成交价。正值表示收盘价高于这个均价。" };
    case "ma_deviation": return { question: "哪些股票的收盘价偏离近期均线？", meaning: `均线乖离衡量当天收盘相对前 ${n} 个交易日平均收盘价的偏离。正值表示高于均线，负值表示低于均线。除权除息也会影响读数。` };
    case "mean_range": return { question: "哪些股票近一个月盘中起伏更大？", meaning: `观察此前 ${n} 个交易日的平均日内振幅。数值越大，近期每天的高低价差相对开盘价越大。` };
    case "float_turnover": return { question: "哪些股票的流通股换手更活跃？", meaning: "把当天成交股数与当天已生效的普通流通股本比较。换手率 5% 表示成交量相当于流通股本的 5%。" };
    case "market_cap": return { question: "按 A 股收盘价估算，哪些公司市值较大？", meaning: "用当天收盘价乘以当时生效的总股本，以亿元计。对于还有其他类别股份的公司，这个估值对所有股份使用同一 A 股价格。" };
    case "financing_share": return { question: "哪些股票上一交易日融资买入较活跃？", meaning: "用前一交易日的融资买入额除以同日成交额。数值越大，融资买入占成交金额的比重越高。" };
    case "lending_share": return { question: "哪些股票上一交易日融券卖出较活跃？", meaning: "用前一交易日的融券卖出量除以同日成交股数。只比较有两融记录和有效成交量的股票。" };
    default: return { question: f.name, meaning: "按这个因子的数值查看股票排名，也可以选一只股票观察历史变化。" };
  }
}
