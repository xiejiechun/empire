"""对一份收盘竞价回测的入选股逐只复核，固定买入规模，拆分卖点与手动反应时间。"""
import argparse
import json
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from sqlalchemy import text

from empire.core.config import load_config
from empire.core.redaction import redact
from empire.plugins.infra.mysql_store import make_engine

from . import continuation, path_exits
from .auction import AuctionAccount
from .patterns import outcome
from .replay import Settings, calendar, load_market

RULES = {'0935': ('0935', 10), '0945': ('0945', 10), '0955': ('0955', 10),
         'stop': ('stop', 10), 'pullback': ('pullback', 10),
         'trail10': ('trail', 10), 'trail30': ('trail', 30), 'trail60': ('trail', 60)}


def orders(market, following, picks, settings):
    """One nominal slot per security, independent of all other orders and dates."""
    unique = {}
    for name, rows in picks.items():
        for row in rows:
            code = row['code']
            if code in unique:
                unique[code]['models'].append(name)
                continue
            if market.tapes[code].anchors[-1].price != row['price_fen']:
                raise ValueError(f'{market.day} {code} 14:50 价格变动')
            account = AuctionAccount(settings, '0935')
            account.enter(market, [row], following)
            trade = account.orders[0]
            unique[code] = dict(date=market.day, due=following, code=code, models=[name],
                                auction=trade['auction'], buy=trade['buy'], status=trade['status'])
    return unique


def settle(previous, market, settings):
    for code, row in previous.items():
        row['early'] = outcome(market, code, 'reference')
        if row['buy'] is None:
            continue
        row['exits'] = {}
        for name, (policy, delay) in RULES.items():
            account = AuctionAccount(replace(settings, reaction=delay), policy)
            order = row['buy']
            trade = dict(date=row['date'], due=row['due'], code=code, buy=order, sales=[],
                         dividend_fen=0, remaining=order['shares'], mark_fen=order['levels_fen'][0][0])
            account.holdings[code] = trade
            account.cash += order['cash_delta_fen']
            account.morning(market)
            row['exits'][name] = {key: value for key, value in trade.items()
                                  if key not in ('date', 'due', 'code', 'buy')}


def summarize(rows):
    bought = [r for r in rows if r['buy']]
    paired = [r for r in bought if all(t['status'] == 'sold' for t in r['exits'].values())]
    summary = dict(unique=len(rows), bought=len(bought), paired=len(paired),
                   days=len({r['date'] for r in paired}),
                   status=dict(Counter(row['status'] for row in rows)), rules={})
    for key in RULES:
        day = defaultdict(list)
        differences = Counter()
        net = []
        for r in paired:
            cost = -r['buy']['cash_delta_fen']
            change = r['exits'][key]['net_fen'] / cost
            net.append(change)
            day[r['date']].append(change)
            differences[r['date']] += change - r['exits']['0935']['net_fen'] / cost
        exits = [r['exits'][key] for r in bought]
        summary['rules'][key] = dict(
            sold=sum(t['status'] == 'sold' for t in exits),
            reasons=dict(Counter(t.get('exit_reason', t['status']) for t in exits)),
            wins=sum(v > 0 for v in net), mean=fmean(net) if net else None,
            mean_day=fmean(fmean(values) for values in day.values()) if day else None,
            days_beating_0935=sum(value > 0 for value in differences.values()))
    return summary


def verify_day(conn, day, expected):
    digest = sha256()
    for code, fingerprint in conn.execute(text(
            'SELECT unified_code,content_hash FROM yuanhang_level1_day '
            'WHERE trade_date=:day ORDER BY unified_code'), dict(day=day)):
        digest.update(code.encode('ascii') + fingerprint)
    if digest.hexdigest() != expected:
        raise ValueError(f'{day} 五档回放版本与原报告不同，需按当前数据重跑主回测')


def report_settings(report):
    options = report['settings'].copy()
    for key in ('commission_bps', 'minimum_fee', 'slippage_bps'):
        options[key] = Decimal(options[key])
    return Settings(**options)


def replay(engine, pool, report):
    settings = report_settings(report)
    if report.get('primary') == continuation.PRIMARY:
        return path_exits.replay(engine, pool, report, settings)
    if not settings.auction or report['select_only'] or 'primary' in report:
        raise ValueError('请指定 --auction 或 --paths 完整回测报告')
    signals = report['signals']
    dates = [date.fromisoformat(s['date']) for s in signals]
    coverage = {c['date']: c['replay_sha256'] for c in report['coverage']}
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, dates[0], dates[-1], False)
        if dates != days[:-1] or report['pending']['date'] != str(days[-1]):
            raise ValueError('原报告的信号日与交易日历不一致')
    previous, rows = {}, []
    for i, day in enumerate(days):
        picks = signals[i]['picks'] if i < len(signals) else {}
        codes = {r['code'] for model in picks.values() for r in model}
        held = {code for code, row in previous.items() if row['buy']}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            verify_day(conn, day, coverage[str(day)])
            market = load_market(conn, pool, day, held, settings, subset=codes | previous.keys())
        settle(previous, market, settings)
        rows.extend(previous.values())
        if i < len(signals):
            previous = orders(market, days[i + 1], picks, settings)
    result = dict(summary=summarize(rows), trades=rows)
    split = report['comparison']['split']
    if split:
        result['test'] = summarize([r for r in rows if str(r['date']) >= split])
    return result


def run(analysis, description, mode, *, options=None):
    parser = argparse.ArgumentParser(description=description, parents=[options] if options else [])
    parser.add_argument('report', type=Path, help=f'{mode} 完整报告')
    parser.add_argument('--config', help='指定 Empire 配置')
    parser.add_argument('--output', type=Path, required=True, help='新建配对 JSON 报告')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('报告已存在，请指定新文件')
    extra = {k: v for k, v in vars(args).items() if k not in ('report', 'config', 'output')}
    config = {}
    try:
        body = args.report.read_bytes()
        config = load_config(args.config)
        engine = make_engine(config['mysql'], pool_size=1)
        try:
            with ProcessPoolExecutor(max_workers=2) as pool:
                result = analysis(engine, pool, json.loads(body), **extra)
        finally:
            engine.dispose()
        result['report_sha256'] = sha256(body).hexdigest()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(result, ensure_ascii=False, default=str, allow_nan=False, indent=2)
        with args.output.open('x', encoding='utf8') as stream:
            stream.write(content + '\n')
        print(result['summary'])
    except Exception as exc:
        raise SystemExit(redact(exc, config)) from None


def main():
    run(replay, __doc__, '--auction 或 --paths')


if __name__ == '__main__':
    main()
