"""Independent business units on the single ordered, byte-bounded prefetch path."""
from contextlib import asynccontextmanager
from dataclasses import dataclass

from empire.plugins.collection.prefetch import ordered_prefetch


class BorrowedReservation:
    """Closing a response cannot release the unit owner's retained-result budget."""
    def __init__(self, owner, request_size=None):
        self.owner = owner
        self.budget, self.size = owner.budget, owner.size if request_size is None else request_size

    @property
    def released(self):
        return self.owner.released

    def release(self):
        pass  # ordered_prefetch releases the owner after consumption/drain.

    def grow_to(self, size):
        extra = max(0, size - self.size)
        if not self.owner.grow_to(self.owner.size + extra):
            return False
        self.size += extra
        return True

    def retain_bytes(self, size):
        """Reuse the unit's pre-reserved result workspace before growing it."""
        return self.owner.grow_to(max(self.owner.size, self.size + size))


class DeferredResponse:
    """Keep source validation in the ordered consumer, with its diagnostic body."""
    def __init__(self, response, consume):
        self.response, self.consume = response, consume
        self.retained = []

    def retain(self, resource):
        self.retained.append(resource)

    def close(self):
        try:
            if self.response is not None:
                self.response.close()
        finally:
            self.response = self.consume = None
            for resource in self.retained:
                resource.close()
            self.retained.clear()


@dataclass
class UnitRead:
    value: object = None
    error: Exception | None = None

    async def resolve(self):
        if self.error is not None:
            raise self.error
        if isinstance(self.value, DeferredResponse):
            return await self.value.consume()
        return self.value

    def close(self):
        if hasattr(self.value, 'close'):
            self.value.close()
        self.value = self.error = None


@asynccontextmanager
async def prefetch_units(collector, units, fetch, *, url, domains, profile='generic',
                         first=0, independent=True, item_name='单元', retained_bytes=0,
                         completed_size=None):
    """Only independent, fully materialized results may declare completed_size in bytes."""
    policy = collector.http.response_policy(profile)
    if type(retained_bytes) is not int or not 0 <= retained_bytes <= 16 * 1024 * 1024:
        raise ValueError('完整单元保留预算须为0～16MiB')
    budget = collector.http.buffer_budget
    workspace = policy.reservation_bytes
    request_bytes = workspace
    if completed_size is not None:
        if not independent or not retained_bytes:
            raise ValueError('滚动预取需要独立单元和明确的结果上限')
        # Reserve wire and decoded workspaces before speculative results can
        # displace them. A single small-budget request can still grow elastically.
        request_bytes += min(6 * retained_bytes, max(0, budget.limit - workspace - 3 * retained_bytes))
    collector.stats['download_item_name'] = item_name
    if first < len(units):
        collector.stats['status'] = 'collecting'

    async def width():
        return await collector.http.parallelism(url, domains) if independent else 1

    async def download(index, lease):
        read = UnitRead()
        try:
            read.value = await fetch(units[index], reservation=BorrowedReservation(lease, request_bytes))
            if completed_size is not None:
                if isinstance(read.value, DeferredResponse):
                    raise ValueError('滚动预取须先处理并关闭响应')
                size = completed_size(read.value)
                if type(size) is not int or not 0 <= size <= retained_bytes:
                    raise ValueError('预取结果超出单元保留预算')
                lease.shrink_to(workspace + 3 * size)
        except Exception as exc:
            read.close()
            read.error = exc
        return read

    async with ordered_prefetch(first, len(units) - 1, download, width,
            budget=budget, reservation_bytes=request_bytes + 3 * retained_bytes, refill=completed_size is not None,
            on_state=collector.stats.update) as reads:
        yield reads
