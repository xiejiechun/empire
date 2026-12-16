from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta

import pytest

from scripts.overnight import paths, shape_check, shape_factors, shape_panel, shape_transfer
from scripts.overnight.replay import CLOSE_AUCTION, OPEN
from tests.test_overnight_1450 import CODE, MONDAY, quote
from tests.test_overnight_auction import ROW, call_market
from tests.test_overnight_local_shapes import feature_fixture
from tests.test_overnight_risk import OPTIONS, indicative


def history():
    start = date(2026, 7, 6)
    samples = []
    for i in range(22):
        rows = []
        for j, code in enumerate(('600000.SH', '600001.SH', '600002.SH')):
            flags = dict(dry_expand=j < 2, pm_strength=j == 0, morning_fade=j == 1)
            rows.append(dict(code=code, gain=.02 if j < 2 else .03, price_fen=1020 if j < 2 else 1030,
                             upper_fen=1100, shape=dict(flags=flags), peak_fen=1030 if j < 2 else 1029,
                             next_reference_fen=1000, complete=True, net_fen=600, value_fen=100000))
        samples.append(dict(date=str(start + timedelta(days=i)), due=str(start + timedelta(days=i + 1)),
                            records=rows))
    return samples


def test_same_clock_pm_needs_both_price_and_volume_and_ignores_close():
    row, prior, library, bars = feature_fixture()
    row['price_fen'] = row['prices'][-1] = 1010
    assert not shape_panel.shape(row, prior, library, bars)['flags']['pm_strength']
    row['volumes'][-1] += 100
    positive = shape_panel.shape(row, prior, library, bars)
    assert positive['flags']['pm_strength']
    row.update(close_fen=0, morning_shares=[1] * 6, open_fen=1200)
    for d in prior:
        library[d]['A']['prices'][46:] = [1010, 1040]
        library[d]['A']['volumes'][46:] = [99999, 99999]
    assert shape_panel.shape(row, prior, library, bars) == positive
    for d in prior[2:]:
        library[d]['A']['prices'][45] = 1010
    assert not shape_panel.shape(row, prior, library, bars)['flags']['pm_strength']


def test_time_order_and_only_prior_twenty_change_selection():
    samples = history()
    first, second = shape_transfer.walk(samples, 2000000)
    assert first['training_due'] == first['date'] and first['enabled']['n'] == 40
    assert second['training_start'] == samples[1]['date']
    altered = deepcopy(samples)
    for s in altered[20:]:
        for row in s['records']:
            row.update(net_fen=-900000, peak_fen=1, open_fen=100, check=dict(accepted=False))
    before, after = shape_transfer.walk(altered, 2000000)
    assert before['enabled'] == first['enabled'] and before['frozen'] == first['frozen']
    assert not after['enabled']['active'] and after['passed']['timed'] == []
    assert after['passed']['dry'] and after['passed']['rolling'] == []
    samples[19]['due'] = samples[21]['date']
    with pytest.raises(ValueError, match='日期'):
        shape_transfer.walk(samples, 2000000)


def test_frozen_target_does_not_replace_natural_names_or_use_auction():
    rows = history()[0]['records']
    rows[0]['check'] = dict(accepted=False)
    natural, frozen = shape_transfer.select(rows[::-1], True)
    assert natural['rolling'] == natural['dry'] == ['600000.SH', '600001.SH']
    assert natural['support'] == ['600000.SH'] and natural['fade'] == ['600001.SH']
    assert frozen['rolling'][0]['code'] == '600000.SH' and len(frozen['rolling']) == 1
    assert frozen['timed'] == frozen['gain'] and frozen['gain'][0]['code'] == '600002.SH'
    rows[0]['price_fen'] = rows[0]['upper_fen']
    with pytest.raises(ValueError, match='涨停'):
        shape_transfer.select(rows, True)


def test_known_unfilled_cash_is_not_an_unsold_position():
    samples = history()[:10]
    assert shape_transfer.activation(samples, 100000)['active']
    row = samples[0]['records'][0]
    row.update(value_fen=None, net_fen=None)
    assert shape_transfer.activation(samples, 100000)['n'] == 20
    row.update(value_fen=100000, remaining=100)
    assert not shape_transfer.activation(samples, 100000)['active']
    row.update(value_fen=None, next_reference_fen=None)
    assert shape_transfer.activation(samples, 100000)['n'] == 19


