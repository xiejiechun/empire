from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from math import dist
from unittest.mock import MagicMock

import pytest

from scripts.overnight import continuation, path_exits, path_outcomes, paths, risk, strength
from scripts.overnight.replay import (
    CLOSE,
    CLOSE_AUCTION,
    DEADLINE,
    OPEN,
    RECHECK,
    SIGNAL,
    observed_high,
)
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, quote
from tests.test_overnight_risk import OPTIONS, indicative, sample_day


@pytest.mark.parametrize('price,expected', [
    (999, 'negative'), (1000, '0-1'), (1010, '1-3'), (1029, '1-3'),
    (1030, '3-5'), (1050, '5-7'), (1070, '7+')])
def test_gain_cutoffs_are_inclusive_at_exact_fen(price, expected):
    assert paths.band(price, 1000) == expected


def example(code, net=100, *, price=1030, size=100, filled=True):
    return dict(code=code, prices=(price,) * 46, volumes=tuple(size * n for n in range(1, 47)),
                gain=(price - 1000) / 1000, typical_shares=5000, price_fen=price, reference_fen=1000,
                limit_fen=price + 10, band=paths.band(price, 1000),
                net_fen=net, value_fen=9900 if filled else None)


def histories(rows, n=8):
    return [paths.examples(FRIDAY - timedelta(days=n - i), rows, 10000) for i in range(n)]


def test_price_and_volume_can_disagree_without_looking_at_outcomes():
    query = example('Q')
    price_twin = example('A', -200, size=200)
    volume_twin = example('B', 100, price=1031)
    assert dist(paths.vectors(query)[1], paths.vectors(price_twin)[1]) == pytest.approx(1)
    history = histories([query, price_twin, volume_twin, example('C', 9000, price=1029)])
    choices = paths.rank([query], history, 0.03, True, 5)
    matched = choices['positive'][0]['matches']
    assert len({m['date'] for m in matched}) == 8
    assert all(m['code'] == 'B' and m['date'] < FRIDAY for m in matched)
    assert choices['price'][0]['score'] == pytest.approx(-0.02)
    assert choices['joint'][0]['score'] == pytest.approx(0.01)
    assert not choices['five'] and choices['one'] == choices['positive']
    query.update(net_fen=-9000, hit=False, later_fen=[100], close_fen=800, close_band='negative')
    assert paths.rank([query], history, 0.03, True, 5) == choices
    inactive = paths.rank([query], history, 0.03, False, 5)
    assert not inactive['positive'] and inactive['ungated'] == choices['positive']


def test_no_self_matching_backfill_or_positive_selection_from_missing_labels():
    query = example('Q')
    assert paths.prediction(query, histories([query]), 1) is None
    assert paths.prediction(query, histories([example('A')], 7), 1) is None
    unknown = histories([example('A', None), example('B', price=1032)])
    assert paths.prediction(query, unknown, 1) is None
    unfilled = histories([example('A', None, filled=False), example('B', price=1032)])
    picks = paths.rank([query], unfilled, 0.03, True, 5)
    assert picks['joint'][0]['score'] == 0 and not picks['positive']


def test_highest_band_is_split_before_top_n_without_post_close_fields():
    near = example('A', price=1089)
    near.update(prices=(1100,) * 45 + (1089,), typical_shares=4600)
    below = example('B', price=1070)
    below['prices'] = (1100,) * 45 + (1070,)
    lower = example('C', price=1069)
    selected = strength.select([below, lower, near], 1)
    assert selected['near'] == selected['heavy'] == selected['all']
    assert selected['near'][0]['code'] == 'A'
    assert selected['below'] == selected['light']
    assert selected['light'][0]['code'] == 'B'
    below.update(close_fen=990, status='limit_locked')
    near.update(close_fen=999, hit=False)
    lower.update(close_fen=1190, hit=True)
    assert strength.select([near, below, lower], 1) == selected


