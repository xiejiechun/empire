"""Ladder details preserve identity, uncertainty, precision and event dates."""
from datetime import date, datetime
from decimal import Decimal

import pytest

from empire.features.market_review.ladder import read_ladder

DAY = date(2026, 11, 13)


def detail(code):
    return dict(unified_code=code, name='同名证券', order_amount=Decimal('123456789.123456'),
                open_num=0, first_limit_up_time=datetime(2026, 11, 13, 9, 25),
                last_limit_up_time=datetime(2026, 11, 12, 15), high_days='9天5板')


def test_partition_unknown_identity_precision_and_invalid_time():
    details = [detail(f'{i:06d}.SZ') for i in range(6)]
    summary = dict(up=6, height=None, chain=None, observed=datetime(2026, 11, 13, 18),
                   rows=[dict(unified_code=d['unified_code'], streak=s)
                         for d, s in zip(details, [2, 5, 2, 1, None, 1], strict=True)])
    ladder = read_ladder(lambda *a, **k: details, DAY, summary)
    assert [g['height'] for g in ladder['groups']] == [5, 2]
    assert [s['unified_code'] for s in ladder['groups'][1]['stocks']] == ['000000.SZ', '000002.SZ']
    assert len(ladder['first_boards']) == 2 and len(ladder['unverified']) == 1
    assert ladder['height'] is None and ladder['chain'] is None and ladder['issue']
    assert details[0]['order_amount'] == Decimal('123456789.123456')
    assert details[0]['open_num'] == 0 and details[0]['high_days'] == '9天5板'
    assert details[0]['first_limit_up_time'].hour == 9 and details[0]['last_limit_up_time'] is None


def test_empty_missing_and_different_identity_sets():
    empty = dict(up=0, height=0, chain=0, observed=None, rows=[])
    value = read_ladder(lambda *a, **k: [], DAY, empty)
    assert value['groups'] == value['first_boards'] == value['unverified'] == []
    assert value['height'] == value['chain'] == value['total'] == 0
    missing = read_ladder(lambda *a, **k: pytest.fail('missing pool must not query details'), DAY, dict(up=None))
    assert missing['groups'] is None and missing['total'] is None
    with pytest.raises(ValueError, match='集合不一致'):
        read_ladder(lambda *a, **k: [detail('000001.SZ')], DAY,
                    dict(empty, up=1, rows=[dict(unified_code='000002.SZ', streak=1)]))
    with pytest.raises(ValueError, match='容量'):
        read_ladder(lambda *a, **k: [detail('000001.SZ')] * 10001, DAY, empty)
