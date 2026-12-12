"""One fixed complete Yuanhang chart instrument through the formal pipeline."""
import asyncio
from itertools import groupby

import source_verification as verification

from empire.features.fx import chart
from empire.features.fx.contract import DATASET, SYMBOLS, digest
from empire.plugins.infra.routing import PROXY_FALLBACK, ROUTE_COUNTS, USE_PROXY

CODE = 'USDCNH'


def prepare(selection, args, report):
    selection.update(instrument_pool=list(SYMBOLS), selected_instruments=[CODE], seed=None,
        sample_ratio=1 / 12, policy='Fixed offshore RMB; one complete desktop chart from source start')


async def verify_scope(manager, selection, args, report):
    await manager.start('collector.ths_fx_daily')
    daily = manager.registry.get('collector.ths_fx_daily')
    daily.selected_codes = [CODE]
    routes, responses, expected = {}, [], {}
    original = chart.fetch_chart

    async def fetch(collector, code, start, end, reservation=None):
        verification.require(code == CODE and start == '1900-01-01', '请求超出固定的完整品种')
        rows = await original(collector, code, start, end, reservation)
        responses.append(dict(start=start, end=end, rows=len(rows), sha256=digest(rows)))
        expected.update((int(year), list(values)) for year, values in groupby(rows, key=lambda r: r[0][:4]))
        return rows

    tokens = USE_PROXY.set(True), PROXY_FALLBACK.set(not args.proxy_only), ROUTE_COUNTS.set(routes)
    chart.fetch_chart = fetch
    try:
        result = await daily.execute(fresh=True, baseline_revision=await daily.checkpoint_revision())
        verification.require(result['phase'] == 'complete' and len(responses) == 1, '日线未完成或重复请求')
        for year, rows in expected.items():
            verification.require(await daily.query.history(CODE, year) == rows, '远航图表与归档日期或内容不一致')
        store = manager.registry.get('redis.store')
        verification.require(await store.client.xlen(store.stream) == 0, '日线消息未清队')
        report['results'][DATASET] = dict(pipeline_verified=True, acceptance_complete=True,
            strict_proxy_verified=verification.strict_proxy(routes, 1), routes=routes, responses=responses,
            business_rows=sum(map(len, expected.values())), years={y: len(v) for y, v in expected.items()},
            full_history_digest=digest(expected), pending=0, untested_instruments=[s for s in SYMBOLS if s != CODE])
    finally:
        report['source_attempts'] = dict(routes=routes, responses=responses)
        chart.fetch_chart = original
        for variable, token in zip((USE_PROXY, PROXY_FALLBACK, ROUTE_COUNTS), tokens, strict=True):
            variable.reset(token)


if __name__ == '__main__':
    args = verification.parser(__doc__).parse_args()
    action = verification.recover(args) if args.cleanup_only else verification.verify(args, verify_scope,
        subject='fx', non_stock_scope=dict(unit='complete instrument',
            reason='Twelve fixed Yuanhang chart instruments, complete source history', fixed=[CODE]), prepare_scope=prepare)
    passed = asyncio.run(action)
    print('PASS' if passed else 'FAIL')
    raise SystemExit(0 if passed else 1)