def test_sensitivity_checks_change_one_cutoff_and_strict_drawdown():
    six = example('six', price=1060)
    six['prices'] = (1080,) * 45 + (1060,)
    eight = example('eight', price=1080)
    eight['prices'] = (1095,) * 45 + (1080,)
    half = example('half', price=1194)
    half['prices'] = (1200,) * 45 + (1194,)
    selected = strength.select([six, eight, half], 5)
    assert [row['code'] for row in selected['six']] == ['eight', 'six']
    assert selected['half'] == selected['eight'] == selected['below']
    assert [row['code'] for row in selected['below']] == ['eight']
    assert [row['code'] for row in selected['near']] == ['half']
    assert not selected['deep']


def test_observed_high_uses_intrabar_frame_excludes_auction_and_future():
    data = {1: [OPEN - 1, OPEN, OPEN + 7, OPEN + 9, SIGNAL, SIGNAL + 1],
            10: [130000, 120000, 110000, 108000, 107000, 115000], 13: [40, 0, 50, 60, 70, 80]}
    assert observed_high(data, 0) == 1100
    data[10][4] = 112000
    assert observed_high(data, 0) == 1120


def test_limit_splits_use_tick_high_before_rank_and_exclude_locked_even_if_close_is_lower():
    def stock(code, price, upper, peak):
        return dict(example(code, price=price), upper_fen=upper, high_1450_fen=peak,
                    prices=(price + 12,) * 45 + (price,), close_fen=1060)

    locked = stock('locked', 1100, 1100, 1100)
    opened = stock('opened', 1086, 1100, 1100)
    clean = stock('clean', 1085, 1200, 1098)
    unknown = stock('unknown', 1084, 1100, None)
    picks = strength.select([locked, opened, clean, unknown], 1)
    assert picks['below'] == picks['reopened']
    assert picks['reopened'][0]['code'] == 'opened'
    assert picks['untouched'][0]['code'] == 'clean'
    assert not strength.select([unknown], 1)['untouched']
    assert 'room' not in strength.limit_groups(dict(price_fen=1089, upper_fen=1100, high_1450_fen=1100))
    assert 'room' in strength.limit_groups(dict(price_fen=1088, upper_fen=1100, high_1450_fen=1100))
    assert all(not group for group in strength.select([locked], 1).values())


def test_old_samples_recover_intraday_limit_from_replay_only_and_detect_mismatch():
    market = sample_day(FRIDAY)
    tape = market.tapes[CODE]
    tape.high_1450 = 1099
    row = paths.sample(market, dict(code=CODE, price_fen=1000, limit_fen=1010, typical_shares=5000))
    row.pop('upper_fen')
    row.pop('high_1450_fen')
    row.update(prices=list(tape.path), volumes=list(tape.path_volume))
    strength.verify_signal(market, row)
    assert row['upper_fen'] == row['high_1450_fen'] == 1099
    tape.high_1450 -= 1
    with pytest.raises(ValueError, match='触板'):
        strength.verify_signal(market, row)


def test_pre_submit_veto_uses_only_early_indication_and_never_backfills():
    market = sample_day(FRIDAY)
    tape = market.tapes[CODE]
    tape.continuous_end = quote(CLOSE_AUCTION - 1)
    tape.indicative = indicative(price=1080)
    result = strength.submission_check(market, CODE, OPTIONS)
    assert result['accepted'] and result['indicative_fen'] == 1080
    tape.close = quote(CLOSE, 1099)
    assert strength.submission_check(market, CODE, OPTIONS) == result
    for q, reason in [(indicative(price=1099), 'indicative_upper'),
                      (indicative(RECHECK + 1), 'missing_or_stale'),
                      (indicative(RECHECK - 16), 'missing_or_stale'),
                      (quote(RECHECK), 'ambiguous_indication')]:
        tape.indicative = q
        assert strength.submission_check(market, CODE, OPTIONS)['reason'] == reason
    tape.indicative = indicative()
    tape.continuous_end = quote(CLOSE_AUCTION, 1000)
    assert strength.submission_check(market, CODE, OPTIONS)['reason'] == 'stale_continuous'
    tape.continuous_end = replace(quote(CLOSE_AUCTION - 1), asks=())
    assert strength.submission_check(market, CODE, OPTIONS)['reason'] == 'empty_book'
    tape.continuous_end = quote(CLOSE_AUCTION - 1, 1099)
    picks = dict(below=[dict(code=CODE)], untouched=[dict(code=CODE)], all=[dict(code=CODE)])
    checks = strength.confirm(market, picks, OPTIONS)
    assert checks[CODE]['reason'] == 'continuous_upper'
    assert picks['below'] and not picks['checked'] and not picks['strict']


