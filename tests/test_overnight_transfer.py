import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from scripts.overnight import candles, cohorts, continuation, guard, indications, peers, transfer
from scripts.overnight.replay import CLOSE_AUCTION, SIGNAL
from tests.test_overnight_1450 import CODE, FRIDAY, MONDAY, quote
from tests.test_overnight_paths import example
from tests.test_overnight_risk import OPTIONS, indicative, sample_day


def candidate(code, price, linked, fading):
    row = example(code, price=price)
    row.update(upper_fen=1200, prices=(1150,) * 45 + (price,), linked=linked, fading=fading)
    return row


def test_third_group_and_date_checks_exclude_overlap_and_incomplete_history(tmp_path):
    codes = [f'{600000 + k}.SH' for k in range(360)]
    history = MagicMock()
    history.shortlist.return_value = ({'turnover': codes}, {})
    sample = dict(records=[dict(code=codes[0])], date=str(FRIDAY), due=str(MONDAY))
    leaders, target, _ = transfer.universe(history, FRIDAY, sample, [], 3)
    assert leaders == set(codes[:120]) and target == set(codes[240:])
    history.shortlist.assert_called_once_with(FRIDAY, count=360)
    signal = dict(date=str(FRIDAY), history_end=str(FRIDAY - timedelta(days=1)),
                  primary_pool=sorted(leaders), primary_locked=[], pool=codes[120:240])
    report = dict(primary=transfer.PRIMARY, report_sha256='same', split=None,
                  settings={transfer.ISOLATED: {}}, signals=[signal],
                  samples=[dict(sample, records=[dict(code=codes[120])])])
    validation = dict(report, primary=transfer.ISOLATED, group=3,
                      signals=[dict(signal, pool=sorted(target))],
                      samples=[dict(sample, records=[dict(code=codes[240])])])
    cohorts.check_inputs(report, validation)
    combined = tmp_path / 'third.json'
    combined.write_text(json.dumps(validation), encoding='utf8')
    samples, _, observing, cohort, digest = candles.inputs(report, 7, combined)
    assert not observing and cohort is None and digest
    assert [row['code'] for row in samples[0]['records']] == [codes[120], codes[240]]
    assert report['samples'][0]['records'] == [dict(code=codes[120])]
    with pytest.raises(ValueError, match='--gain 7'):
        candles.inputs(report, 3, combined)
    validation['signals'][0]['pool'] = codes[119:239]
    combined.write_text(json.dumps(validation), encoding='utf8')
    with pytest.raises(ValueError, match='预选池'):
        candles.inputs(report, 7, combined)
    validation['signals'][0]['history_end'] = str(FRIDAY)
    with pytest.raises(ValueError, match='日期'):
        cohorts.check_inputs(report, validation)
    history.shortlist.return_value = ({'turnover': codes[:-1]}, {})
    with pytest.raises(ValueError, match='预选池'):
        transfer.universe(history, FRIDAY, sample, [], 3)


def test_board_comparison_does_not_pair_across_exchanges_or_drop_missed_fills():
    a = candidate('600000.SH', 1080, False, True)
    b = candidate('000001.SZ', 1080, True, True)
    c = candidate('600001.SH', 1080, True, False)
    d = candidate('600002.SH', 1090, False, False)
    assert cohorts.by_board([a, b], 10000) == []
    c['net_fen'] = -100
    d.update(value_fen=None, net_fen=None)
    samples = [dict(date='2026-08-04', records=[a, b, c, d])]
    result = cohorts.matched_days(samples, 10000)
    assert result['known'] == result['wins'] == 1
    assert result['mean'] == pytest.approx(0.015)
    assert result['rest_mean'] is None
    c['net_fen'] = None
    result = cohorts.matched_days(samples, 10000)
    assert result['unresolved'] == 1 and result['mean'] is None


def test_manual_cap_applies_before_recheck_and_0955_shadow_preserves_missing_exits():
    picks = [dict(code='A'), dict(code='B')]
    signal = dict(date='2026-08-04', frozen=dict(isolated=picks), picks=dict(isolated=picks[1:]),
                  checks={'A': dict(accepted=False), 'B': dict(accepted=True)})
    report = dict(signals=[signal], samples=[dict(records=[example('A'), example('B')])])
    assert cohorts.fixed_slots(report, 1)['orders'] == 0
    two = cohorts.fixed_slots(report, 2)
    assert two['net_fen'] == 100 and two['rest_fen'] == 0
    trades = [dict(buy=True, exit_reason='timeout', net_fen=0),
              dict(buy=True, exit_reason='fixed', net_fen=50, fixed_0955=dict(net_fen=70))]
    assert cohorts.paired_exits(dict(trades=trades))['difference_fen'] == -20
    trades.append(dict(buy=True, status='missing_replay'))
    assert cohorts.paired_exits(dict(trades=trades))['difference_fen'] is None


