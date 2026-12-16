from datetime import timedelta

import pytest

from scripts.overnight import forward, forward_exits, forward_study
from scripts.overnight import forward_signals as fs
from scripts.overnight.replay import OPEN
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, quote
from tests.test_overnight_auction import ROW, call_market
from tests.test_overnight_risk import OPTIONS
from tests.test_overnight_setups import candidate

DAYS = [FRIDAY - timedelta(days=i) for i in range(60, 0, -1)]
STATE = dict(rising=42, known=120, breadth=.35, active=True)


def stock(code=CODE, price=1070):
    row = candidate(code, price)
    row['prices'] = [1030] + [price] * 45
    row['volumes'] = list(row['volumes'])
    row.update(accepted=True, hit=True, factors={}, value_fen=10_000, net_fen=200)
    row['daily'].update(trend=True, gain5=.02, high20=1100, recent_volume=1)
    return row


def test_prior_sixty_daily_bars_and_exact_volume_boundaries():
    row = stock()
    prices = {(d, CODE): (0, 0, 0, 10 + (i >= 40)) for i, d in enumerate(DAYS)}
    row['daily']['volume'] = True
    for bar in row['daily']['bars'][-5:]:
        bar[4] = 4000
    flags = fs.factors(row, DAYS, prices, set())
    assert flags['trend'] and flags['dry'] and flags['flat']
    row['daily']['bars'][-1][4] += 1
    assert not fs.factors(row, DAYS, prices, set())['dry']
    assert fs.factors(row, DAYS, prices, {(DAYS[0], CODE)})['trend'] is None
    prices[FRIDAY, CODE] = (0, 0, 0, 0)
    assert fs.factors(row, DAYS, prices, {(MONDAY, CODE)})['trend']
    del prices[DAYS[1], CODE]
    assert fs.factors(row, DAYS, prices, set())['trend'] is None


def test_closing_shape_uses_two_disjoint_windows_and_exact_percentage_points():
    row = stock(price=1111)
    row['prices'][fs.LAST] = 1100
    assert not fs.factors(row, DAYS, {}, set())['rise']
    row['volumes'][-1] += 1
    flags = fs.factors(row, DAYS, {}, set())
    assert flags['rise'] and not flags['flat']
    row['price_fen'] = 1089
    assert fs.factors(row, DAYS, {}, set())['fall']


def test_reference_thresholds_early_price_and_no_replacement_when_locked():
    low, high, locked = stock(), stock('600001.SH', 1080), stock('600002.SH', 1100)
    high['prices'][0] = 1025
    high['daily']['morning'] = False
    sample = dict(date=FRIDAY, market=STATE, records=[low, high, locked])
    library = fs.Library(20_000)
    frozen = fs.freeze(sample, library, DAYS, {}, set())
    assert frozen['breadth'][0]['code'] == low['code']
    assert frozen['open25'][0]['code'] == high['code']
    assert not frozen['open35'] and not frozen['wide40'] and not frozen['net']
    assert not frozen['trend'] and not frozen['timed']
    low.update(hit=None, close_fen=2000, net_fen=None, accepted=False)
    assert fs.freeze(sample, library, DAYS, {}, set()) == frozen
    sample['market'] = dict(STATE, rising=41, breadth=41 / 120, active=False)
    frozen = fs.freeze(sample, library, DAYS, {}, set())
    assert frozen['wide30'] and not frozen['breadth'] and not frozen['open25']
    with pytest.raises(ValueError, match='信号日'):
        fs.freeze(sample, library, DAYS[1:] + [FRIDAY], {}, set())


def historical(i, *rows):
    return dict(date=i, due=i + 1, records=rows, market=STATE)


def test_each_neighbour_is_an_earlier_distinct_day_not_the_query_security():
    library = fs.Library(2_000_000)
    query = stock()
    for i in range(19):
        library.reveal(historical(i, stock(), stock('600001.SH'), stock('600002.SH')), i + 1)
    assert not library.predict(19, query, .35)
    with pytest.raises(ValueError, match='今日'):
        library.reveal(historical(19, query), 21)
    library.reveal(historical(19, query), 20)
    forecast = library.predict(20, query, .35)
    assert len({m['date'] for m in forecast['matches']}) == 8
    assert all(m['code'] == '600001.SH' and m['date'] < 20 for m in forecast['matches'])
    assert forecast['net'] == .0001 and forecast['hit'] == 1
    query.update(hit=False, net_fen=-999, status='suspended', accepted=False)
    assert library.predict(20, query, .35) == forecast
    with pytest.raises(ValueError, match='终点'):
        library.predict(21, query, .35)
    for i in range(20, 47):
        library.reveal(historical(i, stock('600003.SH')), i + 1)
    assert min(day for day, _ in library.hits) == 7
    assert len(library.history) == 40


