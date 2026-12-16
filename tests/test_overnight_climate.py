from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from scripts.overnight import climate, climate_study, extension
from scripts.overnight.replay import CLOSE, CLOSE_AUCTION, OPEN, SIGNAL
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, quote
from tests.test_overnight_candles import HISTORY, inputs
from tests.test_overnight_risk import OPTIONS, indicative, sample_day
from tests.test_overnight_setups import candidate


def previous(prices):
    rows = [dict(daily=dict(morning=False), morning_fen=[None] * 4 + [p, 1], next_reference_fen=1000,
                 value_fen=None, status='veto') for p in prices]
    return dict(date=FRIDAY, due=MONDAY, records=rows)


def reference(day):
    return dict(date=str(day), rising=35, breadth_sample=100, at_upper_1450=list(range(6)))


ACTIVITY = dict(previous_yuan=20, prior_median_yuan=20)


def test_premium_uses_only_yesterdays_complete_daily_signals_and_strict_0955_observation():
    assert not climate.premium(MONDAY, [])['positive']
    a = previous([999, 999, 999, 999, None])
    b = previous([1001, 1001, 1001, 1001, None])
    b['records'].append(dict(daily=None))
    stats = climate.premium(MONDAY, [a, b])
    assert stats == dict(total=10, known=8, median=0, sufficient=True, positive=False)
    a['records'][0]['morning_fen'][4] = 1001
    assert climate.premium(MONDAY, [a, b])['positive']
    a['records'].append(dict(a['records'][4]))
    assert not climate.premium(MONDAY, [a, b])['sufficient']
    assert not climate.premium(MONDAY, [previous([1001] * 4)])['sufficient']
    with pytest.raises(ValueError, match='上一交易日'):
        climate.premium(FRIDAY, [a])


def test_market_breadth_and_coverage_are_joint_requirements():
    ref = reference(MONDAY)
    yesterday = [previous([1001] * 5)]
    assert all(climate.environment(MONDAY, ref, ACTIVITY, yesterday)['flags'].values())
    for bad in (dict(ref, rising=34), dict(ref, breadth_sample=99)):
        assert not climate.environment(MONDAY, bad, ACTIVITY, yesterday)['flags']['climate']
    assert not climate.environment(MONDAY, ref, ACTIVITY, [])['flags']['climate']
    with pytest.raises(ValueError, match='错位'):
        climate.environment(FRIDAY, ref, ACTIVITY, yesterday)


def test_extension_checks_every_earlier_group_and_amounts_do_not_include_today():
    history = MagicMock()
    names = [str(i) for i in range(840)]
    history.shortlist.return_value = ({'turnover': names}, {})
    second, third = dict(primary_pool=names[:120], pool=names[120:240]), dict(pool=names[240:360])
    pool, _ = extension.universe(history, FRIDAY, second, third, names[360:600])
    assert pool == names[600:]
    with pytest.raises(ValueError, match='361'):
        extension.universe(history, FRIDAY, second, third, names[361:601])
    history.days = [(i, {'A': (None, value), 'B': (None, 1)}) for i, value in enumerate([50, 9, 1, 3, 2, 7, 11])]
    assert extension.activity(history) == dict(previous_yuan=12, prior_median_yuan=4)


def test_volume_price_veto_never_substitutes_another_candidate():
    leader, other = candidate(CODE, 1090), candidate('600001.SH', 1070)
    flags = climate.environment(MONDAY, reference(MONDAY), ACTIVITY, [previous([1001] * 5)])['flags']
    for row in (leader, other):
        row['volumes'] = [1] * 5 + [30] * 40 + [90]
        row['prices'] = list(row['prices'])
    rows = [candidate('600002.SH', 1100), leader, other]
    frozen = climate.freeze(rows, flags)
    assert all(items[0]['code'] == CODE for items in frozen.values())
    leader.update(hit=False, net_fen=None, status='suspended', close_fen=1100, morning_fen=[1] * 6)
    assert climate.freeze(rows, flags) == frozen
    leader['prices'][23] -= 1
    frozen = climate.freeze(rows, flags)
    assert other['steady'] and not frozen['steady'] and not frozen['climatesteady']
    assert frozen['climate'][0]['code'] == CODE
    leader['prices'][23] += 1
    leader['volumes'][-1] += 1
    assert not climate.freeze(rows, flags)['steady']
    assert not any(climate.freeze([], flags).values())


def test_equal_count_comparison_keeps_unresolved_outcomes():
    result = climate_study.random_subsets({'a': 5, 'b': -4, 'c': None}, {'a'}, draws=1000)
    assert 0 < result['unknown'] < 1000
    assert result['upper'] - result['lower'] == pytest.approx(result['unknown'] / 1000)
    same = climate_study.random_subsets({'a': 5, 'b': None}, {'a', 'b'}, draws=10)
    assert same['unknown'] == 0 and same['lower'] == 1


