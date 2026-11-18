"""Cohort identity, uncertainty and independent price/return availability."""
from datetime import date
from decimal import Decimal

import pytest

from empire.features.market_review.promotion import cohorts, read_promotion


def summary(day, *heights):
    return dict(day=day, up=len(heights), rows=[dict(unified_code=f'{i:06d}.SZ',
        name='同名证券', streak=h, change_rate=Decimal('10.02')) for i, h in enumerate(heights)])


def test_exact_cohorts_and_all_broken_heights_with_same_name():
    before = summary(date(2026, 11, 13), 1, 1, 2, 2, 4, 4)
    today = summary(date(2026, 11, 16), 2, 2, 3)
    today['rows'] = [today['rows'][0], today['rows'][2]]
    today['up'] = 2
    value = cohorts(before, today)
    assert value['previous_date'] == date(2026, 11, 13)
    assert (value['first']['total'], value['first']['promoted'], value['first']['rate']) == (2, 1, 50)
    assert (value['second']['total'], value['second']['promoted'], value['second']['rate']) == (2, 1, 50)
    assert [s['previous_height'] for s in value['broken']] == [4, 4, 2]
    assert [s['unified_code'] for s in value['leaders']] == ['000004.SZ', '000005.SZ']
    assert all(s['current_height'] == 0 for s in value['broken'])
    assert value['previous_height'] == 4


@pytest.mark.parametrize('which', ['previous', 'current', 'unknown'])
def test_missing_pool_or_prior_streak_does_not_classify_broken(which):
    before, today = summary(date(2026, 11, 13), 2), summary(date(2026, 11, 16))
    if which == 'unknown':
        before['rows'][0]['streak'] = None
    else:
        (before if which == 'previous' else today)['up'] = None
    value = read_promotion(lambda *a, **k: pytest.fail('Unknown cohort must not query quotes'),
                           today['day'], before, today)
    assert value['first'] is None and value['broken'] is None and value['issue']


def test_true_empty_pool_and_zero_denominator():
    value = cohorts(summary(date(2026, 11, 13)), summary(date(2026, 11, 16)))
    assert value['first'] == dict(total=0, promoted=0, rate=None, stocks=[])
    assert value['broken'] == value['leaders'] == []
    assert value['previous_height'] == 0
    value = cohorts(summary(date(2026, 11, 13), 2), summary(date(2026, 11, 16)))
    assert value['second']['rate'] == 0 and len(value['broken']) == 1


def test_independent_quote_gaps_zero_and_source_return_not_raw_close_ratio():
    before = summary(date(2026, 11, 13), 1, 2, 4)
    today = summary(date(2026, 11, 16), 2)
    quotes = [dict(unified_code='000000.SZ', close=None, change_ratio=Decimal('0.7')),
              dict(unified_code='000001.SZ', close=Decimal('5.123456789'), change_ratio=Decimal(0)),
              dict(unified_code='000002.SZ', close=Decimal('5'), change_ratio=None)]
    value = read_promotion(lambda *a, **k: quotes, today['day'], before, today)
    assert value['first']['stocks'][0]['change_rate'] == Decimal('10.02')
    assert value['first']['stocks'][0]['close'] is None
    assert value['broken'][0]['change_rate'] is None and value['broken'][0]['close'] == 5
    assert value['broken'][1]['change_rate'] == 0
    assert value['broken'][1]['close'] == Decimal('5.123456789')
    for bad in (quotes[:-1], [quotes[0], quotes[0], quotes[2]], quotes * 3334):
        with pytest.raises(ValueError, match='集合不一致或超过容量'):
            read_promotion(lambda *a, **k: bad, today['day'], before, today)
