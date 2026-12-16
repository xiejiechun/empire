import csv
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from scripts.overnight import history_paths, multiday, multiday_check, paths
from scripts.overnight.replay import CLOSE, PATH_CLOCKS, SIGNAL, unpack
from tests.test_overnight_1450 import FRIDAY, OPTIONS, archived, quote
from tests.test_overnight_paths import example


def test_previous_session_extends_path_after_cutoff_only_with_valid_prints():
    quotes = [quote(second, 1000, i * 100) for i, second in enumerate(PATH_CLOCKS, 1)]
    quotes.extend([quote(SIGNAL + 300, 1010, 4700), quote(SIGNAL + 301, 1020, 4800),
                   quote(CLOSE, 1030, 4900)])
    _, tape = unpack((*archived(quotes), replace(OPTIONS, auction=True), False))
    bar = (10, 11, 9, Decimal('10.30'), 4900)
    frame = history_paths.full_session(tape, bar, 15)
    assert tape.path == (1000,) * 46
    assert frame['prices'] == (*tape.path, 1010, 1030)
    assert frame['volumes'][-3:] == (4600, 4700, 4900)
    assert frame['missing_opening']
    for bad in [replace(tape, at_1455=None), replace(tape, at_1455=quote(SIGNAL + 239)),
                replace(tape, close=quote(CLOSE, 1029)), replace(tape, close=quote(CLOSE, 1030, 4699))]:
        assert history_paths.full_session(bad, bar, 15) is None


@pytest.mark.parametrize('peak,complete,expected', [
    (1030, True, True), (1030, False, True), (1029, True, False), (1029, False, None), (None, False, None)])
def test_hit_uses_observed_fen_and_does_not_fill_gaps(peak, complete, expected):
    row = dict(peak_fen=peak, next_reference_fen=1000, complete=complete)
    assert multiday.outcome(row, 3) is expected
    assert multiday.outcome(dict(row, next_reference_fen=None), 3) is None


def sample_row(code, hit=True, net=100):
    return dict(example(code, net), bars=[(1000, 1010, 990, 1000, 4800)] * 6,
                next_reference_fen=1000, peak_fen=1030 if hit else 1029, complete=True)


def frame():
    return dict(prices=[1000] * 48, volumes=list(range(100, 4801, 100)))


def test_previous_volume_profile_only_affects_joint_and_no_future_enters_vectors():
    prior = list(range(5))
    library = {d: {'A': frame()} for d in prior}
    row = sample_row('A')
    original = multiday.vectors(row, prior, library)
    row.update(close_fen=999, next_reference_fen=999, peak_fen=990, net_fen=-500)
    assert multiday.vectors(row, prior, library) == original
    library[0]['A']['volumes'][0] = 50
    changed = multiday.vectors(row, prior, library)
    assert changed[:2] == original[:2] and changed[2] != original[2]
    library[4]['A']['prices'][-1] += 1
    with pytest.raises(ValueError, match='收盘价'):
        multiday.vectors(row, prior, library)


def fixtures():
    days = [str(FRIDAY + timedelta(days=i)) for i in range(paths.WINDOW + 7)]
    library = {d: {c: frame() for c in 'ABC'} for d in days}
    samples = []
    for i in range(paths.WINDOW + 1):
        rows = [sample_row('A', i < 4), sample_row('B')]
        if i == paths.WINDOW:
            rows = [sample_row('B'), sample_row('C')]
        samples.append(dict(date=days[i + 5], prior=days[i:i + 5], due=days[i + 6],
                            records=rows, inputs=2, daily=2))
    return samples, library


def test_two_natural_matches_one_slot_and_prior_dates_only():
    samples, library = fixtures()
    signals, labels = multiday.walk(samples, library, 3, 10000)
    signal, = signals
    assert signal['passed']['joint'] == ['B', 'C']
    pick, = signal['frozen']['joint']
    assert pick['code'] == 'B' and pick['hits'] == 4
    assert len({m['date'] for m in pick['matches']}) == 8
    assert all(m['date'] < signal['date'] and m['code'] == 'A' for m in pick['matches'])
    signal['picks'] = {'joint': []}
    counts = multiday.funnel(signals, labels, samples[-1:], 'joint')
    assert counts['multiple'] == 1 and counts['passed'] == 2
    assert counts['chosen'] == 1 and counts['submitted'] == 0
    samples[-1]['records'][0].update(peak_fen=None, net_fen=None)
    rerun, _ = multiday.walk(samples, library, 3, 10000)
    assert rerun[0]['frozen'] == signal['frozen']


@pytest.mark.parametrize('change', [dict(peak_fen=1029), dict(net_fen=-700), dict(peak_fen=None),
                                    dict(net_fen=None)])
def test_no_fallback_to_more_distant_winners(change):
    samples, library = fixtures()
    samples[0]['records'][0].update(change)
    signals, _ = multiday.walk(samples, library, 3, 10000)
    assert all(not picks for picks in signals[0]['frozen'].values())


