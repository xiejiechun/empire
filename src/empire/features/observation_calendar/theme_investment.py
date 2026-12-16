"""Match the research universe to the benchmark and publicly dated earnings."""
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median

from sqlalchemy import bindparam, text

from empire.core.time import CHINA


def investment_evidence(conn, rows, day, days):
    now = datetime.now(CHINA)
    today = now.date()
    cutoff = today if now.hour >= 15 else today - timedelta(days=1)
    # A missing recent calendar must not certify an old close as current.
    expected = conn.scalar(text("""
        SELECT MAX(trade_date) FROM trade_calendar WHERE is_trade=1 AND trade_date<=:cutoff
        AND EXISTS (SELECT 1 FROM trade_calendar WHERE trade_date=:cutoff)
    """), {'cutoff': cutoff})
    evidence = dict(benchmark=[], expected_day=expected)
    if not day or not days or not rows:
        return evidence
    prices = dict(conn.execute(text("""
        SELECT trade_date,close FROM yuanhang_index_daily_price
        WHERE index_code='1B0300' AND trade_date BETWEEN :first AND :last
    """), dict(first=days[0], last=day)).all())
    evidence['benchmark'] = [prices.get(session) for session in days]
    fill_financials(conn, rows, day)
    updates = issuer_updates(conn, [r['name'] for r in rows if r.get('name')], date.fromisoformat(str(day)))
    for row in rows:
        row['operating_update'] = updates.get((row.get('name'), 'operations'))
        row['capital_update'] = updates.get((row.get('name'), 'capital'))
    return evidence


def fill_financials(conn, rows, day):
    asof = date.fromisoformat(str(day))
    start = asof.replace(year=asof.year-3, day=min(asof.day, monthrange(asof.year-3, asof.month)[1]))
    codes = [row['unified_code'] for row in rows]
    earnings = text("""
        SELECT unified_code,report_date,announcement_date,net_profit,previous_profit,eps,
               revenue,previous_revenue,operating_cashflow
        FROM earnings_report WHERE unified_code IN :codes
        AND report_date BETWEEN :first AND :last AND announcement_date BETWEEN report_date AND :last
        ORDER BY announcement_date,report_date,record_key
    """).bindparams(bindparam('codes', expanding=True))
    reports = defaultdict(list)
    for report in conn.execute(earnings, dict(codes=codes, first=date(start.year-2, 1, 1), last=day)).mappings():
        reports[report['unified_code']].append(dict(report))
    quotes = defaultdict(list)
    query = text("""
        SELECT unified_code,trade_date,close FROM yuanhang_daily_price
        WHERE unified_code IN :codes AND trade_date>:start AND trade_date<=:last ORDER BY unified_code,trade_date
    """).bindparams(bindparam('codes', expanding=True))
    for code, session, price in conn.execute(query, dict(codes=codes, start=start, last=day)):
        quotes[code].append((str(session), price))
    for row in rows:
        code = row['unified_code']
        recent = (r for r in reports[code] if str(r['report_date']) >= (asof-timedelta(days=180)).isoformat())
        row['earnings'] = max(recent, key=lambda r: (r['report_date'], r['announcement_date']), default=None)
        row['valuation'] = valuation(quotes[code], reports[code], asof)


def valuation(quotes, reports, asof):
    # Same-day disclosure times are unknown. Apply a report from the next session.
    known = {}
    index = 0
    historical = []
    current = trailing = None
    for day, close in quotes:
        while index < len(reports) and str(reports[index]['announcement_date']) < day:
            report = reports[index]
            known[str(report['report_date'])] = report['eps']
            index += 1
        if not known or not close or close <= 0:
            continue
        latest = max(known)
        eps = known[latest]
        if eps is None or (date.fromisoformat(day)-date.fromisoformat(latest)).days > 180:
            continue
        year, period = int(latest[:4]), latest[5:]
        if period != '12-31':
            annual, prior = known.get(f'{year-1}-12-31'), known.get(f'{year-1}-{period}')
            if period not in ('03-31', '06-30', '09-30') or annual is None or prior is None:
                continue
            eps += annual - prior
        if eps <= 0:
            continue
        ratio = float(close / eps)
        if day == asof.isoformat():
            current, trailing = ratio, float(eps)
        else:
            historical.append(ratio)
    return dict(current=current, eps=trailing, median=median(historical) if len(historical)>=252 else None,
                samples=len(historical))


def issuer_updates(conn, names, asof):
    if not names:
        return {}
    # Rank only matching headlines. A buyback should not displace production data.
    query = text("""
        WITH headlines AS (
            SELECT news_id, SUBSTRING_INDEX(title,'：',1) AS issuer,
                   published_at, CASE WHEN title REGEXP '回购|注销股份|减持|增持|定增'
                                     THEN 'capital' ELSE 'operations' END AS kind
            FROM finance_news WHERE source='sina' AND published_at>=:since AND published_at<:until
              AND SUBSTRING_INDEX(title,'：',1) IN :names
              AND title REGEXP '发电量|上网电量|上网电价|产销|产量|销量|销售均价|毛利率|产能利用率|回购|注销股份|减持|增持|定增'
        ), matches AS (
            SELECT news_id,issuer,kind,ROW_NUMBER() OVER (
                PARTITION BY issuer,kind ORDER BY published_at DESC,news_id DESC) AS position_in_issuer
            FROM headlines
        )
        SELECT m.issuer,m.kind,n.title,n.published_at,SUBSTR(n.content,1,600) AS excerpt
        FROM matches m JOIN finance_news n ON n.source='sina' AND n.news_id=m.news_id
        WHERE m.position_in_issuer=1
    """).bindparams(bindparam('names', expanding=True))
    records = conn.execute(query, dict(names=names, since=asof-timedelta(days=119),
                                       until=asof+timedelta(days=1))).mappings()
    return {(r['issuer'], r['kind']): dict(r) for r in records}
