"""Public realtime quote parsing and the native daily cutoff."""
import json
import re
from datetime import datetime, timedelta

from empire.core.time import CHINA
from empire.features.fx.contract import number, symbol


class QuoteUnavailable(ValueError):
    """A valid quote head explicitly contains no current prices."""


def decode(body, callback):
    if not isinstance(body, str) or len(body) > 2 * 1024 * 1024:
        raise ValueError('汇率响应正文超限')
    match = re.fullmatch(r'\s*' + re.escape(callback) + r'\((\{.*\})\)\s*;?\s*', body, re.S)
    if not match:
        raise ValueError('汇率JSONP身份不符或响应截断')
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError('汇率JSON字段重复')
            result[k] = v
        return result
    value = json.loads(match[1], object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError('汇率响应不是对象')
    return value


def closed_through(now):
    if now.tzinfo is None:
        raise ValueError('汇率核验时间必须带时区')
    local = now.astimezone(CHINA)
    # Public wh supplies source calendar labels, not an authoritative final bit.
    # At/after 09:00 accept only earlier labels; early manual runs defer one more
    # label to avoid treating an overnight candle as closed during DST transitions.
    return (local.date() - timedelta(days=1 if local.hour >= 9 else 2)).isoformat()


def realtime(body, code, observed):
    symbol(code)
    value = decode(body, f'quotebridge_v4_realhead_wh_{code}_last').get('items')
    if (not isinstance(value, dict) or len(value) > 160 or value.get('5') != code
            or value.get('marketid') != '97'):
        raise ValueError('汇率实时品种或市场身份不符')
    times = {}
    for key, pattern in (('time', '%Y-%m-%d %H:%M:%S 北京时间'), ('updateTime', '%Y-%m-%d %H:%M')):
        raw = value.get(key)
        if not isinstance(raw, str):
            raise ValueError('汇率实时来源时间缺失')
        stamp = datetime.strptime(raw, pattern).replace(tzinfo=CHINA)
        if stamp > observed.astimezone(CHINA) + timedelta(minutes=5):
            raise ValueError('汇率来源时间异常超前')
        times[key] = stamp.isoformat()
    if all(value.get(field) == '' for field in ('10', '7', '8', '9')) and '6' in value:
        if value['6'] != '':
            number(value['6'])
        raise QuoteUnavailable(f'{code}：来源暂无报价，保留上次有效值和采样时间')
    quote = {k: number(value.get(f)) for k, f in
             (('latest', '10'), ('open', '7'), ('high', '8'), ('low', '9'), ('previous_close', '6'))}
    return dict(symbol=code, unified_code=code + '.FX', **quote,
        source_time=times['time'], source_update_time=times['updateTime'], observed_at=observed.isoformat())
