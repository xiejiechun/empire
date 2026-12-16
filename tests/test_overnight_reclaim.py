from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta

import pytest

from scripts.overnight import reclaim, reclaim_check, reclaim_factors
from scripts.overnight.replay import MORNING_END, OPEN
from tests.test_overnight_1450 import CODE, MONDAY, quote
from tests.test_overnight_auction import ROW, call_market
from tests.test_overnight_risk import OPTIONS


def example(code=CODE):
    prices = [1020] * 23 + [1000, 1000] + [1010] * 21
    volume = list(range(1, 26)) + list(range(80, 98)) + [102, 111, 125]
    row = dict(code=code, price_fen=1010, reference_fen=1000, upper_fen=1100, gain=.01,
               prices=prices, volumes=volume, next_reference_fen=1000, peak_fen=1030,
               complete=True, value_fen=90000, net_fen=200, shape=dict(
                   values=dict(pm_shares=100, pm_shares5=99, position20=1), flags={}))
    row['reclaim'] = reclaim_factors.features(row)
    return row


def test_exact_reclaim_and_up_volume_bounds_ignore_auction_and_outcome():
    row = example()
    before = row['reclaim']
    assert before['recovered'] == .5 and before['up_fraction'] == .55
    assert all(before['flags'].values())
    row.update(close_fen=0, peak_fen=0, open_fen=1100, check=dict(accepted=False), net_fen=-999999)
    assert before == reclaim_factors.features(row)
    row['volumes'][25] -= 1
    assert not reclaim_factors.features(row)['flags']['up_volume']
    row['price_fen'] = row['prices'][-1] = 1009
    assert not reclaim_factors.features(row)['flags']['half']


def test_reject_bad_path_wrong_pm_total_and_nonfade():
    row = example()
    row['volumes'][24] += 1
    with pytest.raises(ValueError, match='同钟量'):
        reclaim_factors.features(row)
    row = example()
    row['prices'][23] = 1015
    with pytest.raises(ValueError, match='冲高回落'):
        reclaim_factors.features(row)
    row = example()
    row['price_fen'] = row['prices'][-1] = row['upper_fen']
    with pytest.raises(ValueError, match='限价'):
        reclaim_factors.features(row)


def test_same_day_control_and_veto_never_replace_the_first_target():
    a, b, c = example(), example('600001.SH'), example('600002.SH')
    a['check'] = dict(accepted=False)
    c.update(gain=.03, price_fen=1030)
    c['reclaim']['flags']['up_volume'] = False
    passed, frozen = reclaim.select([b, c, a], False)
    assert passed['flow'] == [CODE, '600001.SH'] and frozen['flow'][0]['code'] == CODE
    assert not passed['rolling'] and frozen['timed'][0]['code'] == '600002.SH'
    assert not reclaim.select([c], True)[0]['timed']


def samples():
    day = date(2026, 8, 3)
    return [dict(date=str(day + timedelta(days=i)), due=str(day + timedelta(days=i + 1)),
                 comparable=10, records=[example()]) for i in range(22)]


def test_prior_day_settlement_only_unknown_vs_cash_and_day_weights():
    data = samples()
    gate = reclaim.activation(data[:20], 100000)
    assert gate['active'] and gate['n'] == 20 and gate['days'] == 20
    data[0]['records'][0].update(value_fen=None, net_fen=None)
    assert reclaim.activation(data[:20], 100000)['n'] == 20
    data[0]['records'][0].update(value_fen=30000, net_fen=None)
    assert not reclaim.activation(data[:20], 100000)['active']
    data[0]['records'] = [dict(example(str(i)), net_fen=-300) for i in range(30)]
    assert reclaim.activation(data[:20], 100000)['net'] == pytest.approx((19 * .002 - .003) / 20)
    before = reclaim.walk(data, 100000)
    altered = deepcopy(data)
    altered[20]['records'][0].update(net_fen=-100000, peak_fen=1000)
    after = reclaim.walk(altered, 100000)
    assert before[0]['training_due'] == before[0]['date']
    assert before[0]['enabled'] == after[0]['enabled'] and before[0]['passed'] == after[0]['passed']
    assert before[1]['enabled']['active'] and not after[1]['enabled']['active']
    data[19]['due'] = data[21]['date']
    with pytest.raises(ValueError, match='不连续'):
        reclaim.walk(data, 100000)


