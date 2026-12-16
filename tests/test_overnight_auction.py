from dataclasses import replace
from datetime import date
from unittest.mock import MagicMock

import pytest

from scripts.overnight import __main__ as runner
from scripts.overnight import paired
from scripts.overnight.auction import AuctionAccount, attempts, limit_order, uncross
from scripts.overnight.replay import CLOSE, DEADLINE, OPEN, SIGNAL, Settings
from scripts.overnight.validation import compare
from scripts.overnight.volume import MODELS, VolumeStudy, net_label
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, OPTIONS, make_market, quote
from tests.test_overnight_patterns import DAYS, synthetic_day

CONFIG = replace(OPTIONS, auction=True)
ROW = dict(code=CODE, price_fen=1000)
BUDGET = CONFIG.capital * 100


def call_market(day=FRIDAY):
    market = make_market(day)
    tape = market.tapes[CODE]
    tape.pre_close = quote(CLOSE - 9, 1009, 3_000_000)
    tape.close = quote(CLOSE, 1000, 3_100_000)
    return market


def enter(policy='trail'):
    account = AuctionAccount(CONFIG, policy)
    account.enter(call_market(), [ROW], MONDAY)
    return account


def test_size_uses_limit_and_fee_before_print_and_incremental_volume_only():
    market = call_market()
    request = limit_order(market, ROW, BUDGET, CONFIG)
    assert request == dict(submit='14:58:00', limit_fen=1010, requested=900)
    tape = market.tapes[CODE]
    tape.entry = quote(CLOSE - 120, 900, 2000)
    tape.close = quote(CLOSE + 2, 1003, 3_025_000)
    fill, status = uncross(market, CODE, request, CONFIG)
    assert status == 'bought' and fill['levels_fen'] == [(1003, 200)]
    assert request['partial'] and request['cross_volume'] == 25000
    assert request['base_time'] == '14:59:51' and request['cross_time'] == '15:00:02'
    assert fill['time'] == '15:00:02' and fill['cash_delta_fen'] == -201142


@pytest.mark.parametrize('change, status', [
    (dict(pre_close=None), 'missing_auction_base'),
    (dict(pre_close=quote(CLOSE - 16)), 'missing_auction_base'),
    (dict(close=quote(CLOSE - 1)), 'missing_cross'),
    (dict(close=quote(CLOSE + 16)), 'missing_cross'),
    (dict(close=quote(CLOSE + 300)), 'missing_cross'),
    (dict(close=quote(CLOSE, 1001, 3_000_000)), 'no_cross_volume'),
    (dict(close=quote(CLOSE, 1001, 3_009_999)), 'insufficient_cross'),
    (dict(close=quote(CLOSE, 1001, 2_000_000)), 'invalid_cross'),
    (dict(close=quote(CLOSE, 1010, 3_100_000)), 'queue_unknown'),
    (dict(close=quote(CLOSE, 1011, 3_100_000)), 'over_limit'),
    (dict(close=quote(CLOSE, 1099, 3_100_000)), 'limit_locked'),
])
def test_no_fills_at_indicative_quotes_or_unprovable_cross(change, status):
    market = call_market()
    market.tapes[CODE] = replace(market.tapes[CODE], **change)
    req = limit_order(market, ROW, BUDGET, CONFIG)
    assert uncross(market, CODE, req, CONFIG) == (None, status)


def test_cap_at_exchange_limit_and_suspend_at_submission():
    market = call_market()
    request = limit_order(market, dict(code=CODE, price_fen=1098), BUDGET, CONFIG)
    assert request['limit_fen'] == 1099
    market.halts[CODE] = {(CLOSE - 121, CLOSE - 119)}
    assert uncross(market, CODE, request, CONFIG) == (None, 'suspended')


def test_signal_at_upper_cannot_buy_even_if_the_close_reopens():
    market = call_market()
    tape = market.tapes[CODE]
    upper = market.limits(CODE)[1]
    tape.anchors = (*tape.anchors[:2], quote(SIGNAL, upper))
    for price in (upper, upper - 1):
        order = limit_order(market, dict(code=CODE, price_fen=price), BUDGET, CONFIG)
        assert order['submit'] is None and order['requested'] == 0
        assert uncross(market, CODE, order, CONFIG) == (None, 'signal_at_upper')


