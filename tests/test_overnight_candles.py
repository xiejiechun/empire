from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from scripts.overnight import candle_study, candles, observe, signals
from scripts.overnight.replay import CLOSE_AUCTION, SIGNAL
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, quote
from tests.test_overnight_paths import example
from tests.test_overnight_risk import OPTIONS, indicative, sample_day

HISTORY = [FRIDAY - timedelta(days=k) for k in range(20, 0, -1)]


def inputs():
    row = example(CODE, price=1030)
    bars = {(d, CODE): (Decimal('9.90'), Decimal('10.29'), Decimal('9.8'), Decimal('10'), 5000)
            for d in HISTORY}
    return row, bars


def test_daily_features_cut_off_before_today_and_never_bridge_a_gap_or_ex_date():
    row, bars = inputs()
    daily, status = candles.features(row, FRIDAY, HISTORY, bars, set())
    assert status == 'ok' and daily['breakout'] and not daily['volume'] and not daily['breakvol']
    assert daily['bullish'] and daily['morning'] and not daily['trend']
    assert daily['high20'] == 1029 and daily['gain5'] == 0
    assert daily['upper_wick'] == pytest.approx(29 / 49)
    row.update(hit=True, next_reference_fen=500, net_fen=99999, later_fen=[2000])
    bars[FRIDAY, CODE] = (9, 22, 7, 12, 1_000_000)
    assert candles.features(row, FRIDAY, HISTORY, bars, set()) == (daily, status)
    assert candles.features(row, FRIDAY, HISTORY, bars, {(MONDAY, CODE)})[0] == daily
    for d in (FRIDAY, HISTORY[0]):
        assert candles.features(row, FRIDAY, HISTORY, bars, {(d, CODE)}) == (None, 'ex_date')
    with pytest.raises(ValueError, match='20 根'):
        candles.features(row, FRIDAY, HISTORY[1:] + [FRIDAY], bars, set())
    del bars[HISTORY[3], CODE]
    assert candles.features(row, FRIDAY, HISTORY, bars, set()) == (None, 'gap')


def test_strict_breakout_and_inclusive_volume_threshold():
    row, bars = inputs()
    row['volumes'] = (*row['volumes'][:-1], 5000)
    bars[HISTORY[-1], CODE] = (10, Decimal('10.30'), 10, 10, 5000)
    daily, _ = candles.features(row, FRIDAY, HISTORY, bars, set())
    assert daily['volume'] and not daily['breakout'] and not daily['breakvol']
    bars[HISTORY[-1], CODE] = (10, 10, 10, 10, 5000)
    daily, _ = candles.features(row, FRIDAY, HISTORY, bars, set())
    assert daily['breakvol'] and daily['upper_wick'] is None
    row['typical_shares'] += 1
    with pytest.raises(ValueError, match='前收'):
        candles.features(row, FRIDAY, HISTORY, bars, set())


def test_observation_has_no_limit_assumption_or_buy_and_keeps_missing_next_morning():
    market = sample_day(FRIDAY)
    market.rates.clear()
    market.previous[CODE] = Decimal('10')
    tape = market.tapes[CODE]
    tape.anchors = (*tape.anchors[:-1], quote(SIGNAL, 1030))
    tape.path = (*tape.path[:-1], 1030)
    profiles = {CODE: dict(typical_shares=5000)}
    rows, info = observe.observe(market, [CODE, 'missing'], profiles, OPTIONS)
    assert len(rows) == 1 and info['missing'] == ['missing']
    assert 'limit_fen' not in rows[0] and rows[0]['band'] == '3-5'
    with pytest.raises(KeyError):
        signals.factors(CODE, tape.anchors, market, OPTIONS)
    tape.anchors = (*tape.anchors[:-1], quote(SIGNAL, 1090))
    assert not observe.observe(market, [CODE], profiles, OPTIONS)[0]
    tape.anchors = (*tape.anchors[:-1], replace(quote(SIGNAL, 1050), asks=()))
    assert not observe.observe(market, [CODE], profiles, OPTIONS)[0]
    market.tapes.clear()
    observe.resolve(market, rows, OPTIONS)
    assert rows[0]['missing_replay'] and rows[0]['hit'] is None
    assert rows[0]['morning_fen'] == [None] * 6


