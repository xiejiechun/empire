from dataclasses import replace
from decimal import Decimal

import pytest

from scripts.overnight import adaptive_model as model
from scripts.overnight import adaptive_panel as panel
from scripts.overnight import adaptive_study as study
from scripts.overnight.replay import CLOSE, OPEN, unpack
from tests.test_overnight_1450 import CODE, archived, quote
from tests.test_overnight_auction import ROW, call_market
from tests.test_overnight_risk import OPTIONS


def opening_quotes():
    early = quote(OPEN - 600, 1010)
    late = quote(OPEN - 360, 990)
    return (replace(early, asks=early.bids), replace(late, asks=late.bids), quote(OPEN - 298, 1000))


def test_opt_in_opening_frames_and_exclusion_of_later_book():
    quotes = [*opening_quotes(), quote(OPEN), quote(CLOSE)]
    inputs = (*archived(quotes)[:4], 3, OPTIONS, True)
    assert not unpack(inputs)[1].opening
    tape = unpack(inputs, include_opening=True)[1]
    assert tape.opening == opening_quotes() and tape.exits == [quotes[3]]
    info, values = panel.auction(tape, 999, 100_000)
    assert info == dict(price=1000, early=1010, late=990, time='09:25:02', shares=5000)
    assert values[-2:] == [0, 0]
    tape.missing_auction = True
    assert panel.auction(tape, 999, 100_000)[1] == [0, 0, 0, 0, 1, 1]


def test_mutating_future_quotes_does_not_change_decision_features():
    market = call_market()
    tape = market.tapes[CODE]
    tape.opening = opening_quotes()
    tape.missing_auction = False
    tape.exits = [quote(OPEN, 1005, 8000), quote(OPEN + 30, 1000, 9000), quote(OPEN + 31, 1010, 9900)]
    row = dict(ROW, close_fen=1000, reference_fen=990, typical_shares=100_000,
               prices=[980] * 46, volumes=list(range(46)), daily=dict(gain5=.05, high20=1050))
    bar = (Decimal(10), Decimal(11), Decimal(9), Decimal(10), 100_000)
    info, before = panel.features(market, row, bar)
    tape.exits[-1] = quote(OPEN + 31, 1090, 25000)
    tape.exits.extend([quote(OPEN + 60, 1020, 26000), quote(OPEN + 90, 990, 28000)])
    new_info, after = panel.features(market, row, bar)
    assert before[1] is not None and before[:2] == after[:2] and info == new_info
    assert before[2] is None and after[2] is not None
    assert model.NAMES.index('acceleration') not in model.indices('intraday', 1)


def test_cutoff_is_inclusive_without_late_fills_or_repeated_depth():
    market = call_market()
    tape = market.tapes[CODE]
    tape.exits = [quote(model.FORCE), quote(model.CUTOFF), quote(model.CUTOFF + 1, 1050)]
    sale = panel.exit_order(market, CODE, 1300, model.FORCE, OPTIONS)
    assert sale['remaining'] == 300 and sale['status'] == 'partial' and 'proceeds' not in sale
    tape.exits[1] = quote(model.CUTOFF, 1020)
    sale = panel.exit_order(market, CODE, 1300, model.FORCE, OPTIONS)
    assert sale['remaining'] == 0 and sale['sales'][-1]['time'] == '09:55:00'
    del market.tapes[CODE]
    assert panel.exit_order(market, CODE, 1300, model.FORCE, OPTIONS)['remaining'] == 1300


def test_ridge_includes_unpenalized_mean_and_handles_collinearity():
    intercept, weights = model.ridge([[-1, 0], [1, 0]], [.01, .03])
    assert intercept == pytest.approx(.02)
    assert weights == pytest.approx([.01 / 1.1, 0])


def test_history_rejects_same_day_and_keeps_unknown_labels_out_of_fit():
    history = model.History()
    valid = dict(x=[[0] * len(model.NAMES)] * 24, y=[.08] * 24)
    missing = dict(valid, y=[None] * 24)
    for i in range(20):
        history.reveal(dict(due=i, rows=[valid] * 5 + [missing]))
    with pytest.raises(ValueError, match='当日'):
        history.train(19)
    fits = history.train(20)
    assert fits['full'][0]['n'] == 100 and fits['full'][0]['intercept'] == pytest.approx(.05)
    assert fits['intraday'][0] is None
    with pytest.raises(ValueError, match='倒序'):
        history.reveal(dict(due=19, rows=[]))


def test_trigger_confirmation_resets_at_missing_observation_and_waits_for_reaction():
    values = [[1]] * len(model.DECISIONS)
    fits = [dict(weights=[.003], indices=[0], n=125, intercept=0)] * len(values)
    values[1] = None
    decision = model.decide(values, fits)
    assert decision['node'] == 3 and len(decision['path']) == 4
    assert model.ready_time(3, 30) == OPEN + 180 and model.ready_time(3, 60) == OPEN + 210
    values[0] = [2]
    assert model.decide(values, fits)['reason'] == 'auction'
    assert model.ready_time(0, 60) == OPEN
    assert model.decide(values, [None] * len(values))['reason'] == 'deadline'


def test_partial_exit_blocks_account_profit_and_paired_difference():
    sale = dict(remaining=100, reason='deadline', last=None, net_fen=None)
    summary = study.stats([dict(exits=dict(full=sale, force=sale))], 'full', 100000)
    assert summary['remaining'] == 100 and not summary['sold']
    assert summary['net_fen'] is None and summary['improvement'] is None and summary['drawdown'] is None


def test_confirmation_waits_for_bid_weakness_and_volume_or_book_even_on_large_forecast():
    x = [0, -1, -.25, 0, 0, -.1, 0]
    assert not model.weakening(x)
    x[4] = .01
    assert model.weakening(x)
    x[2] = -.249
    assert not model.weakening(x)
    x[2], x[4], x[6] = -.25, 0, -.3
    fits = [dict(weights=[0], indices=[0], n=100, intercept=.02)] * len(model.DECISIONS)
    decision = model.decide([[1], None, x], fits, mode='confirmed')
    assert decision['node'] == 2


def test_wait_one_minute_rejects_rebound_and_missing_data_breaks_observation():
    weak = [1, -.2, -.3, 0, .1, -.1, 0]
    bounce = [1.1, .1, -.1, 0, .1, .1, 0]
    falling = [.9, -.2, -.3, 0, .1, -.1, 0]
    fits = [dict(weights=[0], indices=[0], n=100, intercept=.02)] * len(model.DECISIONS)
    observations = [[1], weak, bounce, weak, None, falling, weak, falling]
    result = model.decide(observations, fits, mode='persistent')
    assert result['node'] == 7 and len(result['path']) == 8


def test_history_gate_has_day_and_sample_minimum_and_unknown_blocks_trading():
    past = [[.01] * 4 for _ in range(5)]
    assert model.activate(past)['active']
    assert not model.activate(past[:-1])['active']
    assert not model.activate(past + [[None]])['active']
    assert not model.activate(past + [[-.06]])['active']
    assert not model.activate([[.05] * 100])['active']