def test_upper_counts_distinguish_legacy_reports_from_zero_and_reject_conflicting_evidence():
    first = dict(date='2026-07-06')
    second = dict(date='2026-07-07')
    records = [dict(code=CODE)]
    report = dict(coverage=[first, second, dict(date='2026-07-08')],
                  samples=[dict(day, records=records) for day in (first, second)])
    assert strength.upper_counts(report, OPTIONS) is None
    first['at_upper_1450'] = []
    with pytest.raises(ValueError, match='缺日'):
        strength.upper_counts(report, OPTIONS)
    second['at_upper_1450'] = [dict(code='600001.SH', upper_fen=1100, age_seconds=2)]
    assert strength.upper_counts(report, OPTIONS) == {'2026-07-06': 0, '2026-07-07': 1}
    second['at_upper_1450'][0]['code'] = CODE
    with pytest.raises(ValueError, match='冲突'):
        strength.upper_counts(report, OPTIONS)


def test_same_day_uses_all_signals_cash_for_missed_orders_and_keeps_unknown_separate():
    below = example('A', net=300, price=1070)
    below['prices'] = (1100,) * 45 + (1070,)
    near = example('B', net=-500, price=1080)
    missed = example('C', net=None, filled=False, price=1085)
    records = [below, near, missed]
    means = strength.same_day(records, 10000)
    assert means['below'] == 0.03 and means['near'] == -0.025
    near['net_fen'] = None
    assert strength.same_day(records, 10000) == {'below': 0.03}


def test_concentration_removes_two_best_days_by_return_and_preserves_signal_dates():
    signals = [dict(date=d) for d in ['first', 'second', 'third', 'fourth']]
    account = dict(equity=[dict(equity_fen=v) for v in [110, 99, 99, 119]])
    result = strength.concentration(account, signals, 100)
    assert [r['date'] for r in result['best_days']] == ['fourth', 'first']
    assert result['without_best_two'] == pytest.approx(-0.10)


def test_morning_uses_exclusive_cutoff_and_consecutive_volume_deltas():
    tape = sample_day(MONDAY).tapes[CODE]
    tape.exits = [quote(OPEN, 1000, 80), quote(OPEN + 299, 1011, 120), quote(OPEN + 300, 1020, 130),
                  quote(OPEN + 599, 1025, 180), quote(OPEN + 899, 1010, 200),
                  quote(OPEN + 1499, 1005, 350), quote(DEADLINE - 1, 1007, 400), quote(DEADLINE, 999, 800)]
    curve = path_outcomes.morning(tape, 15)
    assert curve['first_fen'] == 1000
    assert curve['morning_fen'] == [1011, 1025, 1010, None, 1005, 1007]
    assert curve['morning_shares'] == [120, 60, 20, None, None, 50]
    assert path_outcomes.morning(None, 15)['morning_shares'] == [None] * 6


def test_missing_next_session_or_share_action_does_not_erase_the_order():
    market = sample_day(FRIDAY)
    row = dict(code=CODE, price_fen=1000, reference_fen=1000)
    for missing in (True, False):
        probes = path_outcomes.orders(market, [row], OPTIONS, MONDAY)
        following = sample_day(MONDAY)
        if missing:
            del following.tapes[CODE]
        else:
            following.actions[CODE] = (Decimal('0'), Decimal('0.3'), 0, 0)
        continuation.settle_samples(following, probes, [row])
        assert row['status'] == ('missing_replay' if missing else 'share_action_unknown')
        assert row['remaining'] > 0 and row['net_fen'] is None
        assert row['value_fen'] > 0


