import json
from dataclasses import replace
from decimal import Decimal

import pytest

from scripts.overnight import adaptive_model as timing
from scripts.overnight import adaptive_study, candles
from scripts.overnight.auction import AuctionAccount
from scripts.overnight.portfolio import clock
from scripts.overnight.replay import CLOSE, CLOSE_AUCTION, RECHECK, Settings
from tests.test_overnight_1450 import CODE, MONDAY, make_market, quote
from tests.test_overnight_auction import call_market

pytest.importorskip('numpy')
model = pytest.importorskip('scripts.overnight.regime_model')
slots = pytest.importorskip('scripts.overnight.regime_slots')
study = pytest.importorskip('scripts.overnight.regime_study')


def stock(code=CODE, opening=1030, price=1080):
    return dict(code=code, prices=[opening], price_fen=price, reference_fen=1000, upper_fen=1100, daily=True)


def test_previous_cohort_includes_veto_and_misses_but_excludes_wider_panel_and_locked():
    a, b = stock(), stock('other')
    a.update(check=dict(accepted=False), order={}, morning=dict(base_fen=1000, morning_fen=[0] * 4 + [1010, 9999]))
    b.update(check=dict(accepted=True), order=dict(buy=None), morning=dict(base_fen=1000, morning_fen=[None] * 6))
    day = dict(date=5, due=6, candidates=[a, b, stock('wide', 1025), stock('locked', price=1100)])
    cross = {CODE: 980, 'other': None}
    result = model.reveal(day, cross, 6, 2_000_000)
    assert result['target'] == 0 and result['known'] == result['total'] == 2
    assert result['gap'] == pytest.approx(-.02) and result['low'] == 1
    assert result['mark'] == pytest.approx(.01)
    with pytest.raises(ValueError, match='揭晓'):
        model.reveal(day, cross, 5, 2_000_000)
    with pytest.raises(ValueError, match='错位'):
        model.reveal(day, {CODE: 980}, 6, 2_000_000)


def test_five_day_window_weights_days_and_keeps_unknown_distinct():
    history = [dict(due=i + 1, gap=None, mark=v, low=None, x=dict(breadth=.3))
               for i, v in enumerate([1., .01, .03, None, None, None])]
    day = dict(date=6, market=dict(breadth=.5), candidates=[])
    x = model.inputs(day, history)
    assert x['change'] == pytest.approx(.2)
    assert x['mark'] == pytest.approx(.02) and x['missing_mark'] == 0
    assert x['gap'] == x['low'] == 0 and x['missing_gap'] == 1
    day['date'] = 5
    with pytest.raises(ValueError, match='未来'):
        model.inputs(day, history)


def test_budget_boundaries_and_current_auction_cannot_change_allocations():
    assert [model.allocation(v) for v in (None, -.01, 0, .0001, .005)] == [None, None, None, '10000', '20000']
    day = dict(date=20, due=21, market=dict(active=True, breadth=.5), candidates=[stock()])
    x = model.inputs(day, [])
    history = [dict(date=i, due=i + 1, x=x, gap=None, low=None, mark=None, target=.003) for i in range(20)]
    history[0]['target'] = None
    first = model.freeze(day, history)
    assert first['training']['usable'] == 19
    assert first['picks']['combined'] == '10000' and first['picks']['binary'] == '20000'
    day['candidates'][0].update(check=dict(accepted=False), order=None, morning=None)
    assert model.freeze(day, history) == first
    day['market']['active'] = False
    assert not any(model.freeze(day, history)['picks'].values())
    history[0]['due'] = 21
    with pytest.raises(ValueError, match='揭晓'):
        model.freeze(day, history)


def test_smaller_order_replays_lots_minimum_fee_and_manual_delays():
    settings = Settings(auction=True, reaction=30)
    market = call_market()
    tape = market.tapes[CODE]
    tape.close = quote(CLOSE, 1000, 3_500_000)
    tape.continuous_end = quote(CLOSE_AUCTION - 1)
    tape.indicative = replace(quote(RECHECK), asks=((1000, 800),))
    row = dict(code=CODE, price_fen=1000, upper_fen=market.limits(CODE)[1])
    account = AuctionAccount(settings, '0955')
    account.enter(market, [row], MONDAY)
    row['order'] = json.loads(json.dumps(account.orders[0], default=str))
    row['check'] = candles.submission(market, {'leader': [row]}, settings)[1][CODE]
    assert row['check']['accepted']
    small = slots.enter(market, row, settings, MONDAY)
    assert small['buy']['shares'] == 900 and row['order']['buy']['shares'] == 1900
    assert small['buy']['fees_fen']['commission'] == 500
    tomorrow = make_market(MONDAY)
    start = timing.ready_time(1)
    tomorrow.tapes[CODE].exits = [quote(start, 1010), quote(start + 30, 990), quote(timing.CUTOFF + 1)]
    replay = dict(executions=slots.executions(tomorrow, small, settings))
    choices = dict(full=dict(node=1, reason='intraday'))
    assert adaptive_study.execute(replay, small, 'full', choices)['last'] == clock(start)
    assert adaptive_study.execute(replay, small, 'slow', choices)['last'] == clock(start + 30)
    assert adaptive_study.execute(replay, small, 'force', choices)['net_fen'] is None
    tomorrow.actions[CODE] = (Decimal(0), Decimal('.3'), 0, 0)
    replay['executions'] = slots.executions(tomorrow, small, settings)
    unknown = adaptive_study.execute(replay, small, 'full', choices)
    assert unknown['status'] == 'share_action_unknown' and unknown['remaining'] == 900
    assert unknown['net_fen'] is None


def test_permutation_keeps_allocations_and_excludes_unresolved_from_both_arms():
    def sample(large, small, key):
        picks = dict(combined=key, fixed=model.FULL, half=model.HALF)
        outcomes = {k: dict(shares=100, sales=dict(full=dict(net_fen=v)))
                    for k, v in ((model.FULL, large), (model.HALF, small))}
        return dict(leader=CODE, picks=picks, outcomes=outcomes)

    days = [sample(None, 9000, model.HALF), sample(-100, -50, None), sample(100, 50, model.FULL)]
    test = study.randomize(days, 'combined')
    assert test['targets'] == 2 and test['actual'] == 100
    assert test['bounds'] == [-100, 100]
    assert test['rotations_at_least_actual'] == 1
    assert study.randomize(days[:1], 'combined') is None


def test_opening_attribution_does_not_book_a_sale_or_fill_a_missing_quote():
    row = dict(code=CODE, shares=100, buy=dict(value_fen=100000), sales=dict(full=dict(net_fen=700)),
               typical_shares=10000, morning=dict(morning_shares=[2000]))
    item = dict(picks=dict(combined=model.HALF, fixed=model.FULL),
                outcomes={model.FULL: row, model.HALF: dict(shares=0, status='insufficient_cash')})
    audit = study.attribution(item, dict(cross={CODE: 1010}))
    assert audit['group'] == 'lot' and audit['delta'] == -700
    assert audit['gap_fen'] == 1000 and audit['after_fen'] == -300 and audit['volume_ratio'] == .2
    missing = study.attribution(item, dict(cross={CODE: None}))
    assert missing['gap_fen'] is missing['after_fen'] is None
