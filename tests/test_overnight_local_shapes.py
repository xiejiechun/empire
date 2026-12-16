from copy import deepcopy
from datetime import date, timedelta

import pytest

from scripts.overnight import local_check, local_shapes, local_study
from scripts.overnight.replay import PATH_CLOCKS


def feature_fixture():
    bars = [[1000, 1020, 980, 1000, 1000] for _ in range(20)]
    row = dict(code='A', reference_fen=1000, price_fen=1000,
               prices=[1000] * len(PATH_CLOCKS), volumes=list(range(100, 4700, 100)))
    prior = list(range(5))
    library = {d: {'A': dict(prices=[1000] * 48, volumes=list(range(100, 4900, 100)))} for d in prior}
    return row, prior, library, bars


def test_shape_features_ignore_all_future_and_later_same_day_values():
    row, prior, library, bars = feature_fixture()
    before = local_shapes.features(row, prior, library, bars)
    row.update(close_fen=1500, peak_fen=1, net_fen=-500, morning_fen=[1] * 6)
    for frames in library.values():
        frames['A']['volumes'][-2:] = [999999, 9999999]
    assert local_shapes.features(row, prior, library, bars) == before
    assert before['flags']['afternoon_base']
    assert not before['flags']['dry_expand']


def test_dry_expansion_compares_the_same_cutoff_not_prior_full_day():
    row, prior, library, bars = feature_fixture()
    for bar in bars[-3:]:
        bar[4] = 700
    row['volumes'] = list(range(200, 9400, 200))
    assert local_shapes.features(row, prior, library, bars)['flags']['dry_expand']
    for frames in library.values():
        frames['A']['volumes'][45] = 9000
    assert not local_shapes.features(row, prior, library, bars)['flags']['dry_expand']


def test_late_volume_uses_disjoint_twenty_minute_intervals_and_no_downmove():
    row, prior, library, bars = feature_fixture()
    row['volumes'][-4:] = [4400, 4500, 4600, 4700]
    assert local_shapes.features(row, prior, library, bars)['flags']['late_mild']
    row['prices'][-1] = row['price_fen'] = 999
    assert not local_shapes.features(row, prior, library, bars)['flags']['late_mild']
    row['volumes'][-1] = 0
    with pytest.raises(ValueError, match='成交量'):
        local_shapes.features(row, prior, library, bars)


def samples():
    start = date(2026, 1, 1)
    result = []
    for i in range(22):
        rows = []
        for code, positive in [('A', True), ('B', True), ('C', False), ('D', False)]:
            rows.append(dict(code=code, reference_fen=1000, next_reference_fen=1000,
                             price_fen=1000, upper_fen=1100, gain=0, complete=True,
                             peak_fen=1040 if positive else 1000, value_fen=10000, net_fen=100,
                             shape=dict(flags={k: positive for k in local_shapes.COMBOS})))
        result.append(dict(date=str(start + timedelta(days=i)), due=str(start + timedelta(days=i+1)), records=rows))
    return result


def test_natural_passes_are_not_the_manual_cap_and_current_label_cannot_select():
    data = samples()
    signals = local_study.walk(data, 10000)
    first = signals[0]
    assert first['passed']['rolling'] == ['A', 'B']
    assert [r['code'] for r in first['frozen']['rolling']] == ['A']
    assert first['training_due'] == first['date']
    changed = deepcopy(data)
    for s in changed[20:]:
        for r in s['records']:
            r.update(peak_fen=1, net_fen=-999999)
    rerun = local_study.walk(changed, 10000)[0]
    assert {k: v for k, v in rerun.items() if k != 'seconds'} == {k: v for k, v in first.items() if k != 'seconds'}
    data[0]['due'] = data[2]['date']
    with pytest.raises(ValueError, match='标签'):
        local_study.walk(data, 10000)


def test_unknown_and_unsold_are_not_positive_training_cash_but_unfilled_are_cash():
    data = samples()[:20]
    for s in data:
        for r in s['records'][:2]:
            r['net_fen'] = None
    assert not local_study.activation(data, 10000)['recovery']['active']
    for s in data:
        for r in s['records'][:2]:
            r['value_fen'] = None
    active = local_study.activation(data, 10000)['recovery']
    assert active['n'] == 40 and active['net'] == 0 and not active['active']


def test_daily_export_keeps_all_natural_names_when_the_only_target_is_rejected(tmp_path):
    import csv
    data = samples()
    signals = local_study.walk(data, 10000)
    for signal in signals:
        signal.update(checks={'A': dict(reason='continuous_upper')},
                      picks={m: [] for m in local_study.MODELS}, next_observations={})
    accounts = {f'{m}_{s}': dict(trades=[]) for m in local_study.MODELS
                for s in ('0955_base', '0955_slip', 'confirmed_base', 'confirmed_slow')}
    target = tmp_path / 'daily.csv'
    local_check.export_daily(dict(signals=signals, accounts=accounts), target)
    with target.open(encoding='utf-8-sig') as stream:
        rows = list(csv.DictReader(stream))
    row = next(r for r in rows if r['规则'] == 'rolling')
    assert row['自然过关数'] == '2' and row['全部过关代码'] == 'A;B'
    assert row['唯一目标'] == 'A' and row['获准申报'] == 'False'
    assert row['0955_base_状态'] == '复核放弃' and row['0955_base_买入股数'] == '0'
