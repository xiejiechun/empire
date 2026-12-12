import asyncio
import json
import time
from dataclasses import replace

import httpx
import pytest

from empire.plugins.infra.http import COOLDOWN_LUA, HttpService
from empire.plugins.infra.proxy_endpoint import parse_endpoint
from empire.plugins.infra.proxy_pool import CANDIDATE, DIRECTORY, ProxyPool
from empire.plugins.infra.routing import PROXY_FALLBACK, ROUTE_PERMIT, USE_PROXY


def directory_entry(code, source, exit_ip="203.0.113.1", port=18888, protocols=("http", "socks5")):
    return json.dumps({"code": code, "centerId": "center-01", "collector": {"host": source, "port": port, "protocols": protocols}, "exitIp": exit_ip})


class Directory:
    def __init__(self):
        self.mapping = {"node001": directory_entry("node001", "proxy31001.test"),
                        "node002": directory_entry("node002", "proxy31002.test", "203.0.113.2")}
        self.expires = {raw: time.monotonic() + 180 for raw in self.mapping.values()}
        self.next, self.cooldowns, self.permits = {}, {}, []
        self.broken = False
        self.full_reads = self.candidate_reads = 0

    async def eval(self, script, count, *args):
        now = time.monotonic() * 1000
        if script == DIRECTORY:
            self.full_reads += 1
            if self.broken:
                raise RuntimeError("credential-containing failure must not propagate")
            result = []
            for code, raw in self.mapping.items():
                remaining = self.expires.get(raw, 0) - time.monotonic()
                if remaining > 0:
                    result.extend([code, raw, str(remaining)])
            return result
        if script == CANDIDATE:
            self.candidate_reads += 1
            if self.broken:
                raise RuntimeError("credential-containing failure must not propagate")
            code = args[-1]
            raw = self.mapping.get(code)
            remaining = self.expires.get(raw, 0) - time.monotonic()
            return [code, raw, str(remaining)] if raw and remaining > 0 else []
        if script == COOLDOWN_LUA:
            key, ms = args
            self.cooldowns[key] = max(self.cooldowns.get(key, 0), now + ms)
            return self.cooldowns[key]
        assert script == ROUTE_PERMIT
        site, total, device, total_ms, device_ms, direct = args
        wait = max(self.cooldowns.get(site, 0), self.next.get(total, 0),
                   self.next.get(device, 0)) - now
        if wait > 0:
            return max(1, int(wait))
        self.next[total], self.next[device] = now + total_ms, now + device_ms
        self.permits.append((device, now))
        return 0


def test_signed_directory_metadata_and_public_vector():
    from empire.plugins.infra.router_auth import password
    key = bytes(range(32))
    assert password(key, "center-01", "node059", 1760000040000) == (
        "7144e830a17acbc6f46de12cdc9734b397353690d91df0fcd1b1e4e75a1ddeb4")
    assert password(key, "center-01", "node059", 179999) != password(key, "center-01", "node059", 180000)
    endpoint = parse_endpoint("node001", directory_entry("node001", "2001:db8::1"), 180)
    assert endpoint.url == "http://[2001:db8::1]:18888"
    assert endpoint.alternate.url == "socks5h://[2001:db8::1]:18888"
    assert endpoint.center == "center-01" and endpoint.egress_identity == "203.0.113.1"


async def test_only_published_protocols_and_live_directory_changes():
    directory = Directory()
    old = directory_entry("node001", "new-host.test", port=19999, protocols=["http"])
    withdrawn = json.dumps({"code": "node002", "source": "ignored.test", "centerId": "center-01"})
    directory.mapping = {"node001": old, "node002": withdrawn}
    directory.expires = dict.fromkeys(directory.mapping.values(), time.monotonic() + 60)
    pool = ProxyPool(directory, client_factory=lambda _: httpx.AsyncClient())
    try:
        await pool.refresh()
        assert set(pool.entries) == {"node001"}
        assert (await pool.snapshot())["unavailable"] == [
            {"code": "node002", "center": "center-01", "reason": "未发布采集入口"}]
        first = pool.entries["node001"]
        assert first.url == "http://new-host.test:19999" and first.alternate is None
        updated = directory_entry("node001", "changed.test", port=24443, protocols=["https"])
        directory.mapping["node001"] = updated
        directory.expires[updated] = time.monotonic() + 60
        assert not await pool._validate_candidate(first)
        current = pool.entries["node001"]
        assert current.url == "https://changed.test:24443" and current.alternate is None
        del directory.mapping["node001"]
        assert not await pool._validate_candidate(current)
        assert not pool.entries
    finally:
        await pool.close()


