from copy import deepcopy

import pytest

from scripts.overnight import adaptive_model as timing
from scripts.overnight import adaptive_study as ledger
from scripts.overnight import neural_study as study

np = pytest.importorskip('numpy')
net = pytest.importorskip('scripts.overnight.neural_model')
replay = pytest.importorskip('scripts.overnight.neural_replay')


def sample(size=1, date=0):
    rows = []
    for i in range(size):
        x = [[0.] * net.STATIC]
        for j in range(1, len(timing.DECISIONS)):
            x.append([0.] * net.STATIC + [i / 2 + j / 100, -.1, -.25, .4, .3, -.2, .1])
        rows.append(dict(code=str(i), x=x, y=[.01] * len(x)))
    return dict(date=date, due=date + 1, rows=rows)


def test_history_masks_keep_true_minutes_and_exclude_future_and_self():
    source = sample(4)
    source['rows'][0]['x'][2] = None
    before = net.signals(source)
    later = deepcopy(source)
    for row in later['rows']:
        row['x'][4][net.BID] = -1
        row['y'] = [None] * len(row['x'])
    after = net.signals(later)
    np.testing.assert_array_equal(before.inputs[:, :4], after.inputs[:, :4])
    assert before.inputs[0, 3, -net.PEERS] == pytest.approx(1.03)
    assert before.inputs[0, 3, -net.PEERS + 1] == pytest.approx(-1.)
    assert not before.inputs[:, 2, -net.PEERS:].any()
    steps = before.inputs[0, 3, net.STATIC:net.STATIC + net.LAGS * net.STEP].reshape(net.LAGS, -1)
    assert list(steps[:, -1]) == [1, 0, 1, 0]
    assert list(steps[:, 0]) == pytest.approx([.03, 0, .01, 0])
    assert net.view(before.inputs, 'snapshot').shape[-1] == net.INPUTS - 3 * net.STEP
    assert net.view(before.inputs, 'solo').shape[-1] == net.INPUTS - net.PEERS


def test_unavailable_opening_or_duplicate_code():
    day = sample(2)
    day['rows'][0]['x'][0][timing.NAMES.index('missing_call')] = 1
    assert not net.signals(day).valid[0, 0]
    day['rows'][1]['code'] = '0'
    with pytest.raises(ValueError, match='重复'):
        net.signals(day)


def test_training_excludes_missing_labels_and_future_dates_and_balances():
    history = []
    for i in range(timing.WARMUP):
        data = sample(3 if i == 0 else 1, i)
        labels = [r['y'] for r in data['rows']]
        if i == 0:
            labels[0][1:] = [None] * (len(labels[0]) - 1)
            labels[2] = [None] * len(labels[2])
        history.append((net.signals(data), labels))
    today = timing.WARMUP + 1
    _, y, w, seen = net.training(history, today)
    assert seen == {'0', '1'}
    assert len(y) == 1 + timing.WARMUP * len(timing.DECISIONS)
    assert w[0] == pytest.approx(sum(w[1:25]))
    _, _, balanced, _ = net.training(history, today, balance_days=True)
    assert sum(balanced[:25]) == pytest.approx(sum(balanced[25:49]))
    with pytest.raises(ValueError, match='未来'):
        net.training(history, today - 1)
    with pytest.raises(ValueError, match='错序'):
        net.training(history[::-1], today)


def test_short_target_uses_exact_endpoints_only_on_training_days():
    data = sample()
    x = data['rows'][0]['x']
    x[5] = None
    x[6][net.BID] = -3
    labels = net.short_labels(net.signals(data))[0]
    assert labels[1] == pytest.approx(-.0009)
    assert np.isnan(labels[[0, 2, 3, 5, 6, -3, -2, -1]]).all()
    assert labels[4] == pytest.approx(-.0009)


