"""Lossless bounded scope proof inside the existing CAS checkpoint."""
import base64
import zlib

from empire.sources.yuanhang_history import security_identity
from empire.sources.yuanhang_payload import digest

MARKETS = ('BJ', 'SH', 'SZ')
MAX_CODES = 15000
MAX_ENCODED = 14000


def encode_scope(codes):
    if (not isinstance(codes, list) or not 1 <= len(codes) <= MAX_CODES
            or any(not isinstance(code, str) for code in codes) or codes != sorted(set(codes))):
        raise ValueError('远航冻结证券名单无效')
    raw, previous = bytearray(), -1
    for code in codes:
        security_identity(code)
        value = int(code[:6]) * 3 + MARKETS.index(code[7:])
        raw.extend((value - previous).to_bytes(3, 'big'))
        previous = value
    encoded = 'd1:' + base64.b85encode(zlib.compress(bytes(raw), 9)).decode('ascii')
    if len(encoded) > MAX_ENCODED:
        raise ValueError('远航冻结证券名单超过断点容量；未开始本轮采集')
    return encoded


def decode_scope(encoded, expected_hash):
    if not isinstance(encoded, str) or not encoded.startswith('d1:') or len(encoded) > MAX_ENCODED:
        raise ValueError('远航冻结证券名单格式无效；保留断点')
    try:
        packed = base64.b85decode(encoded[3:])
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packed, MAX_CODES * 3 + 1)
    except (ValueError, zlib.error) as exc:
        raise ValueError('远航冻结证券名单损坏；保留断点') from exc
    if (not raw or len(raw) > MAX_CODES * 3 or len(raw) % 3 or not decoder.eof
            or decoder.unconsumed_tail or decoder.unused_data):
        raise ValueError('远航冻结证券名单不完整或超界；保留断点')
    codes, value = [], -1
    for index in range(0, len(raw), 3):
        delta = int.from_bytes(raw[index:index+3], 'big')
        value += delta
        if delta == 0 or not 0 <= value < 3000000:
            raise ValueError('远航冻结证券名单身份或顺序无效；保留断点')
        codes.append(f'{value // 3:06}.{MARKETS[value % 3]}')
    if digest(codes) != expected_hash:
        raise ValueError('远航冻结证券名单摘要不匹配；保留断点')
    return codes


def resume_scope(cursor, current):
    if 'scope_codes' in cursor:
        return decode_scope(cursor['scope_codes'], cursor['scope_hash'])
    if cursor.get('scope_hash') != digest(current):
        raise ValueError('远航未完成批次的股票范围已改变；须显式维护，不能丢弃已入队批次')
    return current
