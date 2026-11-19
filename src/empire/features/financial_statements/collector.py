"""Three independently registered collectors sharing only their source lifecycle."""
import asyncio
import hashlib
from datetime import UTC, datetime
from functools import partial
from uuid import uuid4

from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import measured_run
from empire.features.financial_statements.contract import KINDS, chain, digest
from empire.features.financial_statements.wire import SCHEMA_VERSION, pack_rows
from empire.plugins.collection.unit_prefetch import DeferredResponse, prefetch_units
from empire.plugins.collectors.support import (
    publish_with_capacity,
    record_error_safely,
    wait_for_archive,
    wait_for_capacity,
)
from empire.plugins.datasets.source_compute import compute_source
from empire.plugins.infra.ths_maintenance import due


class ThsStatementCollector:
    def __init__(self, kind):
        self.kind, self.source = kind, 'ths'
        self.project_id = 'ths-' + kind
        self.job_key = self.project_id + '-v1'
        self.manifest = PluginManifest('collector.ths_' + kind, '同花顺' + KINDS[kind][0],
            requires=('http.fetch', 'ingest.publish', kind + '.query', 'archive.confirmation',
                      'collection.records', 'dataset.catalog'),
            provides=('collector.ths_' + kind,), description='单证券完整历史矩阵，整轮末等待归档')
        self.stats = {'status': 'stopped', 'collected': 0}
        self.request_retries = 2
        self.catalog = None

    async def start(self, context):
        self.http, self.ingest = context.get('http.fetch'), context.get('ingest.publish')
        self.query, self.confirmation = context.get(self.kind + '.query'), context.get('archive.confirmation')
        self.records = context.get('collection.records')
        self.catalog = context.get('dataset.catalog')
        self.stats['status'] = 'idle'
        return {'collector.ths_' + self.kind: self}

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))['revision']

    async def fetch(self, stock, *, reservation=None, defer=False):
        await wait_for_capacity(self.ingest, self.stats)
        url = f"https://basic.10jqka.com.cn/api/stock/finance/{stock['code']}_{KINDS[self.kind][1]}.json"
        observed = datetime.now(UTC)
        response = await self.http.request('GET', url,
            headers={'User-Agent': 'Mozilla/5.0',
                     'Referer': f"https://basic.10jqka.com.cn/{stock['code']}/finance.html"},
            allowed_domains=('10jqka.com.cn',), project_id=self.project_id,
            policy=self.http.response_policy('generic'), max_retries=self.request_retries,
            reservation=reservation, retry_empty_body=True)
        async def consume():
            try:
                result = await compute_source(self.catalog, 'ths.' + self.kind, response.content,
                    stock, None, reservation=reservation)
                pending.retain(result)
                return result.value, observed, url
            except (ValueError, TypeError, KeyError) as exc:
                body = response.content
                exc.diagnostic_recorded = await record_error_safely(self.records, self.stats, self.project_id,
                    exc, stage='source_validation', unavailable_message='财报错误样本暂未写入 Redis',
                    fields={'request_url': url, 'status_code': response.status_code, 'raw_body': body[:65536],
                            'observed_bytes': len(body), 'body_sha256': hashlib.sha256(body).hexdigest()})
                raise
            finally:
                if not defer:
                    pending.close()

        pending = DeferredResponse(response, consume)
        if defer:
            return pending
        return await consume()

    async def publish(self, state, cursor, unit, rows, manifest, observed, url):
        envelope = make_envelope(source=self.source, dataset=self.kind + '.statement', business_key=unit,
            job_key=self.job_key, batch_id=cursor['batch_id'], run_id=cursor['batch_id'],
            schema_version=SCHEMA_VERSION,
            payload={'page': cursor['pages'], 'unit': unit, 'rows': pack_rows(rows), 'manifest': manifest})
        envelope = envelope.model_copy(update={'observed_at': observed, 'source_url': url, 'available_at': None})
        return await publish_with_capacity(self.ingest, self.stats, [envelope], job_key=self.job_key,
                                          expected_revision=state['revision'], cursor=cursor)

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        self.stats['reused_units'] = 0
        stage = 'plan'
        self.stats.update(status='planning', collected=0, completed_units=0, unit_name='只股票')
        try:
            state = await self.ingest.checkpoint(self.job_key)
            cursor = state['cursor']
            progressed = state['revision'] > baseline_revision
            force = bool((fresh and not progressed) or (cursor.get('phase') == 'fetch' and cursor.get('fresh')))
            if progressed and cursor.get('phase') == 'complete':
                self.stats.update(status='complete', completed_units=cursor['index'],
                                  total_units=cursor['units'], collected=cursor['collected'])
                return cursor
            if (fresh and not progressed) or cursor.get('phase') == 'complete':
                cursor = {}
            if cursor.get('phase') != 'awaiting_archive':
                stocks = sorted(await self.query.securities(), key=lambda s: (s['market'], s['code']))
                keys = [s['market'] + ':' + s['code'] for s in stocks]
                scope = digest(keys)
                if cursor and cursor.get('scope_hash') != scope:
                    # An index/rolling proof belongs to exactly one ordered pool.
                    # Keep old queued units; a new complete round rebuilds coverage.
                    self.stats.update(scope_changed=True, previous_units=cursor.get('units'))
                    cursor = {}
                units = await self.query.collection_units()
                now = datetime.now(UTC)
                if not cursor:
                    cursor = dict(phase='fetch', batch_id=uuid4().hex, index=0, pages=0, collected=0,
                                  units=len(keys), scope_hash=scope, rolling=digest([]), fresh=force)
                selected = [(i, stocks[i]) for i in range(cursor['index'], len(keys))
                            if cursor.get('fresh', False) or keys[i] not in units or due(units[keys[i]]['stamp'], now)]
                def reuse_before(stop):
                    nonlocal cursor
                    self.stats['reused_units'] = self.stats.get('reused_units', 0) + stop - cursor['index']
                    for i in range(cursor['index'], stop):
                        proof = units[keys[i]]
                        cursor = {**cursor, 'index': i + 1,
                            'collected': cursor['collected'] + proof['count'],
                            'rolling': digest([cursor['rolling'], keys[i], proof['digest'], proof['count']])}
                self.stats.update(completed_units=cursor['index'], total_units=len(keys),
                                  collected=cursor['collected'])
                async def download(item, *, reservation):
                    return await self.fetch(item[1], reservation=reservation, defer=True)
                async with prefetch_units(self, selected, download,
                        url='https://basic.10jqka.com.cn/', domains=('10jqka.com.cn',), item_name='证券') as reads:
                    async for number, read in reads:
                        index = selected[number][0]
                        reuse_before(index)
                        stage = 'source_validation'
                        self.stats.update(status='collecting', current_security=keys[index],
                                          collected=cursor['collected'], pages=cursor['pages'], total_units=len(keys))
                        rows, observed, url = await read.resolve()
                        following = {**cursor, 'index': index + 1, 'pages': cursor['pages'] + 1,
                                     'collected': cursor['collected'] + len(rows),
                                     'rolling': chain(cursor['rolling'], keys[index], rows)}
                        stage = 'queue_publish'
                        state = await self.publish(state, following, keys[index], rows, None, observed, url)
                        cursor = state['cursor']
                        self.stats.update(completed_units=cursor['index'],
                                          collected=cursor['collected'], pages=cursor['pages'])
                reuse_before(len(keys))
                manifest = dict(units=cursor['units'], count=cursor['collected'],
                                scope_hash=scope, digest=cursor['rolling'])
                following = {**cursor, 'phase': 'awaiting_archive', 'pages': cursor['pages'] + 1}
                state = await self.publish(state, following, 'manifest', [], manifest, datetime.now(UTC), None)
                cursor = state['cursor']
            stage = 'archive_confirmation'
            self.stats.update(status='awaiting_archive', collected=cursor['collected'], pages=cursor['pages'],
                              completed_units=cursor['index'], total_units=cursor['units'])
            await wait_for_archive(partial(self.confirmation.page_status, self.source, self.job_key,
                                          self.project_id, cursor['batch_id'], cursor['pages']), retry_seconds=1)
            cursor = {**cursor, 'phase': 'complete'}
            await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
            self.stats.update(status='complete', error='')
            return cursor
        except asyncio.CancelledError:
            self.stats['status'] = 'paused'
            raise
        except Exception as exc:
            self.stats.update(status='error', error=self.records.sanitize_text(exc))
            await record_error_safely(self.records, self.stats, self.project_id, exc, stage=stage,
                                      unavailable_message='错误记录暂未写入 Redis；断点保留')
            raise

    async def stop(self):
        self.stats['status'] = 'stopped'

    def health(self):
        return dict(self.stats)