def test_verify_calendar_before_scoring_and_reject_delayed_labels(monkeypatch):
    samples, library = fixtures()
    actual = [FRIDAY + timedelta(days=i) for i in range(paths.WINDOW + 7)]
    report = dict(primary=history_paths.PRIMARY, samples=samples, lookback=5, library=library)
    monkeypatch.setattr(multiday.paired, 'report_settings', lambda _: OPTIONS)
    monkeypatch.setattr(multiday, 'calendar', lambda *_: actual[5:])
    monkeypatch.setattr(multiday, 'sessions', lambda *_: actual[4::-1])
    samples[-1]['prior'][-1] = samples[-1]['date']
    with pytest.raises(ValueError, match='历史窗口'):
        multiday.study(MagicMock(), None, report)
    samples[0]['due'] = samples[2]['date']
    with pytest.raises(ValueError, match='标签'):
        multiday.walk(samples, library, 3, 10000)


def test_absolute_distance_checks_each_session_and_each_volume_profile():
    row = sample_row('A')
    prior = list(range(5))
    library = {d: {'A': frame()} for d in prior}
    base = multiday_check.profile(row, prior, library)
    assert multiday_check.depth(base, base) == 4
    altered = dict(row, prices=(1051,) * 46)
    assert multiday_check.depth(base, multiday_check.profile(altered, prior, library)) == 0
    altered = dict(row, bars=[row['bars'][0]] + [(1150, 1150, 990, 1000, 4800)] * 5)
    assert multiday_check.depth(base, multiday_check.profile(altered, prior, library)) == 1
    library[2]['A']['volumes'] = [2000] * 47 + [4800]
    assert multiday_check.depth(base, multiday_check.profile(row, prior, library)) == 3
    library[2]['A']['volumes'][-1] = 9601
    assert multiday_check.depth(base, multiday_check.profile(row, prior, library)) == 2


def test_all_history_check_counts_distinct_positive_days_and_exports_one_row_per_day(tmp_path):
    samples, library = fixtures()
    signals, _ = multiday.walk(samples, library, 3, 10000)
    signals[0]['checks'] = {'B': dict(accepted=False, reason='continuous_upper')}
    result = dict(settings=dict(capital=100, count=1), target=3, signals=signals,
                  accounts={multiday.PRIMARY: dict(trades=[])})
    audit = multiday_check.audit(dict(samples=samples, library=library), result)
    assert audit['thresholds'][4]['total'] == 2 and audit['thresholds'][5]['total'] == 0
    assert audit['days_with_matches'] == {20: 2}
    assert audit['days_with_positive_matches'] == {
        4: dict(total=1, actual=dict(known=1, mean=1.0)),
        20: dict(total=1, actual=dict(known=1, mean=1.0)),
    }
    assert audit['strict_hits'] == {4: 2}
    assert audit['matched_pairs']['profile'] == 16
    signals.append(dict(date='2027-01-28', complete=1, counts={'joint': dict(scored=1, passed=0)},
                        frozen={'joint': []}))
    output = tmp_path / 'daily.csv'
    multiday_check.write_daily(output, result, audit['details'])
    with output.open(encoding='utf-8-sig') as stream:
        first, empty = csv.DictReader(stream)
    assert first['自然过关数'] == '2' and first['14:50唯一目标'] == 'B'
    assert first['状态'] == 'continuous_upper'
    assert not empty['14:50唯一目标'] and empty['状态'] == '无目标'


def test_study_splits_on_signal_date_with_real_date_settlement(monkeypatch):
    samples, library = fixtures()
    days = [FRIDAY + timedelta(days=i) for i in range(paths.WINDOW + 8)]
    samples.append(dict(samples[-1], date=str(days[-2]), due=str(days[-1]),
                        prior=[str(day) for day in days[-7:-2]]))
    report = dict(primary=history_paths.PRIMARY, samples=samples, lookback=5, library=library,
                  settings={}, split=str(days[-2]))
    monkeypatch.setattr(multiday.paired, 'report_settings', lambda _: OPTIONS)
    monkeypatch.setattr(multiday, 'calendar', lambda *_: days[5:])
    monkeypatch.setattr(multiday, 'sessions', lambda *_: days[4::-1])

    def simulate(engine, pool, signals, selected, calendar, settings):
        for signal in signals:
            signal['picks'] = signal['frozen']
        equity = [dict(date=d, equity_fen=settings.capital * 100) for d in calendar[1:]]
        return {multiday.PRIMARY: dict(equity=equity, trades=[])}, []

    monkeypatch.setattr(multiday, 'simulate', simulate)
    result = multiday.study(MagicMock(), None, report)
    stats = result['stats'][multiday.PRIMARY]
    assert stats['early']['end'] == days[-2]
    assert stats['later']['start'] == days[-1]
