"""Point-in-time screening; forward observations are attached after selection."""
import hashlib
import json
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date as Date
from decimal import Decimal
from statistics import mean

from sqlalchemy import text

from empire.contracts.stock_factors import FACTORS

from .breadth import breadth_series
from .factor_formula import aggregate, compile_formula, margin_join, valid_price, window_input
from .forward_prices import observation_window


def sessions(conn, day, count, *, forward=False):
    if not day or not count:
        return []
    op, order = ('>', 'ASC') if forward else ('<', 'DESC')
    records = conn.execute(text(f'SELECT trade_date, is_trade FROM trade_calendar WHERE trade_date {op} :d '
                                f'ORDER BY trade_date {order} LIMIT :n'), {'d': day, 'n': 4 * count + 32})
    previous = Date.fromisoformat(str(day))
    found = []
    for raw, trading in records:
        current = Date.fromisoformat(str(raw))
        if abs((current - previous).days) != 1:
            break
        if trading:
            found.append(raw)
            if len(found) == count:
                break
        previous = current
    return found


def historical_join(windows, dates, params, *, previous_margin=False):
    margin = ''
    if previous_margin:
        params['margin_day'] = dates[0] if dates else None
        margin = margin_join('q.unified_code', ':margin_day')
    if not windows:
        return margin
    columns = []
    for field, n in sorted(windows):
        expr = 'NULL'
        if len(dates) >= n:
            params[f'from_{n}'] = dates[n - 1]
            valid = f'CASE WHEN p.trade_date >= :from_{n} THEN {window_input(field)} END'
            if field == 'close':
                expr = f'MAX(CASE WHEN p.trade_date = :from_{n} THEN {window_input(field)} END)'
            else:
                expr = f'CASE WHEN COUNT({valid}) = {n} THEN {aggregate(field, valid)} END'
        columns.append(f'{expr} AS {field}_{n}')
    params['oldest'] = dates[-1] if dates else params['day']
    return (' LEFT JOIN (SELECT p.unified_code, ' + ', '.join(columns) +
            ' FROM yuanhang_daily_price p JOIN trade_calendar t ON t.trade_date=p.trade_date AND t.is_trade=1'
            ' WHERE p.trade_date >= :oldest AND p.trade_date < :day GROUP BY p.unified_code) hist'
            ' ON hist.unified_code=q.unified_code' + margin)


def forward_summary(conn, day, cohort, universe, window):
    steps, expression, exit_join = observation_window(window)
    dates = sessions(conn, day, steps, forward=True)
    out = dict(date=dates[0] if dates else None, valid=0, baseline_valid=0, average=None, baseline=None, positive=None)
    if steps == 2:
        out['exit_day'] = dates[-1] if len(dates) == steps else None
    if len(dates) < steps:
        return out
    query = text(f'SELECT f.unified_code, {expression} FROM yuanhang_daily_price f' + exit_join +
                 ' WHERE f.trade_date=:entry')
    observations = {code: float(value) for code, value in conn.execute(query, dict(entry=dates[0], exit_day=dates[-1]))
                    if code in universe and value is not None}
    selected = [observations[code] for code in cohort if code in observations]
    out.update(valid=len(selected), baseline_valid=len(observations),
               average=mean(selected) if selected else None, baseline=mean(observations.values()) if observations else None,
               positive=100 * sum(value > 0 for value in selected) / len(selected) if selected else None)
    return out


def quantile(ordered, percent):
    if not ordered or percent is None:
        return None
    position = Decimal(str(percent)) * (len(ordered) - 1) / 100
    lower = int(position)
    frac = position - lower
    if not frac:
        return ordered[lower]
    return ordered[lower] + frac * (ordered[lower + 1] - ordered[lower])


def histogram(ordered, lower, upper):
    """Count every valid value once. P10/P90 keep outliers in the two open-ended tails."""
    if not ordered:
        return dict(edges=[], counts=[])
    if lower == upper:
        left, right = bisect_left(ordered, lower), bisect_right(ordered, upper)
        return dict(edges=[lower], counts=[left, right-left, len(ordered)-right])
    edges = [lower, *(lower + (upper-lower)*i/8 for i in range(1, 8)), upper]
    cuts = [0, *(bisect_left(ordered, value) for value in edges[:-1]), bisect_right(ordered, upper), len(ordered)]
    return dict(edges=edges, counts=[end-start for start, end in zip(cuts, cuts[1:])])


def thresholds(rows, sort, rules, *, show_histogram=False):
    keys = {sort, *(r['key'] for r in rules if r.get('mode') == 'percentile')}
    series = {key: sorted(Decimal(str(row['f_' + key])) for row in rows if row['f_' + key] is not None)
              for key in keys}
    resolved = []
    for rule in rules:
        bounds = [rule.get('low'), rule.get('high')]
        if rule.get('mode') == 'percentile':
            low, high = (quantile(series[rule['key']], p) for p in bounds)
        else:
            low, high = (None if p is None else Decimal(str(p)) for p in bounds)
        resolved.append(dict(key=rule['key'], low=low, high=high, hits=0))
    distribution = {f'p{p}': quantile(series[sort], p) for p in (10, 50, 90)}
    if show_histogram:
        distribution["histogram"] = histogram(series[sort], distribution["p10"], distribution["p90"])
    return resolved, distribution


def coverage(conn, previous, universe, invalid, market_clause, params):
    prior = set()
    if previous:
        sql = 'SELECT q.unified_code FROM yuanhang_daily_price q WHERE q.trade_date=:day' + market_clause
        prior.update(conn.execute(text(sql), {**params, 'day': previous}).scalars())
    retained = len(prior & universe)
    return dict(previous=previous, reference=len(prior), retained=retained, invalid=invalid,
                extra=len(universe) - retained if prior else None,
                percent=100 * retained / len(prior) if prior else None)