def test_maximum_uses_same_dates_across_rules_and_includes_partial_blocks():
    cash = [1.0] * 13
    curve = [1.0, 1.01, .99, 1.02] * 3 + [1.03]
    one = climate_study.maximum_check({'a': curve}, cash, draws=100)
    two = climate_study.maximum_check({'a': curve, 'b': curve}, cash, draws=100)
    assert one['fraction'] == two['fraction']
    assert one['means']['a'] == pytest.approx(.09 / 13)
    with pytest.raises(ValueError):
        climate_study.maximum_check({'a': curve[:-1]}, cash, draws=100)


def test_joint_single_slot_rejects_breakout_without_falling_back_to_other_pools():
    first = candidate(CODE, 1090)
    first['daily']['breakout'] = True
    other = candidate('600001.SH', 1080)
    last = candidate('600002.SH', 1070)
    flags = climate.environment(FRIDAY, reference(FRIDAY), ACTIVITY, [])['flags']
    assert climate.freeze([other], flags)['below']
    combined = climate.freeze([other, last, first], flags)
    assert [p['code'] for p in combined['morning']] == [CODE]
    assert not combined['below'] and not combined['climate']


def test_matches_use_exact_bands_board_date_and_keep_unknown_cash_separate():
    a = dict(previous([1010])['records'][0], code=CODE, reference_fen=1000, price_fen=1090,
             hit=True, morning_shares=[10] * 6, typical_shares=100, setup=dict(early=True), steady=True,
             accepted=True, value_fen=1000, net_fen=None, low_open=False)
    b = dict(a, code='600001.SH', steady=False, accepted=False, hit=False, net_fen=200)
    assert [climate_study.gain_band(dict(a, price_fen=p)) for p in (1089, 1090, 1099, 1100)] == [
        '7-9', '9-10', '9-10', '10+']
    assert climate_study.outcomes(b)['net_fen'] == 0
    report = dict(a=dict(samples=[dict(date=FRIDAY, records=[a])]),
                  b=dict(samples=[dict(date=FRIDAY, records=[b, dict(b, code='300001.SZ')])]))
    pairs = climate_study.matched(report)
    assert pairs['summary']['net_fen']['known'] == 0
    assert pairs['summary']['hit']['mean'] == 1 and pairs['daily'][0]['pairs'][0]['weak'] == 1
    report['a']['samples'][0]['date'] = MONDAY
    with pytest.raises(ValueError, match='日期不一致'):
        climate_study.matched(report)


@pytest.mark.parametrize('halt, status', [(True, 'suspended'), (False, 'missing_replay')])
def test_simulate_keeps_next_day_halt_or_missing_replay_without_filtering_entry(monkeypatch, halt, status):
    market = sample_day(FRIDAY)
    market.previous[CODE] = Decimal('10')
    tape = market.tapes[CODE]
    tape.anchors = (*tape.anchors[:-1], quote(SIGNAL, 1070))
    tape.path = (1030,) * 45 + (1070,)
    tape.continuous_end = quote(CLOSE_AUCTION - 1, 1070)
    tape.indicative = indicative(price=1070)
    tape.close = quote(CLOSE, 1070, 3_100_000)
    next_day = sample_day(MONDAY)
    del next_day.tapes[CODE]
    if halt:
        next_day.halts[CODE] = [(OPEN, CLOSE)]
    saved = dict(code=CODE, typical_shares=5000, price_fen=1070, reference_fen=1000,
                 band='7+', gain=.07, prices=list(tape.path), volumes=list(tape.path_volume),
                 net_fen=100_000, morning_fen=[1200] * 6)
    group = dict(records=[saved], history_end=str(HISTORY[-1]), activity=ACTIVITY)
    groups = [[dict(group, records=[])], [dict(group, records=[])], [group]]
    monkeypatch.setattr(climate, 'verify_reference', MagicMock())
    monkeypatch.setattr(climate, 'load_market', MagicMock(side_effect=[market, next_day]))
    results, _, _ = climate.simulate(MagicMock(), None, groups, [(reference(FRIDAY), {})],
                                     [dict(codes=[])], OPTIONS, HISTORY + [FRIDAY, MONDAY], inputs()[1], set())
    result = results['holdout']
    assert not result['signals'][0]['frozen']['climate']
    row = result['samples'][0]['records'][0]
    assert row['status'] == status and row['net_fen'] is None and row['morning_fen'] == [None] * 6
    trade = result['accounts']['morning_0955_base']['trades'][0]
    assert trade['auction']['submit'] == '14:58:00'
    assert trade['status'] == status and trade['remaining'] > 0 and not trade['sales']
    assert results['joint']['accounts']['morning_0955_base']['trades'] == [trade]
    joint = results.pop('joint')
    report = dict(joint=joint, groups=results, conditions=[dict(date=FRIDAY, known=100, rising=35)])
    detail = climate_study.daily_rows(report)[0]
    assert detail[5] == CODE and detail[-3] == status and detail[-2] is None
    report['conditions'][0]['rising'] = 34
    with pytest.raises(ValueError, match='第一名'):
        climate_study.daily_rows(report)
