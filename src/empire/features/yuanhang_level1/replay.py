"""One bounded ordered window for adjacent, independently validated trading days."""
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from empire.features.yuanhang_level1.codec import ClosingMismatch, InvalidDepth, OpeningMismatch
from empire.plugins.collection.unit_prefetch import prefetch_units
from empire.sources.yuanhang_level1 import MAX_BYTES
from empire.sources.yuanhang_wire import EmptyHistoryResponse

EMPTY_WINDOW = 24
PREFETCH = dict(url='https://10jqka.com.cn/', domains=('10jqka.com.cn',), retained_bytes=MAX_BYTES)


@dataclass(frozen=True)
class ReplayGap:
    stage: str
    message: str


def completed_size(result):
    return 0 if isinstance(result, ReplayGap) else len(result[1])


class ReplayWindow:
    def __init__(self, collector):
        self.collector = collector
        self.stack = AsyncExitStack()
        self.reads = None
        self.pending_empty = set()
        self.mainland_days = set()

    async def aclose(self):
        self.reads = None
        await self.stack.aclose()
        self.pending_empty.clear()
        self.mainland_days.clear()

    async def fetch(self, unit, *, reservation, aliases):
        # Keep only the diagnosis, never the decoder traceback and response body.
        # Unexpected failures still stop refill in the shared prefetcher.
        try:
            return await self.collector.download(unit, reservation=reservation, aliases=aliases)
        except EmptyHistoryResponse:
            code, market, day, _ = unit
            if market != 'USTM' or day not in self.mainland_days:
                self.pending_empty.add((day, code))
                if len(self.pending_empty) >= EMPTY_WINDOW:
                    raise
            return ReplayGap('history_empty', '')
        except InvalidDepth as exc:
            return ReplayGap('history_depth', str(exc))
        except OpeningMismatch as exc:
            return ReplayGap('history_opening', str(exc))
        except ClosingMismatch as exc:
            return ReplayGap('history_closing', str(exc))

    @asynccontextmanager
    async def portion(self, units, aliases, following):
        """Hand off a live window only after consuming this entire day in order."""
        if self.reads is None:
            async def download(unit, *, reservation):
                return await self.fetch(unit, reservation=reservation, aliases=aliases)

            self.reads = await self.stack.enter_async_context(prefetch_units(
                self.collector, units + following, download, item_name='证券日',
                completed_size=completed_size, **PREFETCH))
        consumed = False

        async def current():
            nonlocal consumed
            for offset, (code, _, day, _) in enumerate(units):
                _, read = await anext(self.reads)
                self.pending_empty.discard((day, code))
                yield offset, read
            consumed = True

        try:
            yield current()
        finally:
            if not consumed or not following:
                await self.aclose()