def test_single_order_never_replaces_vetoed_name_and_excludes_limit_price():
    row, bars = inputs()
    daily, _ = candles.features(row, FRIDAY, HISTORY, bars, set())
    row.update(daily=daily, upper_fen=1100)
    other = dict(row, code='600001.SH', gain=0.04, price_fen=1040)
    locked = dict(row, code='600002.SH', gain=0.1, price_fen=1100)
    picks = candles.shortlist([row, other, locked], 3)
    assert picks['gain'][0]['code'] == other['code'] and not picks['breakvol']
    assert not candles.shortlist([row], 4)['gain']
    market = sample_day(FRIDAY)
    tape = market.tapes[CODE]
    tape.continuous_end = quote(CLOSE_AUCTION - 1, 1030)
    tape.indicative = indicative(price=1029)
    market.tapes[other['code']] = tape
    confirmed, checks = candles.submission(market, picks, OPTIONS)
    assert not confirmed['gain'] and checks[other['code']]['reason'] == 'weaker_than_signal'
    tape.indicative = indicative(price=1030)
    assert candles.submission(market, picks, OPTIONS)[0]['gain'] == picks['gain']


def test_previous_strategy_checks_the_original_first_name_before_any_daily_filter():
    row, bars = inputs()
    daily, _ = candles.features(row, FRIDAY, HISTORY, bars, set())
    first = dict(example(CODE, price=1080), prices=[1100] * 45 + [1080],
                 daily=None, linked=False, fading=True, upper_fen=1100)
    second = dict(first, code='600002.SH', gain=0.07, daily=daily)
    selected = candles.original_first([first, second])
    assert selected['first'][0]['code'] == CODE
    assert not selected['firstvalid'] and not selected['firstbreak']
    assert candles.shortlist([first, second], 7)['breakout'][0]['code'] == second['code']


def test_predicts_before_adding_current_day_and_preserves_unknown_votes():
    row, bars = inputs()
    daily, _ = candles.features(row, FRIDAY, HISTORY, bars, set())
    row.update(daily=daily, hit=False)
    samples = [dict(date=str(day), records=[dict(row, code='other', hit=(i < 4)), dict(row, hit=True)])
               for i, day in enumerate(HISTORY)]
    samples.append(dict(date=str(FRIDAY), records=[row]))
    before = candle_study.predictions(samples)
    assert before['known'] == 1 and before['brier']['joint'] == 0.25
    vote = before['forecasts'][0]['joint']
    assert len(vote['matches']) == 8 and all(c != CODE and d < str(FRIDAY) for d, c in vote['matches'])
    row.update(hit=None, close_fen=100, net_fen=-999)
    after = candle_study.predictions(samples)
    assert not after['known'] and after['forecasts'][0]['joint'] == vote
    samples[0]['records'][0]['hit'] = None
    assert not candle_study.predictions(samples)['scored']


def test_periods_do_not_overlap_and_groups_do_not_mix_different_markets_or_gain_bands():
    row, bars = inputs()
    daily, _ = candles.features(row, FRIDAY, HISTORY, bars, set())
    first = dict(row, daily=daily, hit=True, next_reference_fen=1000, morning_fen=[1030] * 6)
    second = dict(first, code='000001.SZ', daily=dict(daily, breakout=False), hit=False, morning_fen=[990] * 6)
    samples = [dict(date='2026-07-06', records=[first, second])]
    assert candle_study.matched(samples, 'breakout', False)['change'] == pytest.approx(.04)
    assert not candle_study.matched(samples, 'breakout', True)['days']
    second['band'] = '5-7'
    assert not candle_study.matched(samples, 'breakout', False)['days']
    with pytest.raises(ValueError, match='分离'):
        candle_study.compare(dict(observe_only=True, samples=[dict(due='2026-07-07')]),
                             dict(observe_only=False, samples=samples))
    with pytest.raises(ValueError, match='完整'):
        candles.study(MagicMock(), None, dict(primary='unknown'))
