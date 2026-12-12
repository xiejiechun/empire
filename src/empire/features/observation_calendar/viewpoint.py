"""Fixed CLSA observation periods and A-share returns from archived daily closes."""
from datetime import date, datetime, timedelta

from sqlalchemy import bindparam, text

from empire.core.time import CHINA
from empire.features.calendar.api import read_trade_day_cutoff
from empire.features.yuanhang_indices.quality import price_relation_valid

PERIODS = (
    ('2026-02-04', '下跌开局'), ('2026-03-05', '小幅上扬'), ('2026-04-05', '显著攀升'),
    ('2026-05-05', '继续上涨'), ('2026-06-05', '全年最强上涨'), ('2026-07-07', '回吐前期大半涨幅'),
    ('2026-08-07', '再度上行'), ('2026-09-07', '小幅上扬'), ('2026-10-08', '横盘震荡'),
    ('2026-11-07', '稳健攀升'), ('2026-12-07', '显著回落'), ('2027-01-05', '再度反弹'),
)
END = date(2027, 2, 3)
INDICES = (
    ('1B0300', '沪深300', ''), ('399006', '创业板指', ''), ('1A0001', '上证指数', ''),
    ('399389', '国证通信', '通信 · 原文偏强'), ('399933', '中证医药', '医药 · 原文偏强'),
    ('399393', '国证地产', '房地产 · 原文偏弱'), ('399440', '国证钢铁', '建筑钢材 · 以钢铁行业近似'),
    ('1B0693', '科创机械', '机械制造 · 仅覆盖科创机械'),
)


def window_stats(days, quotes):
    missing = [str(day) for day in days if day not in quotes]
    if missing:
        return {'missing': missing}
    closes = [quotes[day] for day in days]
    peak, drawdown = closes[0], 0.0
    for close in closes:
        peak = max(peak, close)
        drawdown = min(drawdown, close / peak - 1)
    return {'returnPct': (closes[-1] / closes[0] - 1) * 100, 'drawdown': drawdown * 100,
            'closes': closes}


def hong_kong_archive(conn, today):
    # World-index coverage follows the source's sessions, including HK-only trading days.
    upper = min(today, END)
    sql = text("SELECT trade_date,open,high,low,close FROM world_index_daily_price "
               "WHERE unified_code='UFIIHSZS' AND trade_date BETWEEN '2026-01-01' AND :end "
               "ORDER BY trade_date")
    quotes = {}
    trading = []
    for day, op, high, low, close in conn.execute(sql, {'end': upper}):
        trading.append(day)
        if close and close > 0 and price_relation_valid((op, high, low, close)):
            quotes[day] = float(close)
    proofs = dict(conn.execute(text(
        "SELECT quote_year,verified_through FROM world_index_price_year WHERE unified_code='UFIIHSZS' "
        "AND quote_year BETWEEN 2026 AND :year ORDER BY quote_year"), {'year': upper.year}).all())
    through = None
    for year in range(2026, upper.year + 1):
        verified = proofs.get(year)
        if verified is None:
            break
        through = min(verified, upper)
        if through < date(year, 12, 31):
            break
    return [day for day in trading if through and day <= through], quotes, through


def hong_kong_window(first, end, days, quotes, through, today):
    if today < first:
        return {}
    if through is None or through < first:
        return {'problem': '等待恒指日 K 归档核验'}
    group = [day for day in days if first <= day <= end]
    prior = [day for day in days if day < first]
    if not group or not prior:
        return {'problem': '缺少窗口基准或期内恒指收盘'}
    dates = [prior[-1], *group]
    return {**window_stats(dates, quotes), 'dates': list(map(str, dates)),
            'partial': through < min(today, end)}


def industry_window(dates, quotes, running):
    codes = ['1B0300', *(code for code, _, mapping in INDICES if mapping)]
    latest = {code: next((day for day in reversed(dates[1:]) if day in quotes[code]), None)
              for code in codes}
    common = next((day for day in reversed(dates[1:]) if all(day in quotes[c] for c in codes)), None)
    end = common if running else dates[-1] if dates else None
    aligned = [day for day in dates if end and day <= end]
    baseline = window_stats(aligned, quotes['1B0300']) if aligned else {}
    stats = {code: {**window_stats(aligned, quotes[code]), 'dates': list(map(str, aligned))}
             for code in codes[1:]} if aligned else {}
    return stats, {'end': str(end) if end else None, 'baseline': baseline.get('returnPct'),
                   'latest': {code: str(day) if day else None for code, day in latest.items()}}


def read_view(engine, now):
    with engine.begin() as conn:
        cutoff, reason = read_trade_day_cutoff(conn, now)
        if cutoff is None:
            raise ValueError(reason)
        through = min(cutoff.date(), END)
        hk_days, hk_quotes, hk_through = hong_kong_archive(conn, now.date())
        begin = date.fromisoformat(PERIODS[0][0])
        base = conn.execute(text('SELECT MAX(trade_date) FROM trade_calendar WHERE is_trade=1 '
                                 'AND trade_date < :begin'), {'begin': begin}).scalar_one()
        if not base:
            raise ValueError('缺少首段基准交易日')
        calendar = dict(conn.execute(text('SELECT trade_date,is_trade FROM trade_calendar WHERE '
                                          'trade_date BETWEEN :a AND :b ORDER BY trade_date'),
                                     dict(a=base, b=through)).all())
        if len(calendar) != max(0, (through-base).days+1):
            raise ValueError('观察期交易日历缺日，无法确认窗口边界')
        days = [day for day, active in calendar.items() if active]
        quotes = {code: {} for code, _, _ in INDICES}
        sql = text('SELECT index_code,trade_date,open,high,low,close FROM yuanhang_index_daily_price '
                   'WHERE index_code IN :codes AND trade_date BETWEEN :a AND :b').bindparams(
                       bindparam('codes', expanding=True))
        for code, day, op, high, low, close in conn.execute(sql, dict(codes=tuple(quotes), a=base, b=through)):
            if close and close > 0 and price_relation_valid((op, high, low, close)):
                quotes[code][day] = float(close)
    periods = []
    for i, (start, claim) in enumerate(PERIODS):
        first = date.fromisoformat(start)
        end = date.fromisoformat(PERIODS[i+1][0])-timedelta(days=1) if i+1 < len(PERIODS) else END
        group = [day for day in days if first <= day <= end]
        status = '未开始' if through < first else '已结束' if through >= end else '进行中'
        dates = [max(day for day in days if day < first), *group] if group else []
        results = {code: window_stats(dates, quotes[code]) for code, _, mapping in INDICES if not mapping} if dates else {}
        sectors, industry = industry_window(dates, quotes, status == '进行中')
        results.update(sectors)
        results['HSZS'] = hong_kong_window(first, end, hk_days, hk_quotes, hk_through, now.date())
        periods.append(dict(start=start, end=str(end), claim=claim, status=status, dates=list(map(str, dates)),
                            results=results, industry=industry))
    return dict(through=str(through), hkLatest=str(hk_days[-1]) if hk_days else None,
                indices=[dict(code=c, name=n, mapping=m) for c,n,m in (('HSZS', '恒生指数', ''), *INDICES)],
                periods=periods)


async def read_viewpoint(registry):
    store = registry.get('mysql.store')
    return await store.read(read_view, store.read_engine, datetime.now(CHINA))
