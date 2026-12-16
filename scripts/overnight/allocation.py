"""Cash allocations, independent candidate diagnostics and same-principal attribution."""
from collections import Counter, defaultdict
from dataclasses import replace
from statistics import fmean

from .auction import AuctionAccount, scenarios
from .patterns import outcome
from .peers import SCORES

PRIMARY = 'weighted_confirmed_base'
EQUAL = 'combined_confirmed_base'
BENCHMARK = 'regime_confirmed_base'


class WeightedAccount(AuctionAccount):
    def __init__(self, settings, reverse=False):
        super().__init__(settings, 'confirmed')
        self.reverse = reverse

    def budgets(self, picks):
        n = len(picks)
        if n < 2:
            return super().budgets(picks)
        order = sorted(range(n), key=lambda i: (picks[i]['risk'], picks[i]['code']))
        if self.reverse:
            order.reverse()
        budgets = [0] * n
        for index, position in enumerate(order):
            # 1.5 to 0.5 equal slots. Unused slots stay in cash.
            units = 3 * (n - 1) - 2 * index
            budgets[position] = self.cash * units // (2 * (n - 1) * self.settings.count)
        return budgets


def accounts_for(settings):
    models = ('regime', 'quality', 'linked', 'funded', 'combined', 'unfiltered')
    accounts = {f'{name}_confirmed_base': AuctionAccount(settings, 'confirmed') for name in models}
    accounts[PRIMARY] = WeightedAccount(settings)
    accounts['reverse_confirmed_base'] = WeightedAccount(settings, reverse=True)
    stress = scenarios(settings)
    for name in ('slip', 'thin'):
        accounts['weighted_confirmed_' + name] = WeightedAccount(stress[name])
    accounts['weighted_confirmed_slow'] = WeightedAccount(replace(settings, reaction=60))
    return accounts


def independent_orders(market, rows, settings, following):
    samples = {}
    for row in rows:
        account = AuctionAccount(settings, 'confirmed')
        account.enter(market, [row], following)
        trade = account.orders[0]
        trade['ranks'] = {key: row[key + '_rank'] for key in SCORES}
        samples[row['code']] = account
    return samples


def observations(market, samples):
    records = []
    for code, account in samples.items():
        trade = account.orders[0]
        result = outcome(market, code, 'reference')
        records.append(dict(code=code, ranks=trade['ranks'], status=trade['status'],
                            hit=result['hit'], low_open=trade.get('diagnostics', {}).get('low_open'),
                            value_fen=trade['buy']['value_fen'] if trade['buy'] else None,
                            net_fen=trade.get('net_fen'), remaining=trade['remaining']))
    return records


def daily_group(rows):
    bought = [r for r in rows if r['value_fen']]
    closed = [r for r in bought if r['net_fen'] is not None]
    lows = [r['low_open'] for r in bought if r['low_open'] is not None]
    hits = [r['hit'] for r in rows if r['hit'] is not None]
    return dict(selected=len(rows), bought=len(bought), sold=len(closed),
                hit=sum(hits), known_hit=len(hits), low_open=sum(lows), known_open=len(lows),
                net=fmean(r['net_fen'] / r['value_fen'] for r in closed) if closed else None)


def tails(daily):
    result = {}
    for key in SCORES:
        totals = {'low': Counter(), 'high': Counter()}
        pairs = []
        for day in daily:
            low = daily_group([r for r in day['records'] if r['ranks'][key] < 0.2])
            high = daily_group([r for r in day['records'] if r['ranks'][key] >= 0.8])
            for side, group in (('low', low), ('high', high)):
                totals[side].update({k: v for k, v in group.items() if k != 'net'})
            if low['net'] is not None and high['net'] is not None:
                pairs.append((low['net'], high['net']))
        result[key] = dict(**totals, paired_days=len(pairs), high_wins=sum(b > a for a, b in pairs),
                           low_net=fmean(a for a, _ in pairs) if pairs else None,
                           high_net=fmean(b for _, b in pairs) if pairs else None)
    return result


def by_day(account):
    result = defaultdict(list)
    for trade in account['trades']:
        if trade['buy']:
            result[trade['date']].append(trade)
    return result


def matched_capital(accounts, days):
    weighted, equal = (by_day(accounts[name]) for name in (PRIMARY, EQUAL))
    rows = []
    for day in days:
        a, b = weighted[day], equal[day]
        left, right = (sum(t['buy']['value_fen'] for t in orders) for orders in (a, b))
        row = dict(date=day, weighted_fen=left, equal_fen=right)
        if any(t['remaining'] for t in a + b):
            row['status'] = 'unresolved'
        elif not left or not right:
            row['status'] = 'one_sided' if left or right else 'idle'
        else:
            x, y = (sum(t['net_fen'] for t in orders) for orders in (a, b))
            common = min(left, right)
            efficiency = common * (x / left - y / right)
            row.update(status='paired', common_fen=common, weighted_net_fen=x, equal_net_fen=y,
                       efficiency_fen=efficiency, size_fen=x - y - efficiency,
                       same_fills={t['code'] for t in a} == {t['code'] for t in b})
        rows.append(row)
    paired = [r for r in rows if r['status'] == 'paired']
    return dict(daily=rows, counts=dict(Counter(r['status'] for r in rows)),
                wins=sum(r['efficiency_fen'] > 0 for r in paired),
                efficiency_fen=sum(r['efficiency_fen'] for r in paired),
                size_fen=sum(r['size_fen'] for r in paired))


def checks(stats):
    primary = stats[PRIMARY]
    return dict(active=primary['trade_days'] > 0, positive=primary['net'] > 0,
                beats_equal=primary['net'] > stats[EQUAL]['net'],
                beats_previous=primary['net'] > stats[BENCHMARK]['net'],
                without_best=primary['without_best'] > 0, stressed=stats['weighted_confirmed_slip']['net'] > 0,
                sold=primary['bought'] > 0 and primary['sold'] == primary['bought'])
