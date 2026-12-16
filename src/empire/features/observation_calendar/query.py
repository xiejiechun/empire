"""Formal observation query entry point."""
from empire.contracts.plugin import PluginManifest

from .reading import catalog, read_base


async def read(registry, month, index, market, settings=None, include_top=False, include_fx=(), include_turnover=False):
    if settings or include_top or include_fx or include_turnover:
        from .configured import configured_read
        return await configured_read(registry, month, index, market, settings or {}, include_top, include_fx, include_turnover)
    return await read_base(registry, month, index, market)


class ObservationQuery:
    manifest = PluginManifest('data.observation_calendar', '多指标观察查询',
        requires=('calendar.query', 'index.prices.query', 'market_margin.query', 'mysql.store', 'fx.daily.query', 'fx678_calendar.query'),
        provides=('observation.query',))

    async def start(self, context):
        self.context = context
        return {'observation.query': self}

    async def stop(self):
        self.context = None

    def health(self):
        return {'status': 'ok' if getattr(self, 'context', None) else 'stopped'}

    async def catalog(self):
        return await catalog(self.context)

    async def episodes(self):
        from .enso_episodes import read_episodes
        return await read_episodes(self.context)

    async def episode_returns(self, anchor, months):
        from .enso_returns import read_returns
        mysql = self.context.get('mysql.store')

        def read_snapshot():
            with mysql.read_engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
                return read_returns(conn, anchor, months)
        return await mysql.read(read_snapshot)

    async def stock_cycles(self, code):
        from .enso_returns import read_stock_cycles
        mysql = self.context.get('mysql.store')

        def read_snapshot():
            with mysql.read_engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
                return read_stock_cycles(conn, code)
        return await mysql.read(read_snapshot)

    async def remaining_returns(self):
        from .enso_returns import read_remaining
        mysql = self.context.get('mysql.store')

        def read_snapshot():
            with mysql.read_engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
                return read_remaining(conn)
        return await mysql.read(read_snapshot)

    async def climate(self):
        from .theme_history import read_climate
        return await read_climate(self.context)

    async def theme_live(self):
        from .theme_reference import observation_codes
        quotes = self.context.optional('yuanhang.level1.latest')
        if quotes is None:
            return dict(issue='A 股五档盘中查询未启动')
        return await quotes.watch(observation_codes())

    async def overseas_pair(self, symbol, code, end=""):
        from .overseas_pair import pair_window
        mysql = self.context.get('mysql.store')

        def read():
            with mysql.read_engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
                return pair_window(conn, symbol, code, end)
        return await mysql.read(read)

    async def thematic(self, **params):
        from .thematic import thematic_read
        return await thematic_read(self.context, **params)

    async def viewpoint(self):
        from .viewpoint import read_viewpoint
        return await read_viewpoint(self.context)

    async def cycles(self):
        from .cycle_prices import read_cycles
        return await read_cycles(self.context)

    async def events(self, **params):
        from .index_events import read_events
        return await read_events(self.context, **params)

    async def live(self, date, basis):
        from .intraday import read_live
        return await read_live(self.context, date, basis)

    async def month(self, month, index, market, settings=None, include_top=False, include_fx=(), include_turnover=False):
        return await read(self.context, month, index, market, settings, include_top, include_fx, include_turnover)
