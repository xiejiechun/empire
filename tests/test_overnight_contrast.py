import csv
from datetime import date
from io import StringIO

import pytest

from scripts.overnight import adaptive_model as timing
from scripts.overnight import contrast_exits, joint_panel
from scripts.overnight.portfolio import clock
from scripts.overnight.replay import PATH_CLOCKS

np = pytest.importorskip('numpy')
model = pytest.importorskip('scripts.overnight.contrast_model')
study = pytest.importorskip('scripts.overnight.contrast_study')


def row(code='300001.SZ', price=1080, hit=True):
    daily = dict(bars=[[1000, 1020, 980, 1000, 100]] * 20, body=0., upper_wick=.5, lower_wick=.5,
                 gain5=.04, ma5=10, ma20=10, high20=1100, recent_volume=1., last_volume=1.)
    return dict(code=code, price_fen=price, reference_fen=1000, upper_fen=1200, daily=daily,
                typical_shares=100, prices=[1030] * (len(PATH_CLOCKS) - 1) + [price],
                volumes=list(range(1, len(PATH_CLOCKS) + 1)), morning=dict(hit=hit))


def test_inclusive_gap_and_known_labels_required():
    a, b = row(), row('300002.SZ', 1070, False)
    assert model.matches([a, b]) == [(a['code'], b['code'], .01)]
    extras = [row('300003.SZ', 1080, None), row('000001.SZ', 1080, False),
              row('688001.SH', 1080, False), row('300004.SZ', 1091, False)]
    assert model.matches([*extras, a]) == []
    closer = row('300005.SZ', 1079)
    assert model.matches([a, closer, b]) == [(closer['code'], b['code'], .009)]
    assert model.matches([a, closer, b], only=a['code']) == [(a['code'], b['code'], .01)]


def test_signal_flow_boundaries_and_no_closing_or_future_information():
    r = row()
    v = model.features(r)
    assert v['first_share'] == v['up_share'] == v['strong_share'] == 1 / 46
    assert v['pm_share'] == pytest.approx(22 / 46)
    assert v['tail_share'] == pytest.approx(4 / 46)
    assert v['pm_return'] == pytest.approx(1080 / 1030 - 1)
    assert v['breakout'] == pytest.approx(1080 / 1100 - 1)
    assert v == model.features(dict(r, morning=None, order=None, check=None, executions=None))
    with pytest.raises(ValueError, match='候选'):
        model.features(row(price=1200))


def test_fit_has_equal_date_weights_and_stops_before_pending_label():
    h = [dict(date=i, due=i + 1, differences=[]) for i in range(timing.WARMUP)]
    assert not model.fit(h, timing.WARMUP).any()
    x = np.eye(len(model.NAMES))[0]
    h[0]['differences'] = [x] * 10
    h[1]['differences'] = [-x]
    np.testing.assert_allclose(model.fit(h, timing.WARMUP), 0, atol=1e-12)
    h[1]['differences'] = []
    np.testing.assert_allclose(model.fit(h, timing.WARMUP), .5 * x)
    with pytest.raises(ValueError, match='尚未揭晓'):
        model.fit(h, timing.WARMUP - 1)


def test_walk_orders_only_exchange_and_board_peers_without_lookahead():
    days = []
    for i in range(timing.WARMUP + 2):
        rows = [row('300001.SZ', 1090, False), row('300002.SZ', 1080), row('688001.SH', 1088)]
        for r in rows:
            r.update(order=dict(code=r['code'], date=i, due=i + 1), check=dict(code=r['code']))
        rows[1]['volumes'][-1] += 50
        rows[2]['volumes'][-1] += 100
        days.append(dict(date=i, history_end=i - 1, due=i + 1, candidates=rows, market=dict(active=True)))
    _, _, picks, scores, training = next(model.walk(days))
    assert picks == dict(leader='300001.SZ', contrast='300002.SZ', up='300002.SZ')
    assert set(scores) == {'300001.SZ', '300002.SZ'}
    assert training['last_label'] == days[-2]['date'] and training['pairs'] == timing.WARMUP
    for d in days[-2:]:
        for r in d['candidates']:
            r['morning'] = dict(hit=None)
            r['check']['accepted'] = False
            r['order']['buy'] = None
    days[-1]['candidates'][0]['volumes'][-1] += 500
    assert next(model.walk(days))[2:] == (picks, scores, training)
    days[-2]['market']['active'] = False
    assert not any(next(model.walk(days))[2].values())


