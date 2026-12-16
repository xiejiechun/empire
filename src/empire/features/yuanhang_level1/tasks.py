"""Shared routing and independent, ordered daily publications."""
import base64
import struct
from asyncio import sleep
from collections import deque
from contextlib import aclosing
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from itertools import batched, chain
from time import monotonic
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from empire.contracts.collector import NEXT_MAINTENANCE_DUE, CollectionSourceGap
from empire.contracts.data import make_envelope
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_cost import add_cost, measured_run
from empire.core.time import CHINA
from empire.features.yuanhang.authenticated import authenticated
from empire.features.yuanhang_level1.codec import InvalidDepth, MissingAfterClose, encode
from empire.features.yuanhang_level1.dataset import DAILY, DATASET, LIVE, SOURCE
from empire.features.yuanhang_level1.replay import EMPTY_WINDOW, PREFETCH, ReplayGap, ReplayWindow
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.plugins.collectors.support import publish_with_capacity, wait_for_archive
from empire.sources.yuanhang_history import security_identity
from empire.sources.yuanhang_level1 import (
    FIRST_DAY,
    MAX_BYTES,
    history_query,
    live_query,
    live_session,
    observations,
)
from empire.sources.yuanhang_transport import request
from empire.sources.yuanhang_wire import EmptyHistoryResponse

# Last session verified under the original BSE symbols. Empty replies
# still get one dated check under the unified symbol.
BSE_LEGACY_THROUGH = date(2025, 9, 30)
COMMON = ('http.fetch', 'ingest.publish', 'yuanhang.identity', 'collection.records',
          'dataset.catalog', 'yuanhang.level1.query')


class NewTradingDays(Exception):
    """Replan from the last atomic publication at a prefetch-free boundary."""

    def __init__(self, days):
        super().__init__(days)
        self.days = days


def daily_cutoff():
    now = datetime.now(CHINA)
    return now.date() - timedelta(days=int(now.time() < time(15, 30)))


def pack_days(days):
    """Keep the frozen trading calendar inside the 16 KiB checkpoint."""
    offsets = [(day - FIRST_DAY).days for day in days]
    return base64.b64encode(struct.pack(f'<{len(days)}H', *offsets)).decode('ascii')


def unpack_days(encoded):
    raw = base64.b64decode(encoded, validate=True)
    return [FIRST_DAY + timedelta(days=n) for n, in struct.iter_unpack('<H', raw)]


def insert_new_days(cur, days, added):
    """Insert a bounded detour before the interrupted day, retaining its exact position."""
    scan = cur.get('scan', cur)
    at = scan['index']
    resume = dict(index=at + len(added), last=scan['last'], had_gap=cur.get('gap_index') == at)
    days[at:at] = added
    cur = dict(cur, calendar=pack_days(days), resume=resume)
    if at < cur.get('review_count', 2):
        cur['review_count'] = cur.get('review_count', 2) + len(added)
    if resume['had_gap']:
        cur['gap_index'] = resume['index']
    if 'scan' in cur:
        cur['scan'] = dict(index=at, last='')
        if cur['index'] == at:
            cur['index'] = resume['index']
    else:
        cur['last'] = ''
    return cur


class Collector:
    request_retries = 2

    def __init__(self, project):
        self.project_id = project
        self.job_key = project + '-v1'
        self.stats = dict(status='stopped')

    async def start(self, context):
        self.http, self.ingest, self.identity, self.records, self.catalog, self.query = (
            context.get(k) for k in COMMON)
        self.stats['status'] = 'idle'
        return {self.manifest.provides[0]: self}

    async def stop(self):
        self.stats['status'] = 'stopped'

    def health(self):
        return dict(self.stats)

    async def fetch(self, query, operation, args, lease):
        async def decode(body, limit, reserve):
            if not len(body) <= MAX_BYTES <= limit:
                raise ValueError('五档行情超出预算')
            reserve(MAX_BYTES)
            return await self.catalog.compute_lane.call(operation, body, *args)

        async def exchange(session, *, reservation):
            return await request(self.http, session, query, decode, project_id=self.project_id,
                                 reservation=reservation)
        return await authenticated(self, exchange, reservation=lease)


def live_groups(pool, watched):
    """Partition once so each symbol is requested in exactly one market batch."""
    priority, rest = {}, {}
    for code, market in pool:
        native = security_identity(code, market)[:4]
        group = priority if code in watched else rest
        group.setdefault(native, []).append(code)
    return [(market, codes) for group in (priority, rest)
            for market, items in group.items() for codes in batched(items, 100)]


