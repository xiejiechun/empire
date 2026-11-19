"""Recent-first ETF daily ranges and bounded historical initialization."""
import asyncio
from datetime import UTC, date, datetime
from uuid import uuid4

from empire.contracts.collector import CollectionSourceGap
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.features.yuanhang_etf.availability import ListingProof
from empire.features.yuanhang_etf.collector_support import Publisher
from empire.features.yuanhang_etf.contract import PRICE_DATASET, digest
from empire.features.yuanhang_etf.native import fetch_daily, fetch_latest
from empire.features.yuanhang_etf.price_scope import freeze, work_scope
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.sources.yuanhang_wire import EmptyHistoryResponse


class PriceCollector(Publisher):
    capability, query_capability = 'collector.yuanhang_etf_prices', 'yuanhang.etf.prices.query'
    manifest = PluginManifest('collector.yuanhang_etf_prices', '同花顺远航版 ETF日K',
        requires=('http.fetch', 'ingest.publish', 'yuanhang.etf.prices.query', 'yuanhang.identity', 'archive.confirmation', 'collection.records'),
        provides=('collector.yuanhang_etf_prices',))

    def __init__(self):
        super().__init__(PRICE_DATASET)
        self.plans = {}
        self.unavailable_codes = set()

    async def fetch(self, item, *, reservation):
        code, market = item
        plan = self.plans[code]
        async def fetch(session, **kwargs):
            return await fetch_daily(self.http, session, code, market, date.fromisoformat(plan['start']),
                date.fromisoformat(plan['through']), project_id=self.project_id, **kwargs)
        observed = datetime.now(UTC)
        try:
            return await self.authenticated(fetch, reservation=reservation), observed
        except EmptyHistoryResponse:
            # A valid no-table response does not prove historical absence.
            # Confirm the exact current security once, then expose a source gap
            # without creating any SQL fact or coverage proof for this interval.
            async def current(session, **kwargs):
                return await fetch_latest(self.http, session, market, [code], project_id=self.project_id, **kwargs)
            quote = (await self.authenticated(current, reservation=reservation))[0]
            if quote['name'] != self.catalog_names.get(code) or any(quote[k] is not None for k in (
                    'previous_close', 'open', 'high', 'low', 'latest', 'volume', 'amount')):
                proof = await ListingProof(self).prelisting(code,market,plan['through'],reservation)
                self.stats['prelisting_example'] = proof
            return None, observed

    async def _round(self, scope, *, force=False):
        state = await self.ingest.checkpoint(self.job_key)
        cursor = state['cursor']
        active = cursor.get('phase') in ('collecting', 'awaiting_archive')
        if active and 'scope_codes' not in cursor:
            catalog = await self.query.catalog(self.selected_codes)
            if (cursor.get('pool_hash') != digest(catalog)
                    or cursor.get('selection_hash') != digest(self.selected_codes)):
                raise ValueError('ETF旧断点缺少冻结名单且目录或选择已变化；须显式维护，保留原批次')
            cursor = freeze(cursor, catalog)
            state = await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
        if active:
            codes, work = work_scope(cursor)
        if cursor.get('phase') == 'awaiting_archive':
            return await self.finish(state, cursor)
        if cursor.get('phase') not in ('collecting', 'awaiting_archive'):
            catalog = await self.query.catalog(self.selected_codes)
            pool_hash, selection_hash = digest(catalog), digest(self.selected_codes)
            through, trades = await self.query.scope()
            if int(through[:4]) > 2049:
                raise ValueError('ETF日K截止日超出已声明年度范围')
            self.plans = {}
            for first in range(0, len(catalog), 64):
                self.plans.update(await self.query.plans([r['code'] for r in catalog[first:first+64]],
                    through, trades, scope=scope, force=force))
            work = [[r['code'], r['native_market']] for r in catalog if self.plans[r['code']]['start'] and r['code'] not in self.unavailable_codes]
            if scope == 'backfill' and not force:
                work = work[:64]
            cursor = freeze(dict(phase='collecting', batch_id=uuid4().hex, observed_at=datetime.now(UTC).isoformat(),
                through=through, trades=trades, scope=scope, force=force,
                pool_hash=pool_hash, selection_hash=selection_hash,
                work=work if scope == 'backfill' and not force else None, next_index=0,
                next_year=1900, pages=0, collected=0,
                source_gap_count=len(self.unavailable_codes), source_gap_examples=sorted(self.unavailable_codes)[:20]), catalog)
            state = await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
        if cursor['phase'] == 'collecting':
            codes, work = work_scope(cursor)
            self.catalog_names = await self.query.scope_names(codes)
            self.plans = {}
            remaining = [c for c, _ in work[cursor['next_index']:]]
            for first in range(0, len(remaining), 64):
                self.plans.update(await self.query.plans(remaining[first:first+64], cursor['through'],
                    cursor['trades'], scope=cursor['scope'], force=cursor['force']))
            current = cursor.get('current_plan')
            if current:
                code = work[cursor['next_index']][0]
                self.plans[code] = current
                if cursor['next_year'] <= int(cursor['through'][:4]):
                    self.plans[code] = {**current, 'start': max(current['start'], f"{cursor['next_year']}-01-01")}
                else:
                    cursor = {**cursor, 'next_index': cursor['next_index'] + 1, 'next_year': 1900}
                    cursor.pop('current_plan', None)
            active = [i for i in range(cursor['next_index'], len(work)) if self.plans.get(work[i][0], {}).get('start') and work[i][0] not in self.unavailable_codes]
            units = [work[i] for i in active]
            self.stats.update(status='collecting', total_units=len(work), completed_units=cursor['next_index'],
                planned_requests=len(units), maintenance_scope=cursor['scope'])
            async with prefetch_units(self, units, self.fetch, url='https://10jqka.com.cn/',
                    domains=('10jqka.com.cn',), item_name='个ETF') as reads:
                async for n, read in reads:
                    rows, observed = await read.resolve()
                    i = active[n]
                    code, market = work[i]
                    if rows is None:
                        self.unavailable_codes.add(code)
                        cursor = {**cursor, 'next_index': i+1, 'next_year': 1900,
                            'source_gap_count': cursor.get('source_gap_count', 0)+1,
                            'source_gap_examples': [*cursor.get('source_gap_examples', []), code][:20]}
                        cursor.pop('current_plan', None)
                        state = await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
                        self.stats.update(completed_units=i+1, source_gap_units=len(self.unavailable_codes))
                        continue
                    if not rows:
                        raise ValueError('ETF日K空响应缺少身份/完整覆盖证明，不记为完成')
                    plan = self.plans[code]
                    first_year = int(plan['start'][:4])
                    if plan['full'] and not plan.get('history_start'):
                        first_year = max(first_year, int(rows[0][0][:4]))
                    history_start = min(plan.get('history_start') or rows[0][0], rows[0][0]) if plan['full'] else None
                    grouped = {}
                    for row in rows:
                        grouped.setdefault(int(row[0][:4]), []).append(row)
                    self.stats['current_security'] = code
                    for year in range(first_year, int(cursor['through'][:4])+1):
                        first = max(f'{year}-01-01', plan['start'])
                        last = min(f'{year}-12-31', cursor['through'])
                        next_cursor = {**cursor, 'next_index': i, 'next_year': year+1,
                            'current_plan': {**plan, 'history_start': history_start}}
                        state, cursor = await self.publish(state, next_cursor, code + ':' + str(year),
                            dict(code=code, native_market=market, start=first, through=last, rows=grouped.get(year, []),
                                 full=plan['full'], history_start=history_start), observed=observed,
                            source_url=f'yuanhang://210/{market}/{code}')
                    cursor = {**cursor, 'next_index': i+1, 'next_year': 1900}
                    cursor.pop('current_plan', None)
                    state = await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
                    self.stats['completed_units'] = i+1
        return await self.finish(state, cursor)

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        self.unavailable_codes = set()
        try:
            state = await self.ingest.checkpoint(self.job_key)
            if state['revision'] > baseline_revision and state['cursor'].get('phase') == 'complete' and not fresh:
                self.raise_gaps(state['cursor'])
                return self.result(state['cursor'])
            first = await self._round('backfill' if fresh else 'recent', force=fresh)
            if fresh and not first['force']:
                first = await self._round('backfill', force=True)
            if not fresh:
                if first['scope'] == 'backfill':
                    first = await self._round('recent')
                second = await self._round('backfill')
                self.raise_gaps(first, second)
                return dict(recent=self.result(first), historical=self.result(second), status='complete')
            self.raise_gaps(first)
            return self.result(first)
        except asyncio.CancelledError:
            self.stats['status'] = 'paused'
            raise
        except CollectionSourceGap:
            self.stats['status'] = 'source_gap'
            raise
        except Exception as exc:
            await self.report_failure(exc, 'etf_daily')
            raise

    def raise_gaps(self, *cursors):
        count = max((c.get('source_gap_count', 0) for c in cursors), default=0)
        if count:
            self.stats.update(source_gap_units=count, notice='来源暂无日K，不证明无历史；下轮继续核实')
            raise CollectionSourceGap(f'{count}只ETF来源暂无日K，当前身份已核实但原因未知；未写空历史或覆盖证明，合法消息已清队，下轮重查。')

    @staticmethod
    def result(cursor):
        return {k: v for k, v in cursor.items() if k not in ('work', 'trades', 'current_plan', 'scope_codes')}
