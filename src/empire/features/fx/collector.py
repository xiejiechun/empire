"""Daily source candles; atomic enqueue, then whole-round archive confirmation."""
from datetime import UTC, datetime
from functools import partial
from uuid import uuid4

from empire.contracts.collector import CollectionSourceGap
from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.features.fx import chart
from empire.features.fx.contract import BASE, DAILY_JOB, DAILY_PROJECT, DATASET, digest
from empire.features.fx.live import FxLiveCollector
from empire.features.fx.planning import NativeCoverageGap, chart_start, native_payloads
from empire.features.fx.source import closed_through
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import publish_with_capacity, wait_for_archive
from empire.sources.yuanhang_wire import EmptyHistoryResponse


class FxDailyCollector(FxLiveCollector):
    manifest = PluginManifest('collector.ths_fx_daily', '同花顺汇率日线',
        requires=('http.fetch', 'ingest.publish', 'fx.daily.query', 'archive.confirmation', 'collection.records', 'yuanhang.identity', 'dataset.catalog'),
        provides=('collector.ths_fx_daily',))

    def __init__(self):
        super().__init__()
        self.project_id, self.job_key = DAILY_PROJECT, DAILY_JOB

    async def start(self, context):
        self.http, self.ingest = context.get('http.fetch'), context.get('ingest.publish')
        self.query, self.confirmation = context.get('fx.daily.query'), context.get('archive.confirmation')
        self.records = context.get('collection.records')
        self.identity = context.get('yuanhang.identity')
        self.catalog = context.get('dataset.catalog')
        self.stats['status'] = 'idle'
        return {'collector.ths_fx_daily': self}

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))['revision']

    async def publish(self, state, cursor, code, payload, observed):
        page = cursor['pages'] + 1
        next_cursor = dict(cursor, pages=page, collected=cursor['collected'] + len(payload['rows']))
        envelope = make_envelope(source='ths', dataset=DATASET, business_key=f"{code}:{payload['year']}",
            job_key=self.job_key, batch_id=cursor['batch_id'], run_id=cursor['batch_id'],
            payload=dict(page=page, code=code, **payload)).model_copy(update=dict(
                observed_at=observed, source_url=f'yuanhang://210/UFXB/{code}', available_at=None))
        result = await publish_with_capacity(self.ingest, self.stats, [envelope],
            job_key=self.job_key, expected_revision=state['revision'], cursor=next_cursor)
        return result, next_cursor

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        state = await self.ingest.checkpoint(self.job_key)
        cursor = state['cursor']
        if state['revision'] > baseline_revision and cursor.get('phase') == 'complete' and not fresh:
            return cursor
        observed = datetime.now(UTC)
        cutoff = closed_through(observed)
        if cursor.get('phase') not in ('collecting', 'awaiting_archive'):
            cursor = dict(phase='collecting', codes=self.codes(), next_index=0, next_year=1900,
                snapshot_hash='', pages=0, collected=0, batch_id=uuid4().hex, fresh=bool(fresh), native=True)
        elif cursor['phase'] == 'collecting' and not cursor.get('native'):
            # Retain already queued pages, but recheck the previous web prefix with the chart.
            cursor = dict(cursor, native=True, next_index=0, next_year=1900, snapshot_hash='')
        codes = cursor['codes']
        self.stats.update(status=cursor['phase'], collected=cursor['collected'], total_units=len(codes),
            completed_units=cursor['next_index'], unavailable_codes=[], source_gap_units=0, notice='')
        try:
            if cursor['phase'] == 'collecting':
                heads = await self.query.inventory(cutoff)
                positions = list(range(cursor['next_index'], len(codes)))

                async def download(i, *, reservation):
                    code = codes[i]
                    start = chart_start(heads[code], cutoff, fresh=cursor['fresh'])
                    try:
                        rows = await chart.fetch_chart(self, code, start, cutoff, reservation)
                    except EmptyHistoryResponse:
                        return None
                    return start, rows

                deferred = False
                async with prefetch_units(self, positions, download, url=BASE,
                        domains=('10jqka.com.cn',), item_name='汇率品种') as reads:
                    for_index = cursor['next_index']
                    async for offset, read in reads:
                        i = for_index + offset
                        code = codes[i]
                        try:
                            snapshot = await read.resolve()
                            if snapshot is None:
                                raise NativeCoverageGap('远航日K暂无数据')
                            first, rows = snapshot
                            payloads = await native_payloads(self.query, code, heads[code], first, cutoff, rows)
                        except NativeCoverageGap:
                            deferred = True
                            self.stats['unavailable_codes'].append(code)
                            self.stats['source_gap_units'] += 1
                            continue
                        checksum = digest(payloads)
                        if not deferred and checksum != cursor['snapshot_hash']:
                            cursor = dict(cursor, next_year=1900, snapshot_hash=checksum)
                        for payload in payloads:
                            year = payload['year']
                            if not deferred and year < cursor['next_year']:
                                continue
                            position = cursor if deferred else dict(cursor, next_year=year + 1)
                            state, cursor = await self.publish(state, position, code, payload, observed)
                        if not deferred:
                            cursor = dict(cursor, next_index=i + 1, next_year=1900, snapshot_hash='')
                            state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                                expected_revision=state['revision'], cursor=cursor)
                        self.stats.update(completed_units=self.stats['completed_units'] + 1,
                                          collected=cursor['collected'], pages=cursor['pages'])
                if not deferred:
                    cursor = dict(cursor, phase='awaiting_archive')
                    state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                        expected_revision=state['revision'], cursor=cursor)
            self.stats['status'] = 'awaiting_archive'
            if cursor['pages']:
                await wait_for_archive(partial(self.confirmation.page_status, 'ths', self.job_key,
                    self.project_id, cursor['batch_id'], cursor['pages']), retry_seconds=1)
            if self.stats['unavailable_codes']:
                self.stats['notice'] = ('远航日K缺口：' + '、'.join(self.stats['unavailable_codes'])
                    + f"；已核验{self.stats['completed_units']}/{len(codes)}个品种，有效数据已归档；下轮继续核验")
                raise CollectionSourceGap(self.stats['notice'])
            cursor = dict(cursor, phase='complete')
            await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
            self.stats.update(status='complete', error='')
            return {k: v for k, v in cursor.items() if k != 'codes'}
        except CollectionSourceGap:
            self.stats['status'] = 'source_gap'
            raise
        except BaseException:
            self.stats['status'] = 'paused'
            raise