def test_morning_vote_only_uses_previous_days_and_can_score_unfilled_examples():
    samples, signals = [], []
    for i in range(21):
        day = FRIDAY + timedelta(days=i)
        code = 'A' if i < 20 else 'B'
        row = dict(example(code, price=1080, filled=i == 20), hit=i < 4)
        samples.append(dict(date=str(day), due=str(day + timedelta(days=1)), records=[row]))
        picks = dict(isolated=[dict(code=code)])
        signals.append(dict(date=str(day), checks={code: dict(accepted=True)}, frozen=picks, picks=picks))
    report = dict(samples=samples, signals=signals)
    study = cohorts.morning_predictions(report, 10000)
    assert study['total'] == study['known'] == 1
    assert study['brier'] == pytest.approx(dict(base=0.04, price=0.25, joint=0.25))
    assert study['manual']['joint']['net_fen'] == 100
    vote = study['forecasts'][0]['joint']
    assert vote['rate'] == 0.5 and len(vote['matches']) == 8
    samples[-1]['records'][0].update(hit=None, net_fen=None, close_fen=900)
    unknown = cohorts.morning_predictions(report, 10000)
    assert unknown['known'] == 0 and unknown['forecasts'][0]['joint'] == vote
    assert unknown['manual']['joint']['bought'] == 1
    assert unknown['manual']['joint']['net_fen'] is None
    samples[0]['records'][0]['hit'] = None
    assert not cohorts.morning_predictions(report, 10000)['forecasts']
    samples[-2]['due'] = samples[-1]['due']
    with pytest.raises(ValueError, match='对齐'):
        cohorts.morning_predictions(report, 10000)


def test_fixed_dates_use_signal_dates_in_replay_and_serialized_reports():
    account = dict(equity=[dict(equity_fen=v) for v in (11000, 12100)])
    signals = [dict(date='2026-08-04'), dict(date='2026-08-06')]
    stats = cohorts.concentration(account, signals, 100)
    assert stats['without_fixed'] == pytest.approx(0.1)
    replay = [dict(date=date.fromisoformat(s['date'])) for s in signals]
    assert cohorts.concentration(account, replay, 100) == stats


def test_sell_on_a_reversal_does_not_consult_post_0940_quotes():
    trade = dict(date='2026-08-04', code=CODE, buy=True, exit_reason='fixed', net_fen=60,
                 auction=dict(cross_fen=1000), fixed_0955=dict(net_fen=100))
    accounts = {f'isolated_{p}_base': dict(trades=[trade]) for p in ('0935', '0945', 'confirmed')}
    row = dict(code=CODE, morning_fen=[1020, 1010, 1000])
    samples = [dict(date=trade['date'], records=[row])]
    actual = cohorts.exit_study(accounts, samples)['turning']
    assert actual['triggered'] == 1 and actual['difference_fen'] == -40
    row['morning_fen'][2] = 1080
    assert cohorts.exit_study(accounts, samples)['turning'] == actual
    for pair in ([1000, 990], [1030, 1030], [None, 990], [1010, None]):
        row['morning_fen'] = pair
        result = cohorts.exit_study(accounts, samples)['turning']
        assert result['triggered'] == 0 and result['missing'] == int(None in pair)