async def test_center_key_round_trip_rotation_and_failed_save():
    from unittest.mock import AsyncMock

    from empire.plugins.infra.router_auth import CenterKeys
    store = AsyncMock(namespace="empire:test")
    store.namespace = "empire:test"
    keys = CenterKeys(store)
    original = bytes(range(32))
    await keys.save("center-01", original.hex())
    row = store.save.await_args.args[-1]
    assert set(row) == {"protected"} and original.hex() not in str(row)
    store.load.return_value = {"center-01": row}
    restarted = CenterKeys(store)
    await restarted.load()
    assert restarted.keys["center-01"] == original
    store.save.side_effect = OSError()
    with pytest.raises(OSError):
        await restarted.save("center-01", "ab" * 32)
    assert restarted.keys["center-01"] == original
    with pytest.raises(ValueError):
        await restarted.save("center-01", "ab" * 31)


@pytest.mark.parametrize("payload", [
    {"code": "other", "proxy": "u:p@localhost:1", "exit_ip": "223.73.162.16"},
    {"code": "node001", "proxy": "u:p@localhost:1", "exit_ip": "not-an-ip"},
    {"code": "node001", "exit_ip": "223.73.162.16"},
])
def test_json_directory_rejects_inconsistent_metadata(payload):
    with pytest.raises(ValueError):
        parse_endpoint("node001", json.dumps(payload), 180)


async def test_devices_sharing_exit_ip_share_one_concurrent_slot():
    directory = Directory()
    first = directory_entry("node001", "first.test", "223.73.162.16")
    second = directory_entry("node002", "second.test", "223.73.162.16")
    directory.mapping = {"node001": first, "node002": second}
    directory.expires = {first: time.monotonic() + 180, second: time.monotonic() + 180}
    pool = ProxyPool(directory, client_factory=lambda url: httpx.AsyncClient())
    try:
        entry = await pool.acquire(site="sina")
        waiting = asyncio.create_task(pool.acquire(site="sina"))
        await asyncio.sleep(.02)
        assert not waiting.done() and pool.healthy_egress_count() == 1
        snapshot = await pool.snapshot()
        assert snapshot["online"] == 2 and snapshot["online_egresses"] == 1
        await pool.release(entry, site="sina")
        other = await asyncio.wait_for(waiting, 1)
        await pool.release(other, site="sina")
    finally:
        await pool.close()


async def test_expiry_remove_rejoin_rotation_and_active_client_retirement():
    directory = Directory()
    pool = ProxyPool(directory, client_factory=lambda url: httpx.AsyncClient())
    try:
        entry = await pool.acquire()
        old_client = entry.client
        directory.mapping.pop(entry.code)
        await pool.refresh()
        assert entry.code not in pool.entries and not old_client.is_closed
        await pool.release(entry)
        await pool._reap()
        assert old_client.is_closed
        raw = directory_entry(entry.code, "rotated31001.test", entry.exit_ip)
        directory.mapping[entry.code] = raw
        directory.expires[raw] = time.monotonic() + 180
        await pool.refresh()
        assert pool.entries[entry.code].version != entry.version
        directory.expires[raw] = 0  # Hash still present, ZSET lease expired.
        await pool.refresh()
        assert entry.code not in pool.entries
        snapshot_data = await pool.snapshot()
        snapshot = json.dumps(snapshot_data)
        assert "secret" not in snapshot and "rotated" not in snapshot
        assert all(device["proxy_address"].endswith(":18888")
                   and "@" not in device["proxy_address"]
                   for device in snapshot_data["devices"])
        directory.broken = True
        await pool.refresh()
        assert not pool.entries and pool.error
        with pytest.raises(httpx.ProxyError, match="目录"):
            await pool.acquire(fallback=True)
    finally:
        await pool.close()


def setup(directory, handler, *, direct=None):
    pool = ProxyPool(directory, client_factory=lambda url: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: handler(url, request))))
    groups = {"sina": {"domains": ["sina.com.cn"], "min_interval_ms": 100,
                       "proxy_interval_ms": 100, "total_interval_ms": 10, "max_concurrency": 2}}
    service = HttpService(directory, "test", groups, pool=pool,
        transport=httpx.MockTransport(direct or (lambda request: httpx.Response(200, text="direct"))))
    return pool, service


async def get(service, **kwargs):
    return await service.request("GET", "https://finance.sina.com.cn/",
                                 allowed_domains=("sina.com.cn",), **kwargs)


