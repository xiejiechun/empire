"""Node-bound native requests and ordered publication on shared infrastructure."""
import asyncio
from datetime import date, datetime
from functools import partial
from uuid import uuid4

import httpx

from empire.contracts.collector import CollectionSourceGap
from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import add_cost, measured_run
from empire.contracts.request_retry import retry_delay
from empire.core.time import CHINA
from empire.features.yuanhang.availability import (
    DeferredSecurity,
    ExitedSecurity,
    confirm_exit,
    resolve_empty,
)
from empire.features.yuanhang.contract import (
    FINANCIAL_DATASET,
    FINANCIAL_JOB,
    FINANCIAL_PROJECT,
    PRICE_DATASET,
    PRICE_JOB,
    PRICE_PROJECT,
    SOURCE,
)
from empire.features.yuanhang.frozen_scope import encode_scope, resume_scope
from empire.features.yuanhang.node_diagnostics import failure
from empire.features.yuanhang.node_selection import NodeUnavailableError, RouteFailures, select_node
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import (
    publish_with_capacity,
    record_error_safely,
    wait_for_archive,
    wait_for_capacity,
)
from empire.plugins.infra.sensitive_request import SensitiveRequestError
from empire.sources.yuanhang_auth import AuthenticationError, IdleConnectionError
from empire.sources.yuanhang_client import fetch_history
from empire.sources.yuanhang_history import IncompleteFinancialHistory, MissingFinancialValue
from empire.sources.yuanhang_payload import (
    FINANCIAL_END,
    FIRST,
    daily_years,
    digest,
    financial_payload,
)
from empire.sources.yuanhang_range_payload import daily_ranges
from empire.sources.yuanhang_wire import EmptyHistoryResponse