def test_auction_guard_uses_signal_price_and_keeps_first_slot_vacant_after_veto(monkeypatch):
    market = sample_day(FRIDAY)
    market.previous[CODE] = Decimal('10')
    tape = market.tapes[CODE]
    tape.anchors = (*tape.anchors[:-1], quote(SIGNAL, 1000))
    other = '600001.SH'
    market.tapes[other] = tape
    market.previous[other] = market.previous[CODE]
    frozen = [dict(code=c, price_fen=1000) for c in (CODE, other)]
    checks = {CODE: dict(accepted=False), other: dict(accepted=True, indicative_fen=990)}
    observed = {k: dict(v) for k, v in checks.items()}
    monkeypatch.setattr(guard.strength, 'submission_check', lambda m, c, s: observed[c])
    signal = dict(frozen=dict(isolated=frozen), checks=checks, picks=dict(isolated=frozen[1:]))
    expected = dict(isolated=frozen[1:], first=[], floor=frozen[1:], firstfloor=[])
    assert guard.verify_picks(market, signal, OPTIONS) == expected
    observed[other]['indicative_fen'] = 989
    with pytest.raises(ValueError, match='指示已变化'):
        guard.verify_picks(market, signal, OPTIONS)
    checks[other]['indicative_fen'] = 989
    assert guard.verify_picks(market, signal, OPTIONS) == dict(expected, floor=[])
    checks[CODE] = observed[CODE] = dict(accepted=True, indicative_fen=988)
    signal['picks']['isolated'] = frozen
    assert guard.verify_picks(market, signal, OPTIONS) == dict(isolated=frozen, first=frozen[:1], floor=[], firstfloor=[])
    checks[CODE]['indicative_fen'] = 990
    assert guard.verify_picks(market, signal, OPTIONS)['firstfloor'] == frozen[:1]


def test_rank_uses_external_breadth_and_filters_before_cap_without_next_day_fields():
    first = candidate('A', 1100, None, False)
    linked = candidate('B', 1090, True, True)
    other = candidate('C', 1080, False, False)
    locked = candidate('D', 1200, True, True)
    records = [first, linked, other, locked]
    chosen = transfer.rank(records, 1, 6, 5)
    assert not chosen['local'] and chosen['rally'][0]['code'] == 'A'
    assert chosen['rallylinked'] == chosen['fading']
    assert chosen['rallylinked'][0]['code'] == 'B'
    assert chosen['rallyisolated'][0]['code'] == 'C'
    linked.update(hit=False, close_fen=1200, net_fen=-10000)
    assert transfer.rank(records, 1, 6, 5) == chosen
    local = transfer.rank(records, 1, 5, 6)
    assert not local['rally'] and not local['rallylinked']
    assert local['local'] == chosen['rally'] and local['linked'] == chosen['linked']


def test_peer_groups_never_use_stocks_from_the_test_pool_as_leaders(monkeypatch):
    series = {k: {i: i for i in range(40)} for k in 'ABCDE'}
    monkeypatch.setattr(peers, 'residuals', lambda history, codes: {c: series[c] for c in codes})
    records = [dict(code='A'), dict(code='B')]
    transfer.peer_groups(records, None, set('CDE'), {'D'})
    for row in records:
        assert row['linked'] and {p['code'] for p in row['peers']} == set('CDE')
    transfer.peer_groups(records, None, set('CD'), {'D'})
    assert all(r['linked'] is None for r in records)


def test_reference_peer_check_excludes_self_and_later_outcomes(monkeypatch):
    leaders = set('ABCD')
    series = {k: {i: i for i in range(40)} for k in leaders}
    monkeypatch.setattr(peers, 'residuals', lambda history, codes: series)
    sample = dict(records=[candidate('A', 1090, None, False), candidate('B', 1080, None, False)])
    result = transfer.reference_peers(sample, None, leaders, {'C'}, 1)
    assert set(result) == {'A'} and result['A']['linked']
    assert {r['code'] for r in result['A']['peers']} == set('BCD')
    sample['records'][0].update(net_fen=-1000, close_fen=970, hit=False)
    assert transfer.reference_peers(sample, None, leaders, {'C'}, 1) == result


def test_verify_limit_uses_the_original_price_and_frame_age():
    market = sample_day(FRIDAY)
    tape = market.tapes[CODE]
    tape.anchors = (*tape.anchors[:-1], quote(SIGNAL - 2, 1099, 6000))
    entry = dict(code=CODE, upper_fen=1099, age_seconds=2)
    assert transfer.verified_limits(market, [entry], OPTIONS) == {CODE}
    with pytest.raises(ValueError, match='涨停'):
        transfer.verified_limits(market, [dict(entry, age_seconds=3)], OPTIONS)


def test_indication_requires_fresh_pre_submission_observations():
    check = dict(accepted=True, last_time='14:56:44', time='14:57:40',
                 last_fen=1000, indicative_fen=1000, indicated_shares=100)
    assert indications.direction(check, 15) == 'flat'
    assert indications.direction(dict(check, indicative_fen=1001), 15) == 'higher'
    assert indications.direction(dict(check, time='14:57:25', indicative_fen=999), 15) == 'lower'
    for invalid in (dict(time='14:57:41'), dict(time='14:57:24'), dict(last_time='14:56:43'),
                    dict(last_time='14:57:00'), dict(indicated_shares=0), dict(accepted=False)):
        with pytest.raises(ValueError, match='竞价指示'):
            indications.direction({**check, **invalid}, 15)