def test_vetoed_slot_stays_cash_but_keeps_next_hit_and_official_open():
    market = call_market()
    tape = market.tapes[CODE]
    tape.continuous_end = quote(CLOSE_AUCTION - 2)
    tape.indicative = indicative(price=989)
    row = dict(ROW, typical_shares=1_000_000)
    probes = shape_panel.submit(market, [row], OPTIONS, MONDAY)
    assert not probes and row['check']['reason'] == 'weaker_than_signal'
    morning = call_market(MONDAY)
    morning.tapes[CODE] = replace(morning.tapes[CODE], exits=[quote(OPEN, 990), quote(OPEN + 599, 1030)],
                                  peak=1030, peak_second=OPEN + 599)
    shape_panel.settle(morning, [row], probes, {CODE: 1001}, OPTIONS)
    assert paths.slot_return(row, 100000) == 0 and row['status'] == 'veto'
    assert row['first_hit_time'] == '09:39:59'
    stats = shape_factors.describe([row], 100000)
    assert stats['first_snapshot_higher']['mean'] == 0 and stats['high_open']['mean'] == 1


def test_missing_next_day_keeps_unliquidated_trade_and_unknown_label():
    market = call_market()
    tape = market.tapes[CODE]
    tape.continuous_end = quote(CLOSE_AUCTION - 2)
    tape.indicative = indicative(price=990)
    row = dict(ROW, reference_fen=999)
    probes = shape_panel.submit(market, [row], OPTIONS, MONDAY)
    assert row['check']['accepted'] and probes[CODE].holdings
    morning = call_market(MONDAY)
    morning.tapes.clear()
    shape_panel.settle(morning, [row], probes, {}, OPTIONS)
    assert row['remaining'] and row['missing_replay'] and row['status'] == 'missing_replay'
    assert row['hit'] is None and paths.slot_return(row, 100000) is None


def test_history_request_dates_are_prior_only_and_membership_is_checked():
    dates = [date(2026, 5, 1) + timedelta(days=i) for i in range(22)]
    rank = dict(date=str(dates[20]), due=str(dates[21]), as_of=str(dates[19]), codes=list(range(360)))
    requests = shape_panel.historical_requests([rank], dates)
    assert set(requests) == set(dates[15:20]) and requests[dates[19]] == set(range(120, 360))
    rank['codes'][121] = 10
    with pytest.raises(ValueError, match='预选'):
        shape_panel.historical_requests([rank], dates)


def test_block_interval_keeps_empty_days_and_does_not_fill_with_zero():
    dates = list(range(12))
    assert shape_factors.block_intervals(dates, {}) == [None, None]
    assert shape_factors.block_intervals(dates, {4: [0.5, -0.25]}) == [[.5, .5], [-.25, -.25]]


def test_export_retains_all_passes_and_rejected_first():
    signal = shape_transfer.walk(history(), 100000)[0]
    rows = {r['code']: r for r in history()[0]['records']}
    signal['checks'] = {c: dict(reason='weaker_than_signal') for c in rows}
    accounts = {f'{k}_{suffix}': dict(trades=[], equity=[dict(equity_fen=100000)])
                for k in shape_transfer.MODELS for suffix in shape_transfer.EXITS}
    result = shape_check.daily_rows('transfer', dict(signals=[signal], accounts=accounts), {signal['date']: rows})
    first = result[0]
    assert first['自然过关数'] == 2 and first['全部过关代码'] == '600000.SH;600001.SH'
    assert first['唯一目标'] == '600000.SH' and first['状态'] == '复核放弃' and first['买入股数'] == 0


def test_zero_share_orders_and_missing_exit_tapes_do_not_inflate_counts():
    trades = [dict(auction=dict(requested=100), buy=True, status='suspended'),
              dict(auction=dict(requested=0), buy=None, status='insufficient_cash'),
              dict(auction=dict(requested=200), buy=None, status='over_limit'),
              dict(auction=dict(requested=300), buy=True, trigger_time='09:38:20',
                   exit_reason='pullback', net_fen=400, fixed_0955=dict(net_fen=300))]
    account = dict(trades=trades, summary=dict(bought=2))
    assert shape_transfer.orders(account) == dict(approved=4, submitted=3, bought=2, fill_rate=2/3)
    result = shape_transfer.early_sales(account)
    assert result['triggered'] == 1 and result['difference_fen'] == 100