def simulate(quotes, reaction=30):
    account = reclaim.BidTargetAccount(replace(OPTIONS, reaction=reaction), '0955')
    account.enter(call_market(), [ROW], MONDAY)
    next_day = call_market(MONDAY)
    next_day.tapes[CODE].exits = quotes
    account.morning(next_day)
    return account.orders[0]


@pytest.mark.parametrize('lag', [30, 60])
def test_bid_threshold_uses_reference_then_reprices_after_delay(lag):
    trade = simulate([quote(OPEN, 1028), quote(OPEN + 1, 1029), quote(OPEN + lag, 1080),
                      quote(OPEN + 1 + lag, 980), quote(OPEN + 1500, 1060)], lag)
    assert trade['trigger_time'] == '09:30:01' and trade['trigger_ref_fen'] == 999
    assert trade['sales'][0]['levels_fen'][0][0] == 980 and trade['net_fen'] < 0


def test_print_without_executable_bid_and_exact_0940_do_not_trigger():
    last = replace(quote(OPEN, 1040), bids=((1020, 10000),))
    trade = simulate([last, quote(MORNING_END, 1050), quote(MORNING_END + 30, 999), quote(OPEN + 1500, 1010)])
    assert 'trigger_time' not in trade and trade['sales'][0]['time'] == '09:55:00'


def test_last_second_hit_waits_until_after_window_to_trade():
    trade = simulate([quote(MORNING_END - 1, 1030), quote(MORNING_END, 1060), quote(MORNING_END + 29, 1010)])
    assert trade['trigger_time'] == '09:39:59' and trade['sales'][0]['time'] == '09:40:29'


def test_paired_trigger_keeps_unresolved_positions_unknown():
    unresolved = dict(buy=True, trigger_time='09:31:00', fixed_0955=dict(net_fen=300))
    good = dict(unresolved, net_fen=400)
    report = reclaim.paired_sales(dict(trades=[dict(buy=True), good, unresolved]), triggered=True)
    assert report == dict(n=2, known=1, improved=1, worse=0, difference_fen=None)


def test_daily_comparison_aligns_live_ledger_and_json_dates_and_rejects_shift():
    selected = samples()
    curve = [dict(date=date.fromisoformat(s['due']), equity_fen=100000) for s in selected]
    books = dict(flow_0955_base=dict(equity=curve), timed_0955_base=dict(equity=deepcopy(curve)))
    curve[-1]['equity_fen'] += 1000
    assert reclaim.compare_days(books, dict(capital=1000), selected)['delta'] == pytest.approx(.01)
    curve[-1]['date'] = curve[-2]['date']
    with pytest.raises(ValueError, match='结算日期错位'):
        reclaim.compare_days(books, dict(capital=1000), selected)


def test_weighting_distinguishes_busy_days_from_first_place_and_retains_unresolved_slots():
    one = dict(信号日='a', 自然过关数=1, 当日等权名额回报=-.03, 第一名固定名额回报=-.03, 名额未知数=0)
    many = dict(信号日='b', 自然过关数=3, 当日等权名额回报=.01, 第一名固定名额回报=0, 名额未知数=0)
    result = reclaim_check.weighting([one, many, dict(自然过关数=0)])
    assert result['per_stock'] == pytest.approx(0)
    assert result['per_day'] == pytest.approx(-.01)
    assert result['leader'] == pytest.approx(-.015)
    assert result['largest_contribution'] == 'b' and result['without_largest'] == pytest.approx(-.03)
    assert reclaim_check.weighting([one])['without_largest'] is None
    many.update(名额未知数=1, 当日等权名额回报=None)
    assert reclaim_check.weighting([one, many]) == dict(days=2, stocks=4, unknown=1)