class YuanhangCollector:
    def __init__(self, financial=False):
        self.financial = financial
        self.project_id = FINANCIAL_PROJECT if financial else PRICE_PROJECT
        self.job_key = FINANCIAL_JOB if financial else PRICE_JOB
        self.dataset = FINANCIAL_DATASET if financial else PRICE_DATASET
        capability = 'collector.yuanhang_financial' if financial else 'collector.yuanhang_prices'
        self.capability, self.source = capability, SOURCE
        self.manifest = PluginManifest(capability, '远航权息与股本' if financial else '远航完整历史日线',
            requires=('http.fetch', 'ingest.publish', 'yuanhang.history.query', 'yuanhang.identity',
                      'archive.confirmation', 'collection.records'), provides=(capability,),
            description='固定节点身份、完整原生响应、共享预取及统一归档')
        self.request_retries, self.selected_codes = 2, None
        self.stats = dict(status='stopped', collected=0)
        self.plans = {}
        self.exit_candidates = set()
        self.partial_code = None

    async def start(self, context):
        self.http, self.ingest = context.get('http.fetch'), context.get('ingest.publish')
        self.query, self.identity = context.get('yuanhang.history.query'), context.get('yuanhang.identity')
        self.confirmation, self.records = context.get('archive.confirmation'), context.get('collection.records')
        self.stats['status'] = 'idle'
        return {self.capability: self}

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))['revision']

    def result(self, cursor):
        # Rebuildable pool-wide plans live only in memory. Do not retain even
        # the current in-progress plan in the bounded operational run history.
        costs = ('logical_history_requests', 'response_bytes', 'decoded_bytes',
                 'planned_requests', 'skipped_units', 'full_units', 'range_units')
        return {**{k: v for k, v in cursor.items() if k not in ('current_plan', 'scope_codes')},
                **{k: self.stats.get(k, 0) for k in costs}}

    async def fetch(self, unit, *, reservation=None):
        code, preferred, through = unit
        plan = self.plans.get(code, {})
        await wait_for_capacity(self.ingest, self.stats)
        failures = {}
        last_error = None
        null_observations = []
        partial_rejected = False
        diagnostics = dict(security=code, through=through, retry_limit=self.request_retries, failures=[])
        routes = RouteFailures(self.request_retries)
        attempt = -1
        while attempt < self.request_retries:
            attempt += 1
            diagnostics.update(attempt=attempt + 1, attempt_limit=self.request_retries + 1,
                               remaining_retries=self.request_retries - attempt)
            try:
                node = await select_node(self.identity, preferred, failures, last_error=last_error,
                                         diagnostics=diagnostics, excluded=routes.nodes)
            except NodeUnavailableError:
                if attempt >= self.request_retries:
                    raise
                add_cost('retries')
                self.stats['node_unavailable_retries'] = self.stats.get('node_unavailable_retries', 0) + 1
                await asyncio.sleep(retry_delay(attempt + 1))
                continue
            try:
                return await self.fetch_authenticated(node, code, through, plan, reservation,
                                                      fresh_connection=bool(null_observations) or partial_rejected)
            except MissingFinancialValue as exc:
                evidence = {key: value for key, value in getattr(exc, 'yuanhang_diagnostics', {}).items()
                    if key in ('node', 'security', 'native_market', 'field', 'source_date',
                               'fresh_connection', 'response_bytes', 'response_sha256', 'null_tables')}
                null_observations.append({**{key: value for key, value in evidence.items() if key != 'null_tables'},
                    'node': node, 'attempt': attempt + 1, 'field': exc.field, 'source_date': str(exc.day)})
                null_observations = null_observations[-5:]
                diagnostics['failures'] = (diagnostics['failures'] + [failure(node, exc, attempt + 1)])[-5:]
                # Keep table structure shallow enough for bounded Redis metadata.
                exc.yuanhang_diagnostics = {**diagnostics, **evidence,
                    'null_observations': null_observations, 'confirmation_attempted': len(null_observations) > 1}
                if not self.financial or attempt >= self.request_retries:
                    raise
                # NULL is scoped to this complete security response. Prefer a
                # different ready node without cooling its unrelated requests.
                failures[node] = failures.get(node, 0) + 1
                last_error = exc
                add_cost('retries')
                self.stats['financial_null_retries'] = self.stats.get('financial_null_retries', 0) + 1
                await asyncio.sleep(retry_delay(attempt + 1))
            except (EmptyHistoryResponse, IncompleteFinancialHistory) as exc:
                # The stock list can be published after this batch froze its scope.
                # A partially published security must still finish its original plan.
                if (plan and code != self.partial_code and code not in self.exit_candidates
                        and await self.query.removed_from_pool(code)):
                    self.exit_candidates.add(code)
                if code in self.exit_candidates:
                    return await confirm_exit(self, code, reservation)
                if plan.get('mode') == 'range':
                    raise ValueError('远航区间含已知成交日仍返回空响应；保留断点，不转为成功或全历史') from exc
                if isinstance(exc, IncompleteFinancialHistory):
                    exc.yuanhang_diagnostics = {**diagnostics, 'node': node,
                        'source_date': exc.source_date.isoformat(),
                        'first_source_date': exc.first_source_date.isoformat(), 'point_count': exc.point_count,
                        'missing_fields': [380],
                        'present_fields': [1, 402, 407]}
                try:
                    if partial_rejected and isinstance(exc, IncompleteFinancialHistory):
                        raise exc
                    return await resolve_empty(self, code, through, reservation=reservation, cause=exc, node=node)
                except IncompleteFinancialHistory as rejected:
                    if not self.financial or attempt >= self.request_retries:
                        raise
                    partial_rejected = True
                    failures[node] = failures.get(node, 0) + 1
                    last_error = rejected
                    add_cost('retries')
                    self.stats['financial_omitted_retries'] = self.stats.get('financial_omitted_retries', 0) + 1
                    await asyncio.sleep(retry_delay(attempt + 1))
            except IdleConnectionError:
                # Shared transport has retired the connection. A backlog says
                # nothing about proxy/account health: reconnect on this node
                # using the same session and the single outer retry budget.
                if attempt >= self.request_retries:
                    raise
                preferred = node
                add_cost('retries')
                self.stats['idle_connection_retries'] = self.stats.get('idle_connection_retries', 0) + 1
                await asyncio.sleep(retry_delay(attempt + 1))
            except (httpx.TransportError, SensitiveRequestError, TimeoutError) as exc:
                diagnostics['failures'] = (diagnostics['failures'] + [failure(node, exc, attempt + 1)])[-5:]
                exc.yuanhang_diagnostics = dict(diagnostics)
                if isinstance(exc, SensitiveRequestError) and not exc.retryable_transport:
                    raise
                failures[node] = failures.get(node, 0) + 1
                if routes.switch(node):
                    last_error = exc
                    add_cost('retries')
                    attempt -= 1
                    continue
                if attempt >= self.request_retries:
                    raise
                add_cost('retries')
                last_error = exc
                self.stats['node_transport_retries'] = self.stats.get('node_transport_retries', 0) + 1
                await asyncio.sleep(retry_delay(attempt + 1))

    async def fetch_authenticated(self, node, code, through, plan, reservation, *, fresh_connection=False):
        session = await self.identity.login(node, project_id=self.project_id)
        for renewal in range(2):
            try:
                result = await fetch_history(self.http, session, unified_code=code,
                    dataset='financial' if self.financial else 'daily',
                    start=date.fromisoformat(plan['start']) if plan.get('start') else FIRST,
                    end=FINANCIAL_END if self.financial else date.fromisoformat(through),
                    max_retries=0, reservation=reservation, native_market=plan.get('native_market'),
                    fresh_connection=fresh_connection)
                self.identity.sessions.confirm(node, session)
                return result
            except AuthenticationError as exc:
                if exc.stage != 'native-login' or exc.code is None:
                    raise
                if renewal:
                    self.identity.sessions.reject(node, session)
                    raise
                session = await self.identity.login(node, project_id=self.project_id, rejected=session)
                add_cost('retries')

    async def publish(self, state, cursor, history, observed):
        page = cursor['pages'] + 1
        cursor = {**cursor, 'pages': page, 'collected': cursor['collected']
                  + len(history.get('rows', [])) + len(history.get('actions', [])) + len(history.get('capital', []))}
        suffix = 'financial' if self.financial else str(history['year'])
        e = make_envelope(source=SOURCE, dataset=self.dataset,
            business_key=history['code'] + ':' + suffix, job_key=self.job_key,
            batch_id=cursor['batch_id'], run_id=cursor['batch_id'], payload=dict(page=page, history=history))
        e = e.model_copy(update=dict(observed_at=observed, available_at=None))
        state = await publish_with_capacity(self.ingest, self.stats, [e], job_key=self.job_key,
                                           expected_revision=state['revision'], cursor=cursor)
        return state, cursor

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        result = await self._execute(fresh=fresh, baseline_revision=baseline_revision)
        carried = {}
        if not fresh and not result.get('force_full'):
            if self.financial:
                behind = result['run_date'] < datetime.now(CHINA).date().isoformat()
            else:
                _, current_through = await self.query.collection_scope(self.selected_codes)
                behind = result['through'] < current_through
            if behind:
                carried = {key: self.stats.get(key, 0) for key in ('logical_history_requests',
                    'response_bytes', 'decoded_bytes', 'planned_requests', 'full_units', 'range_units')}
                result = await self._execute(baseline_revision=await self.checkpoint_revision())
        if (not self.financial and not fresh and not result.get('force_full')
                and result.get('maintenance_scope') == 'recent'):
            recent_result, recent_stats = result, dict(self.stats)
            costs = {key: self.stats.get(key, 0) for key in ('logical_history_requests',
                'response_bytes', 'decoded_bytes', 'planned_requests', 'full_units', 'range_units')}
            result = await self._execute(baseline_revision=await self.checkpoint_revision(), maintenance_scope='backfill')
            if not result['pages']:
                self.stats.update(recent_stats)
                result = recent_result
            else:
                for key, value in costs.items():
                    self.stats[key] += value
                    result[key] = self.stats[key]
        for key, value in carried.items():
            self.stats[key] += value
            result[key] = self.stats[key]
        return result

    async def _execute(self, *, fresh=False, baseline_revision=0, maintenance_scope='recent'):
        stage = 'plan'
        try:
            self.stats.update(logical_history_requests=0, response_bytes=0, decoded_bytes=0)
            state = await self.ingest.checkpoint(self.job_key)
            cursor = state['cursor']
            if cursor and not self.financial and cursor.get('contract') != 2:
                raise ValueError('远航日线断点需通过显式维护转换为十交易日契约')
            if state['revision'] > baseline_revision and cursor.get('phase') == 'complete' and not fresh:
                return self.result(cursor)
            # An explicit development selection may also have left today's
            # catalogue. Resume its proved batch before validating a new one.
            active_frozen = ('scope_codes' in cursor and cursor.get('phase') in ('collecting', 'awaiting_archive'))
            codes, through = await self.query.collection_scope(None if active_frozen else self.selected_codes)
            current_codes = codes
            scope = digest(codes)
            today = datetime.now(CHINA).date().isoformat()
            if (not fresh and cursor.get('phase') == 'complete' and cursor.get('scope_hash') == scope
                    and not cursor.get('deferred') and cursor.get('through') == through
                    and self.financial and cursor.get('run_date') == today):
                self.stats.update(status='complete', planned_requests=0, skipped_units=len(codes),
                                  completed_units=len(codes), total_units=len(codes))
                return self.result({**cursor, 'pages': 0, 'collected': 0})
            if cursor.get('phase') == 'source_gap' and self.financial:
                # A source-gap round has already confirmed its valid messages.
                # Same-day retries keep the frozen scope; a new day starts a
                # normal daily round. An interrupted retry is still collecting
                # and must finish its old plan, even across a date change.
                frozen = resume_scope(cursor, codes)
                if fresh or cursor['run_date'] != today or cursor['through'] != through:
                    cursor = {}
                else:
                    codes, scope = frozen, cursor['scope_hash']
                    pending = set(cursor['deferred'])
                    if not pending or not pending <= set(codes):
                        raise ValueError('远航来源缺口证券集合无效，保留断点')
                    cursor = {**cursor, 'phase': 'collecting', 'retry_deferred': True,
                              'next_index': min(codes.index(code) for code in pending)}
            if cursor.get('phase') == 'complete':
                cursor = {}
            if 'plans' in cursor or 'work_codes' in cursor:
                raise ValueError('远航旧版整池计划断点需通过显式维护入口转换，保留原断点')
            self.exit_candidates = set()
            self.partial_code = None
            if cursor:
                codes = resume_scope(cursor, current_codes)
                self.exit_candidates = set(codes).difference(current_codes)
                if cursor.get('current_plan'):
                    self.partial_code = codes[cursor['next_index']]
                    self.exit_candidates.discard(self.partial_code)
                scope = cursor['scope_hash']
            if not cursor:
                cursor = dict(phase='collecting', scope_hash=scope, through=through,
                    next_index=0, next_year=1900, snapshot_hash='', pages=0, collected=0, batch_id=uuid4().hex,
                    run_date=today, force_full=fresh, skipped_units=0, contract=2, maintenance_scope=maintenance_scope)
            if 'scope_codes' not in cursor:
                cursor = {**cursor, 'scope_codes': encode_scope(codes)}
                state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                    expected_revision=state['revision'], cursor=cursor)
            if cursor.get('replan_recent'):
                cursor = {**cursor, 'through': through, 'run_date': today}
                cursor.pop('replan_recent')
                state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                    expected_revision=state['revision'], cursor=cursor)
            # Positions always refer to the complete, scope-hashed stock pool.
            # SQL may have advanced after a crash; rebuild only the unstarted
            # suffix, pinning any partially published security to its old plan.
            self.plans = {}
            if cursor['phase'] == 'collecting':
                first = cursor['next_index'] + int(bool(cursor.get('current_plan')))
                remaining = codes[first:cursor.get('round_end', len(codes))]
                if self.financial:
                    markets = await self.query.financial_markets()
                    if cursor.get('retry_deferred'):
                        remaining = [code for code in remaining if code in cursor['deferred']]
                    self.plans = {c: dict(mode='financial', native_market=markets.get(c)) for c in remaining}
                elif remaining:
                    self.plans = await self.query.daily_plans(self.ingest.redis.prefix, remaining,
                        cursor['through'], force=cursor.get('force_full', False), scope=cursor['maintenance_scope'])
                    if (cursor['maintenance_scope'] == 'recent' and cursor['next_index'] == 0 and not cursor.get('current_plan')
                            and not any(p['mode'] != 'skip' for p in self.plans.values())):
                        cursor = {**cursor, 'maintenance_scope': 'backfill'}
                        self.plans = await self.query.daily_plans(self.ingest.redis.prefix, remaining,
                            cursor['through'], scope='backfill')
                if cursor.get('current_plan'):
                    self.plans[codes[cursor['next_index']]] = cursor['current_plan']
            positions = [i for i in range(cursor['next_index'], len(codes))
                         if codes[i] in self.plans and self.plans[codes[i]]['mode'] != 'skip']
            if not self.financial and cursor['maintenance_scope'] == 'backfill':
                if 'round_end' in cursor:
                    positions = [i for i in positions if i < cursor['round_end']]
                else:
                    positions = positions[:64]
                    cursor = {**cursor, 'round_end': positions[-1] + 1 if positions else len(codes)}
                    state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                        expected_revision=state['revision'], cursor=cursor)
            selected_plans = [self.plans[codes[i]] for i in positions]
            self.stats.update(planned_requests=len(positions), skipped_units=cursor.get('skipped_units', 0)
                              + sum(p['mode'] == 'skip' for p in self.plans.values()),
                full_units=sum(p['mode'] == 'full' for p in selected_plans),
                range_units=sum(p['mode'] == 'range' for p in selected_plans))
            cursor = {**cursor, 'deferred': cursor.get('deferred', {}),
                      'skipped_units': cursor.get('skipped_units', 0)}
            self.stats.update(status=cursor['phase'], total_units=len(positions),
                completed_units=0, collected=cursor['collected'],
                deferred_units=len(cursor['deferred']), error='')
            self.stats['notice'] = ('每日权息股本完整联合响应（来源能力限制）' if self.financial else
                '历史初始化/补缺，每轮最多64只证券' if cursor['maintenance_scope'] == 'backfill' else
                '最近10个交易日；旧历史缺口另轮补齐')
            if cursor['phase'] == 'collecting' and positions:
                profiles = await self.identity.get_profiles()
                nodes = sorted(code for code in self.identity.online_codes()
                               if code in profiles and profiles[code].provisioned)
                # No live route at planning time is transient too. The first
                # bounded prefetch unit owns waiting/retries, without a full-pool
                # retry loop or changing durable identities and checkpoints.
                units = [(codes[i], nodes[n % len(nodes)] if nodes else None, cursor['through'])
                         for n, i in enumerate(positions)]
                async with prefetch_units(self, units, self.fetch, url='https://10jqka.com.cn/',
                        domains=('10jqka.com.cn',), profile='stocks', item_name='只股票') as reads:
                    async for n, read in reads:
                        i = positions[n]
                        stage = 'source_validation'
                        snapshot = await read.resolve()
                        self.stats['logical_history_requests'] += 1
                        self.stats['response_bytes'] += getattr(snapshot, 'response_bytes', 0)
                        self.stats['decoded_bytes'] += getattr(snapshot, 'decoded_bytes', 0)
                        code = codes[i]
                        if isinstance(snapshot, ExitedSecurity):
                            if snapshot.code != code or code not in self.exit_candidates:
                                raise ValueError('退出名单证券与原批次位置不一致')
                            histories = []
                            cursor['deferred'].pop(code, None)
                            cursor = {**cursor, 'exited_units': cursor.get('exited_units', 0) + 1,
                                      'last_exited_security': code}
                        elif isinstance(snapshot, DeferredSecurity):
                            if snapshot.code != code or snapshot.through != cursor['through']:
                                raise ValueError('远航上市前范围证据身份或截止日不一致')
                            histories = []
                            cursor = {**cursor, 'deferred': {**cursor['deferred'], code: snapshot.evidence()}}
                        else:
                            cursor['deferred'].pop(code, None)
                            plan = self.plans.get(code, {})
                            if plan.get('mode') == 'range':
                                histories = daily_ranges(snapshot, code=code, start=date.fromisoformat(plan['start']),
                                                         through=date.fromisoformat(cursor['through']))
                            else:
                                histories = ([financial_payload(snapshot, code=code)] if self.financial else
                                    daily_years(snapshot, code=code, through=date.fromisoformat(cursor['through'])))
                        checksum = digest(histories)
                        if cursor['snapshot_hash'] != checksum:
                            cursor = {**cursor, 'next_year': 1900, 'snapshot_hash': checksum}
                        self.stats['current_security'] = code
                        for history in histories:
                            year = history.get('year', 1900)
                            if year < cursor['next_year']:
                                continue
                            stage = 'queue_publish'
                            # The cursor advances only in the same Redis operation as this unit.
                            next_cursor = {**cursor, 'next_index': i, 'next_year': year + 1,
                                           'current_plan': self.plans[code],
                                           'skipped_units': cursor['skipped_units'] + i - cursor['next_index']}
                            state, cursor = await self.publish(state, next_cursor, history, snapshot.observed_at)
                        cursor = {**cursor, 'skipped_units': cursor['skipped_units'] + i - cursor['next_index'],
                                  'next_index': i + 1, 'next_year': 1900, 'snapshot_hash': ''}
                        cursor.pop('current_plan', None)
                        state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                            expected_revision=state['revision'], cursor=cursor)
                        self.stats.update(completed_units=n + 1, collected=cursor['collected'], pages=cursor['pages'],
                                          deferred_units=len(cursor['deferred']))
            if cursor['phase'] == 'collecting':
                end = cursor.get('round_end', len(codes))
                cursor = {**cursor, 'phase': 'awaiting_archive', 'next_index': len(codes),
                          'skipped_units': cursor['skipped_units'] + end - cursor['next_index']}
                state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                    expected_revision=state['revision'], cursor=cursor)
                self.stats.update(completed_units=len(positions))
            stage = 'archive_confirmation'
            self.stats['status'] = 'awaiting_archive'
            if cursor['pages']:
                await wait_for_archive(partial(self.confirmation.page_status, SOURCE, self.job_key,
                    self.project_id, cursor['batch_id'], cursor['pages']), retry_seconds=1)
            for code in cursor['deferred']:
                if await self.query.has_history(code, financial=self.financial):
                    raise ValueError(code + ': 延期证券出现已归档原生历史，需重新核实上市状态')
            gaps = [code for code, proof in cursor['deferred'].items()
                    if proof['status'] == 'deferred_initial_capital']
            phase = 'source_gap' if gaps else 'complete'
            cursor = {**cursor, 'phase': phase}
            cursor.pop('retry_deferred', None)
            await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=cursor)
            self.stats.update(status=phase, error='', source_gap_units=len(gaps), deferred_units=len(cursor['deferred']))
            if gaps:
                notice = (f'远航 {len(gaps)} 只已上市证券初始股本来源尚未就绪（缺自由流通股本）：'
                          + '、'.join(sorted(gaps)[:5]) + '；有效数据已归档，缺口保留并于下轮复查')
                self.stats['notice'] = notice
                raise CollectionSourceGap(notice)
            return self.result(cursor)
        except asyncio.CancelledError:
            self.stats['status'] = 'paused'
            raise
        except CollectionSourceGap:
            raise
        except Exception as exc:
            self.stats.update(status='error', error=self.records.sanitize_text(exc))
            await record_error_safely(self.records, self.stats, self.project_id, exc, stage=stage,
                fields={'metadata': exc.yuanhang_diagnostics}
                if hasattr(exc, 'yuanhang_diagnostics') else None,
                unavailable_message='远航错误记录暂不可用；已入队断点保留')
            raise

    async def stop(self):
        self.stats['status'] = 'stopped'

    def health(self):
        return dict(self.stats)
