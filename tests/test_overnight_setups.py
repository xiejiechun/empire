from unittest.mock import MagicMock

import pytest

from scripts.overnight import candles, extension, setup_study, setups
from tests.test_overnight_1450 import CODE, FRIDAY
from tests.test_overnight_paths import example


def candidate(code, price):
    row = example(code, price=price)
    bars = [[1000, 1200, 980, 1000, 5000] for _ in range(10)]
    bars.extend([1000, 1150, 1000, 1000, 5000] for _ in range(10))
    row.update(daily=dict(morning=True, bars=bars, breakout=False, volume=False), upper_fen=1100)
    return row


def test_windows_use_exact_boundaries_and_consecutive_20_minute_increments():
    row = candidate(CODE, 1070)
    row['volumes'] = list(range(1, 47))
    row['volumes'][5:24] = [30] * 19
    row['volumes'][23:37] = [45] * 14
    row['volumes'][37:41] = [70] * 4
    row['volumes'][41:45] = [80] * 4
    row['volumes'][-1] = 90
    flags = setups.conditions(row)
    assert flags['early'] and flags['afternoon'] and not flags['late']
    assert flags['reset'] and flags['narrow'] and flags['lower']
    row['volumes'][-1] = 91
    flags = setups.conditions(row)
    assert not flags['early'] and flags['late']
    row['volumes'].pop()
    with pytest.raises(ValueError, match='完整'):
        setups.conditions(row)


def test_prior_five_sessions_and_contraction_are_independent_of_next_day():
    row = candidate(CODE, 1080)
    bars = row['daily']['bars']
    bars[-6][3] = 999
    bars[-7][1] = 1151
    flags = setups.conditions(row)
    assert not flags['rest'] and not flags['reset'] and not flags['narrow']
    row.update(hit=True, net_fen=999, morning_shares=[1000] * 6, close_fen=300)
    assert setups.conditions(row) == flags
    bars[-6][3] = 1000
    row['daily']['breakout'] = True
    flags = setups.conditions(row)
    assert flags['rest'] and not flags['below'] and not flags['reset']


def test_veto_only_vs_pre_filtering_and_limit_exclusion():
    leader = candidate(CODE, 1090)
    leader['daily']['bars'][-6][3] = 995
    runner = candidate('600001.SH', 1070)
    not_strong = candidate('600002.SH', 1099)
    not_strong['daily']['morning'] = False
    locked = candidate('600003.SH', 1100)
    missing = dict(leader, daily=None, code='600004.SH')
    rows = [locked, not_strong, leader, runner, missing, candidate('600005.SH', 1069)]
    picks = candles.shortlist(rows, 7, study_setups=True)
    assert picks['gain'][0]['code'] == not_strong['code']
    assert picks['morning'][0]['code'] == CODE
    assert not picks['rest'] and not picks['reset']
    assert picks['rerank'][0]['code'] == runner['code']
    assert [r['code'] for r in rows if 'setup' in r] == [CODE, runner['code']]
    assert all(not items for items in candles.shortlist([], 7, study_setups=True).values())


def test_fixed_share_attribution_keeps_unsold_unknown():
    signals = [dict(date='D', frozen={k: [dict(code=CODE)] for k in setups.FILTERS})]
    trade = dict(date='D', status='partial', buy=dict(value_fen=10_000))
    account = dict(trades=[trade, dict(date='E', status='sold', buy=dict(value_fen=2000), net_fen=50)])
    result = setups.attribution([], signals, account)['rest']
    assert result['kept']['bought'] == 1 and result['kept']['sold'] == 0
    assert result['kept']['profit_fen'] is None and result['kept']['net_per_yuan'] is None
    assert result['skipped']['net_per_yuan'] == 0.025


def test_extension_checks_all_earlier_groups_and_membership():
    codes = [f'{600000 + k}.SH' for k in range(600)]
    history = MagicMock()
    history.shortlist.return_value = ({'turnover': codes}, {})
    second = dict(primary_pool=codes[:120], pool=codes[120:240])
    third = dict(pool=codes[240:360])
    new, _ = extension.universe(history, FRIDAY, second, third)
    assert new == codes[360:]
    third['pool'] = codes[241:361]
    with pytest.raises(ValueError, match='第 3 组'):
        extension.universe(history, FRIDAY, second, third)
    sample = dict(date='2026-07-06', history_end='2026-07-03', pool=new, records=[candidate(new[0], 1070)])
    report = dict(primary=extension.PRIMARY, samples=[sample], coverage=[dict(date=sample['date'])])
    extension.validate(report)
    with pytest.raises(ValueError, match='--gain 7'):
        candles.study(None, None, report)
    sample['records'][0]['code'] = codes[0]
    with pytest.raises(ValueError, match='候选'):
        extension.validate(report)
    sample['pool'][-1] = new[0]
    with pytest.raises(ValueError, match='重复'):
        extension.validate(report)


def test_earlier_period_observes_only_7_to_under_9_and_keeps_missing_results():
    first = candidate(CODE, 1080)
    first.update(morning_shares=[None] * 6, morning_fen=[None] * 6, hit=None, next_reference_fen=None)
    second = candidate('600001.SH', 1070)
    second.update(morning_shares=[500] * 6, morning_fen=[1100] * 6, hit=True, next_reference_fen=1070)
    second['daily']['morning'] = False
    rows = [first, second, candidate('600002.SH', 1090), candidate('600003.SH', 1069)]
    result = setup_study.observations([dict(records=rows)])
    assert result['all']['n'] == 2 and result['all']['hit']['known'] == 1
    assert result['other']['volume'][0]['mean'] == .1
    assert result['leader']['hit']['mean'] is None
    assert result['reset_leader']['n'] == 1


def test_pairing_uses_one_draw_for_both_curves_and_rejects_date_shifts(monkeypatch):
    monkeypatch.setattr(setup_study, 'DRAWS', 100)
    curve = [1.01, .998, 1., 1.04, .96, 1., .99]
    pair = setup_study.paired_blocks(curve, curve)
    assert (pair['delta'], pair['low'], pair['high']) == (0., 0., 0.)
    with pytest.raises(ValueError, match='缺少交易日'):
        setup_study.paired_blocks(curve, curve[:-1])
    sample = dict(history_end='2026-07-03', date='2026-07-06', due='2026-07-07', records=[dict(code=CODE)])
    earlier = dict(rank_start=121, rank_end=360, observe_only=True,
                   samples=[dict(history_end='2026-07-02', date='2026-07-03', due='2026-07-06')])
    original = dict(observe_only=False, gain=7, settings={}, split=None,
                    samples=[sample], report_sha256='a', combined_sha256='b')
    check = dict(original, reference_hashes=['a', 'b'], samples=[dict(sample, pool=['600001.SH'])])
    setup_study.validate(earlier, original, check)
    check['samples'][0]['pool'] = [CODE]
    with pytest.raises(ValueError, match='重叠'):
        setup_study.validate(earlier, original, check)
    check['samples'][0]['due'] = '2026-07-08'
    with pytest.raises(ValueError, match='信号日'):
        setup_study.validate(earlier, original, check)
