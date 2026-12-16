"""Column-major, fixed point L1 day blocks. The source frame is never persisted."""
import hashlib
import struct
import zlib
from collections import Counter
from datetime import datetime, time
from decimal import Decimal

from empire.core.time import CHINA
from empire.sources.yuanhang_level1 import MAX_ROWS, QUOTE, detail_rows, phase

FIELDS = (1, *QUOTE)
SCALES = (1, 10000, 1, 100, *([10000, 1] * 10))
MAX_RAW = MAX_ROWS * len(FIELDS) * 8
MAX_BLOCK = 1024 * 1024
FORMAT = b'L1A1'


class OpeningMismatch(ValueError):
    """The first continuous trade cannot account for the opening volume."""


class ClosingMismatch(ValueError):
    """A validated session has unresolved closing totals."""


class MissingAfterClose(ClosingMismatch):
    """The Beijing session ends at the closing auction with lower cumulative totals."""


class InvalidDepth(ValueError):
    """The dated reply has unusable depth but a comparable quote sequence."""

    def __init__(self, message, signature):
        super().__init__(message, signature)
        self.signature = signature

    def __str__(self):
        return self.args[0]


def integer(value, scale):
    if value is None:
        return -1
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError('五档数值类型或范围无效')
    scaled = value * scale
    if scaled >= 2**63:
        raise ValueError('五档数值超出编码精度')
    result = int(scaled)
    if scaled != result:
        raise ValueError('五档数值超出编码精度')
    return result


def scaled_column(rows, field, scale):
    # Adjacent quotes often reference the same immutable value in the decoded table.
    # Only reuse a conversion for the identical object, never a rounded comparison.
    values = []
    previous, scaled = None, -1
    for row in rows:
        value = row[field]
        if value is not previous:
            scaled = integer(value, scale)
            previous = value
        values.append(scaled)
    return values


def quote_signature(rows):
    # These six fields precede the corrupted extended book in dated 205 replies.
    digest = hashlib.sha256()
    for row in rows:
        digest.update(struct.pack('<6q', row[1], integer(row[10], 10000), integer(row[13], 1),
                                  integer(row[19], 100), integer(row[24], 10000), integer(row[30], 10000)))
    return digest.digest()


def encode(body, code, market, day, closing, expected_signature=None, require_after_close=False):
    rows = detail_rows(body, code, market, day)
    required = set(FIELDS)
    if any(not row.keys() >= required for row in rows):
        raise ValueError('回放五档字段缺失')
    actual = tuple(rows[-1][k] for k in (10, 13, 19))
    if expected_signature is not None and quote_signature(rows) != expected_signature:
        raise ValueError(f'{code} {day} 最新回放与历史回放逐帧时间、量价额或买卖一价不符')
    raw = bytearray()
    for field, scale in zip(FIELDS, SCALES, strict=True):
        try:
            values = [row[1] for row in rows] if field == 1 else scaled_column(rows, field, scale)
        except ValueError as exc:
            message = f'{code} {day} 字段 {field} {exc}'
            if field in (10, 13, 19, 24, 30) or expected_signature is not None:
                raise ValueError(message) from exc
            raise InvalidDepth(message, quote_signature(rows)) from exc
        raw.extend(struct.pack(f'<{len(rows)}q', *values))
    block = FORMAT + zlib.compress(raw, 3)
    meta, _ = read_block(block, day)
    after_close = meta['last_second'] >= 15 * 3600 + 60
    if actual != closing:
        price, volume, amount = actual
        message = (f'{code} {day} 收盘价或累计量额与日线不符，'
                   f'回放 {price}/{volume}/{amount}，日线 {closing[0]}/{closing[1]}/{closing[2]}')
        if (market == 'USTM' and not after_close
                and price == closing[0] and closing[1] is not None and closing[2] is not None
                and 0 < volume < closing[1] and 0 < amount < closing[2]):
            raise MissingAfterClose(message)
        raise ClosingMismatch(message)
    if require_after_close and not after_close:
        raise ClosingMismatch(f'{code} {day} 复核回放仍缺盘后更新')
    first = rows[0]
    if datetime.fromtimestamp(first[1], CHINA).time() >= time(9, 30):
        if first[13] is None or first.get(49) != first[13]:
            raise OpeningMismatch(f'{code} {day} 开盘首帧成交量与累计量无法核齐')
    return block


def read_block(block, day):
    if not block.startswith(FORMAT) or len(block) > MAX_BLOCK:
        raise ValueError('五档块版本或长度无效')
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(block[len(FORMAT):], MAX_RAW + 1)
    except zlib.error as exc:
        raise ValueError('五档压缩块损坏') from exc
    count, remainder = divmod(len(raw), len(FIELDS) * 8)
    if (not decoder.eof or decoder.unused_data or remainder or not 0 < count < MAX_ROWS):
        raise ValueError('五档块边界或数量错误')
    columns = [struct.unpack_from(f'<{count}q', raw, i * count * 8) for i in range(len(FIELDS))]
    times = columns[0]
    midnight = int(datetime.combine(day, time(), CHINA).timestamp())
    if not midnight <= times[0] <= times[-1] < midnight + 86400 or any(
        a > b for a, b in zip(times, times[1:])
    ):
        raise ValueError('五档时间倒序或跨日')
    if any(min(col) < -1 for col in columns[1:]) or min(col[-1] for col in columns[1:4]) < 0:
        raise ValueError('五档负数或缺少收盘值')
    counts = Counter(phase(datetime.fromtimestamp(t, CHINA).time()) for t in times)
    # Illiquid stocks can have no updates until their first morning trade.
    if not counts['opening'] and not time(9, 30) <= datetime.fromtimestamp(times[0], CHINA).time() <= time(11, 30):
        raise ValueError('五档缺开盘竞价且缺上午连续竞价记录')
    if not counts['continuous'] or not counts['closing'] or times[-1] < midnight + 54000:
        raise ValueError('五档缺连续竞价或收盘记录')
    meta = dict(frame_count=count, first_second=times[0] - midnight, last_second=times[-1] - midnight,
                opening_count=counts['opening'], closing_count=counts['closing'],
                content_hash=hashlib.sha256(raw).digest())
    return meta, columns


def frames(block, day, expected_hash, start=0, stop=None):
    meta, columns = read_block(block, day)
    if meta['content_hash'] != expected_hash:
        raise ValueError('五档正文摘要不符')
    return [{field: (None if value == -1 else Decimal(value) / scale if field != 1 else value)
             for field, value, scale in zip(FIELDS, row, SCALES, strict=True)}
            for row in zip(*(col[start:stop] for col in columns), strict=True)]