def point(i, positive=True):
    return dict(time=clock(timing.DECISIONS[i]), edge=.001, probability=.6,
                move=.002, decline=.51 if positive else .5)


def test_only_live_bids_arm_and_reversal_needs_volume_and_two_predictions():
    bid = [1, -.1, -.25, 0, 0, .1, 0]
    live = [None, None, bid, [*bid[:-1], -.1], [*bid[:-1], -.1]]
    saved = dict(path=[point(i, i != 3) for i in range(len(live))])
    armed, choices = contrast_exits.signals(live, saved)
    assert armed == '09:31:30' and choices == dict(touch=2, fade=3, confirmed=4)
    # No observation beyond the original stopping point can change a decision.
    prefix = dict(path=saved['path'][:3])
    assert contrast_exits.signals(live, prefix) == (armed, dict(touch=2))
    live[3] = None
    assert contrast_exits.signals(live[:3], prefix) == (armed, dict(touch=2))


def test_bid_window_and_no_sale_on_late_or_missing_observation():
    bid = [1, -.1, -.25, 0, .1, .2, 0]
    saved = dict(path=[point(i) for i in range(len(timing.DECISIONS))])
    live = [None] * len(timing.DECISIONS)
    live[11] = bid
    assert contrast_exits.signals(live, saved) == (None, {})
    live[10] = bid
    assert contrast_exits.signals(live, saved) == ('09:39:30', dict(touch=10, fade=10, confirmed=10))
    live[10] = [1, 0, 0, 0, 0, 0, 0]
    live[11], live[21] = None, bid
    assert contrast_exits.signals(live, saved)[1] == dict(touch=10)


def test_unsettled_alternative_preserved_in_statistics():
    sold = dict(remaining=0, net_fen=500, reason='deadline', last='09:54:00')
    pending = dict(remaining=100, net_fen=None, reason='fade', last=None)
    trace = dict(variants={'fade': dict.fromkeys(contrast_exits.COSTS, pending)},
                 armed='09:30:30', auction=dict(price=None))
    item = dict(morning=dict(hit=None), sales=dict.fromkeys(contrast_exits.COSTS, sold))
    d = dict(date=1, market=dict(active=True), timing={'a': trace}, outcomes={'a': item}, picks=dict(leader='a'))
    record = contrast_exits.analyze([d], 10000000)['leader']['fade']['full']
    assert record['account']['net_fen'] is None and record['account']['drawdown'] is None
    assert len(record['unknown']) == 1 and record['no_call'] == 1 and record['known'] == 0
    assert record['delta'] is None and record['known_delta'] == 0


def test_diagnostics_assign_equal_weight_to_dates_and_keep_empty_days():
    matrix = np.array([[1., .05], [np.nan, np.nan], [1., .05], [1., .05], [1., .05]])
    bounds = study.day_intervals(matrix)
    np.testing.assert_allclose(bounds, [[1., 1.], [.05, .05]])
    assert study.day_intervals(matrix[:2]) == [[None, None], [None, None]]


def test_changed_response_uses_matching_execution_and_cannot_pass_original_stop(monkeypatch):
    def execute(row, order, cost, decisions):
        node = decisions['full']['node']
        return dict(ready=clock(timing.ready_time(node, 60 if cost == 'slow' else 30)))

    monkeypatch.setattr(contrast_exits.adaptive_study, 'execute', execute)
    bid = [1, 0, 0, 0, 0, 0, 0]
    path = [point(i) for i in range(3)]
    decision = dict(node=2, path=path)
    item = dict(shares=100, buy={}, decision=decision,
                sales={k: execute(None, None, k, {'full': decision}) for k in contrast_exits.COSTS})
    source = dict(outcomes={'a': item})
    d = dict(candidates=[dict(code='a', order=dict(buy={}))],
             rows=[dict(code='a', shares=100, x=[None, bid, bid], auction={})])
    variants = contrast_exits.simulate(d, source)['a']['variants']
    assert set(variants) == {'touch'}
    assert variants['touch']['full']['ready'] == '09:31:00'
    assert variants['touch']['slow']['ready'] == '09:31:30'
    path.append(point(3))
    with pytest.raises(ValueError, match='判断路径'):
        contrast_exits.simulate(d, source)


