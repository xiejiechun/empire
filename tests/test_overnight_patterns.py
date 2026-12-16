from dataclasses import replace
from datetime import date
from unittest.mock import MagicMock

import pytest

from scripts.overnight import __main__ as runner
from scripts.overnight.patterns import PatternStudy, closest, curve, outcome, summarize
from scripts.overnight.replay import MORNING_END, OPEN, PATH_CLOCKS, SIGNAL, intraday
from tests.test_overnight_1450 import CODE, OPTIONS, make_market

PEER = '600001.SH'
OTHER = '600002.SH'
DAYS = [date(2026, 12, d) for d in (1, 2, 3, 4, 7, 8, 9)]
SETTINGS = replace(OPTIONS, similarity=True)


def frame_data(points):
    return {1: [t for t, _ in points], 10: [v * 100 for _, v in points], 13: [100] * len(points)}


def test_ten_minute_window_includes_open_excludes_0940_and_auction():
    points = [(OPEN - 1, 1200), (OPEN, 1030), (OPEN + 1, 1010),
              (MORNING_END - 1, 1029), (MORNING_END, 1090)]
    path, high, when, complete = intraday(frame_data(points), 0)
    assert not path and high == 1030 and when == OPEN
    assert not complete
    points = [(t, 1010) for t in range(OPEN, MORNING_END, 60)]
    points.extend([(MORNING_END - 1, 1031), (MORNING_END, 1100)])
    assert intraday(frame_data(points), 0)[1:] == (1031, MORNING_END - 1, True)


def test_shape_asof_covers_both_sessions_and_rejects_missing_or_stale():
    assert len(PATH_CLOCKS) == 46
    assert PATH_CLOCKS[0] == OPEN + 300
    assert PATH_CLOCKS[24] - PATH_CLOCKS[23] == 95 * 60
    assert PATH_CLOCKS[-1] == SIGNAL
    data = [(t - 60, 1000 + i) for i, t in enumerate(PATH_CLOCKS)]
    data.extend([(SIGNAL, 999), (SIGNAL + 1, 1200)])
    assert intraday(frame_data(data), 0)[0] == (*range(1000, 1045), 999)
    data[2] = (PATH_CLOCKS[2] - 61, 1002)
    assert intraday(frame_data(data), 0)[0] == ()


def test_three_percent_exact_threshold_two_bases_and_unknown_misses():
    market = make_market()
    market.previous[CODE] = 10
    market.open_prices[CODE] = 1010
    tape = market.tapes[CODE]
    tape.peak, tape.peak_second, tape.early_mark = 1030, OPEN + 1, 990
    reference = outcome(market, CODE, 'reference')
    assert reference['hit'] and reference['missing_auction']
    assert reference['mark_return'] == pytest.approx(-0.01)
    assert outcome(market, CODE, 'open')['hit'] is None
    tape.morning_complete = True
    assert outcome(market, CODE, 'open')['hit'] is False
    tape.peak = 1029
    assert outcome(market, CODE, 'reference')['hit'] is False
    market.actions[CODE] = 1, 0, 0, 0
    assert outcome(market, CODE, 'reference')['hit'] is True
    missing = outcome(market, OTHER, 'reference')
    assert missing['hit'] is None
    assert summarize([reference, missing])['rate'] == 1
    assert summarize([missing])['rate'] is None


def test_closest_excludes_self_scales_prices_and_breaks_ties_by_code():
    p = [1000 + i for i in range(46)]
    percent, x = curve(p, 1000)
    assert curve([2 * value for value in p], 2000) == (percent, x)
    _, flat = curve([1000] * 46, 1000)
    assert closest(CODE, x, {CODE: {'vector': x}}) is None
    choices = {CODE: {'vector': x}, OTHER: {'vector': flat}, PEER: {'vector': flat}}
    distance, peer = closest(CODE, x, choices)
    assert distance > 0 and peer == PEER


