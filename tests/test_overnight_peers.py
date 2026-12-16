import json
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from empire.features.graymarket.contract import CONTRACT, digest
from scripts.overnight import allocation, peers, risk, targets
from scripts.overnight.gaps import OpeningHistory
from scripts.overnight.replay import SIGNAL
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, quote
from tests.test_overnight_risk import BAR, OPTIONS, sample_day

SETTINGS = replace(OPTIONS, count=5, capital=100000)


def test_flow_requires_intact_prior_days_and_valid_turnover(monkeypatch):
    rows = [[CODE, '样本', '3', '-2', '1', '0.1', '11', '0.01', '153403', 3]]
    conn = MagicMock()
    head = conn.execute.return_value.first
    head.return_value = (1, CONTRACT, digest(rows))
    monkeypatch.setattr(peers, 'read_rows', lambda conn, stamp: rows)
    assert peers.read_flow(conn, FRIDAY) == {CODE: 1}
    for wrong in [(1, CONTRACT + 1, digest(rows)), (2, CONTRACT, digest(rows)), (1, CONTRACT, b'old')]:
        head.return_value = wrong
        with pytest.raises(ValueError, match='摘要'):
            peers.read_flow(conn, FRIDAY)
    head.return_value = None
    assert peers.read_flow(conn, FRIDAY) == {}
    read = []

    def fetch(conn, day):
        read.append(day)
        return {CODE: day}

    monkeypatch.setattr(peers, 'read_flow', fetch)
    history = SimpleNamespace(days=[(d, {CODE: (None, 20)}) for d in range(1, 4)])
    flows = peers.prior_flows(conn, history, 4, {})
    assert read == [1, 2, 3]
    assert peers.flow_features(CODE, flows, history.days) == dict(main_yuan=[1, 2, 3], flow_ratio=0.1, inflow_days=3)
    history.days.append((4, {CODE: (None, 0)}))
    flows = peers.prior_flows(conn, history, 5, flows)
    assert read == [1, 2, 3, 4] and list(flows) == [2, 3, 4]
    assert peers.flow_features(CODE, flows, history.days[-3:]) is None
    assert peers.flow_features('other', flows, history.days[-3:]) is None
    with pytest.raises(ValueError, match='之前'):
        peers.prior_flows(conn, history, 4, flows)


def test_clipped_market_residuals_skip_gaps_and_ex_dates():
    history = OpeningHistory()
    history.advance(0, {c: BAR for c in 'abc'})
    history.advance(1, {'a': (10, 13, 100, 10), 'b': (10, 10, 100, 10), 'c': (None, 7, 100, 10)})
    history.advance(2, {'a': BAR, 'd': BAR})
    history.advance(3, {'b': BAR})
    series = peers.residuals(history, ['b', 'a', 'c', 'd'])
    assert series == {'a': {1: 0.05, 2: 0}, 'b': {1: -0.05}, 'c': {}, 'd': {}}


def test_historical_neighbors_precede_quote_filter_and_reject_self():
    own = {i: i for i in range(40)}
    series = {code: own for code in 'abcdefghijk'}
    series['zero'] = dict.fromkeys(own, 0)
    series['short'] = {i: i for i in range(31)}
    series['opposite'] = {i: -i for i in own}
    assert [c for _, c, _ in peers.neighbors('a', series)] == list('bcdefghi')
    current = {c: (0.01, 0.002) for c in 'abcjk'}
    assert peers.link_features('a', series, current) is None
    current['i'] = (0.04, 0.005)
    features = peers.link_features('a', series, current)
    assert features['group_tail'] == pytest.approx(0.003)
    assert features['relative'] == pytest.approx(-0.01)
    market = sample_day(FRIDAY)
    tape = market.tapes[CODE]
    for when in (SIGNAL + 1, SIGNAL - 16):
        tape.anchors = (*tape.anchors[:2], quote(when))
        assert not peers.moves(market, [CODE], SETTINGS)


