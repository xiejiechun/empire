"""沪深北 A 股 14:50 选股与隔夜五档回放，仅作历史模拟。"""
import argparse
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from empire.core.config import load_config
from empire.core.redaction import redact
from empire.core.time import CHINA
from empire.features.market_review.screener import sessions
from empire.plugins.infra.mysql_store import make_engine

from . import continuation, risk
from .auction import EXITS, AuctionAccount, scenarios
from .patterns import LOOKBACK, PATTERN_METHODS, PatternStudy
from .portfolio import Account
from .replay import CLOSE, Settings, calendar, load_market
from .signals import METHODS, select
from .validation import compare
from .volume import MODELS, VolumeStudy


def simulate(engine, pool, start, end, settings, select_only, split=None):
    as_of = datetime.now(CHINA)
    study = PatternStudy() if settings.similarity else None
    if settings.auction:
        study = VolumeStudy(settings)
    warmup = []
    with engine.connect() as conn:
        conn.exec_driver_sql('START TRANSACTION READ ONLY')
        days = calendar(conn, start, end, select_only)
        if split and (select_only or not settings.auction or not days[0] < split <= days[-2]):
            raise ValueError('--split 仅用于竞价回测，须在首日之后且不晚于最后一个信号日')
        if study:
            warmup = list(reversed(sessions(conn, days[0], LOOKBACK)))
            if len(warmup) != LOOKBACK:
                raise ValueError('缺少分时学习所需的前五个交易日历日')
            days = warmup + days
    if datetime.combine(days[-1], time(15, 30), CHINA) > as_of:
        raise ValueError('回放需等最后一个观察日日终归档。只查看已归档信号日可用 --select-only')
    if select_only:
        accounts = {}
    elif settings.auction:
        accounts = {f'{name}_{policy}_{scenario}': AuctionAccount(options, policy)
                    for name in MODELS for policy in EXITS for scenario, options in scenarios(settings).items()}
    else:
        methods = PATTERN_METHODS if study else METHODS
        accounts = {key: Account(settings) for key in methods}
    coverage, signals = [], []
    previous_codes = set()
    for i, day in enumerate(days):
        started = perf_counter()
        held = {code for account in accounts.values() for code in account.holdings}
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            market = load_market(conn, pool, day, held, settings)
        if i:
            market.coverage.update(
                paired_replays=len(previous_codes & market.tapes.keys()),
                absent_since_previous=sorted(previous_codes - market.tapes.keys()),
            )
        previous_codes = set(market.tapes)
        coverage.append(market.coverage)
        last = i == len(days) - 1
        if study:
            prior = signals[-1]['picks'] if signals and not select_only else None
            study.observe(market, prior, last=last and prior is not None)
        if settings.auction and i < len(warmup):
            study.predict(market, settings)
        if i > len(warmup):
            for account in accounts.values():
                account.morning(market)
        if i >= len(warmup) and (select_only or not last):
            info, picks = study.predict(market, settings) if study else select(market, settings)
            signals.append(dict(**info, picks=picks))
            for key, account in accounts.items():
                model = key.rsplit('_', 2)[0] if settings.auction else key
                account.enter(market, picks[model], days[i + 1])
        quality = market.coverage
        if settings.auction:
            quality['timely_cross_pair'] = sum(
                1 for t in market.tapes.values() if t.close and t.pre_close
                and 0 < CLOSE - t.pre_close.second <= settings.freshness
                and 0 <= t.pre_close.volume < t.close.volume)
        print(f"{day}  回放 {quality['replay']}  缺竞价 {quality['missing_auction']}  "
              f"与成交日线差集 {len(quality['missing_replay'])}/{len(quality['extra_replay'])}  "
              f"{perf_counter() - started:.1f}s", file=sys.stderr, flush=True)
    if not any(item['replay'] for item in coverage[len(warmup):len(warmup) + len(signals)]):
        raise ValueError('所选信号日均无已归档的五档回放')
    report = dict(as_of=as_of.isoformat(), settings=asdict(settings), select_only=select_only,
                  coverage=coverage, signals=signals,
                  accounts={key: a.report() for key, a in accounts.items()})
    if study:
        report['study'] = study.report()
        if not select_only:
            info, picks = study.predict(market, settings)
            report['pending'] = dict(**info, picks=picks)
    if settings.auction and not select_only:
        report['comparison'] = compare(report['accounts'], signals, split, settings.capital)
        report['scenarios'] = {key: asdict(value) for key, value in scenarios(settings).items()}
    return report


def print_auction(report):
    info = report.get('pending') or report['signals'][-1]
    print(info['date'], '14:50 共同池', info['common_pool'], '只，历史排名及模拟限价（元）')
    for name, rows in info['picks'].items():
        print(name, ' '.join(f"{r['code']} {r['limit_fen'] / 100:.2f}" for r in rows) or '空仓')
    if report['select_only']:
        return
    comparison = report['comparison']
    print('组合 | 买入 | 按时卖清 | 扣费收益 | 最大回撤 | 盈利天数')
    for name, stats in comparison['full'].items():
        print(f"{name} | {stats['bought']} | {stats['sold']} | {stats['net']:+.2%} | "
              f"{stats['drawdown']:.2%} | {stats['positive']}/{stats['days']}")
    chosen = comparison['chosen']
    if chosen:
        test = comparison['test'][chosen]
        print(f"前段选定 {chosen}，留出段扣费收益 {test['net']:+.2%}，最大回撤 {test['drawdown']:.2%}")
        print('留出检查', comparison['checks'])
    elif comparison['split']:
        print('前段无合格方案')


