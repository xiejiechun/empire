from copy import deepcopy
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest

from scripts.overnight import adaptive_model as timing
from scripts.overnight import joint_panel
from scripts.overnight.replay import PATH_CLOCKS

np = pytest.importorskip('numpy')
model = pytest.importorskip('scripts.overnight.joint_model')
study = pytest.importorskip('scripts.overnight.joint_study')


def candidate(code='a', price=1080):
    size = len(PATH_CLOCKS)
    daily = dict(bars=[[995, 1050, 970, 1000, 1500]] * 20, body=.005, upper_wick=.35,
                 lower_wick=.2, gain5=.03, high20=1050, ma5=10., ma20=9.75,
                 recent_volume=1.5, last_volume=1.8)
    return dict(code=code, prices=[1030] * (size - 1) + [price], volumes=list(range(1, size + 1)),
                price_fen=price, reference_fen=1000, upper_fen=1100, typical_shares=100, daily=daily,
                check=dict(code=code, accepted=True), order=dict(code=code, buy=None, date=1, due=2),
                morning=dict(hit=False))


def test_signal_rejects_already_locked_and_mismatched_prices():
    locked = candidate('b', 1100)
    valid = candidate('a', 1070)
    assert joint_panel.strong([locked, valid]) == [valid]
    for row in (locked, candidate(price=1069), dict(valid, prices=[1080] * 46)):
        with pytest.raises(ValueError, match='候选'):
            model.vector(row, .5, 'full')


def test_feature_cutoff_and_ablation():
    row = candidate()
    later = dict(row, order=None, executions='unknown', check=None, morning={'hit': True}, close_fen=1088)
    assert model.vector(row, .5, 'full') == model.vector(later, .5, 'full')
    changed = deepcopy(row)
    changed['volumes'][-1] += 10
    assert model.vector(row, .5, 'no_flow') == model.vector(changed, .5, 'no_flow')
    assert model.vector(row, .5, 'full') != model.vector(changed, .5, 'full')
    changed = deepcopy(row)
    changed['daily']['body'] = -.08
    assert model.vector(row, .5, 'no_daily') == model.vector(changed, .5, 'no_daily')
    assert model.vector(row, .5, 'full') != model.vector(changed, .5, 'full')


def test_freeze_ignores_late_approval_and_unavailable_exits():
    rows = [candidate('a'), candidate('b', 1090), candidate('c', 1075)]
    day = dict(date=1, candidates=rows, market=dict(active=True))
    scores = {(1, r['code']): dict.fromkeys((*model.FEATURES, *model.SEEDS, 'hit'), .04 - .01 * i)
              for i, r in enumerate(rows)}
    picks = model.freeze(day, scores)
    assert picks['leader'] == picks['matched'] == picks['blend'] == 'b'
    assert picks['full'] == picks['positive'] == 'a'
    rows[0]['check'].update(accepted=False)
    rows[0]['morning'] = dict(hit=None)
    rows[1]['executions'] = {}
    assert model.freeze(day, scores) == picks
    scores[1, 'a']['full'] = scores[1, 'b']['full'] = scores[1, 'c']['full'] = 0
    result = model.freeze(day, scores)
    assert result['positive'] is None and result['matched'] is None and result['full'] == 'b'
    day['market']['active'] = False
    assert all(v is None for v in model.freeze(day, scores).values())


def test_buy_training_uses_only_completed_labels_and_equal_date_weight():
    history = [dict(date=i, due=i + 1, candidates=[candidate()], market=dict(breadth=.4))
               for i in range(timing.WARMUP)]
    history[0]['candidates'].append(candidate('b'))
    history[0]['candidates'][0]['check']['accepted'] = False
    values = model.train_rows(history, timing.WARMUP, 2_000_000)
    assert len(values) == timing.WARMUP + 1
    assert values[0][3] == values[1][3] == .5 and values[2][3] == 1
    assert all(r[2] == 0 for r in values)
    history[0]['candidates'][0]['morning']['hit'] = True
    history[0]['candidates'][1]['morning']['hit'] = None
    events = model.train_rows(history, timing.WARMUP, 2_000_000, predict_hit=True)
    assert len(events) == timing.WARMUP and events[0][2] == .02
    assert all(v[2] == -.02 for v in events[1:])
    with pytest.raises(ValueError, match='尚未揭晓'):
        model.train_rows(history, timing.WARMUP - 1, 2_000_000)


def test_training_predictions_are_invariant_to_future_days():
    days = [dict(date=i, due=i + 1, candidates=[candidate(price=1071 + i)], market=dict(breadth=.5))
            for i in range(timing.WARMUP + 2)]
    history, evaluation = days[:-2], days[-2:]
    before, _, _ = model.buy_scores(history, evaluation, 2_000_000)
    evaluation[1]['candidates'][0]['volumes'][-1] = 1_000_000
    evaluation[0]['candidates'][0].update(order=None, morning=None, executions=None)
    after, _, _ = model.buy_scores(history, evaluation, 2_000_000)
    assert before[timing.WARMUP, 'a'] == pytest.approx(after[timing.WARMUP, 'a'])


