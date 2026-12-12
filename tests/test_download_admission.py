import asyncio
from collections import Counter

import pytest

from empire.plugins.infra.download_admission import DownloadAdmission


async def test_continuously_ready_projects_round_robin_and_idle_capacity_is_borrowed():
    gate = DownloadAdmission(1)
    await gate.acquire('site', 'holder')
    order = []

    async def request(project):
        await gate.acquire('site', project)
        order.append(project)
        await asyncio.sleep(0)
        gate.release()

    tasks = [asyncio.create_task(request(project))
             for project in ('large', 'small', 'third') for _ in range(100)]
    await asyncio.sleep(0)
    gate.release()
    await asyncio.gather(*tasks)
    for index in range(0, 300, 3):
        assert Counter(order[index:index + 3]) == Counter(large=1, small=1, third=1)
    assert not gate.waiting and gate.active == 0
    gate = DownloadAdmission(8)
    await asyncio.gather(*(gate.acquire('site', 'single') for _ in range(8)))
    assert gate.active == 8
    for _ in range(8):
        gate.release()


async def test_cancellation_before_and_after_grant_returns_ownership():
    gate = DownloadAdmission(1)
    await gate.acquire('site', 'first')
    cancelled = asyncio.create_task(gate.acquire('site', 'cancelled'))
    await asyncio.sleep(0)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert not gate.waiting and gate.active == 1
    granted = asyncio.create_task(gate.acquire('site', 'granted'))
    await asyncio.sleep(0)
    gate.release()
    granted.cancel()
    with pytest.raises(asyncio.CancelledError):
        await granted
    assert gate.active == 0 and not gate.waiting


def test_feedback_hysteresis_keeps_completion_capacity_and_saved_ceiling():
    gate = DownloadAdmission(128)
    for _ in range(2):
        gate.sample(pending=100, oldest_seconds=31)
        assert gate.limit == 128
    gate.sample(pending=100, oldest_seconds=31)
    assert gate.limit == 96 and gate.ceiling == 128
    for _ in range(100):
        gate.sample(pending=100, oldest_seconds=31)
    assert gate.limit == 1
    for _ in range(9):
        gate.sample()
    assert gate.limit == 1
    gate.sample()
    assert gate.limit == 2
    for _ in range(2000):
        gate.sample()
    assert gate.limit == gate.ceiling == 128 and not gate.reason


def test_unfinished_aggregate_is_not_counted_as_downstream_pressure():
    gate = DownloadAdmission(128)
    # Archive reports only immediately processable or failed units, omitting
    # incomplete aggregate batches. Remaining downloads can finish the batch.
    for _ in range(100):
        gate.sample(pending=0, oldest_seconds=0)
    assert gate.limit == 128


def test_capacity_estimate_needs_saturated_work_and_accounts_for_elapsed_time():
    gate = DownloadAdmission(128)
    for _ in range(20):
        gate.sample(archived_per_second=2)
    assert gate.capacity_rate is None
    gate.sample(pending=100, archived_per_second=100, oldest_seconds=6)
    for _ in range(3):
        gate.sample(pending=100, archived_per_second=100, oldest_seconds=6, elapsed_seconds=2)
    assert gate.capacity_rate == 100
    gate.limit = 64
    # A stable, rotating queue at capacity prevents recovery without causing
    # repeated reductions. An aged queue that keeps growing prunes the window.
    for _ in range(20):
        gate.sample(pending=100, archived_per_second=100, oldest_seconds=6)
    assert gate.limit == 64 and not gate.reason
    for pending in (101, 102, 103):
        gate.sample(pending=pending, archived_per_second=100, oldest_seconds=6)
    assert gate.limit == 64
    gate.sample(pending=60, archived_per_second=100, oldest_seconds=6)
    for pending in range(61, 71):
        gate.sample(pending=pending, archived_per_second=100, oldest_seconds=6)
    assert gate.limit == 48 and gate.reason == '归档积压'


async def test_clean_queue_recovers_multiple_waiting_downloads_from_a_low_window():
    gate = DownloadAdmission(40)
    gate.limit = 1
    await gate.acquire('site', 'holder')
    finish = asyncio.Event()

    async def request():
        await gate.acquire('site', 'waiting')
        try:
            await finish.wait()
        finally:
            gate.release()

    requests = [asyncio.create_task(request()) for _ in range(8)]
    await asyncio.sleep(0)
    try:
        for _ in range(2):
            gate.sample()
        assert gate.limit == 1
        gate.sample()
        assert gate.limit == gate.active == 5
        assert gate.snapshot()['download_admission_waiting'] == 4
        gate.release()
        finish.set()
        await asyncio.gather(*requests)
        assert gate.active == 0
    finally:
        for request in requests:
            request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)


