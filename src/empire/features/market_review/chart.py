"""Daily candles and the selected factor, aligned to the same market sessions as screening."""
from sqlalchemy import text

from .factor_formula import aggregate, compile_formula, margin_join, valid_price, window_input
from .screener import FACTORS, sessions


def chart(conn, code, date, key, custom):
    factor = next((f for f in (*FACTORS, *custom) if f['key'] == key), None)
    if factor is None:
        raise ValueError('因子未登记')
    compiled = compile_formula(factor['formula'], factor['period'])
    day = date or conn.scalar(text('SELECT MAX(trade_date) FROM yuanhang_daily_price'))
    if not day:
        return {'rows': []}
    previous = sessions(conn, day, 60 + compiled.lookback)
    params = {'code': code, 'first': previous[-1] if previous else day, 'day': day}
    fields = []
    for field, n in sorted(compiled.windows):
        window = f'OVER (ORDER BY t.trade_date ROWS BETWEEN {n} PRECEDING AND 1 PRECEDING)'
        if field == 'close':
            expr = f'LAG({window_input(field)},{n}) OVER (ORDER BY t.trade_date)'
        else:
            value = window_input(field)
            expr = f'CASE WHEN COUNT({value}) {window}={n} THEN {aggregate(field, value)} {window} END'
        fields.append(f', {expr} AS {field}_{n}')
    join = ''
    if compiled.previous_margin:
        fields.append(', LAG(t.trade_date) OVER (ORDER BY t.trade_date) AS margin_day')
        join = margin_join('hist.unified_code', 'hist.margin_day')
    sql = ('WITH hist AS (SELECT t.trade_date,p.unified_code,p.trade_date AS quoted,p.open,p.high,p.low,p.close,'
           'p.volume_shares,p.amount_yuan' + ''.join(fields) +
           ' FROM trade_calendar t LEFT JOIN yuanhang_daily_price p ON p.trade_date=t.trade_date '
           'AND p.unified_code=:code WHERE t.is_trade=1 AND t.trade_date BETWEEN :first AND :day) '
           'SELECT hist.trade_date AS day,hist.quoted,hist.open,hist.high,hist.low,hist.close,' +
           f"CASE WHEN hist.quoted IS NOT NULL AND NOT COALESCE({valid_price('hist')}, 0) THEN 1 ELSE 0 END AS invalid_price," +
           "CASE WHEN hist.quoted IS NOT NULL THEN " + compiled.sql.replace('q.', 'hist.') +
           ' END AS value FROM hist' + join + ' ORDER BY hist.trade_date DESC LIMIT 60')
    name = conn.scalar(text('SELECT name FROM stock WHERE unified_code=:code'), {'code': code})
    return {'name': name, 'rows': list(reversed([dict(r) for r in conn.execute(text(sql), params).mappings()]))}