def test_ordinary_limit_assumption_never_overwrites_source():
    key = ('limit_rules', 'SH', 'MAIN', 'limit_ratio')
    market = SimpleNamespace(rates={key: Decimal('.08')})
    joint_panel.ordinary_limits(market)
    assert len(market.rates) == 5 and market.rates[key] == Decimal('.08')
    assert market.rates['limit_rules', 'BJ', 'ALL', 'limit_ratio'] == Decimal('.3')


def test_share_conversion_retains_signals_and_blocks_profit(monkeypatch):
    row = candidate()
    row.update(value_fen=108000, close_fen=1080)
    size = len(timing.DECISIONS)
    monkeypatch.setattr(joint_panel.adaptive_panel, 'features', lambda *args: ({}, [[.1]] * size))
    market = SimpleNamespace(actions={'a': (0, .45, 0, 0)}, reference=lambda _: 745)
    item = joint_panel.settle(market, {'a': row}, {'a': []}, None)[0]
    assert item['forced_remaining'] == 100 and item['forced_status'] == 'share_action_unknown'
    assert len(item['x']) == size and item['y'] == [None] * size
    assert all(r['remaining'] == 100 and not r['sales'] for r in row['executions'][100].values())
    assert {'09:54:00', '09:53:30', '09:30:00'} <= row['executions'][100].keys()


def test_missing_exit_not_imputed_or_removed_from_matched_days():
    missing = dict(net_fen=None, reason='deadline', remaining=100, last=None)
    row = dict(shares=100, accepted=True, sales=dict(full=missing, force=missing))
    d = dict(date='2026-05-20', picks=dict(full='a', leader=None), outcomes={'a': row})
    group = study.metrics([d], 'full', 'full', 10000000)
    assert group['remaining'] == 100 and group['net_fen'] is None and group['drawdown'] is None
    check = study.compare([d], 'full', 'leader', 10000000)
    assert check['missing'] == [d['date']] and check['paired'] is None and check['delta'] is None


def test_morning_does_not_condition_on_a_fill():
    morning = dict(base_fen=1000, hit=True, morning_fen=[1030, 990, None, None, 995],
                   morning_shares=[100, 200, None, None, 150])
    row = dict(shares=0, accepted=False, morning=morning, typical_shares=2000)
    day = dict(picks=dict(full='a'), outcomes={'a': row})
    result = study.opening([day], 'full')
    assert result['hits'] == 1 and result['path'][1]['volume'] == .1
    assert result['path'][0]['change'] == pytest.approx(.03)
    stream = StringIO()
    flat = dict(date=1, due=2, picks=dict.fromkeys(model.MODELS), outcomes={})
    study.export(dict(days=[flat]), stream)
    assert all(len(line.split(',')) == 24 for line in stream.getvalue().splitlines())


def test_shuffle_never_mixes_dates_and_preserves_input_boundaries():
    diag = study.joint_diagnostics
    pending = [(dict(date=d), candidate(c)) for d in ['2026-04-01', '2026-04-02'] for c in ('a', 'b')]
    matrix = np.array([model.vector(row, .5, 'full') for _, row in pending])
    matrix += np.arange(len(matrix))[:, None]
    variants = diag.shuffle(matrix, pending).reshape(1 + 2 * diag.DRAWS, *matrix.shape)
    np.testing.assert_array_equal(variants[0], matrix)
    for i, cols in enumerate(diag.COLUMNS.values()):
        batch = variants[1 + i * diag.DRAWS:1 + (i + 1) * diag.DRAWS]
        assert np.any(batch[:, :, cols] != matrix[:, cols])
        for start in (0, 2):
            actual = np.sort(batch[:, start:start + 2, :], axis=1)
            expected = np.broadcast_to(matrix[start:start + 2], actual.shape)
            np.testing.assert_array_equal(actual, expected)
        fixed = np.ones(matrix.shape[1], dtype=bool)
        fixed[cols] = False
        assert (batch[:, :, fixed] == matrix[:, fixed]).all()


def test_gain_band_uses_integer_boundaries_and_keeps_unresolved_targets():
    morning = dict(hit=None, base_fen=None, morning_fen=[None] * 6, morning_shares=[None] * 6)
    cases = {i: dict(price_fen=i, reference_fen=1000, shares=100, morning=morning,
                     sales=dict(full=dict(net_fen=None))) for i in (1070, 1090, 1100, 1150)}
    bands = study.joint_diagnostics.bands([dict(market=dict(active=True), outcomes=cases)], 2_000_000)
    assert all(v['targets'] == v['unknown'] == 1 and v['net'] is None for v in bands.values())
