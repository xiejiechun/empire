"""Bounded plans, day summaries and single-day replay."""
import json
from datetime import date, datetime
from decimal import Decimal
from time import monotonic

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.core.time import CHINA
from empire.features.yuanhang_level1.codec import frames
from empire.features.yuanhang_level1.dataset import KEYS, TABLE, TABLES
from empire.plugins.infra.query_order import column_fields, ordered_page
from empire.sources.yuanhang_history import security_identity
from empire.sources.yuanhang_level1 import ASKS, BIDS, FIRST_DAY, live_session

SUMMARY = sorted(TABLES[TABLE] - {'frames', 'content_hash'})
LATEST = """
local saved = redis.call('HGET',KEYS[1],'observed_at')
if saved and saved >= ARGV[1] then return 0 end
redis.call('HSET',KEYS[1],'observed_at',ARGV[1],'rows',ARGV[2])
redis.call('EXPIRE',KEYS[1],ARGV[3])
return 1
"""


class Query:
    manifest = PluginManifest('data.yuanhang_level1', '五档回放查询', requires=('mysql.store',),
                              provides=('yuanhang.level1.query',))

    async def start(self, context):
        self.mysql = context.get('mysql.store')
        await self.mysql.require_schema(TABLES, KEYS)
        return {self.manifest.provides[0]: self}

    async def stop(self):
        self.mysql = None

    def health(self):
        return {'status': 'ok' if self.mysql else 'stopped'}

    async def read(self, operation):
        def run():
            with self.mysql.read_engine.connect() as conn:
                return operation(conn)
        return await self.mysql.read(run)

    async def days(self, cutoff):
        rows = await self.read(lambda c: c.execute(text(
            'SELECT trade_date FROM trade_calendar WHERE trade_date BETWEEN :first AND :last '
            'AND is_trade=1 ORDER BY trade_date DESC'), dict(first=FIRST_DAY, last=cutoff)).scalars().all())
        if not rows:
            raise ValueError('缺少五档规划所需交易日历')
        return rows

    async def added_days(self, through, cutoff):
        if through >= cutoff:
            return []
        rows = await self.read(lambda c: c.execute(text(
            'SELECT t.trade_date, EXISTS(SELECT 1 FROM yuanhang_daily_price p '
            'WHERE p.trade_date=t.trade_date AND p.volume_shares>0) '
            'FROM trade_calendar t WHERE t.trade_date>:through AND t.trade_date<=:cutoff '
            'AND t.is_trade=1 ORDER BY t.trade_date'), dict(through=through, cutoff=cutoff)).all())
        # Keep the first date without a price plan eligible on the next resume.
        ready = []
        for day, available in rows:
            if not available:
                break
            ready.append(day)
        return ready[::-1]

    async def units(self, day, refresh, codes):
        def plan(c):
            rows = c.execute(text(
                'SELECT p.unified_code,y.native_market,p.close,p.volume_shares,p.amount_yuan,'
                '(b.unified_code IS NULL OR b.opening_count=0) AS missing FROM yuanhang_daily_price p '
                'LEFT JOIN yuanhang_price_year y ON y.unified_code=p.unified_code AND y.quote_year=:year '
                'LEFT JOIN yuanhang_level1_day b ON b.unified_code=p.unified_code AND b.trade_date=p.trade_date '
                'WHERE p.trade_date=:day AND p.volume_shares>0 ORDER BY p.unified_code LIMIT 15001'),
                dict(day=day, year=day.year)).all()
            if not rows or len(rows) > 15000:
                raise ValueError(f'{day} 请先准备远航日线')
            if codes and set(codes) - {row[0] for row in rows}:
                raise ValueError(f'{day} 指定证券缺少有成交的日线')
            return [(code, security_identity(code, market)[:4], day, (close, volume, amount))
                    for code, market, close, volume, amount, missing in rows
                    if (refresh or missing) and (not codes or code in codes)]
        return await self.read(plan)

    async def browse(self, code='', start='', end='', after=None, limit=50, order=None):
        filters, params = [], {}
        if code:
            if len(code) == 6 and code.isascii() and code.isdigit():
                filters.append('unified_code LIKE :code')
                params['code'] = code + '.%'
            else:
                security_identity(code.upper())
                filters.append('unified_code=:code')
                params['code'] = code.upper()
        for key, op, value in [('start', '>=', start), ('end', '<=', end)]:
            if value:
                params[key] = date.fromisoformat(value)
                filters.append(f'trade_date{op}:{key}')
        relation = f"SELECT {','.join(SUMMARY)} FROM yuanhang_level1_day"
        if filters:
            relation += ' WHERE ' + ' AND '.join(filters)

        def page(c):
            rows, cursor = ordered_page(c, relation, params, order=order or dict(field='trade_date', direction='desc'),
                                        fields=column_fields(SUMMARY), identity=tuple(KEYS[TABLE]),
                                        after=after, limit=limit)
            return dict(rows=rows, next=cursor)
        return await self.read(page)

    async def ticks(self, security, day, after=None, limit=50):
        if after is None:
            after = 0
        if type(after) is not int or not 0 <= after < 10000 or not 1 <= limit <= 500:
            raise ValueError('回放分页范围无效')
        values = await self.replay(security, date.fromisoformat(day), after, after + limit + 1) or []
        rows = []
        for sequence, value in enumerate(values[:limit], after + 1):
            row = dict(sequence=sequence, clock=datetime.fromtimestamp(value[1], CHINA).strftime('%H:%M:%S'),
                       latest=value[10], volume=value[13], amount=value[19])
            for side, fields in [('bids', BIDS), ('asks', ASKS)]:
                for i, field in enumerate(fields, 1):
                    row[f'{side}{i}'] = value[field]
                    row[f'{side}{i}_size'] = value[field + 1]
            rows.append(row)
        return dict(rows=rows, next=after + limit if len(values) > limit else None)

    async def replay(self, code, day, start=0, stop=None):
        security_identity(code)
        def read(c):
            row = c.execute(text('SELECT frames,content_hash FROM yuanhang_level1_day '
                                 'WHERE unified_code=:code AND trade_date=:day'), dict(code=code, day=day)).one_or_none()
            return None if row is None else frames(row.frames, day, row.content_hash, start, stop)
        return await self.read(read)