@pytest.mark.parametrize('bid,reason', [(1014, 'pullback'), (985, 'stop')])
def test_dynamic_signal_observes_bid_and_sells_only_after_delay(bid, reason):
    account = enter()
    market = call_market(MONDAY)
    market.tapes[CODE].exits = [
        quote(OPEN - 1, 950), quote(OPEN, 1020), quote(OPEN + 1, 1015),
        quote(OPEN + 3, bid), quote(OPEN + 12, 1080), quote(OPEN + 14, 1001),
        quote(OPEN + 20, 1090)]
    account.morning(market)
    trade = account.orders[0]
    assert trade['exit_reason'] == reason and trade['trigger_time'] == '09:30:03'
    assert trade['peak_bid_fen'] == 1020 and trade['ready'] == '09:30:13'
    assert trade['sales'][0]['time'] == '09:30:14'
    assert trade['sales'][0]['levels_fen'][0][0] == 1001
    assert trade['net_fen'] == account.cash - BUDGET


@pytest.mark.parametrize('policy, minute', [('0935', 5), ('0945', 15), ('0955', 25), ('trail', 25)])
def test_deadline_and_partial_exit_do_not_spend_duplicate_depth(policy, minute):
    account = enter(policy)
    market = call_market(MONDAY)
    start = OPEN + 60 * minute
    first = replace(quote(start), bids=((999, 800),))
    market.tapes[CODE].exits = [quote(start - 1), first, replace(first, second=start + 60), quote(DEADLINE)]
    account.morning(market)
    trade = account.orders[0]
    assert trade['status'] == 'partial' and trade['remaining'] == 700
    assert len(trade['sales']) == 1


def test_missing_frame_can_retry_next_minute_and_skip_stale_minutes():
    quotes = [quote(OPEN + i) for i in (3, 8, 31, 32, 60, 81, 251, 252, 287, 1800)]
    assert [q.second - OPEN for q in attempts(quotes, OPEN + 10, 15)] == [60, 251]


@pytest.mark.parametrize('suspended', [True, False])
def test_unobserved_tomorrow_never_cancels_a_fill(suspended):
    account = enter()
    market = call_market(MONDAY)
    market.tapes.clear()
    if suspended:
        market.halts[CODE] = {(OPEN, DEADLINE)}
    account.morning(market)
    report = account.report()
    trade = report['trades'][0]
    assert trade['status'] == ('suspended' if suspended else 'missing_replay')
    assert report['summary']['bought'] == 1 and report['summary']['unsold_shares'] == 900
    assert report['equity'][0]['stale_marks'] == [CODE]


def test_net_training_needs_complete_single_shot_and_counts_costs():
    order = enter().orders[0]['buy']
    market = call_market(MONDAY)
    tape = market.tapes[CODE]
    assert net_label(market, CODE, order, CONFIG) is None
    tape.bid_0935 = replace(quote(OPEN + 300), bids=((1000, 3200),))
    assert net_label(market, CODE, order, CONFIG) is None
    tape.bid_0935 = quote(OPEN + 300)
    assert net_label(market, CODE, order, CONFIG) < 0


def price_day(day, volume=100):
    market = synthetic_day(day)
    for tape in market.tapes.values():
        tape.path_volume = tuple((i + 1) * volume for i in range(len(tape.path)))
        tape.pre_close = quote(CLOSE - 5, 1000, 2_000_000)
        tape.close = quote(CLOSE + 1, 1000, 2_150_000)
        tape.bid_0935 = quote(OPEN + 300)
        tape.exits = [quote(OPEN + i * 60) for i in (5, 15, 25)]
    return market


def test_trained_rank_uses_only_prior_days_and_no_closing_information():
    def run(close):
        study = VolumeStudy(CONFIG)
        for i, day in enumerate(DAYS[:6]):
            market = price_day(day)
            if i == 5:
                for tape in market.tapes.values():
                    tape.close = close
                    tape.anchors = (*tape.anchors[:2], replace(tape.anchors[-1], volume=10000))
            study.observe(market)
            info, picks = study.predict(market, CONFIG)
            if i < 5:
                assert not picks
        return info, picks

    info, picks = run(None)
    assert (info, picks) == run(quote(CLOSE, 1020, 3_000_000))
    assert info['training_dates'] == DAYS[:5] and info['common_pool'] == 3
    assert all(rows[0]['relative_volume'] == 2 for rows in picks.values() if rows)
    assert picks['learn_hit'][0]['code'] == CODE


