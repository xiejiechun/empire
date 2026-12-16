"""Test sell signals after a live 3% bid, preserving the original dynamic exit."""
from statistics import fmean, median

from . import adaptive_model as timing
from . import adaptive_study, forward_study, setup_study
from .portfolio import clock
from .replay import OPEN

RULES = ('touch', 'fade', 'confirmed')
COSTS = ('full', 'slow', 'slip')
FIRST_FIVE = timing.DECISIONS.index(OPEN + 330)


def volume_pairs(outcomes):
    """Cross-sectional information available before making a decision at 09:35:30."""
    rows = {}
    for code, item in outcomes.items():
        if not item['shares']:
            continue
        m = item['morning']
        price, shares = m['morning_fen'][0], m['morning_shares'][0]
        if price and m['base_fen'] and shares is not None:
            rows[code] = dict(code=code, price_fen=price, reference_fen=m['base_fen'],
                              volume=shares / item['typical_shares'])
    if not rows:
        return []
    threshold = median(r['volume'] for r in rows.values())
    high = [r for r in rows.values() if r['volume'] > threshold]
    low = [r for r in rows.values() if r['volume'] <= threshold]
    return [dict(high=a, low=b, gap=gap, threshold=threshold, high_volume=rows[a]['volume'],
                 low_volume=rows[b]['volume']) for a, b, gap in forward_study.matched_pairs(high, low)]


def wait_effect(day, outcomes):
    if not day['market']['active']:
        return []
    pairs = volume_pairs(outcomes)
    candidates = {r['code']: r for r in day['candidates']}
    for pair in pairs:
        for side in ('high', 'low'):
            code = pair[side]
            row = candidates[code]
            early = adaptive_study.execute(row, row['order'], 'full',
                                           {'full': dict(node=FIRST_FIVE, reason='first_five')})
            later = outcomes[code]['sales']['force']
            gain = None
            if not early['remaining'] and not later['remaining']:
                gain = (later['net_fen'] - early['net_fen']) / row['order']['buy']['value_fen']
            pair[side + '_early'] = early
            pair[side + '_wait'] = gain
    return pairs


def signals(observations, original, *, threshold_bps=300):
    """Scan the observed prefix only. No first-ten-minute high or later fill in the trigger."""
    armed = None
    choices = {}
    for node, point in enumerate(original['path']):
        now = timing.DECISIONS[node]
        if point['time'] != clock(now):
            raise ValueError('卖出决策时钟不符')
        if node == 0 or now >= OPEN + 20 * 60 or observations[node] is None:
            continue
        bid, momentum, drawdown, _, acceleration, _, imbalance = observations[node][-len(timing.LIVE):]
        if armed is None and now < OPEN + 10 * 60 and bid * 300 >= threshold_bps - 1e-9:
            # adaptive_panel measures bid gain in units of three percentage points.
            armed = point['time']
            choices['touch'] = node
        if armed is None or not (drawdown <= -.25 and momentum < 0 and (imbalance < 0 or acceleration > 0)):
            continue
        choices.setdefault('fade', node)
        if ('move' in point and point['edge'] > 0 and point['probability'] > .5
                and point['move'] > 0 and point['decline'] > .5):
            choices['confirmed'] = node
            break
    return armed, choices


def simulate(day, source):
    observations = {row['code']: row for row in day['rows']}
    result = {}
    for row in day['candidates']:
        code = row['code']
        item = source['outcomes'][code]
        if not item['shares']:
            continue
        held = observations[code]
        order = row['order']
        if held['shares'] != item['shares'] or item['buy'] != order['buy']:
            raise ValueError('卖出股数或原始买单错位')
        original = item['decision']
        stop = original['node']
        expected = len(timing.DECISIONS) if stop is None else stop + 1
        if len(original['path']) != expected:
            raise ValueError('原卖出判断路径超出或缺少观测节点')
        for cost in COSTS:
            if item['sales'][cost] != adaptive_study.execute(row, order, cost, {'full': original}):
                raise ValueError('原卖出账本无法复现')
        armed, choices = signals(held['x'], original)
        variants = {}
        for rule in RULES:
            node = choices.get(rule)
            if node is None or node == original['node']:
                continue
            choice = dict(node=node, reason=rule)
            variants[rule] = {k: adaptive_study.execute(row, order, k, {'full': choice}) for k in COSTS}
        result[code] = dict(armed=armed, auction=held['auction'], variants=variants)
    return result


def compare(days, rule, cost, *, portfolio):
    """Broader independent slots are averaged by day, never compounded into a portfolio."""
    traces, unknown = [], []
    for d in days:
        if not d['market']['active']:
            continue
        for code, trace in d['timing'].items():
            if portfolio and d['picks']['leader'] != code:
                continue
            row = d['outcomes'][code]
            base = row['sales'][cost]
            alternative = trace['variants'].get(rule, row['sales'])[cost]
            if base['remaining'] or alternative['remaining']:
                unknown.append(dict(date=d['date'], code=code, base=base, alternative=alternative))
            traces.append(dict(date=d['date'], exits=dict(force=base, full=alternative),
                               armed=trace['armed'] is not None, changed=rule in trace['variants'],
                               hit=row['morning']['hit'], call=trace['auction']['price'] is not None))
    known = [t for t in traces if all(not v['remaining'] for v in t['exits'].values())]
    differences = {}
    for t in known:
        diff = t['exits']['full']['net_fen'] - t['exits']['force']['net_fen']
        differences.setdefault(t['date'], []).append(diff)
    deltas = [v for items in differences.values() for v in items]
    return dict(bought=len(traces), known=len(known), unknown=unknown,
                no_call=sum(not t['call'] for t in traces), armed=sum(t['armed'] for t in traces),
                hits=sum(t['hit'] is True for t in traces),
                observed_hits=sum(t['hit'] is True and t['armed'] for t in traces),
                changed=sum(t['changed'] for t in traces), better=sum(v > 0 for v in deltas),
                worse=sum(v < 0 for v in deltas), known_delta=sum(deltas), delta=None if unknown else sum(deltas),
                mean_day_fen=fmean(map(fmean, differences.values())) if differences else None,
                without_three=sum(sorted(deltas)[:-3]) if len(deltas) > 3 else None,
                traces=traces)


def analyze(days, capital):
    result = {}
    for group in ('leader', 'all'):
        result[group] = {}
        for rule in RULES:
            result[group][rule] = {}
            for cost in COSTS:
                record = compare(days, rule, cost, portfolio=group == 'leader')
                traces = record.pop('traces')
                if group == 'leader':
                    record['account'] = adaptive_study.stats(traces, 'full', capital)
                    missing = {t['date'] for t in record['unknown']}
                    dates = [d for d in days if d['date'] not in missing]
                    valid = [t for t in traces if t['date'] not in missing]
                    if len(dates) >= setup_study.BLOCK:
                        record['paired_known'] = adaptive_study.compare_days(dates, valid, capital)
                result[group][rule][cost] = record
    return result
