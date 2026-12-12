"""Authenticated Yuanhang FX daily chart, with bounded native decoding."""
from datetime import datetime

from empire.features.fx.contract import number, symbol
from empire.features.yuanhang.authenticated import authenticated
from empire.sources.yuanhang_history import _same_grid
from empire.sources.yuanhang_transport import request
from empire.sources.yuanhang_wire import decode_response, validate_history_tables

FIELDS = {1, 7, 8, 9, 11}
MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 25000


def decode_chart(body, limit, code, start, end):
    tables = decode_response(body, instance=1, request_id=210, limit=limit)
    validate_history_tables(tables, security='UFXB' + code, required_fields=FIELDS,
                            start=start, end=end)
    rows = _same_grid(tables, FIELDS)
    if len(rows) > MAX_ROWS:
        raise ValueError('远航汇率日K日期数超限')
    return [[datetime.strptime(str(row[1]), '%Y%m%d').date().isoformat(),
             *[number(format(row[field], 'f')) for field in (7, 8, 9, 11)]] for row in rows]


async def fetch_chart(collector, code, start, end, reservation=None):
    symbol(code)
    first, last = (int(value.replace('-', '')) for value in (start, end))
    query = (f'id=210&market=UFXB&code={code}&start={first}&end={last}'
             '&period=16384&datatype=1,7,8,9,11&zipversion=2&instance=1').encode('ascii')

    async def decode(body, limit, reserve):
        bound = min(MAX_BYTES, limit)
        if len(body) > bound:
            raise ValueError('远航汇率日K超出计算预算')
        reserve(bound)
        return await collector.catalog.compute_lane.call(decode_chart, body, bound, code, first, last)

    async def fetch(session, *, reservation):
        return await request(collector.http, session, query, decode, project_id=collector.project_id,
                             reservation=reservation, service='96')
    return await authenticated(collector, fetch, reservation=reservation)
