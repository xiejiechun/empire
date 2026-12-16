"""Regular-session Yuanhang 207 samples, in exchange-local minute order."""
import hashlib
import json
import zlib
from datetime import date, datetime

from PySide6.QtCore import QDateTime

from empire.features.us_ai.contract import NEW_YORK, PRODUCTS, number
from empire.sources.yuanhang_wire import decode_response

FIRST = date(2021, 1, 1)
OPEN = 570
CLOSE = 960
MAX_BYTES = 512 * 1024
MAX_RAW = 49152


class IncompleteDay(ValueError):
    """A dated response that cannot prove coverage of the minute grid."""


def native_symbol(code, day):
    """The chart service retained Facebook history under its listing-time ticker."""
    return "FB" if code == "META" and day < date(2022, 6, 9) else code


def local_time(instant):
    return QDateTime.fromSecsSinceEpoch(int(instant.timestamp()), NEW_YORK).toPython()


def minute_of(value, day):
    if type(value) is not int or value < 0:
        raise ValueError("远航分时时标缺失")
    stamp = datetime(1900 + (value >> 20), (value >> 16) & 15, (value >> 11) & 31,
                     (value >> 6) & 31, value & 63)
    if stamp.date() != day:
        raise ValueError("远航分时日期不符")
    return stamp.hour * 60 + stamp.minute


def validate(rows, last=CLOSE, *, complete=True):
    if not isinstance(rows, list) or not 1 <= len(rows) <= CLOSE - OPEN + 1:
        raise IncompleteDay("分时条数无效")
    if complete and len(rows) != CLOSE - OPEN + 1:
        raise IncompleteDay("日终分时缺少分钟")
    for expected, row in enumerate(rows, OPEN):
        minute, price, volume, amount = row
        if type(minute) is not int or minute != expected or minute > last:
            raise IncompleteDay("分时分钟错序、缺失或超前")
        for value in (price, volume, amount):
            if value is None:
                continue
            if number(value) != value or value.startswith("-"):
                raise IncompleteDay("分时价格或累计量额无效")
        if price == "0":
            raise IncompleteDay("分时价格为零")
    if complete and not any(row[1] is not None for row in rows):
        raise IncompleteDay("日终分时缺少所有价格")
    return rows


def parse(body, code, day, last=None):
    tables = decode_response(body, instance=1, request_id=207, limit=MAX_BYTES)
    expected = PRODUCTS[code][0] + native_symbol(code, day)
    if len(tables) != 1 or tables[0]["extra"].get(5) != expected:
        raise ValueError("远航分时证券身份不符")
    points = tables[0]["rows"]
    if points and points[0][1] == int(day.strftime("%Y%m%d")) - 2**31:
        points = points[1:]
    rows = []
    for point in points:
        minute = minute_of(point[1], day)
        if last is not None and minute > last:
            continue
        values = [number(point[field], optional=True) for field in (10, 13, 19)]
        rows.append([minute, *values])
    return validate(rows, last if last is not None else CLOSE, complete=last is None)


def pack(rows):
    raw = json.dumps(rows, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(raw) > MAX_RAW:
        raise ValueError("分时正文超限")
    return zlib.compress(raw), hashlib.sha256(raw).digest()


def unpack(block, digest):
    decoder = zlib.decompressobj()
    raw = decoder.decompress(block, MAX_RAW + 1)
    if (len(raw) > MAX_RAW or not decoder.eof or decoder.unused_data
            or hashlib.sha256(raw).digest() != digest):
        raise ValueError("分时正文摘要或长度异常")
    return validate(json.loads(raw))


def details(rows, after=None, limit=50):
    offset = 0 if after is None else after
    if type(offset) is not int or not 0 <= offset <= CLOSE - OPEN or not 1 <= limit <= 500:
        raise ValueError("分时翻页参数无效")
    result = [dict(sequence=i, clock=f"{minute // 60:02}:{minute % 60:02}",
                   latest=price, volume=volume, amount=amount)
              for i, (minute, price, volume, amount) in enumerate(rows[offset:offset + limit], offset + 1)]
    return dict(rows=result, next=offset + limit if offset + limit < len(rows) else None)