def test_unknown_holding_stays_in_its_neighbour_slot_and_veto_is_cash():
    query = stock()
    library = fs.Library(20_000)
    for i in range(20):
        row = stock('600001.SH')
        if i == 0:
            row.update(status='suspended', net_fen=None)
        library.reveal(historical(i, row), i + 1)
    prediction = library.predict(20, query, .35)
    assert prediction['net'] is None and prediction['hit'] == 1
    assert prediction['matches'][0]['date'] == 0
    assert fs.fixed_return(dict(row, accepted=False, net_fen=None), 20_000) == 0
    assert fs.fixed_return(dict(row, value_fen=None), 20_000) == 0
    query['prediction'] = prediction
    alt = dict(stock('600002.SH'), prediction=dict(hit=.5, net=0))
    assert not fs.pick([query, alt], 'net') and fs.pick([query, alt], 'hit') == [query]
    alt['prediction']['net'] = .001
    assert fs.pick([query, alt], 'net') == [alt]


def test_pending_purchase_is_not_a_trade_or_cash_movement_in_settled_account():
    account = forward.books(OPTIONS)[forward.BASE]
    market = call_market()
    initial = account.cash
    pending = forward.pending_orders(market, {forward.BASE: account}, {'breadth': [ROW]}, MONDAY)
    assert pending[forward.BASE][0]['buy'] and pending[forward.BASE][0]['due'] == MONDAY
    assert account.cash == initial and not account.orders and not account.holdings
    assert not account.curve


def test_daily_export_rejects_a_trade_at_or_after_ten():
    signal = dict(date=FRIDAY, frozen={}, picks={}, checks={})
    sample = dict(date=FRIDAY, due=MONDAY, market=STATE, records=[stock()])
    report = dict(signals=[signal], samples=[sample], accounts={})
    for model in ('breadth', 'net', 'hit', 'timed'):
        signal['frozen'][model] = signal['picks'][model] = [ROW]
        trade = dict(date=FRIDAY, due=MONDAY, code=CODE, sales=[dict(time='10:00:00')])
        report['accounts'][model + '_0955_base'] = dict(trades=[trade], equity=[dict(date=MONDAY)])
    with pytest.raises(ValueError, match='超时'):
        forward_study.daily(report)


def test_exit_replay_retains_share_count_delay_and_due_date():
    account = forward.books(OPTIONS)[forward.BASE]
    account.enter(call_market(), [ROW], MONDAY)
    trade = account.orders[0]
    market = call_market(MONDAY)
    market.tapes[CODE].exits = [quote(OPEN, 1030), quote(OPEN + 30, 1010), quote(OPEN + 60, 990)]
    early = forward_exits.sell(market, trade, OPTIONS, 'bid30')
    late = forward_exits.sell(market, trade, OPTIONS, 'bid60')
    assert early['net_fen'] > 0 > late['net_fen']
    assert late['sales'][0]['shares'] == early['sales'][0]['shares'] == trade['buy']['shares']
    assert late['sales'][0]['time'] == '09:31:00' and not trade['sales']
    with pytest.raises(ValueError, match='下一交易日'):
        forward_exits.sell(call_market(), trade, OPTIONS, '0955')


def test_unknown_exit_blocks_both_total_and_comparison():
    exits = {k: dict(net_fen=100) for k in forward_exits.EXITS}
    exits['0955'] = dict(remaining=100)
    summary = forward_exits.summarize([dict(exits=exits)])
    assert summary['0955']['sold'] == 0 and summary['0955']['net_fen'] is None
    assert summary['0935']['net_fen'] == 100 and summary['0935']['improvement_fen'] is None


def test_match_same_board_and_one_point_inclusive_with_no_duplicate_or_hindsight():
    left = stock('600001.SH', 1070)
    left.update(factors=dict(below=True), morning_fen=[1000] * 6, next_reference_fen=1000,
                morning_shares=[100] * 6)
    right = dict(left, code='600002.SH', price_fen=1080, factors=dict(below=False), net_fen=None)
    others = [dict(right, code='600003.SH'), dict(right, code='000001.SZ', price_fen=1070),
              dict(right, code='688001.SH', price_fen=1070), dict(right, code='600004.SH', price_fen=1081)]
    result = forward_study.matched_highs([historical(0, left, *others, right)], 20_000)
    pairs = result['daily'][0]['pairs']
    assert len(pairs) == 1 and pairs[0]['above'] == right['code'] and pairs[0]['gap'] == .01
    assert result['summary']['net']['mean'] is None and result['summary']['hit']['known'] == 1
    assert not list(forward_study.high_pairs([left, *others[1:]]))


def test_unresolved_slot_disables_resampling_and_drawdown_includes_initial_capital():
    row = stock()
    row['net_fen'] = None
    report = dict(samples=[historical(0, row)], signals=[dict(picks=dict(breadth=[ROW], below=[ROW]))])
    assert forward_study.exposure_check(report)['draws'] == 0
    assert forward_study.fixed_drawdown([-20, 70, -15], 100) == pytest.approx(.2)
