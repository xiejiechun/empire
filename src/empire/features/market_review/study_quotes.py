"""Bounded reads for cross-sectional studies, with calendar-aligned lookbacks."""
from collections import defaultdict
from itertools import batched

from sqlalchemy import bindparam, text

from .factor_formula import aggregate, margin_join, valid_price, window_input

BATCH_DAYS = 12


def check_stop(stopped):
    if stopped():
        raise InterruptedError('研究已取消')


def daily_quotes(conn, days, stopped):
    quotes = text(f"SELECT trade_date, unified_code, CASE WHEN {valid_price('p')} THEN close END "
                  "FROM yuanhang_daily_price p WHERE trade_date IN :days "
                  "AND (unified_code LIKE '%.SH' OR unified_code LIKE '%.SZ' OR unified_code LIKE '%.BJ')"
                  ).bindparams(bindparam('days', expanding=True))
    for batch in batched(days, BATCH_DAYS):
        check_stop(stopped)
        grouped = {day: [] for day in batch}
        with conn.execute(quotes, dict(days=batch)) as rows:
            check_stop(stopped)
            for day, code, close in rows:
                grouped[day].append((code, close))
        for day in batch:
            check_stop(stopped)
            yield day, grouped.pop(day)


def _signal_dates(batch, calendar, offsets, params):
    selects = []
    for slot, (index, entry, exit_day) in enumerate(batch):
        values = dict(signal_day=calendar[index], entry_day=entry, exit_day=exit_day)
        for n in offsets:
            values[f'prior_{n}'] = calendar[index-n] if index >= n else None
        fields = []
        for name, value in values.items():
            params[f'{name}_{slot}'] = value
            fields.append(f':{name}_{slot} AS {name}')
        selects.append('SELECT ' + ', '.join(fields))
    return '(' + ' UNION ALL '.join(selects) + ') d'


def _rolling_source(windows, batch, calendar, params, market_sql):
    if not windows:
        return 'yuanhang_daily_price q'
    depth = max(n for _, n in windows)
    params['history'] = calendar[max(0, batch[0][0]-depth):batch[-1][0]+1]
    fields = []
    order = 'PARTITION BY p.unified_code ORDER BY p.trade_date'
    for n in sorted({n for _, n in windows}):
        fields.append(f'LAG(p.trade_date,{n}) OVER ({order}) AS oldest_{n}')
    for field, n in sorted(windows):
        frame = f'OVER ({order} ROWS BETWEEN {n} PRECEDING AND 1 PRECEDING)'
        value = window_input(field)
        fields.append(f'CASE WHEN COUNT({value}) {frame}={n} THEN {aggregate(field, value)} {frame} '
                      f'END AS {field}_{n}')
    return ('(SELECT p.unified_code,p.trade_date,p.open,p.high,p.low,p.close,p.volume_shares,p.amount_yuan,'
            + ', '.join(fields) + ' FROM yuanhang_daily_price p WHERE p.trade_date IN :history'
            + market_sql.replace('q.', 'p.') + ') q')


def signal_rows(conn, calendar, signals, formulas, market, window, stopped, *, detail=False):
    """Read each rolling block once. A missing session invalidates averages, not a point reference."""
    steps, outcome, exit_join = window
    windows = set().union(*(formula.windows for formula in formulas))
    rolling = {(field, n) for field, n in windows if field != 'close'}
    offsets = {n for _, n in windows}
    joins = ''
    if any(formula.previous_margin for formula in formulas):
        offsets.add(1)
        joins += margin_join('q.unified_code', 'd.prior_1')
    expressions = ', '.join(formula.sql for formula in formulas)
    for field, n in sorted(windows, key=lambda pair: -pair[1]):
        if field == 'close':
            # CREF uses exactly the requested session, even after an intervening suspension.
            joins += (f' LEFT JOIN yuanhang_daily_price ref_{n} ON ref_{n}.unified_code=q.unified_code'
                      f' AND ref_{n}.trade_date=d.prior_{n}')
            value = window_input(field).replace('p.', f'ref_{n}.')
        else:
            value = f'(CASE WHEN q.oldest_{n}=d.prior_{n} THEN q.{field}_{n} END)'
        expressions = expressions.replace(f'hist.{field}_{n}', value)
    columns = order = ''
    if detail:
        end = 'x.open, x.volume_shares' if steps == 2 else 'f.close, f.volume_shares'
        last = 'x' if steps == 2 else 'f'
        columns = (f', q.unified_code, s.name, f.open, f.volume_shares, {end}, '
                   f"f.trade_date IS NOT NULL AND NOT COALESCE({valid_price('f')}, 0), "
                   f"{last}.trade_date IS NOT NULL AND NOT COALESCE({valid_price(last)}, 0)")
        joins += ' LEFT JOIN stock s ON s.unified_code=q.unified_code'
        order = ' ORDER BY q.unified_code'
    market_sql = '' if market == 'all' else ' AND q.unified_code LIKE :market'
    for batch in batched(signals, BATCH_DAYS):
        check_stop(stopped)
        params = {'market': '%.' + market}
        dates = _signal_dates(batch, calendar, sorted(offsets), params)
        quotes = _rolling_source(rolling, batch, calendar, params, market_sql)
        sql = text(f'SELECT q.trade_date, {expressions}, {outcome}{columns} FROM {dates}'
                   f' JOIN {quotes} ON q.trade_date=d.signal_day' + market_sql + joins +
                   ' LEFT JOIN yuanhang_daily_price f ON f.unified_code=q.unified_code AND f.trade_date=d.entry_day'
                   + exit_join + order)
        if rolling:
            sql = sql.bindparams(bindparam('history', expanding=True))
        grouped = defaultdict(list)
        with conn.execute(sql, params) as rows:
            check_stop(stopped)
            for row in rows:
                grouped[row[0]].append(row[1:])
        for index, _, _ in batch:
            check_stop(stopped)
            day = calendar[index]
            yield day, grouped.pop(day, [])