def test_csv_includes_flat_day_and_unchanged_sell_fallback():
    d = dict(date=1, due=2, market=dict(active=False), picks=dict.fromkeys(model.RULES),
             training=dict(pairs=0), outcomes={}, pairs=[], held=[], timing={}, volume_pairs=[])
    stream = StringIO()
    study.export(dict(days=[d]), stream)
    header, record = csv.reader(StringIO(stream.getvalue()))
    assert len(header) == len(record) and record[2] == 'False'
    sale = dict(ready='09:54:00', net_fen=-100)
    trace = dict(auction=dict(price=1000), armed=None, variants={})
    assert study.exit_columns(trace, dict(sales=dict(full=sale))) == [1000, None] + ['09:54:00', -100] * 3


def test_first_five_does_not_use_next_interval_hit_future_fill_or_unbought():
    def outcome(qty, price):
        m = dict(base_fen=1000, morning_fen=[price, 990], morning_shares=[qty, 300])
        return dict(shares=100, morning=m, typical_shares=1000)

    rows = {'300001.SZ': outcome(90, 1020), '300002.SZ': outcome(70, 1030),
            '300003.SZ': outcome(None, 1020), '300004.SZ': dict(outcome(200, 1020), shares=0)}
    pairs = contrast_exits.volume_pairs(rows)
    assert len(pairs) == 1 and pairs[0]['high'] == '300001.SZ' and pairs[0]['gap'] == .01
    rows['300002.SZ']['morning'].update(hit=False, morning_shares=[70, 10000], morning_fen=[1030, 800])
    rows['300001.SZ']['sales'] = None
    assert contrast_exits.volume_pairs(rows) == pairs
    assert clock(timing.ready_time(contrast_exits.FIRST_FIVE)) == '09:36:00'


def test_wait_difference_uses_only_complete_pairs_and_equal_session_weights():
    first = dict(high_wait=.04, low_wait=.01)
    second = dict(high_wait=0., low_wait=.01)
    missing = dict(high_wait=None, low_wait=-.02)
    result = study.wait_stats([dict(volume_pairs=[first, first, missing]), dict(volume_pairs=[second])])
    assert result['known'] == 3 and result['pairs'] == 4
    assert result['difference']['mean'] == pytest.approx(.01)
    assert result['difference']['positive'] == 1


def test_auction_split_uses_buy_value_and_retains_unresolved_holdings():
    def day(net, cross):
        stock = dict(code='a', shares=200, buy=dict(value_fen=200000),
                     morning=dict(hit=True), sales=dict(full=dict(net_fen=net)))
        return dict(picks=dict(leader='a'), outcomes={'a': stock}, timing={'a': dict(auction=dict(price=cross))})

    result = study.gap_summary([day(-500, 990), day(None, 990), day(800, None)])['hit']
    assert result == dict(positions=3, known=1, wins=0, down=1, gap_fen=-2000, after_fen=1500, net_fen=-500)


def test_early_period_cannot_overlap_original_signals(monkeypatch):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def exec_driver_sql(self, sql):
            assert sql == 'START TRANSACTION READ ONLY'

    class Engine:
        def connect(self):
            return Connection()

    span = [date(2026, 7, 3), date(2026, 7, 6)]
    report = dict(samples=[dict(date='2026-07-06')])
    received = []
    def calendar(conn, start, end, select_only):
        received.extend([start, end])
        return [start, end, date(2026, 7, 7)]

    monkeypatch.setattr(joint_panel, 'calendar', calendar)
    with pytest.raises(ValueError, match='重叠'):
        joint_panel.source_days(Engine(), report, True, span)
    assert received == span