def synthetic_day(day):
    market = make_market(day)
    market.coverage = dict(replay=3, missing_auction=3, missing_replay=[], extra_replay=[])
    for i, code in enumerate((CODE, PEER, OTHER)):
        market.previous[code] = 10
        market.open_prices[code] = 1000
        market.listings[code] = date(2005, 1, 1)
        # Only PEER is a winner. CODE is its closest other path.
        prices = tuple(1000 + (1 if i < 2 else -1) * j for j in range(46))
        market.tapes[code] = replace(market.tapes[CODE], path=prices,
                                     peak=1040 if code == PEER else 1010,
                                     peak_second=OPEN + 120, morning_complete=True,
                                     early_mark=1000)
    return market


def test_no_peeking_and_window_rolls_only_after_next_morning():
    study = PatternStudy()
    for day in DAYS[:5]:
        market = synthetic_day(day)
        study.observe(market)
    with pytest.raises(ValueError, match='学习期不足'):
        study.predict(market, SETTINGS)
    market = synthetic_day(DAYS[5])
    study.observe(market)
    info, picks = study.predict(market, SETTINGS)
    assert info['training_dates'] == DAYS[:5]
    selected = picks['reference'][0]
    assert selected['code'] == CODE and selected['distance'] == 0
    matches = selected['matches']
    assert len({p['path_date'] for p in matches}) == 3
    assert all(p['code'] == PEER and p['path_date'] < p['label_date'] <= market.day for p in matches)
    assert study.report()['validation'] == []
    tomorrow = synthetic_day(DAYS[6])
    del tomorrow.tapes[CODE]
    study.observe(tomorrow, picks, last=True)
    assert selected['code'] == CODE
    report = study.report()
    assert report['summary']['reference']['total'] == 1
    assert report['summary']['reference']['known'] == 0
    assert report['last_day_retrospective']['reference']['pairs'][0]['peer'] == CODE
    assert study.predict(tomorrow, SETTINGS)[0]['training_dates'] == DAYS[1:6]
    with pytest.raises(ValueError, match='递增'):
        study.observe(tomorrow)


def test_insufficient_distinct_days_do_not_create_matches():
    study = PatternStudy()
    for day in DAYS[:6]:
        market = synthetic_day(day)
        if day in DAYS[1:4]:
            market.tapes[PEER].peak = 1000
        study.observe(market)
    _, picks = study.predict(market, SETTINGS)
    assert not picks['reference'] and not picks['open']
    assert picks['liquidity']


@pytest.mark.parametrize('select_only', [False, True])
def test_replay_entry_learning_days_have_no_orders(monkeypatch, select_only):
    days = DAYS[5:6] if select_only else DAYS[5:]
    monkeypatch.setattr(runner, 'calendar', lambda *args: days)
    monkeypatch.setattr(runner, 'sessions', lambda *args: list(reversed(DAYS[:5])))
    calls = []

    def load(conn, pool, day, held, settings):
        calls.append((day, held))
        market = synthetic_day(day)
        if day == DAYS[-1]:
            market.tapes[CODE].peak = 1050
            market.tapes[CODE].exits = []
        return market

    monkeypatch.setattr(runner, 'load_market', load)
    report = runner.simulate(MagicMock(), None, days[0], days[0], SETTINGS, select_only)
    assert len(report['signals']) == 1
    assert report['signals'][0]['picks']['reference'][0]['code'] == CODE
    assert [d for d, _ in calls] == DAYS[:5] + days
    if select_only:
        assert report['accounts'] == {} and 'pending' not in report
    else:
        assert CODE in calls[-1][1]
        assert report['pending']['date'] == DAYS[-1]
        account = report['accounts']['reference']
        assert len(account['equity']) == 1
        assert account['summary']['orders'] == 1
        assert account['summary']['unsold_shares'] > 0
        assert report['study']['summary']['reference']['hits'] == 1