class Live(Collector):
    manifest = PluginManifest('collector.yuanhang_level1_live', 'A股五档盘中',
                              requires=(*COMMON, 'yuanhang.level1.latest'),
                              provides=('collector.yuanhang_level1_live',))

    def __init__(self):
        super().__init__(LIVE)

    async def start(self, context):
        self.latest = context.get('yuanhang.level1.latest')
        return await super().start(context)

    async def checkpoint_revision(self):
        return 0

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        now = datetime.now(CHINA)
        clock = now.time()
        self.stats.update(status='idle', collected=0, completed_units=0, total_units=0)
        if not live_session(clock):
            return dict(phase='complete', collected=0, storage='redis_only')
        flag = await self.query.read(lambda c: c.execute(text(
            'SELECT is_trade FROM trade_calendar WHERE trade_date=:day'), dict(day=now.date())).scalar_one())
        if not flag:
            return dict(phase='complete', collected=0, storage='redis_only')
        pool = await self.query.read(lambda c: c.execute(text(
            'SELECT s.unified_code,y.native_market FROM stock s LEFT JOIN yuanhang_price_year y '
            'ON s.unified_code=y.unified_code AND y.quote_year=:year '
            'ORDER BY y.native_market,s.unified_code LIMIT 15001'), dict(year=now.year)).all())
        if not 0 < len(pool) <= 15000:
            raise ValueError('当前股票池为空或超限')
        watched = self.latest.watched_codes()
        groups = live_groups(pool, watched)
        observed = now.astimezone(UTC).isoformat(timespec='microseconds')

        async def download(group, *, reservation):
            market, codes = group
            return await self.fetch(live_query(codes, market), observations, (codes, market), reservation)

        self.stats.update(status='collecting', total_units=len(pool))
        rows = {}
        try:
            async with prefetch_units(self, groups, download, item_name='市场批次', **PREFETCH) as reads:
                async for _, read in reads:
                    rows.update(await read.resolve())
                    self.stats['completed_units'] = len(rows)
                    if watched and rows.keys() == watched:
                        await self.ingest.publish_volatile(self.project_id, partial(
                            self.latest.save_watch, rows, observed))
            if set(rows) != {code for code, _ in pool}:
                raise ValueError('盘中全市场集合不完整')
            await self.ingest.publish_volatile(self.project_id, partial(self.latest.save, rows, observed))
            self.stats.update(status='complete', collected=len(rows))
            return dict(phase='complete', collected=len(rows), storage='redis_only', queued_messages=0)
        except BaseException:
            self.stats['status'] = 'paused'
            raise


