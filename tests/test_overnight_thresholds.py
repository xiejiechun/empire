from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts.overnight import adaptive_model as timing
from scripts.overnight import contrast_exits, joint_panel, threshold_tape
from scripts.overnight.portfolio import clock
from scripts.overnight.replay import MORNING_END, OPEN

np = pytest.importorskip('numpy')
model = pytest.importorskip('scripts.overnight.threshold_model')
entry = pytest.importorskip('scripts.overnight.threshold_entry')
exits = pytest.importorskip('scripts.overnight.threshold_exits')
study = pytest.importorskip('scripts.overnight.threshold_study')


def test_incomplete_tape_never_turns_a_missing_peak_into_a_negative():
    labels = threshold_tape.labels(1035, 1000, False)
    assert labels[250] and labels[350] and labels[400] is None
    assert threshold_tape.labels(1034, 1000, True)[350] is False
    assert all(v is None for v in threshold_tape.labels(None, 1000, False).values())
    assert all(v is None for v in threshold_tape.labels(1200, None, True).values())
    assert threshold_tape.labels(1080, 1000, True)[800]


def test_first_valid_bid_can_jump_multiple_levels_and_excludes_0940(monkeypatch):
    def quote(t, bid):
        return SimpleNamespace(second=t, bids=[(bid, 1000)])

    frames = [quote(OPEN - 1, 1100), quote(OPEN, 1025), quote(OPEN + 1, 1080),
              quote(MORNING_END - 1, 1050), quote(MORNING_END, 1080)]
    monkeypatch.setattr(threshold_tape, 'executable',
                        lambda m, c, q, sell: ([], 'suspended') if q is frames[2] else (q.bids, None))
    bids = threshold_tape.first_bids(None, 'a', 1000, SimpleNamespace(exits=frames))
    assert bids[200] == bids[250] == dict(second=OPEN, price_fen=1025)
    assert bids[300] == bids[500] == dict(second=MORNING_END - 1, price_fen=1050)
    assert 550 not in bids and 800 not in bids


def test_minute_confirmation_compares_original_normalized_bid_to_the_requested_level():
    live = [None, [(.035 / .03), -.1, -.3, 0, 1, .2, -.1]]
    decision = dict(path=[dict(time=clock(timing.DECISIONS[0])),
                          dict(time=clock(timing.DECISIONS[1]), edge=.01, probability=.51, move=.01, decline=.6)])
    assert contrast_exits.signals(live, decision, threshold_bps=350)[1]['confirmed'] == 1
    assert contrast_exits.signals(live, decision, threshold_bps=400) == (None, {})


def test_direct_sale_must_precede_existing_signal_and_wait_for_manual_order(monkeypatch):
    signal = OPEN + 9
    event = dict(first={'250': dict(second=signal)}, orders={str(signal + d): d for d in (30, 60)})
    assert exits.tick_exit({}, event, '250', signal) is None
    assert exits.tick_exit({}, event, '250', signal - 1) is None
    assert exits.tick_exit({}, event, '350', signal + 1) is None

    def settle(order, sale, start, reason, *, stress):
        assert start == signal + sale
        return start, stress

    monkeypatch.setattr(exits.adaptive_study, 'settle_sale', settle)
    v = exits.tick_exit(dict(order={}), event, '250', signal + 1)
    assert v['signal'] == '09:30:09'
    assert v['sales'] == dict(full=(signal + 30, False), slow=(signal + 60, False), slip=(signal + 30, True))


def test_each_label_has_its_own_equal_day_weights_and_cutoff():
    size = len(model.TARGETS)
    empty = [dict(date=i, due=i + 1, x=np.empty((0, 1)), y=np.empty((0, size + 1)))
             for i in range(timing.WARMUP)]
    assert model.fit(empty, timing.WARMUP) == {}
    empty[0].update(x=np.zeros((20, 1)), y=np.ones((20, size + 1)))
    empty[1].update(x=np.zeros((1, 1)), y=np.zeros((1, size + 1)))
    empty[1]['y'][0, -1] = np.nan
    estimates = model.fit(empty, timing.WARMUP)
    assert estimates['250']['rate'] == pytest.approx(.5)
    assert estimates['250']['n'] == 21
    assert estimates['low']['rate'] == pytest.approx(1.)
    with pytest.raises(ValueError, match='早盘'):
        model.fit(empty, timing.WARMUP - 1)


def test_selection_cannot_peek_at_the_check_or_current_morning():
    rows = [dict(code=c, price_fen=p, reference_fen=1000) for c, p in [('a', 1150), ('b', 1120)]]
    day = dict(candidates=rows, market=dict(active=True))
    fits = {k: dict(rate=.2, intercept=.2, beta=[.1]) for k in model.TARGETS}
    fits['low'] = dict(rate=.2, intercept=.2, beta=[.4])
    x = {'a': [1], 'b': [0]}
    picks, scores = model.freeze(day, x, fits)
    assert picks['leader'] == picks['average'] == picks['350'] == 'a'
    assert picks['adjusted'] == 'b' and picks['gate'] is None
    before = deepcopy(scores)
    rows[0].update(morning=dict(hit=True), order=None, check=dict(accepted=False))
    rows[1].update(morning=None, order=None, sales={})
    assert model.freeze(day, x, fits) == (picks, before)
    day['market']['active'] = False
    assert not any(model.freeze(day, x, fits)[0].values())


def test_rolling_exit_does_not_chase_current_profit_or_impute_missing_sales():
    past = [dict(due=i + 1, delta=dict.fromkeys(model.TARGETS, 0)) for i in range(timing.WARMUP)]
    assert model.rolling_level(past[:-1], timing.WARMUP) is None
    assert model.rolling_level(past, timing.WARMUP) is None
    past[0]['delta']['350'] = 10
    past[1]['delta']['200'] = None
    past[1]['delta']['500'] = 20000
    assert model.rolling_level(past, timing.WARMUP) == '350'
    with pytest.raises(ValueError, match='未揭晓'):
        model.rolling_level(past, timing.WARMUP - 1)
    assert exits.effect(dict(shares=100, sales=dict(full=dict(net_fen=None))), None) is None


def test_entry_floor_is_independent_of_morning_label_and_preserves_upper_limit_screen():
    def stock(code, opening, price):
        return dict(code=code, prices=[opening], price_fen=price, reference_fen=1000,
                    daily=True, upper_fen=1200, morning=None)

    rows = [stock('a', 1025, 1190), stock('b', 1035, 1100), stock('c', 1100, 1200),
            stock('d', 1050, 1069)]
    assert joint_panel.strong(rows) == [rows[1]]
    assert joint_panel.strong(rows, 250) == rows[:2]
    selected = entry.freeze(dict(market=dict(active=True), candidates=rows))
    assert selected['250'] == 'a' and selected['300'] == selected['350'] == 'b'
    assert selected['400'] is None


def test_nonfill_and_unresolved_days_in_threshold_counts():
    def day(shares, net):
        item = dict(hit={'250': True}, shares=shares, first={'250': {}}, buy=dict(value_fen=100000),
                    sales=dict(full=dict(remaining=100 if net is None else 0, net_fen=net)))
        return dict(picks=dict(leader='a'), outcomes={'a': item})

    counts = study.threshold_counts([day(0, 0), day(100, None), day(100, 2500), day(100, 2200)], 'leader', '250')
    assert counts['hits'] == 4 and counts['bought'] == 3 and counts['closed_hits'] == 2
    assert counts['wins'] == 2 and counts['retained'] == 1 and counts['realized'] == 4700