def test_joint_loss_gradient_and_out_of_block_rows():
    rng = np.random.default_rng(8)
    x = rng.normal(size=(5, net.INPUTS))
    y = np.array([.01, -.01, .005, 0, .02])
    target = np.column_stack((y / net.SCALE, y > 0))
    weights = np.array([.5, 1., 1.5, .5, 1.5])
    params = net.initial(net.INPUTS, rng)

    def loss():
        pred = net.forward(x, params)[2]
        residual = pred[:, 0] - target[:, 0]
        likelihood = np.where(y > 0, pred[:, 1], 1 - pred[:, 1])
        return np.mean(weights * (.5 * residual ** 2 - np.log(likelihood)))

    grads = net.gradients(x, target, weights, params)
    for p, g in zip(params, grads, strict=True):
        for i in (0, p.size - 1):
            old = p.flat[i]
            p.flat[i] = old + 1e-6
            upper = loss()
            p.flat[i] = old - 1e-6
            lower = loss()
            p.flat[i] = old
            assert g.flat[i] == pytest.approx((upper - lower) / 2e-6, abs=1e-8)
    train = (x, y, weights, set())
    original = net.forecast(train, x, 'sequence')
    later = x.copy()
    later[1:] = 1000
    updated = net.forecast(train, later, 'sequence')
    np.testing.assert_allclose(original[:, 0], updated[:, 0], atol=1e-12)
    assert not np.allclose(original[0], original[1])


def test_auction_and_intraday_thresholds_respect_validity():
    x = sample()['rows'][0]['x']
    valid = [True] * len(x)
    scores = [[.003, .60]] * len(x)
    assert replay.decision(x, valid, scores)['node'] == 1
    scores[0] = [.006, .65]
    assert replay.decision(x, valid, scores)['reason'] == 'auction'
    valid[:2] = [False, False]
    assert replay.decision(x, valid, scores)['node'] == 2
    assert replay.decision(x, [False] * len(x), scores)['reason'] == 'deadline'


def test_matched_controls_and_guarded_trigger_ignore_future_availability():
    x = sample()['rows'][0]['x']
    x[7] = None
    valid = [v is not None for v in x]
    cash = [[.001, .51]] * len(x)
    short = [[.001, .51]] * len(x)
    x[1][net.BID] = 3
    cash[2] = [.01, .5]
    short[3] = [0., .7]
    expected = dict(price_volume=2, cash_only=3, bid_only=2, guarded=4)
    for k, node in expected.items():
        result = replay.decision(x, valid, cash, short=short, confirmation=k)
        assert result['node'] == node and len(result['path']) == node + 1
    valid[:20] = [False] * 20
    assert replay.decision(x, valid, cash, short=short)['path'][-1]['time'] == '09:49:30'
    valid[20] = False
    assert replay.decision(x, valid, cash, short=short)['reason'] == 'deadline'


def test_trigger_diagnostics_deduplicate_and_balance_dates():
    def slot(date, code, value):
        return dict(date=date, code=code, guarded=dict(node=1, difference=value))

    rows = [slot(1, 'a', .1), slot(1, 'b', .02), slot(1, 'c', .04), slot(2, 'a', -.05), slot(2, 'd', None)]
    trade = dict(date=1, code='a', decisions=dict(guarded=dict(node=1)))
    result = study.crosscheck(dict(potential=rows, trades=dict(breadth=[trade], other=[trade])))
    assert result['outside_accounts']['total'] == 4
    assert result['outside_accounts']['unknown'] == 1
    assert result['outside_accounts']['per_date'] == pytest.approx(-.01)
    assert result['same_dates']['per_stock'] == pytest.approx(.03)
    assert study.auc([(.4, True), (.4, False), (.8, True)]) == .75
    assert study.auc([(.1, False)]) is None


def test_stressed_cash_and_paired_returns_use_the_matching_baseline():
    def sold(net_fen):
        return dict(net_fen=net_fen, remaining=0, reason='fixed', last='09:55:00')

    exits = dict(guard_slip=sold(160), force_slip=sold(100), force=sold(200))
    trade = dict(date=0, exits=exits)
    assert ledger.stats([trade], 'guard_slip', 10000)['improvement'] == 60
    days = [dict(date=i) for i in range(5)]
    diff = ledger.compare_days(days, [trade], 10000, 'guard_slip', baseline='force_slip')
    assert diff['delta'] == pytest.approx(.006)
    exits['force_slip']['remaining'] = 100
    assert ledger.compare_days(days, [trade], 10000, 'guard_slip', baseline='force_slip') is None
