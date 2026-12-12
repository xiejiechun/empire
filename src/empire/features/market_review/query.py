"""Read-only review service over existing archived business data."""
from threading import Event
from time import monotonic

from sqlalchemy import text

from empire.contracts.plugin import PluginManifest
from empire.features.market_review.reading import read_review


class ReviewQuery:
    manifest = PluginManifest('data.market_review', '市场复盘查询', requires=('mysql.store',),
                              provides=('market.review.query',))

    def __init__(self, namespace='empire'):
        self.namespace = namespace
        self._ranking = None

    async def start(self, context):
        self.mysql = context.get('mysql.store')
        return {'market.review.query': self}

    async def stop(self):
        self._ranking = None
        self.mysql = None

    def health(self):
        return {'status': 'ok' if getattr(self, 'mysql', None) else 'stopped'}

    async def review(self, start, end):
        return await self._snapshot(lambda conn: read_review(conn, start, end))

    async def market(self, date):
        from .market import read_market
        return await self._snapshot(lambda conn: read_market(conn, date, namespace=self.namespace))

    def factors(self):
        from .screener import FACTORS
        return list(FACTORS)

    async def chart(self, **params):
        from .chart import chart
        return await self._snapshot(lambda conn: chart(conn, **params))

    async def research(self, **params):
        from .factor_research import research
        return await self._study(research, params)

    async def compare_volume(self, **params):
        from .volume_comparison import compare_volume
        return await self._study(compare_volume, params)

    async def _study(self, calculation, params):
        stopped = Event()
        return await self._snapshot(lambda conn: calculation(conn, **params, stopped=stopped.is_set),
                                    stop_event=stopped)

    async def screen(self, page=1, **params):
        from .screener import page_of, rank_screen

        # Retain one bounded ranking. A fresh first page always takes a new snapshot.
        mysql = self.mysql
        revision = mysql.archive_revision
        cacheable = params.get('requested_only') and not params.get('outcome')
        if cacheable and page > 1 and self._ranking:
            previous, generation, expires, ranked = self._ranking
            if revision == generation and monotonic() < expires and previous == params:
                return page_of(ranked, page)
        ranked = await self._snapshot(lambda conn: rank_screen(conn, **params))
        if cacheable and self.mysql is mysql and revision == mysql.archive_revision:
            pinned = {**params, 'date': str(ranked['date'] or '')}
            self._ranking = (pinned, revision, monotonic() + 30, ranked) if 50 < ranked['total'] <= 10000 else None
        return page_of(ranked, page)

    async def _snapshot(self, reader, *, stop_event=None):
        mysql = self.mysql

        def operation():
            with mysql.read_engine.connect() as conn:
                conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ'))
                conn.execute(text('START TRANSACTION READ ONLY, WITH CONSISTENT SNAPSHOT'))
                try:
                    return reader(conn)
                finally:
                    conn.rollback()
        if stop_event is not None:
            return await mysql.read(operation, stop_event=stop_event)
        return await mysql.read(operation)