@pytest.mark.parametrize('volume,expected', [(320, 'fading'), (500, 'steady_or_rising')])
def test_morning_exit_respects_signal_delay_matched_quantity_and_replay_version(volume, expected):
    row = dict(code=CODE, price_fen=1000, reference_fen=1000)
    probes = path_outcomes.orders(sample_day(FRIDAY), [row], OPTIONS, MONDAY)
    market = sample_day(MONDAY)
    tape = market.tapes[CODE]
    tape.exits = [quote(OPEN + 299, 1020, 100), quote(OPEN + 599, 1030, 300),
                  quote(OPEN + 899, 1010, volume), quote(OPEN + 929, 1080, 510),
                  quote(OPEN + 930, 1020, 520), quote(OPEN + 1500, 1000, 800)]
    continuation.settle_samples(market, probes, [row])
    trade = probes[CODE].orders[0]
    result = path_exits.compare(market, trade, row, OPTIONS)
    assert result['signal'] == expected and result['difference_fen'] > 0
    assert result['ready'] == result['sales'][0]['time'] == '09:45:30'
    assert result['shares'] == trade['buy']['shares'] == result['sales'][0]['shares']
    assert trade['sales'][0]['time'] == '09:55:00'
    row['morning_shares'][2] = None
    assert path_exits.condition(row) == 'unknown'
    with pytest.raises(ValueError, match='不一致'):
        path_exits.compare(market, trade, row, OPTIONS)


def test_rolling_entry_matches_select_only_and_keeps_following_day_out_of_signal(monkeypatch):
    days = [FRIDAY - timedelta(days=i) for i in reversed(range(21))] + [MONDAY]
    history = MagicMock()
    history.days = [(days[0] - timedelta(days=60), {})]
    codes = sorted(sample_day(FRIDAY).tapes)
    history.shortlist.return_value = ({'turnover': codes}, {k: dict(typical_shares=5000) for k in codes})

    def seed(engine, start, end, only, split, warmup):
        assert warmup == 20
        return FRIDAY, days[:-1] if only else days, days[0] - timedelta(days=1), history

    def load(conn, pool, day, held, settings, *, subset, previous):
        market = sample_day(day)
        market.previous = dict.fromkeys(codes, Decimal('9.65'))
        if day == FRIDAY:
            market.tapes[CODE].close = quote(CLOSE, 1050, 3_100_000)
        if day == MONDAY:
            assert CODE in held
            market.tapes[CODE].peak = 1100
            market.tapes[CODE].peak_second = OPEN + 5
        return market

    monkeypatch.setattr(risk, 'calendar_and_history', seed)
    monkeypatch.setattr(continuation, 'daily_bars', lambda *args: {})
    monkeypatch.setattr(continuation, 'load_market', load)
    inputs = (MagicMock(), None, FRIDAY, FRIDAY, replace(OPTIONS, count=1))
    report = continuation.simulate(*inputs, False)
    only = continuation.simulate(*inputs, True)
    continuation.print_report(report)
    signal = report['signals'][0]
    assert signal['picks'] == only['signals'][0]['picks']
    assert len(only['samples']) == 20 and not only['accounts']
    assert signal['training_start'] == days[0] and signal['training_end'] < FRIDAY
    assert signal['picks']['positive'][0]['code'] == CODE
    sample = report['samples'][-1]['records'][0]
    assert sample['hit'] and sample['band'] == '3-5' and sample['close_band'] == '7+'
    assert sample['status'] == 'over_limit' and sample['value_fen'] is None
    assert report['comparison']['full']['stats'][continuation.PRIMARY]['bought'] == 0
    assert report['pending']['date'] == MONDAY
    with pytest.raises(ValueError, match='门槛'):
        continuation.simulate(*inputs, True, gain=float('nan'))
