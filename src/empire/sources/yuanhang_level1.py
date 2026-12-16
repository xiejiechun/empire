"""Yuanhang L1 observations and historical source checks, without coverage claims."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from empire.core.time import CHINA
from empire.sources.yuanhang_history import day_number, security_identity
from empire.sources.yuanhang_wire import decode_response

FIRST_DAY = date(2021, 1, 1)
BIDS = (24, 26, 28, 150, 154)
ASKS = (30, 32, 34, 152, 156)
BOOK = tuple(field for price in (*BIDS, *ASKS) for field in (price, price + 1))
QUOTE = (10, 13, 19, *BOOK)
AUCTIONS = {68763: 'open_volume', 68758: 'open_amount', 199711: 'close_volume', 199710: 'close_amount'}
MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 10000
DETAIL_FIELDS = (1, 10, 12, 13, 14, 18, 19, 20, 21, 25, 24, 27, 26, 28, 29,
                 150, 151, 154, 155, 30, 31, 32, 33, 34, 35, 152, 153, 156, 157, 49, 92, 123, 125)


def phase(clock):
    if time(9, 15) <= clock < time(9, 26):
        return 'opening'
    if time(9, 30) <= clock <= time(11, 30) or time(13) <= clock < time(14, 57):
        return 'continuous'
    if time(14, 57) <= clock < time(15, 1):
        return 'closing'
    return 'other'


def live_session(clock):
    return time(9, 15) <= clock <= time(11, 30) or time(13) <= clock < time(15, 1)


def live_query(codes, market):
    if not market:
        raise ValueError('盘中批次必须指定市场')
    if not 1 <= len(codes) <= 100 or len(set(codes)) != len(codes):
        raise ValueError('盘中批次要求 1 至 100 个不同证券')
    symbols = ','.join(security_identity(code, market)[4:] for code in codes)
    fields = ','.join(map(str, (5, 1, 56, 199, 6, *QUOTE, *AUCTIONS)))
    return (f'id=200&market={market}&codelist={symbols}&datatype={fields}'
            '&zipversion=2&instance=1').encode('ascii')


def history_query(code, market, day, *, trend=False, latest=False):
    if not market:
        raise ValueError('历史核验必须指定市场')
    security = security_identity(code, market)
    if not FIRST_DAY <= day <= datetime.now(CHINA).date():
        raise ValueError('历史核验日期超出范围')
    fields = ','.join(map(str, (1, *QUOTE) if trend else DETAIL_FIELDS))
    mode = 207 if trend else 205
    end = 0 if latest else int(datetime.combine(day + timedelta(days=1), time(9, 15), CHINA).timestamp())
    bounds = '' if trend else f'&start=-{MAX_ROWS}&end={end}&tracedetail=1'
    return (f'id={mode}&market={security[:4]}&code={security[4:]}{bounds}'
            f'&date={day_number(day)}&datatype={fields}&zipversion=2&instance=1').encode('ascii')


def single_table(body, request_id):
    tables = decode_response(body, instance=1, request_id=request_id, limit=MAX_BYTES)
    if len(tables) != 1 or not tables[0]['rows']:
        raise ValueError('远航五档要求非空单表')
    return tables[0]


def quote(row):
    if not set(QUOTE).issubset(row):
        raise ValueError('远航盘口缺少五档或量价字段')
    for field in (6, *QUOTE, *AUCTIONS):
        value = row.get(field)
        if value is not None and (not isinstance(value, Decimal) or not value.is_finite() or value < 0):
            raise ValueError(f'远航盘口字段 {field} 无效')

    def levels(fields, descending):
        prices = [row[f] for f in fields if row[f]]
        if prices != sorted(set(prices), reverse=descending):
            raise ValueError('远航盘口档位乱序')
        return [(row[f], row[f + 1]) for f in fields]

    return dict(latest=row[10], previous_close=row.get(6), volume=row[13], amount=row[19],
                bids=levels(BIDS, True), asks=levels(ASKS, False),
                auction={name: row[key] for key, name in AUCTIONS.items() if key in row})


def observations(body, codes, market):
    table = single_table(body, 200)
    expected = {security_identity(code, market): code for code in codes}
    result = {}
    for row in table['rows']:
        code = expected.get(row.get(5))
        if code is None or code in result:
            raise ValueError('远航五档证券身份错误或重复')
        result[code] = dict(**quote(row), source_clock={k: row[k] for k in (1, 56, 199) if k in row})
    if len(result) != len(codes):
        missing = [code for code in codes if code not in result]
        raise ValueError(f'远航五档证券集合不完整，市场 {market}，请求 {len(codes)}，'
                         f'返回 {len(result)}，缺少 {len(missing)} 只：{", ".join(missing[:10])}')
    return result


def inspect_trend(body, code, market):
    """The trend clock uses a different encoding from the tick clock."""
    table = single_table(body, 207)
    if table['extra'].get(5) != security_identity(code, market):
        raise ValueError('远航分时证券身份不符')
    rows = table['rows']
    last = rows[-1]
    return dict(rows=len(rows), close=last[10], volume=last[13], amount=last[19],
                missing=sorted(set(BOOK).difference(last)),
                populated_levels=sum(any(row.get(key) is not None for row in rows) for key in BOOK))


def detail_rows(body, code, market, day):
    table = single_table(body, 205)
    if table['extra'].get(5) != security_identity(code, market):
        raise ValueError('远航历史证券身份不符')
    rows = table['rows']
    if len(rows) >= MAX_ROWS or any(type(row.get(1)) is not int for row in rows):
        raise ValueError('远航历史条数或时间类型错误')
    # The replay protocol prefixes dated replies with a sign-bit tagged YYYYMMDD.
    if rows[0][1] < 0:
        if rows[0][1] + 2**31 != day_number(day) or len(rows) == 1:
            raise ValueError('回放日期标记错误或缺少行情')
        rows = rows[1:]
    for row in rows:
        for native, standard in ((20, 24), (21, 30)):
            if native in row:
                if standard in row and row[standard] != row[native]:
                    raise ValueError('回放一档报价冲突')
                row[standard] = row[native]
    return rows


def inspect_history(body, code, market, day):
    """Report all mismatch reasons together. A matching date alone proves no coverage."""
    rows = detail_rows(body, code, market, day)
    stamps = [datetime.fromtimestamp(row[1], CHINA) for row in rows]
    missing = sorted(set(QUOTE).difference(rows[0]))
    issues = []
    if any(stamp.date() != day for stamp in stamps):
        issues.append('日期不符')
    if any(a > b for a, b in zip(stamps, stamps[1:])):
        issues.append('时间倒序')
    if missing:
        issues.append('缺少必要字段')
    elif any(all(row[key] is None for row in rows) for key in BOOK):
        issues.append('盘口字段整日为空')
    phases = {phase(stamp.time()) for stamp in stamps}
    if not {'opening', 'continuous', 'closing'} <= phases:
        issues.append('交易阶段缺失')
    return dict(requested=day.isoformat(), rows=len(rows), first=stamps[0].isoformat(),
                last=stamps[-1].isoformat(), missing=missing, phases=sorted(phases), issues=issues)