def test_indication_keeps_unfilled_orders_and_unresolved_exits_distinct():
    trade = dict(date='2026-08-04', bought=True, direction='higher', low_open=False,
                 premium=0.001, next_bid=0.01, value_fen=10000, net_fen=100)
    other = dict(trade, direction='lower', value_fen=20000, net_fen=-100)
    unfilled = dict(other, bought=False, value_fen=0, net_fen=0)
    rows = [trade, other, unfilled, dict(trade, date='2026-08-05')]
    stats = indications.summarize(rows)
    assert (stats['orders'], stats['bought'], stats['sold'], stats['wins']) == (4, 3, 3, 2)
    assert stats['per_yuan'] == 100 / 40000
    assert indications.same_day(rows) == {'2026-08-04': pytest.approx(0.015)}
    rows.append(dict(other, net_fen=None, low_open=None, next_bid=None))
    stats = indications.summarize(rows)
    assert stats['net_fen'] is None and stats['per_yuan'] is None
    assert stats['low_open']['known'] == stats['sold'] == 3
    assert not indications.same_day(rows)


def test_replay_new_pool_trade_and_reject_inconsistent_original(monkeypatch):
    history = MagicMock()
    history.days = [(FRIDAY - timedelta(days=1), {})]
    leaders = [f'{610000 + i}.SH' for i in range(120)]
    second = [f'{600000 + i}.SH' for i in range(120)]
    history.shortlist.return_value = ({'turnover': leaders + second},
                                      {c: dict(typical_shares=6000) for c in second})
    settings = replace(OPTIONS, capital=100000, count=5)
    report = dict(primary=continuation.PRIMARY, select_only=False, samples=[
        dict(date=str(FRIDAY), due=str(MONDAY), records=[])], coverage=[
            dict(date=str(FRIDAY), at_upper_1450=[
                dict(code=c, upper_fen=1100, age_seconds=0) for c in leaders[:6]]),
            dict(date=str(MONDAY), at_upper_1450=[])])
    market = sample_day(FRIDAY)
    for c in leaders[:6]:
        template = market.tapes[CODE]
        market.tapes[c] = replace(template, anchors=(*template.anchors[:-1], quote(SIGNAL, 1100)))
        market.listings[c] = market.listings[CODE]
        market.previous[c] = Decimal('10')
    tape = market.tapes[CODE]
    market.previous[CODE] = Decimal('10')
    tape.anchors = (*tape.anchors[:-1], quote(SIGNAL, 1070))
    tape.path = (1085,) * 45 + (1070,)
    tape.continuous_end = quote(CLOSE_AUCTION - 1, 1070)
    tape.indicative = indicative(price=1070)
    tape.close = replace(tape.close, price=1070)
    monkeypatch.setattr(transfer.paired, 'report_settings', lambda r: settings)
    monkeypatch.setattr(transfer.risk, 'calendar_and_history',
                        lambda *a: (None, [FRIDAY, MONDAY], history.days[0][0], history))
    monkeypatch.setattr(transfer.gaps, 'daily_bars', lambda *a: {})
    monkeypatch.setattr(peers, 'residuals', lambda h, codes: {c: {} for c in codes})

    def load(conn, pool, day, held, options, *, subset, previous):
        if day == FRIDAY:
            assert subset == set(leaders[:6] + second)
            return market
        assert subset == held == {CODE}
        return sample_day(MONDAY)

    monkeypatch.setattr(transfer, 'load_market', load)
    result = transfer.replay(MagicMock(), None, report)
    assert result['summary']['sold'] == result['summary']['bought'] == 1
    assert result['signals'][0]['picks']['rally'][0]['code'] == CODE
    assert result['samples'][0]['records'][0]['fading'] is False
    assert result['stats']['local_0955_base']['full']['orders'] == 0
    assert result['settings']['isolated_0955_slip']['slippage_bps'] == 5
    assert result['settings']['rallyisolated_0955_thin']['participation_bps'] == 50
    assert indications.study(result, 'rally')['stats']['full']['flat']['bought'] == 1
    report['samples'][0]['records'] = [dict(code=CODE)]
    with pytest.raises(ValueError, match='预选池'):
        transfer.replay(MagicMock(), None, report)