class Latest:
    manifest = PluginManifest('data.yuanhang_level1_live', '五档最新采样', requires=('redis.store',),
                              provides=('yuanhang.level1.latest',))

    async def start(self, context):
        self.store = context.get('redis.store')
        self.key = f'{self.store.prefix}:yuanhang:level1:latest'
        self.watch_key = f'{self.store.prefix}:yuanhang:level1:watch'
        self.interest = frozenset()
        self.interest_until = 0
        return {self.manifest.provides[0]: self}

    async def stop(self):
        self.store = None

    def health(self):
        return {'status': 'ok' if self.store else 'stopped'}

    async def save(self, rows, observed):
        body = json.dumps(rows, default=str, separators=(',', ':'))
        if not rows or len(rows) > 15000 or len(body) > 16 * 1024 * 1024:
            raise ValueError('五档最新采样为空或超限')
        return await self.store.client.eval(LATEST, 1, self.key, observed, body, 86400)

    def watched_codes(self):
        return self.interest if monotonic() < self.interest_until else frozenset()

    async def save_watch(self, rows, observed):
        prices = {code: {k: row.get(k) for k in ('latest', 'previous_close', 'volume')}
                  for code, row in rows.items()}
        body = json.dumps(prices, default=str, separators=(',', ':'))
        if not 0 < len(prices) <= 100 or len(body) > 65536:
            raise ValueError('关注股报价为空或超限')
        return await self.store.client.eval(LATEST, 1, self.watch_key, observed, body, 60)

    async def watch(self, codes):
        now = datetime.now(CHINA)
        if not live_session(now.time()):
            return dict(issue='当前不在盘中采样时段')
        if not 0 < len(codes) <= 100:
            raise ValueError('关注股数量超限')
        self.interest = frozenset(codes)
        self.interest_until = monotonic()+15
        stamp, body = await self.store.client.hmget(self.watch_key, 'observed_at', 'rows')
        if not stamp or not body:
            return dict(issue='等待报价，请核对交易日及 A 股五档 Tick（盘中）任务')
        if len(body) > 65536:
            return dict(issue='专题报价超限')
        observed = datetime.fromisoformat(stamp)
        if observed.tzinfo is None or observed.astimezone(CHINA).date()!=now.date() or observed>now:
            return dict(issue='盘中采样时间异常')
        timestamp = observed.astimezone(CHINA).isoformat(timespec='seconds')
        if (now-observed).total_seconds()>30:
            return dict(issue='盘中采样已过期', observed_at=timestamp)
        rows = json.loads(body)
        if not isinstance(rows, dict) or rows.keys()!=self.interest:
            return dict(issue='等待完整的专题采样')
        return dict(observed_at=timestamp, rows=rows)

    async def browse(self, code='', after=None, limit=50, order=None):
        stamp, body = await self.store.client.hmget(self.key, 'observed_at', 'rows')
        if body and len(body) > 16 * 1024 * 1024:
            raise ValueError('五档缓存超限')
        data = json.loads(body) if body else {}
        if after and (not isinstance(after, dict) or after.get('stamp') != stamp
                      or type(after.get('offset')) is not int or not 0 <= after['offset'] <= len(data)):
            raise ValueError('盘中采样已更新，请刷新')
        codes = sorted(k for k in data if not code or code.upper() in (k, k[:6]))
        start = after['offset'] if after else 0
        if order:
            field = order['field']

            def sort_value(key):
                item = data[key]
                if field == 'unified_code' or field == 'observed_at':
                    return key
                if field.startswith(('bids', 'asks')):
                    level = int(field[4]) - 1
                    value = item[field[:4]][level][int(field.endswith('_size'))]
                else:
                    value = item.get(field, item['auction'].get(field))
                return Decimal(value) if value is not None else Decimal(-1)

            codes.sort(key=sort_value, reverse=order['direction'] == 'desc')
        rows = []
        for key in codes[start:start + limit]:
            value = data[key]
            row = dict(unified_code=key, observed_at=stamp, latest=value['latest'],
                       volume=value['volume'], amount=value['amount'], **value['auction'])
            for side in ('bids', 'asks'):
                for i, (price, size) in enumerate(value[side], 1):
                    row[f'{side}{i}'] = price
                    row[f'{side}{i}_size'] = size
            rows.append(row)
        offset = start + len(rows)
        return dict(rows=rows, next=dict(stamp=stamp, offset=offset) if offset < len(codes) else None)
