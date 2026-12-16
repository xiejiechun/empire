"""用 --peers 逐股回放比较十分钟冲高和扣费损益两种学习目标。"""
from collections import deque
from dataclasses import asdict, replace
from datetime import date
from statistics import fmean

from . import paired, risk
from .allocation import PRIMARY, independent_orders, observations
from .auction import AuctionAccount, scenarios
from .replay import calendar, load_market

WINDOW = 10
FACTORS = ('quality', 'link', 'funds')
TARGETS = ('hit', 'profit')


def outcome(row, target, budget):
    if target == 'hit':
        return row['hit']
    if not row['value_fen']:
        return 0
    return row['net_fen'] / budget if row['net_fen'] is not None else None


def spread(records, factor, target, budget):
    low, high = [], []
    for row in records:
        value = outcome(row, target, budget)
        if value is None:
            continue
        rank = row['ranks'][factor]
        if rank < 0.2:
            low.append(value)
        elif rank >= 0.8:
            high.append(value)
    return fmean(high) - fmean(low) if low and high else None


def coefficients(history, target):
    weights = {}
    for key in FACTORS:
        values = [day[target][key] for day in history if day[target][key] is not None]
        weights[key] = fmean(values) if values else 0
    return weights


def choose(ranks, weights, count):
    def score(code):
        return sum(w * ranks[code][key] for key, w in weights.items())

    return sorted(ranks, key=lambda code: (-score(code), code))[:count]


def evaluate(rows, capital):
    known = [r['hit'] for r in rows if r['hit'] is not None]
    bought = [r for r in rows if r['value_fen']]
    closed = [r for r in bought if r['net_fen'] is not None]
    pnl = sum(r['net_fen'] for r in closed) if len(bought) == len(closed) else None
    return dict(codes=[r['code'] for r in rows], selected=len(rows), hits=sum(known), known=len(known),
                bought=len(bought), sold=len(closed), net_fen=pnl, net=pnl / capital if pnl is not None else None)


def summarize(daily, name):
    results = [day['results'][name] for day in daily]
    returns = [r['net'] for r in results if r['net'] is not None]
    counts = {key: sum(r[key] for r in results) for key in ('selected', 'known', 'hits', 'bought', 'sold')}
    return dict(**counts, days=len(daily), known_days=len(returns), trade_days=sum(r['bought'] > 0 for r in results),
                positive=sum(v > 0 for v in returns), mean=fmean(returns) if returns else None,
                without_best=fmean(sorted(returns)[:-1]) if len(returns) > 1 else None)


def study(report):
    if report.get('primary') != PRIMARY or report['select_only'] or len(report['signals']) <= WINDOW:
        raise ValueError('请指定至少 11 个信号日的 --peers 完整回测报告')
    settings = report['settings']
    count = settings['count']
    capital = settings['capital'] * 100
    budget = capital // count
    if not budget:
        raise ValueError('单票名义预算不足一分')
    history = deque(maxlen=WINDOW)
    daily = []
    for signal, sample in zip(report['signals'], report['samples'], strict=True):
        day, due = sample['date'], sample['due']
        if day != signal['date'] or day >= due or (history and day != history[-1]['due']):
            raise ValueError('逐股样本与信号日期或下一交易日不匹配')
        records = sample['records']
        index = {r['code']: r for r in records}
        if len(index) != len(records) or len(index) != signal['common_pool']:
            raise ValueError('共同池逐股记录重复或缺失')
        if len(history) == WINDOW:
            weights = {key: coefficients(history, key) for key in TARGETS}
            ranks = {code: row['ranks'] for code, row in index.items()}
            limit = count if signal['regime']['active'] else 0
            picks = {key: choose(ranks, w, limit) for key, w in weights.items()}
            picks['fixed'] = [r['code'] for r in signal['picks']['combined']]
            results = {key: evaluate([index[c] for c in codes], capital) for key, codes in picks.items()}
            daily.append(dict(date=day, due=due, start=history[0]['date'], learned_through=history[-1]['due'],
                              weights=weights, results=results))
        # The entry-day auction and following morning are only available to subsequent signals.
        labels = {t: {k: spread(records, k, t, budget) for k in FACTORS} for t in TARGETS}
        history.append(dict(date=day, due=due, **labels))
    if history[-1]['due'] != report['pending']['date']:
        raise ValueError('最后交易日与回测报告不符')
    return dict(window=WINDOW, capital_fen=capital, daily=daily,
                summary={name: summarize(daily, name) for name in (*TARGETS, 'fixed')})


def accounts_for(settings):
    accounts = {f'{key}_confirmed_base': AuctionAccount(settings, 'confirmed')
                for key in (*TARGETS, 'fixed', 'regime')}
    for policy in ('0935', '0955'):
        accounts[f'hit_{policy}_base'] = AuctionAccount(settings, policy)
    stress = scenarios(settings)
    for scenario in ('slip', 'thin'):
        accounts['hit_confirmed_' + scenario] = AuctionAccount(stress[scenario], 'confirmed')
    accounts['hit_confirmed_slow'] = AuctionAccount(replace(settings, reaction=60), 'confirmed')
    return accounts


def replay(engine, pool, report):
    data = study(report)
    settings = paired.report_settings(report)
    dates = [date.fromisoformat(d['date']) for d in data['daily']]
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
    if days[:-1] != dates or str(days[-1]) != report['pending']['date']:
        raise ValueError('学习对照与交易日历不一致')
    accounts = accounts_for(settings)
    previous, original = {}, {}
    checked = 0
    for i, day in enumerate(days):
        picks = {}
        if i < len(dates):
            signal = report['signals'][i + WINDOW]
            picks = {k: v['codes'] for k, v in data['daily'][i]['results'].items()}
            picks['regime'] = [r['code'] for r in signal['picks']['regime']]
        held = set().union(*(a.holdings for a in accounts.values()), *(a.holdings for a in previous.values()))
        codes = set().union(*picks.values())
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings, subset=codes | held | previous.keys())
        if i:
            risk.settle(market, accounts, shadows=('hit_confirmed_base',))
            risk.settle(market, previous)
            for row in observations(market, previous):
                if row != original[row['code']]:
                    raise ValueError(f"{day} {row['code']} 名义预算回放与原报告不同，请重跑主回测")
                checked += 1
        if not picks:
            break
        original = {r['code']: r for r in report['samples'][i + WINDOW]['records']}
        rows = {c: dict(code=c, price_fen=market.tapes[c].anchors[-1].price) for c in codes}
        probes = [dict(rows[c], **{k + '_rank': v for k, v in original[c]['ranks'].items()})
                  for c in sorted(codes & original.keys())]
        previous = independent_orders(market, probes, settings, days[i + 1])
        for name, account in accounts.items():
            selected = picks[name.split('_', 1)[0]]
            account.enter(market, [rows[c] for c in selected], days[i + 1])
    results = {k: a.report() for k, a in accounts.items()}
    stats = {k: risk.summarize(a, settings.capital * 100, 0, len(dates)) for k, a in results.items()}
    data.update(accounts=results, stats=stats, checked=checked,
                scenarios={k: asdict(a.settings) for k, a in accounts.items()})
    return data


if __name__ == '__main__':
    paired.run(replay, __doc__, '--peers')
