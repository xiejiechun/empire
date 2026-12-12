"""Actual Redis scripts, isolated keys and fake outbound HTTP (no target traffic)."""
import json
import os
from time import monotonic
from uuid import uuid4

import httpx
import pytest

from empire.core.config import load_config
from empire.plugins.infra.http import COOLDOWN_LUA, HttpService
from empire.plugins.infra.proxy_pool import CANDIDATE, ProxyPool
from empire.plugins.infra.redis_store import create_client
from empire.plugins.infra.routing import ROUTE_PERMIT, USE_PROXY


def directory_entry(code, source, exit_ip="203.0.113.1", port=18888, protocols=("http", "socks5")):
    return json.dumps({"code": code, "centerId": "center-01", "collector": {"host": source, "port": port, "protocols": protocols}, "exitIp": exit_ip})


pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("EMPIRE_INTEGRATION") != "1", reason="Explicit integration opt-in required")]


async def test_real_redis_candidate_verifies_current_mapping_and_field_ttl():
    client = create_client(load_config()["redis"])
    prefix = "empire:test:" + uuid4().hex
    mapping = prefix + ":mapping"
    try:
        raw = directory_entry("node001", "proxy31001.test")
        await client.hset(mapping, "node001", raw)
        await client.hexpire(mapping, 60, "node001")
        value = await client.eval(CANDIDATE, 1, mapping, "node001")
        assert value[:2] == ["node001", raw] and 0 < float(value[2]) <= 60
        newer = directory_entry("node001", "replacement.test")
        await client.hset(mapping, "node001", newer)
        assert (await client.eval(CANDIDATE, 1, mapping, "node001"))[1] == newer
        await client.hdel(mapping, "node001")
        assert await client.eval(CANDIDATE, 1, mapping, "node001") == []
    finally:
        await client.delete(mapping)
        await client.aclose()


async def test_real_redis_directory_expiry_rotation_and_hierarchical_permits():
    client = create_client(load_config()["redis"])
    prefix = "empire:test:" + uuid4().hex
    mapping = prefix + ":mapping"
    site, total, device = prefix + ":site", prefix + ":total", prefix + ":device"
    pool = ProxyPool(client, mapping_key=mapping)
    try:
        await client.hset(mapping, mapping={"node001": directory_entry("node001", "proxy31001.test"),
                                          "node002": directory_entry("node002", "proxy31002.test", "203.0.113.2")})
        await client.hexpire(mapping, 0, "node002")
        await pool.refresh()
        assert set(pool.entries) == {"node001"}
        version = pool.entries["node001"].version
        await client.hset(mapping, "node001", directory_entry("node001", "replacement.test"))
        await pool.refresh()
        assert pool.entries["node001"].version != version
        await client.hdel(mapping, "node001")
        await pool.refresh()
        assert not pool.entries  # Unexpired ZSET orphan is not assigned.
        assert await client.eval(ROUTE_PERMIT, 3, site, total, device, 100, 2000, 0) == 0
        assert await client.eval(ROUTE_PERMIT, 3, site, total, device, 100, 2000, 0) > 0
        assert 0 < await client.pttl(device) <= 86400000
        await client.eval(COOLDOWN_LUA, 1, site, 30000)
        assert await client.eval(ROUTE_PERMIT, 3, site, total, site, 100, 100, 1) > 29000
    finally:
        await pool.close()
        await client.delete(mapping, site, total, device)
        await client.aclose()


async def test_real_redis_rotates_devices_under_shared_site_rate():
    client = create_client(load_config()["redis"])
    prefix = "empire:test:" + uuid4().hex
    mapping = prefix + ":mapping"
    calls = []

    def response(request):
        calls.append(monotonic())
        return httpx.Response(200)

    pool = ProxyPool(client, mapping_key=mapping,
        client_factory=lambda url: httpx.AsyncClient(transport=httpx.MockTransport(response)))
    service = HttpService(client, prefix, {"sina": {"domains": ["sina.com.cn"],
        "proxy_interval_ms": 100, "total_interval_ms": 50,
        "scaling_mode": "auto", "max_concurrency": 64, "max_rps": 20}}, pool=pool)
    token = USE_PROXY.set(True)
    try:
        await client.hset(mapping, mapping={"node001": directory_entry("node001", "proxy31001.test"),
                                          "node002": directory_entry("node002", "proxy31002.test", "203.0.113.2")})
        for _ in range(4):
            downloaded = await service.request("GET", "https://finance.sina.com.cn/",
                                               allowed_domains=("sina.com.cn",))
            downloaded.close()
        assert all(b - a >= .045 for a, b in zip(calls, calls[1:]))
        assert all(e.requests == 2 for e in pool.entries.values())
    finally:
        USE_PROXY.reset(token)
        await service.close()
        await pool.close()
        keys = [key async for key in client.scan_iter(match=prefix + ":*")]
        if keys:
            await client.delete(*keys)  # Only this test's random namespace.
        await client.aclose()
