"""Built-in definitions shared by stock selection and desktop request validation."""


def definition(key, name, category, unit, formula, period=5):
    return dict(key=key, name=name, category=category, unit=unit, formula=formula, period=period)


# These two definitions also identify the method used by saved forward_v1 observations.
VOLUME_WATCH_V1 = (
    definition('momentum', 'N 日价格动量', '趋势', '%', '(C / CREF(N) - 1) * 100', 20),
    definition('volume_ratio', '相对成交量', '量能', '倍', 'V / VMA(N)'),
)


FACTORS = (
    definition('amount', '成交额', '量能', '万元', 'A / 10000'),
    definition('return', '开盘至收盘收益率', '价格表现', '%', '(C - O) * 100 / O'),
    definition('volume', '成交量', '量能', '万股', 'V / 10000'),
    definition('range', '日内振幅（相对开盘）', '波动', '%', '(H - L) / O * 100'),
    definition('clv', '收盘位置值（CLV）', '价格表现', '', '(2 * C - H - L) / (H - L)'),
    VOLUME_WATCH_V1[0],
    definition('breakout', '距前 N 日高点', '趋势', '%', '(C / HMAX(N) - 1) * 100', 20),
    VOLUME_WATCH_V1[1],
    definition('amount_ratio', '相对成交额', '量能', '倍', 'A / AMA(N)', 20),
    definition('opening_gap', '隔夜跳空幅度', '价格表现', '%', '(O / CREF(N) - 1) * 100', 1),
    definition('vwap_deviation', '收盘相对成交均价', '价格表现', '%', '(C / (A / V) - 1) * 100'),
    definition('ma_deviation', '距前 N 日收盘均线', '趋势', '%', '(C / CMA(N) - 1) * 100', 20),
    definition('mean_range', '前 N 日平均日内振幅', '波动', '%', 'RANGEMA(N)', 20),
    definition('float_turnover', '普通流通换手率', '换手', '%', 'V / FLOAT_SHARES * 100'),
    definition('market_cap', 'A 股价格估算总市值', '规模', '亿元', 'C * TOTAL_SHARES / 100000000'),
    definition('financing_share', '前一日融资买入占比', '两融', '%', 'PREV_FIN_BUY / PREV_AMOUNT * 100'),
    definition('lending_share', '前一日融券卖出占比', '两融', '%', 'PREV_LEND_SELL / PREV_VOLUME * 100'),
)