class Daily(Collector):
    manifest = PluginManifest('collector.yuanhang_level1_daily', 'A股五档日终',
                              requires=(*COMMON, 'archive.confirmation'),
                              provides=('collector.yuanhang_level1_daily',))

    def __init__(self):
        super().__init__(DAILY)
        self.selected_days = None
        self.selected_codes = None
        self.recent_publications = deque()

    def health(self):
        self.trim_publications(monotonic())
        return dict(self.stats, queued_last_10s=len(self.recent_publications))

    def trim_publications(self, now):
        while self.recent_publications and self.recent_publications[0] <= now - 10:
            self.recent_publications.popleft()

    async def start(self, context):
        self.confirmation = context.get('archive.confirmation')
        return await super().start(context)

    async def checkpoint_revision(self):
        return (await self.ingest.checkpoint(self.job_key))['revision']

    async def download(self, unit, *, reservation, aliases):
        code, market, day, closing = unit
        symbol = aliases.get(code, code)
        request_unit = (symbol, market, day, closing)
        query = history_query(symbol, market, day)
        started = datetime.now(UTC)
        try:
            try:
                block = await self.fetch(query, encode, request_unit, reservation)
            except EmptyHistoryResponse:
                symbol = code
                request_unit = unit
                query = history_query(code, market, day)
                started = datetime.now(UTC)
                block = await self.fetch(query, encode, request_unit, reservation)
        except MissingAfterClose:
            # Some dated BJ replies end at 15:00 and omit the 15:30 update.
            # Recheck once through normal routing; never combine two snapshots.
            started = datetime.now(UTC)
            block = await self.fetch(query, encode, (*request_unit, None, True), reservation)
        except InvalidDepth as exc:
            # end=0 always selects the current session, even with an explicit date.
            latest = await self.query.read(lambda c: c.execute(text(
                'SELECT MAX(trade_date) FROM trade_calendar WHERE is_trade=1 AND trade_date<=:today'),
                dict(today=started.astimezone(CHINA).date())).scalar_one())
            if latest is None or day > latest:
                raise ValueError(f'{code} {day} 请核对交易日历') from exc
            if day < latest:
                raise
            block = await self.fetch(history_query(code, market, day, latest=True), encode,
                                     (*unit, exc.signature), reservation)
        return started, base64.b64encode(block).decode('ascii'), symbol

    async def plan_day(self, day, refresh, codes):
        try:
            return await self.query.units(day, refresh, codes)
        except DBAPIError as exc:
            args = getattr(exc.orig, 'args', ())
            if not exc.connection_invalidated or not args or args[0] not in (2006, 2013):
                raise
        # This read precedes all downloads and publications for the day.
        return await self.query.units(day, refresh, codes)

    async def update_coverage(self, day):
        """Sample a single trading date without using queue counters as SQL evidence."""
        try:
            expected, archived = await self.query.read(lambda c: c.execute(text(
                'SELECT COUNT(*), COUNT(b.unified_code) FROM yuanhang_daily_price p '
                'LEFT JOIN yuanhang_level1_day b ON b.trade_date=p.trade_date AND b.unified_code=p.unified_code '
                'WHERE p.trade_date=:day AND p.volume_shares>0'), dict(day=day)).one())
        except (SQLAlchemyError, RuntimeError):
            self.stats['coverage_day'] = ''
            return
        self.stats.update(coverage_day=str(day), coverage_time=datetime.now(CHINA).strftime('%H:%M:%S'),
                          expected_count=expected, archived_count=archived)

    async def prior_empty(self, units, cur, last, day):
        # Only the current batch and day are eligible. Summary pages omit raw bodies.
        empty = set()
        offset = 0
        while True:
            page = await self.records.list_error_summaries(self.project_id, offset=offset, limit=100)
            empty.update(row['id'] for row in page['rows'] if row['stage'] == 'history_empty')
            offset += 100
            if offset >= page['total']:
                break
        prefix = f"{cur['batch_id']}:{day}:"
        candidates = [unit for unit in units if unit[0] <= last and prefix + unit[0] in empty]
        if not candidates:
            return []
        # The ordinary plan also includes archived days with zero opening frames.
        # Those must not be counted a second time as recovered empty replies.
        archived = await self.query.read(lambda c: set(c.execute(text(
            'SELECT unified_code FROM yuanhang_level1_day WHERE trade_date=:day AND unified_code<=:last'),
            dict(day=day, last=last)).scalars()))
        return [unit for unit in candidates if unit[0] not in archived]

    async def day_reads(self, units, aliases, prior_count, last, check_calendar=None, *, window=None,
                        following=None):
        """Hold only empty positions until a gap or a temporary outage is known."""
        first = retry_end = confirmed_end = 0
        group = 6 if last else 3
        wide = len(units) - prior_count >= EMPTY_WINDOW
        limit = EMPTY_WINDOW if wide else group
        mainland_ready = True if last.endswith(('.SH', '.SZ')) else None
        empty = []
        attempts = 0
        max_attempts = min(self.request_retries, 18)
        window = window or ReplayWindow(self)
        while first < len(units):
            stop = len(units)
            if first < retry_end:
                # Spread long rounds across the group. No lease or
                # prefetched result survives the wait between two positions.
                seconds = 60 * min(2 ** (attempts - 1), 30)
                stop = retry_end
                if attempts > 3:
                    seconds //= group
                    stop = first + 1
                now = datetime.now(CHINA)
                wake = now + timedelta(seconds=seconds)
                schedule = NEXT_MAINTENANCE_DUE.get()
                due = schedule(now.timestamp()) if schedule else None
                if due is not None and wake.timestamp() >= due:
                    # Include only positions that have already returned empty.
                    empty.extend(range(first, confirmed_end))
                    limit = len(empty)
                    break
                code, _, day, _ = units[first]
                confirmed = len(empty) + max(0, confirmed_end - first)
                self.stats.update(status='waiting_replay',
                    message=f'等待远航回放，{wake:%H:%M:%S} 自动复查（第 {attempts}/{max_attempts} 轮）',
                    current_unit=f'{day} · 连续{confirmed}只回放为空 · {wake:%H:%M:%S} 复查 {code}')
                try:
                    await sleep(seconds)
                finally:
                    self.stats.update(status='collecting', message='', current_unit=f'{day} · {code}')
                if check_calendar:
                    await check_calendar()
                if first < confirmed_end:
                    add_cost('retries', stop - first)

            ahead = following if following and stop == len(units) else []
            async with window.portion(units[first:stop], aliases, ahead) as reads:
                async for offset, read in reads:
                    index = first + offset
                    gap = isinstance(read.value, ReplayGap)
                    is_empty = isinstance(read.error, EmptyHistoryResponse) or (
                        gap and read.value.stage == 'history_empty')
                    _, market, day, _ = units[index]
                    # A Beijing-only outage must not stall other dates. On a
                    # gap-only pass the Shanghai/Shenzhen rows may already be in SQL.
                    if is_empty and market == 'USTM' and mainland_ready is None:
                        mainland_ready = await self.query.read(lambda c: c.execute(text(
                            "SELECT 1 FROM yuanhang_level1_day WHERE trade_date=:day "
                            "AND RIGHT(unified_code,3) IN ('.SH','.SZ') LIMIT 1"),
                            dict(day=day)).first() is not None)
                    bse_gap = is_empty and market == 'USTM' and mainland_ready
                    if bse_gap:
                        window.mainland_days.add(day)
                    # Prior gaps are a sparse list of previously checked stocks.
                    # They cannot establish an outage in the unscanned range.
                    if is_empty and index < prior_count:
                        yield index, None
                        continue
                    if not is_empty or bse_gap:
                        for gap in empty:
                            yield gap, None
                        empty.clear()
                    if bse_gap:
                        yield index, None
                        continue
                    if is_empty:
                        empty.append(index)
                        self.stats['current_unit'] = f'{day} · {units[index][0]} · 连续{len(empty)}只回放为空'
                        if len(empty) == limit:
                            break
                        continue
                    retry_end = 0
                    if read.error is None and not gap:
                        if market != 'USTM':
                            mainland_ready = True
                            window.mainland_days.add(day)
                        group = 6
                        attempts = 0
                    limit = EMPTY_WINDOW if wide else group
                    yield index, read

            if len(empty) < limit:
                first = stop
                continue
            if attempts >= max_attempts:
                break
            # Recheck the tail once, then use the same budget on the next
            # required stocks. Hold only indices until an ordered recovery.
            confirmed_end = empty[-1] + 1
            attempts += 1
            if wide and attempts > 1 and confirmed_end + group <= len(units):
                first, retry_end = confirmed_end, confirmed_end + group
                limit = len(empty) + group
            else:
                first, retry_end = empty[-group], confirmed_end
                del empty[-group:]

        for gap in empty:
            yield gap, None
        if len(empty) == limit:
            code, _, day, _ = units[empty[-1]]
            raise ValueError(f'{code} {day} 连续{limit}个证券日复核回放为空，暂停采集')

    @measured_run
    async def execute(self, *, fresh=False, baseline_revision=0):
        self.recent_publications.clear()
        self.stats.update(status='collecting', collected=0, completed_units=0, queued_messages=0,
                          queued_records=0, current_unit='', source_gap_units=0, message='', scan_day=0,
                          scanned_days=0, total_units=0, scan_processed=0, scan_total=0,
                          coverage_day='', coverage_time='', archived_count=0, expected_count=0)
        added = None
        try:
            while True:
                try:
                    async with aclosing(ReplayWindow(self)) as window:
                        result = await self.collect(fresh, baseline_revision, window, added)
                    break
                except NewTradingDays as change:
                    added = change.days
            self.stats.update(status='complete', collected=result['collected'])
            return result
        except CollectionSourceGap:
            self.stats['status'] = 'source_gap'
            raise
        except BaseException:
            self.stats['status'] = 'paused'
            raise

    async def collect(self, fresh, baseline_revision, window, added=None):
        state = await self.ingest.checkpoint(self.job_key)
        cur = state['cursor']
        if cur.get('phase') == 'complete' and state['revision'] > baseline_revision and not fresh:
            return cur
        cutoff = daily_cutoff()
        pending = cur.get('phase') in ('collecting', 'awaiting_archive')
        if pending and cur.get('codes') and not self.selected_codes:
            # A targeted verification run must never narrow the scheduled universe.
            if cur['pages']:
                await wait_for_archive(partial(self.confirmation.page_status, SOURCE, self.job_key,
                    self.project_id, cur['batch_id'], cur['pages']), retry_seconds=1)
            pending = False
        if not pending:
            days = self.selected_days or await self.query.days(cutoff)
            if not days or min(days) < FIRST_DAY or max(days) > cutoff or len(days) != len(set(days)):
                raise ValueError('日终日期范围无效')
            cur = dict(phase='collecting', batch_id=uuid4().hex, calendar=pack_days(days),
                       codes=self.selected_codes, refresh=fresh, index=0, last='', pages=0, collected=0)
        else:
            days = unpack_days(cur['calendar'])
            if (cur['phase'] == 'collecting' and not cur.get('resume') and not cur['refresh']
                    and not cur.get('codes') and not self.selected_codes and not self.selected_days):
                added = added or await self.query.added_days(max(days), cutoff)
                if added:
                    cur = insert_new_days(cur, days, added)
        start_page = cur['pages'] - self.stats['queued_records']
        through = max(days)
        next_check = 0

        async def check_calendar():
            nonlocal next_check
            if (not cur['pages'] or cur.get('resume') or cur['refresh'] or cur.get('codes')
                    or self.selected_codes or self.selected_days or monotonic() < next_check):
                return
            next_check = monotonic() + 300
            ready = await self.query.added_days(through, daily_cutoff())
            if ready:
                raise NewTradingDays(ready)

        # After a gap the coverage cursor stays pinned. Only the independent
        # scan position follows later valid publications in the same batch.
        scan = cur.get('scan', cur)
        resume = cur.get('resume')
        held_gap = int(bool(resume and resume['had_gap']))
        prior_gaps = cur.get('gap_days', 0) - held_gap - int(cur.get('gap_index') == scan['index'])
        self.stats.update(total_units=len(days), scanned_days=scan['index'], completed_units=scan['index'] - prior_gaps,
                          collected=cur['collected'], source_gap_units=cur.get('gap_count', 0))
        legacy = None
        planned = None
        next_coverage = 0
        for index in range(scan['index'], len(days)):
            if index > scan['index']:
                await check_calendar()
            if resume and index == resume['index']:
                # The new dates have been enqueued. A second interruption must
                # resume at the old stock even if its next reply is still empty.
                scan = dict(index=index, last=resume['last'])
                cur.pop('resume')
                if resume['had_gap']:
                    cur['gap_index'] = index
                if cur.get('gap_count'):
                    cur['scan'] = scan
                else:
                    cur.update(scan)
                state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                    expected_revision=state['revision'], cursor=cur)
                resume = None
                held_gap = 0
            day = days[index]
            self.stats.update(current_unit=str(day), scan_day=index + 1, scan_processed=0, scan_total=0)
            refresh = cur['refresh'] or index < cur.get('review_count', 2)
            if isinstance(planned, Exception):
                raise planned
            paired = planned is not None
            units = planned if paired else await self.plan_day(day, refresh, cur['codes'])
            planned = None
            last = scan['last'] if index == scan['index'] else ''
            retry = []
            if last and cur.get('gap_index') == index and not refresh:
                retry = await self.prior_empty(units, cur, last, day)
            remaining = retry + [unit for unit in units if unit[0] > last]
            self.stats['scan_total'] = len(remaining)
            if remaining:
                self.stats['current_unit'] = f'{day} · {remaining[0][0]}'
            if (remaining and not paired and not resume and not cur['refresh'] and not cur['codes']
                    and not self.selected_days and not self.selected_codes and index + 1 < len(days)
                    and (day <= BSE_LEGACY_THROUGH) == (days[index + 1] <= BSE_LEGACY_THROUGH)):
                try:
                    planned = await self.plan_day(days[index + 1], index + 1 < cur.get('review_count', 2), None)
                except (SQLAlchemyError, RuntimeError, ValueError) as exc:
                    # Report a failed plan only after publishing the earlier day's valid units.
                    planned = exc
            following = planned if isinstance(planned, list) else []
            aliases = {}
            if day <= BSE_LEGACY_THROUGH and any(u[1] == 'USTM' for u in chain(remaining, following)):
                if legacy is None:
                    legacy = await self.query.read(lambda c: {
                        code: old + '.BJ' for code, old in c.execute(text(
                            'SELECT unified_code,legacy_code FROM security_code_alias'))})
                aliases = legacy
            stream = self.day_reads(remaining, aliases, len(retry), last, check_calendar,
                                    window=window, following=following)
            async with aclosing(stream) as reads:
                async for i, read in reads:
                    code, market, _, _ = remaining[i]
                    if not cur['codes'] and monotonic() >= next_coverage:
                        next_coverage = monotonic() + 30
                        await self.update_coverage(day)
                    if read is None or isinstance(read.value, ReplayGap):
                        if read is None:
                            stage = 'history_empty_retry' if i < len(retry) else 'history_empty'
                            message = f'{code} {day} 远航五档复核回放为空，保留缺口'
                        else:
                            stage, message = read.value.stage, read.value.message
                        await self.records.add_error(
                            self.project_id, stage=stage, error=message,
                            record_id=f"{cur['batch_id']}:{day}:{code}",
                            metadata=dict(unified_code=code, trade_date=str(day), legacy_code=aliases.get(code)))
                        cur = dict(cur, first_gap=cur.get('first_gap', f'{code} {day}'),
                                   gap_count=cur.get('gap_count', 0) + int(i >= len(retry)),
                                   gap_days=cur.get('gap_days', 0) + int(cur.get('gap_index') != index),
                                   gap_index=index)
                        self.stats.update(source_gap_units=cur['gap_count'], scan_processed=i + 1)
                        if i + 1 < len(remaining):
                            self.stats['current_unit'] = f'{day} · {remaining[i + 1][0]}'
                        continue
                    try:
                        started, block, symbol = await read.resolve()
                    except ValueError as exc:
                        if str(exc).startswith(f'{code} {day}'):
                            raise
                        raise ValueError(f'{code} {day} {exc}') from exc
                    page = cur['pages'] + 1
                    env = make_envelope(source=SOURCE, dataset=DATASET, business_key=f'{code}:{day}',
                                        job_key=self.job_key, batch_id=cur['batch_id'], run_id=cur['batch_id'],
                                        payload=dict(code=code, day=day.isoformat(), block=block, page=page)
                                        ).model_copy(update=dict(observed_at=started,
                                            source_url=f'yuanhang://205/{market}/{symbol}/{day}'))
                    # Keep the original coverage barrier until the next full difference check.
                    if i < len(retry) and cur['first_gap'] != f'{code} {day}':
                        cur = dict(cur, gap_count=cur['gap_count'] - 1)
                        self.stats['source_gap_units'] = cur['gap_count']
                    position = dict(index=index, last=max(last, code))
                    if cur.get('gap_count'):
                        position = dict(scan=position)
                    cur = dict(cur, pages=page, collected=page, **position)
                    state = await publish_with_capacity(self.ingest, self.stats, [env], job_key=self.job_key,
                                                        expected_revision=state['revision'], cursor=cur)
                    now = monotonic()
                    self.trim_publications(now)
                    self.recent_publications.append(now)
                    self.stats.update(collected=page, queued_messages=page, queued_records=page - start_page,
                                      scan_processed=i + 1)
                    if i + 1 < len(remaining):
                        self.stats['current_unit'] = f'{day} · {remaining[i + 1][0]}'
            self.stats.update(scanned_days=index + 1, completed_units=index + 1 - cur.get('gap_days', 0) + held_gap)
        if cur['phase'] == 'collecting':
            if cur.get('gap_count'):
                cur = dict(cur, scan=dict(index=len(days), last=''), phase='awaiting_archive')
            else:
                cur = dict(cur, index=len(days), phase='awaiting_archive')
            state = await self.ingest.advance_checkpoint(job_key=self.job_key,
                expected_revision=state['revision'], cursor=cur)
        self.stats.update(status='awaiting_archive', current_unit='等待归档确认')
        if cur['pages']:
            await wait_for_archive(partial(self.confirmation.page_status, SOURCE, self.job_key,
                self.project_id, cur['batch_id'], cur['pages']), retry_seconds=1)
        if not cur['codes']:
            await self.update_coverage(days[-1])
        if cur.get('gap_count'):
            notice = f"历史五档来源异常 {cur['gap_count']} 个证券日，首个为 {cur['first_gap']}，下轮按缺口补查"
            await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'],
                                                 cursor=dict(cur, phase='source_gap'))
            self.stats['current_unit'] = notice
            raise CollectionSourceGap(notice)
        result = dict(phase='complete', collected=cur['pages'], pages=cur['pages'],
                      batch_id=cur['batch_id'], start=min(days).isoformat(), through=max(days).isoformat())
        await self.ingest.advance_checkpoint(job_key=self.job_key, expected_revision=state['revision'], cursor=result)
        return result