@pytest.mark.parametrize('only', [False, True])
def test_auction_entry_point_and_holdout_have_no_future_selection(monkeypatch, capsys, only):
    days = DAYS[5:] + ([] if only else [date(2026, 12, 10)])
    monkeypatch.setattr(runner, 'calendar', lambda *args: days)
    monkeypatch.setattr(runner, 'sessions', lambda *args: list(reversed(DAYS[:5])))
    monkeypatch.setattr(runner, 'load_market', lambda conn, pool, day, held, settings: price_day(day))
    split = None if only else DAYS[6]
    report = runner.simulate(MagicMock(), None, DAYS[5], DAYS[6], CONFIG, only, split)
    runner.print_auction(report)
    assert '14:50 共同池' in capsys.readouterr().out
    assert len(report['signals']) == 2 and set(report['signals'][0]['picks']) == set(MODELS)
    if only:
        assert not report['accounts'] and 'pending' not in report
        return
    assert len(report['accounts']) == len(MODELS) * 4 * 4
    assert report['pending']['date'] == days[-1]
    comparison = report['comparison']
    chosen = comparison['chosen']
    assert chosen.endswith('_base') and comparison['train'][chosen]['days'] == 1
    assert comparison['test'][chosen]['initial_fen'] == BUDGET + comparison['train'][chosen]['profit_fen']
    report['accounts'][chosen]['equity'][1]['equity_fen'] = 1
    rerun = compare(report['accounts'], report['signals'], split, CONFIG.capital)
    assert rerun['chosen'] == chosen and not rerun['checks']['positive']


@pytest.mark.parametrize('kwargs', [dict(auction=True, similarity=True), dict(reaction=0),
                                    dict(limit_bps=-1), dict(participation_bps=0)])
def test_bad_inputs(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)


def test_paired_same_buy_different_delays_and_single_conditions():
    picks = dict(support=[ROW], quiet=[ROW])
    positions = paired.orders(call_market(), MONDAY, picks, CONFIG)
    assert len(positions) == 1 and positions[CODE]['models'] == ['support', 'quiet']
    tomorrow = call_market(MONDAY)
    tomorrow.tapes[CODE].exits = [
        quote(OPEN, 1020), quote(OPEN + 3, 1014), quote(OPEN + 13, 1010),
        quote(OPEN + 34, 999), quote(OPEN + 63, 985), quote(OPEN + 73, 990),
        quote(OPEN + 300), quote(OPEN + 900), quote(OPEN + 1500)]
    paired.settle(positions, tomorrow, CONFIG)
    exits = positions[CODE]['exits']
    assert exits['trail10'] == exits['pullback']
    assert exits['stop']['trigger_time'] == '09:31:03'
    assert exits['trail10']['net_fen'] > exits['trail30']['net_fen'] > exits['trail60']['net_fen']
    assert all(t['sales'][0]['shares'] == 900 for t in exits.values())
    summary = paired.summarize(list(positions.values()))
    assert summary['paired'] == summary['unique'] == 1
    assert summary['rules']['trail10']['days_beating_0935'] == 1


def test_paired_incomplete_outcomes_kept_and_excluded_from_matched_means():
    positions = paired.orders(call_market(), MONDAY, dict(quiet=[ROW]), CONFIG)
    tomorrow = call_market(MONDAY)
    tomorrow.tapes[CODE].exits = [quote(OPEN + 300)]
    paired.settle(positions, tomorrow, CONFIG)
    summary = paired.summarize(list(positions.values()))
    assert summary['paired'] == 0 and summary['bought'] == 1
    assert summary['rules']['0935']['sold'] == 1
    assert summary['rules']['trail60']['sold'] == 0
    assert summary['rules']['0935']['mean'] is None


def test_paired_rejects_changed_archives():
    conn = MagicMock()
    conn.execute.return_value = [(CODE, b'new')]
    with pytest.raises(ValueError, match='版本'):
        paired.verify_day(conn, FRIDAY, 'old')