async def test_rotation_shared_device_rate_and_total_cap():
    directory = Directory()
    routes = []

    def respond(url, request):
        routes.append(url)
        return httpx.Response(200)

    pool, service = setup(directory, respond)
    async def consume():
        response = await get(service)
        response.close()

    token = USE_PROXY.set(True)
    try:
        await asyncio.gather(*(consume() for _ in range(5)))
        assert len(set(routes)) == 2
        permits = directory.permits
        assert all(b[1] - a[1] >= 9 for a, b in zip(permits, permits[1:]))
        for key in {key for key, _ in permits}:
            stamps = [stamp for route, stamp in permits if route == key]
            assert all(b - a >= 99 for a, b in zip(stamps, stamps[1:]))
        assert service.active["sina"] == 0
        assert all(e.busy == 0 for e in pool.entries.values())
    finally:
        USE_PROXY.reset(token)
        await service.close()
        await pool.close()


async def test_failing_proxy_retries_on_direct_without_exposing_secret():
    directory = Directory()
    directory.mapping.pop("node002")

    def fail(url, request):
        raise httpx.ConnectError("SECRET " + url)

    pool, service = setup(directory, fail)
    token = USE_PROXY.set(True)
    try:
        response = await get(service, max_retries=1)
        try:
            assert response.text == "direct"
        finally:
            response.close()
        assert pool.entries["node001"].failures == 1
        assert service.stats["sina"]["fallback_requests"] == 1
        pool.entries["node001"].cooldown = 0
        response = await get(service, max_retries=0)
        assert response.text == "direct"
        response.close()
    finally:
        USE_PROXY.reset(token)
        await service.close()
        await pool.close()


@pytest.mark.parametrize("mode", ["fixed", "auto"])
async def test_429_cools_all_routes_including_direct_and_cancellation_releases_lease(mode):
    directory = Directory()
    pool, service = setup(directory, lambda url, request: httpx.Response(429,
                        headers={"Retry-After": "30"}))
    service.rules.groups = [replace(group, scaling_mode=mode) for group in service.rules.groups]
    token = USE_PROXY.set(True)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await get(service, max_retries=0)
        USE_PROXY.reset(token)
        token = USE_PROXY.set(False)
        task = asyncio.create_task(get(service))
        await asyncio.sleep(.1)
        assert len(directory.permits) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert service.active["sina"] == 0
    finally:
        USE_PROXY.reset(token)
        await service.close()
        await pool.close()


async def test_empty_pool_strict_mode_waits_and_does_not_make_direct_request():
    directory = Directory()
    directory.mapping.clear()
    pool, service = setup(directory, lambda url, request: httpx.Response(200))
    token = USE_PROXY.set(True)
    fallback = PROXY_FALLBACK.set(False)
    try:
        with pytest.raises(TimeoutError):
            await get(service, total_timeout=.03)
        assert not directory.permits and pool.waiting == 0
    finally:
        USE_PROXY.reset(token)
        PROXY_FALLBACK.reset(fallback)
        await service.close()
        await pool.close()

@pytest.mark.parametrize("prefer,fallback,failed,expected", [
    (False, True, False, "direct"), (True, False, False, "proxy"), (True, True, True, "direct"),
])
async def test_live_activity_tracks_transfer_and_clears_afterward(prefer, fallback, failed, expected):
    from empire.plugins.infra.routing import ROUTE_ACTIVITY

    active = {}
    seen = []
    async def respond(route, request):
        seen.append((route, dict(active)))
        if route == "proxy" and failed:
            raise httpx.ConnectError("test")
        return httpx.Response(200)

    pool, service = setup(Directory(), lambda url, req: respond("proxy", req),
                          direct=lambda req: respond("direct", req))
    use, allow, token = USE_PROXY.set(prefer), PROXY_FALLBACK.set(fallback), ROUTE_ACTIVITY.set(active)
    try:
        (await get(service, max_retries=0)).close()
        assert seen[-1][0] == expected
        assert all(counts[route] == 1 for route, counts in seen)
        assert not any(active.values())
        if not prefer:
            assert pool.candidate_checks == 0
    finally:
        ROUTE_ACTIVITY.reset(token)
        PROXY_FALLBACK.reset(allow)
        USE_PROXY.reset(use)
        await service.close()
        await pool.close()

async def test_device_switches_to_its_second_url_before_direct():
    directory = Directory()
    raw = directory_entry("node001", "localhost")
    directory.mapping = {"node001": raw}
    directory.expires = {raw: time.monotonic() + 180}
    protocols = []

    def respond(url, request):
        protocols.append(url.partition(":")[0])
        if protocols[-1] == "http":
            raise httpx.ConnectError("test")
        return httpx.Response(200)

    pool, service = setup(directory, respond)
    use = USE_PROXY.set(True)
    try:
        (await get(service, max_retries=0)).close()
        assert protocols == ["http", "socks5h"]
        assert service.stats["sina"].get("direct_requests", 0) == 0
    finally:
        USE_PROXY.reset(use)
        await service.close()
        await pool.close()