def test_dynamic_allocation_orders_once_reserves_unused_slots_and_reverses():
    picks = [dict(code=str(i), risk=i) for i in [3, 0, 2, 1, 4]]
    dynamic = allocation.WeightedAccount(SETTINGS)
    reverse = allocation.WeightedAccount(SETTINGS, reverse=True)
    assert dynamic.budgets(picks) == [1500000, 3000000, 2000000, 2500000, 1000000]
    assert reverse.budgets(picks) == [2500000, 1000000, 2000000, 1500000, 3000000]
    assert dynamic.budgets(picks[:2]) == [1000000, 3000000]
    assert dynamic.budgets(picks[:1]) == [2000000]
    assert not dynamic.budgets([])
    dynamic.cash = 10013
    assert sum(dynamic.budgets(picks[:4])) <= 10013 * 4 / 5


def test_attribution_distinguishes_scaling_from_returns_and_missing_sales():
    def trade(day, amount, pnl, left=0):
        return dict(date=day, code=CODE, buy=dict(value_fen=amount), net_fen=pnl, remaining=left)

    accounts = {allocation.PRIMARY: dict(trades=[trade(1, 2000, 60), trade(2, 500, 10), trade(3, 500, None, 5)]),
                allocation.EQUAL: dict(trades=[trade(1, 1000, 20), trade(3, 500, 10)])}
    result = allocation.matched_capital(accounts, range(1, 5))
    assert result['efficiency_fen'] == pytest.approx(10)
    assert result['size_fen'] == pytest.approx(30)
    assert result['counts'] == dict(paired=1, idle=1, one_sided=1, unresolved=1)


def test_tail_averages_have_equal_day_weight_and_keep_unfilled_orders():
    def record(rank, value, net):
        return dict(ranks=dict.fromkeys(peers.SCORES, rank), low_open=None, hit=None, value_fen=value, net_fen=net)

    samples = [dict(records=[record(0.1, 100, 1), record(0.9, 100, 4), record(0.9, 200, 8)]),
               dict(records=[record(0.1, 100, 1), record(0.9, 100, -2)]),
               dict(records=[record(0.1, 100, 8), record(0.9, None, None), record(0.9, 100, None)])]
    tail = allocation.tails(samples)['link']
    assert tail['high']['selected'] == 5 and tail['high']['bought'] == 4 and tail['high']['sold'] == 3
    assert tail['high']['known_open'] == 0
    assert tail['paired_days'] == 2 and tail['high_wins'] == 1
    assert tail['high_net'] == pytest.approx(0.01) and tail['low_net'] == pytest.approx(0.01)


def test_peer_simulation_freezes_ranks_and_keeps_missing_exits(monkeypatch):
    days = [FRIDAY, MONDAY]
    monkeypatch.setattr(risk, 'calendar', lambda *args: days[:1] if args[-1] else days)
    monkeypatch.setattr(risk, 'sessions', lambda conn, d, n: [d - timedelta(days=i + 1) for i in range(n)])
    codes = sorted(sample_day(FRIDAY).tapes)
    complete = False
    unfilled = codes[12]
    shortlist = OpeningHistory.shortlist

    def pools(history, day):
        groups, profiles = shortlist(history, day)
        if day == MONDAY:
            for group in groups.values():
                group.remove(unfilled)
        return groups, profiles

    def daily(conn, day):
        bars = dict.fromkeys(codes, BAR)
        if day.day % 2:
            for code in codes[:20]:
                bars[code] = (BAR[0], Decimal('10.03'), *BAR[2:])
        return bars

    def load(conn, pool, day, held, settings, *, subset, previous):
        market = sample_day(day)
        if day == MONDAY:
            assert CODE in held and codes[10] in held
            assert unfilled not in held and unfilled in subset
            market.tapes[unfilled].peak = 1040
            market.tapes[unfilled].peak_second = 34202
            del market.tapes[CODE]
        else:
            market.tapes[unfilled].close = None
            if complete:
                market.tapes[CODE].close = None
        return market

    monkeypatch.setattr(OpeningHistory, 'shortlist', pools)
    monkeypatch.setattr(risk, 'daily_bars', daily)
    monkeypatch.setattr(risk, 'load_market', load)
    monkeypatch.setattr(peers, 'read_flow', lambda conn, day: dict.fromkeys(codes, 10))
    inputs = (MagicMock(), None, FRIDAY, FRIDAY, SETTINGS)
    report = risk.simulate(*inputs, False, use_peers=True)
    risk.print_report(report)
    signal = report['signals'][0]
    assert signal['flow_history'][-1]['date'] < FRIDAY and signal['common_pool'] == 20
    assert signal['picks']['combined'][0]['code'] == CODE
    assert not report['comparison']['full']['checks']['sold']
    account = report['accounts'][allocation.PRIMARY]
    assert account['trades'][0]['status'] == 'missing_replay'
    assert account['trades'][0]['auction']['partial']
    assert account['summary']['open_positions'] == 1
    probe = next(r for r in report['samples'][0]['records'] if r['code'] == CODE)
    assert probe['remaining'] > 0 and probe['net_fen'] is None and probe['hit'] is None
    missed = next(r for r in report['samples'][0]['records'] if r['code'] == unfilled)
    assert missed['value_fen'] is None and missed['hit'] is True
    # The missing holding and the unfilled name outside the new shortlist both drop out.
    assert report['pending']['common_pool'] == 18
    complete = True
    only = risk.simulate(*inputs, True, use_peers=True)
    assert only['signals'][0]['picks'] == signal['picks']
    assert not only['accounts'] and not only['samples'] and 'pending' not in only


