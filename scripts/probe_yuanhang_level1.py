"""Read-only L1 source checks. No queue, coverage, or business writes."""
import argparse
import asyncio
import json
from datetime import date, datetime

from yuanhang_node_profiles import manager_for

from empire.core.config import load_config
from empire.core.protected_values import WindowsProtection
from empire.core.time import CHINA
from empire.features.yuanhang.node_selection import select_node
from empire.plugins.infra.compute_lane import ComputeLane
from empire.plugins.infra.routing import LOCAL_ROUTE, PROXY_FALLBACK, ROUTE_COUNTS, USE_PROXY
from empire.plugins.infra.settings import SettingsStore
from empire.sources.yuanhang_history import MARKETS
from empire.sources.yuanhang_level1 import (
    MAX_BYTES,
    history_query,
    inspect_history,
    inspect_trend,
    live_query,
    observations,
)
from empire.sources.yuanhang_profiles import ProfileRegistry
from empire.sources.yuanhang_service import IdentityService
from empire.sources.yuanhang_transport import request

PROJECT = 'ths-yuanhang-level1-research'


async def run(args):
    codes = tuple(args.codes.split(','))
    market = args.market or MARKETS.get(codes[0][-2:])
    query = live_query(codes, market)
    if args.days and (len(codes) != 1 or len(args.days) > 3 or len(set(args.days)) != len(args.days)):
        raise ValueError('历史核验限一股、至多三个不同交易日')
    queries = [(history_query(codes[0], market, day, trend=args.trend), day) for day in args.days]
    cfg = load_config()
    manager = manager_for(cfg)
    lane = ComputeLane(1)
    service = None
    counts = {}
    tokens = USE_PROXY.set(True), PROXY_FALLBACK.set(True), ROUTE_COUNTS.set(counts)
    try:
        await manager.start('infra.http')
        http = manager.registry.get('http.fetch')
        pool = manager.registry.get('proxy.pool')
        await pool.snapshot()
        settings = SettingsStore(manager.registry.get('mysql.store'), cfg['redis']['namespace'])
        service = IdentityService(ProfileRegistry(settings, WindowsProtection()), pool, http)
        node = await select_node(service, None, {})
        if node == LOCAL_ROUTE:
            raise ValueError('当前无就绪代理，停止本次代理核验')
        session = await service.login(node, project_id=PROJECT)

        async def fetch(payload, operation, *params):
            async def decode(body, limit, reserve):
                if not len(body) <= MAX_BYTES <= limit:
                    raise ValueError('五档核验响应超过预算')
                reserve(MAX_BYTES)
                return await lane.call(operation, body, *params)

            return await request(http, session, payload, decode, project_id=PROJECT)

        if queries:
            results = []
            for payload, day in queries:
                if args.trend:
                    trend = await fetch(payload, inspect_trend, codes[0], market)
                    result = dict(requested=day.isoformat(), trend=trend, issues=['分钟走势无法证明逐帧五档'])
                else:
                    result = await fetch(payload, inspect_history, codes[0], market, day)
                print(json.dumps(result, ensure_ascii=False, default=str))
                results.append(result)
            return 1 if any(item['issues'] for item in results) else 0
        started = datetime.now(CHINA)
        data = await fetch(query, observations, codes, market)
        print(json.dumps(dict(started=started, finished=datetime.now(CHINA), observations=data),
                         ensure_ascii=False, default=str))
        return 0
    finally:
        try:
            if service:
                await service.close()
        finally:
            await lane.close()
            await manager.shutdown()
            print(json.dumps(dict(routes=counts)))
            for variable, token in zip((USE_PROXY, PROXY_FALLBACK, ROUTE_COUNTS), tokens, strict=True):
                variable.reset(token)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('codes', help='同市场证券代码，逗号分隔')
    parser.add_argument('--market', choices=['USHA', 'USHT', 'USZA', 'USTM'])
    parser.add_argument('--days', nargs='+', type=date.fromisoformat, default=[])
    parser.add_argument('--trend', action='store_true', help='比较历史分时走势的尾点和五档字段')
    options = parser.parse_args()
    if options.trend and not options.days:
        parser.error('--trend 需指定 --days')
    try:
        raise SystemExit(asyncio.run(run(options)))
    except Exception as exc:
        parser.exit(2, f'远航五档核验失败（{type(exc).__name__}）\n')