def main():
    parser = argparse.ArgumentParser(prog='python -m scripts.overnight', description=__doc__,
                                     formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('--start', type=date.fromisoformat, required=True, help='首个信号日期 YYYY-MM-DD')
    parser.add_argument('--end', type=date.fromisoformat, help='最后信号日期，省略则只跑起始日')
    parser.add_argument('--select-only', action='store_true', help='仅输出历史排名')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--similarity', action='store_true', help='学习开盘十分钟涨幅达到 3%% 的前日分时')
    mode.add_argument('--auction', action='store_true', help='14:58 收盘竞价、量价学习和四种早盘退出对照')
    mode.add_argument('--risk', action='store_true', help='60 日开盘风险、空仓过滤与缩量回落卖出研究')
    mode.add_argument('--peers', action='store_true', help='历史联动股、前三日资金榜与动态仓位研究')
    mode.add_argument('--paths', action='store_true', help='按当天涨幅匹配量价路径并回放次日分时')
    parser.add_argument('--gain', type=float, help='分时路径模式的 14:50 涨幅下限，单位百分点，默认 3')
    parser.add_argument('--split', type=date.fromisoformat, help='竞价回测留出段首个信号日')
    parser.add_argument('--limit-bps', type=int, default=Settings.limit_bps, help='竞价委托价加幅（基点）')
    parser.add_argument('--participation-bps', type=int, default=Settings.participation_bps, help='收盘增量参与上限（基点）')
    parser.add_argument('--reaction', type=int, help='提前退出响应秒数，风险、联动及路径研究默认 30，其余默认 10')
    parser.add_argument('--config', help='指定 Empire 配置')
    parser.add_argument('--output', type=Path, help='新建 JSON 报告，省略则写到标准输出')
    parser.add_argument('--capital', type=int, default=Settings.capital, help='初始现金（元）')
    parser.add_argument('--count', type=int, default=Settings.count, help='每日入选上限')
    parser.add_argument('--min-amount', type=int, default=Settings.min_amount, help='累计成交额下限（元）')
    parser.add_argument('--lag', type=int, default=Settings.lag, help='计算延迟（秒）')
    parser.add_argument('--freshness', type=int, default=Settings.freshness, help='取帧容差（秒）')
    parser.add_argument('--sell-minute', type=int, default=Settings.sell_minute, help='连续竞价买入实验的 09 点起卖分钟')
    parser.add_argument('--depth-pct', type=int, default=Settings.depth_pct, help='各档可用比例（%%）')
    parser.add_argument('--commission-bps', type=Decimal, default=Settings.commission_bps, help='单边佣金（基点）')
    parser.add_argument('--minimum-fee', type=Decimal, default=Settings.minimum_fee, help='最低佣金（元）')
    parser.add_argument('--slippage-bps', type=Decimal, default=Settings.slippage_bps, help='单边滑点（基点）')
    args = parser.parse_args()
    if args.gain is not None and not args.paths:
        parser.error('--gain 仅适用于 --paths')
    risk_mode = args.risk or args.peers
    if args.reaction is None:
        args.reaction = 30 if risk_mode or args.paths else Settings.reaction
    if risk_mode or args.paths:
        args.auction = True
    if args.output and args.output.exists():
        parser.error('报告已存在，请指定新文件')
    config = {}
    try:
        settings = Settings(**{k: getattr(args, k) for k in asdict(Settings())})
        config = load_config(args.config)
        engine = make_engine(config['mysql'], pool_size=1)
        try:
            workers = min(6 if settings.auction else 4, max(1, (os.cpu_count() or 1) // 4))
            with ProcessPoolExecutor(max_workers=workers) as pool:
                inputs = (engine, pool, args.start, args.end or args.start, settings, args.select_only, args.split)
                if args.paths:
                    report = continuation.simulate(*inputs, gain=3 if args.gain is None else args.gain)
                elif risk_mode:
                    report = risk.simulate(*inputs, use_peers=args.peers)
                else:
                    report = simulate(*inputs)
        finally:
            engine.dispose()
        body = json.dumps(report, ensure_ascii=False, default=str, indent=2, allow_nan=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(body + '\n')
            if args.paths:
                continuation.print_report(report)
            elif risk_mode:
                risk.print_report(report)
            elif settings.auction:
                print_auction(report)
            else:
                for name, account in report['accounts'].items():
                    print(name, account['summary'])
            print(args.output)
        else:
            print(body)
    except Exception as exc:
        raise SystemExit(redact(exc, config)) from None


if __name__ == '__main__':
    main()