def test_targets_only_use_known_mornings_and_preserve_cash_and_unknowns():
    signals, samples = [], []
    for day in range(12):
        signals.append(dict(date=day, common_pool=2, regime=dict(active=day != 11),
                            picks=dict(combined=[dict(code='A')] if day != 11 else [])))
        records = [dict(code='A', ranks=dict.fromkeys(targets.FACTORS, 0.9), hit=True,
                        value_fen=1000, net_fen=-100),
                   dict(code='B', ranks=dict.fromkeys(targets.FACTORS, 0.1), hit=False,
                        value_fen=None, net_fen=None)]
        samples.append(dict(date=day, due=day + 1, records=records))
    report = dict(primary=allocation.PRIMARY, select_only=False, signals=signals, samples=samples,
                  settings=dict(count=1, capital=100), pending=dict(date=12))
    high, idle = targets.study(report)['daily']
    assert high['date'] == high['learned_through'] == 10 and high['start'] == 0
    assert high['results']['hit']['codes'] == ['A']
    assert high['results']['profit']['codes'] == ['B'] and high['results']['profit']['net'] == 0
    assert not idle['results']['hit']['codes']
    samples[10]['records'][0].update(hit=None, net_fen=None)
    changed = targets.study(report)
    assert changed['daily'][0]['weights'] == high['weights']
    assert changed['daily'][0]['results']['hit']['net'] is None
    assert changed['summary']['hit']['known_days'] == 1 and changed['summary']['hit']['sold'] == 0
    samples[8]['due'] = 11
    with pytest.raises(ValueError, match='日期'):
        targets.study(report)


def test_target_cash_accounts_verify_original_outcomes_and_clock(monkeypatch):
    monkeypatch.setattr(targets, 'calendar', lambda *args: [FRIDAY, MONDAY])
    monkeypatch.setattr(targets, 'load_market', lambda conn, pool, d, *args, **kwargs: sample_day(d))
    row = dict(code=CODE, price_fen=1000)
    row.update({k + '_rank': 0.9 for k in peers.SCORES})
    probes = allocation.independent_orders(sample_day(FRIDAY), [row], SETTINGS, MONDAY)
    risk.settle(sample_day(MONDAY), probes)
    records = allocation.observations(sample_day(MONDAY), probes)
    dates = [FRIDAY - timedelta(days=i) for i in reversed(range(11))] + [MONDAY]
    samples = [dict(date=d, due=dates[i + 1], records=records) for i, d in enumerate(dates[:-1])]
    signals = [dict(date=d, common_pool=1, regime=dict(active=True),
                    picks=dict(combined=[row], regime=[row])) for d in dates[:-1]]
    report = dict(primary=allocation.PRIMARY, select_only=False, settings=asdict(SETTINGS),
                  pending=dict(date=MONDAY), samples=samples, signals=signals)
    data = json.loads(json.dumps(report, default=str))
    result = targets.replay(MagicMock(), None, data)
    assert result['checked'] == 1
    assert result['stats']['hit_confirmed_base']['sold'] == 1
    assert result['accounts']['hit_confirmed_base']['trades'][0]['fixed_0955']['status'] == 'sold'
    assert result['stats']['hit_confirmed_slip']['net'] < result['stats']['hit_confirmed_base']['net']
    data['samples'][-1]['records'][0]['net_fen'] += 1
    with pytest.raises(ValueError, match='原报告不同'):
        targets.replay(MagicMock(), None, data)