def test_recovery_obeys_measured_headroom_and_stale_capacity_expires():
    gate = DownloadAdmission(128)
    gate.limit = 64
    pending = 10000
    gate.sample(pending=pending, archived_per_second=100, oldest_seconds=6)
    for _ in range(20):
        pending -= 40
        gate.sample(pending=pending, archived_per_second=100, oldest_seconds=6)
    before = gate.limit
    for _ in range(20):
        pending -= 40
        gate.sample(pending=pending, archived_per_second=100, oldest_seconds=6)
    assert gate.limit > before and gate.limit <= gate.ceiling
    for _ in range(40):
        gate.sample()
    assert gate.capacity_rate is None
    assert gate.ceiling == 128


def test_fresh_rolling_queue_is_not_mistaken_for_archive_capacity():
    gate = DownloadAdmission(40)
    for i in range(120):
        gate.sample(pending=1 + i % 3, oldest_seconds=1.5, archived_per_second=2)
    assert gate.limit == 40 and gate.capacity_rate is None and not gate.reason


def test_low_window_recovers_with_a_fresh_queue_and_stale_capacity_estimate():
    gate = DownloadAdmission(40)
    gate.limit = 3
    for _ in range(10):
        gate.sample(pending=100, oldest_seconds=7, archived_per_second=2)
    assert gate.capacity_rate == 2
    limited = gate.limit
    for _ in range(10):
        gate.sample(pending=1, oldest_seconds=1, archived_per_second=2)
    assert gate.limit > limited and gate.capacity_rate == 2
    for _ in range(600):
        gate.sample(pending=1, oldest_seconds=1, archived_per_second=2)
    assert gate.limit == gate.ceiling == 40 and gate.capacity_rate is None


def test_delayed_sample_measures_rate_per_second_and_monitor_loss_is_conservative():
    gate = DownloadAdmission(128)
    gate.sample(pending=100, archived_per_second=100, elapsed_seconds=2)
    gate.sample(pending=120, archived_per_second=100, elapsed_seconds=2)
    assert gate.arrival_rate == 105
    gate.sample(monitored=False, elapsed_seconds=3)
    assert gate.limit == 96 and gate.capacity_rate is None
    with pytest.raises(ValueError, match='时长'):
        gate.sample(elapsed_seconds=0)


def test_serviced_burst_never_delays_memory_or_stalled_archive_protection():
    for pressure in (dict(buffer_ratio=.9), dict(lag_ms=110), dict(archived_per_second=0)):
        gate = DownloadAdmission(40)
        for pending in range(1, 10):
            gate.sample(pending=pending, oldest_seconds=7, archived_per_second=2)
        assert gate.limit == 40
        for pending in range(10, 13):
            gate.sample(**(dict(pending=pending, oldest_seconds=7, archived_per_second=2) | pressure))
        assert gate.limit == 30


def test_old_backlog_requires_both_net_drain_and_head_progress_to_probe():
    for advancing in (True, False):
        gate = DownloadAdmission(128)
        gate.limit = 32
        limits = []
        for i in range(32):
            gate.sample(pending=600-i*3, oldest_seconds=1100+i*(0.8 if advancing else 1),
                        oldest_timestamp_ms=1000+i*int(advancing),
                        archived_per_second=4)
            limits.append(gate.limit)
        if advancing:
            assert limits[-1] > limits[10]
        else:
            assert limits[-1] == 1


def test_batched_confirmations_and_dense_timestamps_recover_without_exceeding_capacity():
    gate = DownloadAdmission(128)
    gate.limit = 1
    for i in range(31):
        # A transaction confirms 32 messages every four seconds, two new per second.
        batches = i // 4
        gate.sample(pending=1000 + 2*i - 32*batches, oldest_seconds=240+i,
                    oldest_timestamp_ms=1000+batches, archived_per_second=32 if i % 4 == 0 else 0)
    assert gate.limit > 1
    assert gate.capacity_rate is not None


def test_redis_headroom_absorbs_bursts_but_not_a_stopped_worker_or_resource_pressure():
    gate = DownloadAdmission(128)
    def sample(**kwargs):
        gate.sample(**(dict(pending=2452, oldest_seconds=180, scan_stalled=True,
                            redis_headroom=True) | kwargs))
    for i in range(120):
        sample(archived_per_second=40 if i % 12 == 0 else 0)
    assert gate.limit == 128 and not gate.reason
    for _ in range(65):
        sample()
    assert gate.limit < 128
    for pressure in (dict(redis_headroom=False), dict(archive_failed=True),
                     dict(buffer_ratio=.9), dict(lag_ms=150), dict(monitored=False)):
        gate = DownloadAdmission(128)
        for _ in range(3):
            sample(**pressure)
        assert gate.limit == 96