@dataclass
class Ranking:
    data: dict
    universe: set[str]
    tables: set[str]

    def page(self, page, ranking_id=None):
        if ranking_id and self.data.get('ranking_id') != ranking_id:
            return {'ranking_changed': True}
        return {**self.data, 'rows': self.data['rows'][(page-1)*50:page*50]}

    def performance(self, conn, window):
        cohort = {row['unified_code'] for row in self.data['rows']}
        return forward_summary(conn, self.data['date'], cohort, self.universe, window)


def screen(conn, date, sort, descending, page, ranking_id=None, **params):
    return rank_screen(conn, date, sort, descending, **params).page(page, ranking_id)


def rank_screen(conn, date, sort, descending, *, rules, match, custom, outcome, market='all', research_group=False,
                environment='all', show_environment=False, return_window='intraday', show_histogram=False,
                requested_only=False):
    day = date or conn.scalar(text('SELECT MAX(trade_date) FROM yuanhang_daily_price'))
    params = {'day': day}
    catalog = [dict(f) for f in FACTORS] + [dict(**f, category='自定义') for f in custom]
    keys = {f['key'] for f in catalog}
    if len(keys) != len(catalog) or sort not in keys or any(r['key'] not in keys for r in rules):
        raise ValueError('因子引用无效或重复，请重新选择')
    needed = {sort, *(rule['key'] for rule in rules)}
    measured, projections, windows = [], [], set()
    tables = {'trade_calendar', 'stock', 'yuanhang_daily_price'}
    for index, factor in enumerate(catalog):
        compiled = compile_formula(factor['formula'], factor['period'])
        factor.update(parameterized=compiled.parameterized, rolling=bool(compiled.lookback),
                      column='f_' + factor['key'], valid=None)
        if requested_only and factor['key'] not in needed:
            continue
        measured.append(factor)
        windows.update(compiled.windows)
        if compiled.previous_margin:
            tables.add('margin_daily')
        if compiled.capital:
            tables.add('yuanhang_capital')
        factor['valid'] = 0
        projections.append(f'{compiled.sql} AS value_{index}')
    depth = 19 if environment != 'all' or show_environment else 1
    dates = sessions(conn, day, max(depth, max((n for _, n in windows), default=0)))
    join = historical_join(windows, dates, params, previous_margin='margin_daily' in tables)
    market_clause = ''
    if market != 'all':
        market_clause = ' AND q.unified_code LIKE :market'
        params['market'] = '%.' + market
    result = conn.execute(text(f"SELECT q.unified_code,s.name,q.close,{valid_price('q')}," + ', '.join(projections) +
                               ' FROM yuanhang_daily_price q LEFT JOIN stock s ON s.unified_code=q.unified_code'
                               + join + ' WHERE q.trade_date=:day' + market_clause + ' ORDER BY q.unified_code'), params)
    rows, universe = [], set()
    invalid = 0
    for code, name, close, valid, *values in result:
        invalid += int(not valid)
        universe.add(code)
        row = dict(unified_code=code, name=name, close=close, invalid_price=not valid)
        for f, value in zip(measured, values, strict=True):
            row[f['column']] = value
            f['valid'] += int(value is not None)
        rows.append(row)
    quality = coverage(conn, dates[0] if dates else None, universe, invalid, market_clause, params)
    resolved, distribution = thresholds(rows, sort, rules, show_histogram=show_histogram)
    eligible = True
    if research_group:
        values = sorted(Decimal(str(row['f_' + sort])) for row in rows if row['f_' + sort] is not None)
        eligible = len(values) >= 5 and quantile(values, 20) < quantile(values, 80)
    breadth = None
    if day and (environment != 'all' or show_environment):
        calendar = dates[:19]
        if conn.scalar(text('SELECT is_trade FROM trade_calendar WHERE trade_date=:day'), {'day': day}):
            breadth = breadth_series(conn, [*reversed(calendar), day])[day]
    environment_ok = environment == 'all' or (breadth is not None and breadth['state'] == environment)
    selected = []
    for row in rows if eligible and environment_ok else ():
        checks = []
        for rule in resolved:
            value = row['f_' + rule['key']]
            value = Decimal(str(value)) if value is not None else None
            passed = (value is not None and (rule['low'] is None or value >= rule['low'])
                      and (rule['high'] is None or value <= rule['high']))
            checks.append(passed)
            rule['hits'] += int(passed)
        if not checks or (all(checks) if match == 'all' else any(checks)):
            row['checks'] = checks
            selected.append(row)
    column = 'f_' + sort
    ranked = sorted((r for r in selected if r[column] is not None), key=lambda r: r[column], reverse=descending)
    ranked.extend(r for r in selected if r[column] is None)
    data = dict(date=day, sample=len(universe), eligible=eligible, breadth=breadth, environment_ok=environment_ok,
                total=len(selected), factors=catalog, rows=ranked, coverage=quality, outcome=None,
                thresholds=resolved, distribution=distribution)
    result = Ranking(data, universe, tables)
    if requested_only:
        # Recompute the same identity after eviction. Equal counts alone do not
        # identify either the ordered cohort or the market used as its baseline.
        identity = json.dumps([data, sorted(universe)], default=str, sort_keys=True, separators=(',', ':'))
        data['ranking_id'] = hashlib.sha256(identity.encode()).hexdigest()
    if outcome:
        data['outcome'] = result.performance(conn, return_window)
    return result
