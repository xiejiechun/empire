"""Authenticated desktop quotes and daily bars; both validate the returned identity."""

import struct
from datetime import date

from empire.features.commodity import contract
from empire.features.commodity.contract import LIVE_FIELDS, daily_values, identity, number
from empire.features.yuanhang.authenticated import authenticated
from empire.sources.yuanhang_history import _same_grid
from empire.sources.yuanhang_transport import request
from empire.sources.yuanhang_wire import decode_response, decode_table, validate_history_tables

DAILY_FIELDS = {1, 7, 8, 9, 11, 13, 19}
MAX_BYTES = 2 * 1024 * 1024


def history(body, limit, code, first, last, security=None, max_dates=25000, values_parser=daily_values):
    tables = decode_response(body, instance=1, request_id=210, limit=limit)
    validate_history_tables(
        tables,
        security=security or identity(code),
        required_fields=DAILY_FIELDS,
        start=first,
        end=last,
        identical_fields=DAILY_FIELDS,
    )
    values = _same_grid(tables, DAILY_FIELDS)
    if len(values) > max_dates:
        raise ValueError("商品原生日K日期数超限")
    return [
        [
            date.fromisoformat(str(row[1])).isoformat(),
            *values_parser(row[k] for k in (7, 8, 9, 11, 13, 19)),
        ]
        for row in values
    ]


def quotes(body, _, reserve, codes, market=contract):
    if not 21 <= len(body) <= 8192 or struct.unpack_from("<HiIHiBI", body) != (
        17,
        1,
        200,
        1,
        len(body) - 17,
        1,
        len(body) - 21,
    ):
        raise ValueError("商品盘口响应不完整")
    table = decode_table(body[21:], 8192, reserve, text_encodings={55: "utf8"})
    wire_identity = getattr(market, 'native_identity', market.identity)
    expected = {wire_identity(code): code for code in codes}
    if {f for f, *_ in table["fields"]} != {5, 55, *LIVE_FIELDS}:
        raise ValueError("商品盘口字段集合不符")
    rows = {}
    for row in table["rows"]:
        code = expected.get(row[5])
        if code is None or code in rows or row[55] != market.PRODUCTS[code][2]:
            raise ValueError("商品盘口身份或名称不符")
        rows[code] = dict(
            unified_code=market.identity(code),
            symbol=code,
            name=row[55],
            **{key: number(row[f], optional=True) for f, key in LIVE_FIELDS.items()},
        )
    if set(rows) != set(codes):
        raise ValueError("商品盘口缺少品种")
    return rows


async def fetch(collector, codes, *, first=None, last=None, reservation=None):
    code = codes[0]
    scope = getattr(collector, "market", contract)
    market, service, _ = scope.PRODUCTS[code]
    if first is None:
        query = f"id=200&market={market}&codelist={','.join(codes)}&datatype=5,55,6,7,8,9,10,13,19"

        def decode(body, limit, reserve):
            return quotes(body, limit, reserve, codes, scope)
    else:
        start, end = int(first.replace("-", "")), int(last.replace("-", ""))
        query = f"id=210&market={market}&code={code}&start={start}&end={end}&period=16384&datatype=1,7,8,9,11,13,19"

        async def decode(body, limit, reserve):
            bound = min(limit, MAX_BYTES)
            if len(body) > bound:
                raise ValueError("商品日线响应超出计算预算")
            reserve(bound)
            return await collector.catalog.compute_lane.call(
                history, body, bound, code, start, end, getattr(scope, 'native_identity', scope.identity)(code), scope.MAX_DATES, scope.daily_values
            )

    async def exchange(session, *, reservation):
        return await request(
            collector.http,
            session,
            (query + "&zipversion=2&instance=1").encode("ascii"),
            decode,
            project_id=collector.project_id,
            service=service,
            reservation=reservation,
        )

    return await authenticated(collector, exchange, reservation=reservation)
