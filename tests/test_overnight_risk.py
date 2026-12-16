from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from scripts.overnight import risk
from scripts.overnight.auction import AuctionAccount, fading_volume
from scripts.overnight.gaps import (
    OpeningHistory,
    confirm,
    discounted,
    profile,
    qualifies,
    recheck,
    regime,
    select,
)
from scripts.overnight.replay import CLOSE, CLOSE_AUCTION, DEADLINE, OPEN, RECHECK, SIGNAL
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, make_market, quote
from tests.test_overnight_auction import CONFIG, ROW, call_market

OPTIONS = replace(CONFIG, reaction=30)
BAR = (Decimal('10.02'), Decimal('10'), 120_000_000, 5000)


def test_gap_profile_is_robust_to_outliers_missing_days_and_ex_dates():
    assert profile([0.02] * 49 + [None] * 11) is None
    stats = profile([-0.6] * 20 + [0.5] * 20 + [0.015] * 20)
    assert stats['gap_blocks'] == pytest.approx([-0.03, 0.03, 0.015])
    assert stats['gap'] == pytest.approx(0.005)
    assert stats['downside'] == pytest.approx(0)
    assert stats['loss_frequency'] == pytest.approx(1 / 3)
    history = OpeningHistory()
    for i in range(61):
        day = FRIDAY - timedelta(days=61 - i)
        bars = {CODE: BAR, '600001.SH': BAR}
        if i == 4:
            del bars[CODE]
        if i == 10:
            bars[CODE] = (None, *BAR[1:])
        history.advance(day, bars)
    _, profiles = history.shortlist(FRIDAY)
    assert profiles[CODE]['observations'] == 57
    assert profiles[CODE]['gap'] == pytest.approx(0.002)
    with pytest.raises(ValueError, match='信号日前'):
        history.shortlist(day)
    with pytest.raises(ValueError, match='递增'):
        history.advance(day, bars)


def test_risk_boundaries():
    row = dict(gap_blocks=[0, 0.0015, 0.002], loss_frequency=0.15, relative_volume=0.6,
               premium=-0.02, drawdown=-0.04, momentum=0.015, spread=0.002)
    assert qualifies(row)
    for key, value in dict(gap_blocks=[0, 0, 0.002], loss_frequency=0.16, relative_volume=2.51,
                           premium=-0.021, drawdown=-0.05, momentum=-0.016, spread=0.003).items():
        assert not qualifies({**row, key: value})


def indicative(when=RECHECK, price=1000):
    return replace(quote(when), bids=((price, 1000),), asks=((price, 1000),))


@pytest.mark.parametrize('when,price,expected', [
    (RECHECK - 15, 990, True), (RECHECK, 1003, True), (RECHECK, 989, False),
    (RECHECK, 1004, False), (RECHECK - 16, 1000, False), (RECHECK + 1, 1000, False)])
def test_auction_recheck_uses_only_timely_matching_indications(when, price, expected):
    tape = call_market().tapes[CODE]
    tape.indicative = indicative(when, price)
    assert recheck(ROW, tape, OPTIONS)['accepted'] is expected
    tape.indicative = replace(indicative(), asks=((1000, 3000),))
    assert recheck(ROW, tape, OPTIONS)['reason'] == 'ambiguous_indication'


def sample_day(day):
    market = call_market(day)
    template = market.tapes[CODE]
    template.path = (990,) * 45 + (1000,)
    template.path_volume = tuple(range(500, 5001, 100))
    template.indicative = indicative()
    template.exits = [quote(OPEN + 30, 1010), quote(OPEN + 1500, 1010)]
    for i in range(100):
        code = f'{600000 + i}.SH'
        market.previous[code] = Decimal('9.99') if i < 35 else Decimal('10')
        market.tapes[code] = replace(template)
        market.listings[code] = market.listings[CODE]
    market.coverage.update(replay=100)
    return market


def test_market_state_veto_does_not_use_late_print_or_existing_position():
    market = sample_day(FRIDAY)
    codes = sorted(market.tapes)
    assert regime(market, codes, OPTIONS)['active']
    assert not regime(market, codes[:99], OPTIONS)['active']
    market.tapes['600100.SH'] = market.tapes[CODE]
    pools = {key: codes for key in ('turnover', 'gap', 'downside')}
    values = dict(turnover=120_000_000, gap=0.002, downside=0.002, gap_blocks=[0.002] * 3,
                  loss_frequency=0.0, typical_shares=5000)
    profiles = {code: values for code in codes}
    info, original = select(market, pools, profiles, OPTIONS)
    assert info['eligible'] == 100 and original['regime'][0]['code'] == CODE
    tape = market.tapes[CODE]
    tape.indicative = indicative(price=1050)
    tape.close = quote(CLOSE, 1090, 4000000)
    assert select(market, pools, profiles, OPTIONS) == (info, original)
    confirm(market, original, OPTIONS)
    assert original['indicative'] == [] and len(original['regime']) == 1
    tape.anchors = (*tape.anchors[:2], quote(SIGNAL + 1))
    assert not regime(market, codes, OPTIONS)['active']


def test_confirmed_exit_needs_two_past_volume_windows_and_waits_30_seconds():
    account = AuctionAccount(OPTIONS, 'confirmed')
    account.enter(call_market(), [ROW], MONDAY)
    market = make_market(MONDAY)
    pullback = replace(quote(OPEN + 60, 1010, 2700), bids=tuple((1010 - i, 400) for i in range(5)))
    quotes = [quote(OPEN, 1010, 1000), quote(OPEN + 30, 1020, 2400), pullback,
              quote(OPEN + 89, 1070), quote(OPEN + 92, 1011), quote(DEADLINE, 1080)]
    market.tapes[CODE].exits = quotes
    market.tapes[CODE].mark = quotes[-2]
    risk.settle(market, {risk.PRIMARY: account})
    trade = account.orders[0]
    assert trade['confirmation'] == dict(earlier_shares=1400, recent_shares=300, bid_size=2000, ask_size=4000)
    assert trade['trigger_time'] == '09:31:00' and trade['ready'] == '09:31:30'
    assert trade['sales'][0]['time'] == '09:31:32'
    assert trade['fixed_0955']['status'] == 'no_timely_bid'
    assert trade['fixed_0955']['remaining'] == trade['buy']['shares']
    assert trade['diagnostics']['highest_bid_fen'] == 1070
    assert not fading_volume([quotes[0], pullback], 1, 15)
    assert not fading_volume([*quotes[:2], replace(pullback, volume=4000)], 2, 15)
    assert not fading_volume([*quotes[:2], quote(OPEN + 60, 1010, 2700)], 2, 15)


def test_discount_uses_only_last_continuous_print_and_strict_limit():
    market = call_market()
    source = [dict(**ROW, limit_fen=1010)]
    tape = market.tapes[CODE]
    for stale in (CLOSE_AUCTION, CLOSE_AUCTION - 17):
        tape.continuous_end = quote(stale, 1000)
        assert not discounted(market, source, OPTIONS)
    tape.continuous_end = quote(CLOSE_AUCTION - 2, 1000)
    capped = discounted(market, source, OPTIONS)
    assert capped[0]['limit_fen'] == 998 and source[0]['limit_fen'] == 1010
    account = AuctionAccount(OPTIONS, 'confirmed')
    tape.close = replace(tape.close, price=998)
    account.enter(market, capped, MONDAY)
    assert account.orders[0]['status'] == 'queue_unknown'
    tape.close = replace(tape.close, price=997)
    account.enter(market, capped, MONDAY)
    assert account.orders[1]['buy']['shares'] == 1000
    assert account.orders[1]['auction']['limit_fen'] == 998


def test_matched_exit_does_not_change_held_shares_or_count_dividend_twice():
    account = AuctionAccount(OPTIONS, 'confirmed')
    account.enter(call_market(), [ROW], MONDAY)
    market = make_market(MONDAY)
    market.actions[CODE] = (Decimal('0.05'), 0, 0, 0)
    market.tapes[CODE].exits = [quote(OPEN + 1500, 1010)]
    risk.settle(market, {risk.PRIMARY: account})
    trade = account.orders[0]
    assert trade['fixed_0955']['net_fen'] == trade['net_fen']
    assert trade['fixed_0955']['sales'] == trade['sales']
    assert trade['fixed_0955']['sales'] is not trade['sales']
    assert account.receivable == 4500


def test_missing_early_bids_never_become_a_low_open_or_certain_loss():
    account = AuctionAccount(OPTIONS, '093030')
    account.enter(call_market(), [ROW], MONDAY)
    market = make_market(MONDAY)
    market.tapes[CODE].exits = [quote(OPEN + 30, 980), quote(DEADLINE, 1090)]
    risk.settle(market, dict(example=account))
    trade = account.orders[0]
    assert trade['sales'][0]['time'] == '09:30:30'
    assert trade['diagnostics']['low_open'] is None
    assert trade['diagnostics']['below_cost'] is None
    assert trade['diagnostics']['ceiling_fen'] < 0


@pytest.mark.parametrize('only', [False, True])
def test_entry_honors_history_boundaries_and_no_future_filter(monkeypatch, only):
    following = MONDAY + timedelta(days=1)
    days = [FRIDAY, MONDAY] if only else [FRIDAY, MONDAY, following]
    monkeypatch.setattr(risk, 'calendar', lambda *args: days)
    monkeypatch.setattr(risk, 'sessions', lambda conn, d, n: [d - timedelta(days=i + 1) for i in range(n)])
    read = []

    def daily(conn, day):
        read.append(day)
        return {k: BAR for k in sample_day(day).tapes}

    def load(conn, pool, day, held, settings, *, subset, previous):
        market = sample_day(day)
        if day == MONDAY:
            del market.tapes[CODE]
        return market

    monkeypatch.setattr(risk, 'daily_bars', daily)
    monkeypatch.setattr(risk, 'load_market', load)
    report = risk.simulate(MagicMock(), None, FRIDAY, MONDAY, OPTIONS, only, None if only else MONDAY)
    assert len(report['signals']) == 2
    assert read[-1] == days[-2] and read[-2] < read[-1]
    assert report['signals'][1]['history_end'] == FRIDAY
    assert report['signals'][0]['picks']['regime'][0]['code'] == CODE
    risk.print_report(report)
    if only:
        assert not report['accounts'] and 'pending' not in report
    else:
        assert report['pending']['date'] == following
        assert not report['comparison']['early']['checks']['sold']
        assert report['accounts'][risk.PRIMARY]['trades'][0]['status'] == 'missing_replay'
        assert report['accounts'][risk.PRIMARY]['summary']['open_positions'] == 1
