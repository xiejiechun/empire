"""Read-only RouterProxy discovery; connection credentials never leave this module."""
from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from time import monotonic

import httpx
from redis.exceptions import ResponseError

from empire.contracts.download_settings import MAX_PARALLEL_DOWNLOADS
from empire.contracts.plugin import PluginManifest
from empire.plugins.infra.proxy_endpoint import Endpoint, UnavailableCollector, parse_endpoint
from empire.plugins.infra.proxy_index import ExitIndex
from empire.plugins.infra.router_auth import CenterKeys, SignedTransport, password
from empire.plugins.infra.settings import SettingsStore

# Redis expires individual fields. Entries without a TTL are rechecked on allocation too.
_FIELD_LIFETIME = """
local function remaining(key, code)
    local ttl = redis.call('HPTTL', key, 'FIELDS', 1, code)[1]
    if ttl == -1 then return '300' end
    return tostring(math.max(0, ttl) / 1000)
end
"""

DIRECTORY = _FIELD_LIFETIME + """
if redis.call('HLEN', KEYS[1]) > 5000 then return redis.error_reply('Directory item limit exceeded') end
local mapping = redis.call('HGETALL', KEYS[1])
local result, bytes = {}, 0
for i = 1, #mapping, 2 do
    bytes = bytes + #mapping[i] + #mapping[i+1]
    if bytes > 8388608 then return redis.error_reply('Directory byte limit exceeded') end
    table.insert(result, mapping[i])
    table.insert(result, #mapping[i+1] <= 4096 and mapping[i+1] or '')
    table.insert(result, remaining(KEYS[1], mapping[i]))
end
return result
"""

CANDIDATE = _FIELD_LIFETIME + """
local raw = redis.call('HGET', KEYS[1], ARGV[1])
if not raw or #raw > 4096 then return {} end
return {ARGV[1], raw, remaining(KEYS[1], ARGV[1])}
"""


MAX_IDLE_ORIGINS_PER_DEVICE = 16


class ProxyPool:
    def __init__(self, redis, *, keys=None, client_factory=None, mapping_key="routerproxy:proxies:by-code"):
        self.redis = redis
        self.keys = keys
        self.mapping_key = mapping_key
        self.entries: dict[str, Endpoint] = {}
        self.retired: list[Endpoint] = []
        self.lock = asyncio.Lock()
        self.close_tasks: dict[int, asyncio.Task] = {}
        self.ssl_context = None
        self.factory = client_factory
        self.error = ""
        self.invalid = 0
        self.unavailable = {}
        self.waiting = 0
        self.closed = False
        self.changed = asyncio.Event()
        self.refreshed_at = 0.0
        self.directory_reads = 0
        self.candidate_checks = 0
        self.directory_limited = False
        self.directory_unreadable = False
        self.index = ExitIndex()
        self.waiters = {}
        self.wait_timers = {}

    def _wake(self, site=None, *, all_waiters=False, device_code=None):
        keys = list(self.waiters) if all_waiters else [(site, device_code)]
        for key in keys:
            waiting = self.waiters.get(key, {})
            while waiting:
                future, _ = waiting.popitem(last=False)
                if not future.done():
                    future.set_result(None)
                    if not all_waiters:
                        break

    def _timer_wake(self, key):
        self.wait_timers.pop(key, None)
        self._wake(*key[:1], device_code=key[1])

    async def _wait(self, site, delay, *, device_code=None):
        loop = asyncio.get_running_loop()
        key = (site, device_code)
        future = loop.create_future()
        waiting = self.waiters.setdefault(key, OrderedDict())
        waiting[future] = None
        # One deadline per interchangeable waiter group. Successful reservation
        # passes the wake to the next general waiter; an unavailable candidate
        # rearms this timer. Bound identities have their own wake channel.
        deadline = loop.time() + delay
        timer = self.wait_timers.get(key)
        if timer is None or timer.when() > deadline:
            if timer:
                timer.cancel()
            self.wait_timers[key] = loop.call_at(deadline, self._timer_wake, key)
        try:
            await future
        finally:
            waiting.pop(future, None)
            if not waiting:
                timer = self.wait_timers.pop(key, None)
                if timer:
                    timer.cancel()
            # Cancellation after a wake must not strand the released slot.
            if future.cancelled():
                self._wake(site, device_code=device_code)

    def _create_client(self, entry):
        if self.ssl_context is None:
            # One verified certifi trust store per pool, not one per device.
            self.ssl_context = httpx.create_ssl_context(verify=True, trust_env=False)
        transport = SignedTransport(entry, lambda: self._credentials(entry), self.ssl_context,
                                    MAX_PARALLEL_DOWNLOADS, MAX_IDLE_ORIGINS_PER_DEVICE)
        return httpx.AsyncClient(transport=transport, trust_env=False, timeout=httpx.Timeout(30, connect=10),
            follow_redirects=False, headers={"User-Agent": "EmpireResearch/0.1 personal-research"})

    def _credentials(self, entry):
        key = self.keys.keys.get(entry.center) if self.keys else None
        if key is None:
            raise httpx.ProxyError("请在采集出口配置该中心的共享密钥")
        return entry.code.encode(), password(key, entry.center, entry.code).encode()

    async def open_tunnel(self, entry, host, port, *, site):
        """Connect only while the shared router owns this site's proxy lease."""
        from empire.plugins.infra.proxy_tunnel import open_tunnel

        if site not in entry.active_sites or self.closed:
            raise RuntimeError("代理隧道必须持有当前网站许可")
        user, secret = self._credentials(entry)
        scheme, address = entry.url.split("://", 1)
        return await open_tunnel(f"{scheme}://{user.decode()}:{secret.decode()}@{address}", host, port)

    def _parse(self, code, raw, ttl):
        entry = parse_endpoint(code, raw, ttl)
        if self.keys is not None and entry.center not in self.keys.keys:
            raise UnavailableCollector(entry.center, "待配置中心密钥")
        return entry

    async def refresh(self, *, waiting=False):
        async with self.lock:
            if self.closed:
                return
            if waiting and monotonic() - self.refreshed_at < 5:
                return
            old = self.entries
            current = {}
            self.invalid = 0
            try:
                self.directory_reads += 1
                values = await self.redis.eval(DIRECTORY, 1, self.mapping_key)
                if self.closed:
                    return
                self.directory_unreadable = False
                unavailable = {}
                for i in range(0, len(values), 3):
                    try:
                        entry = self._parse(*values[i:i + 3])
                    except UnavailableCollector as exc:
                        unavailable[values[i]] = {"code": values[i], "center": exc.center, "reason": str(exc)}
                        continue
                    except (ValueError, TypeError, OverflowError):
                        self.invalid += 1
                        continue
                    previous = old.get(entry.code)
                    if previous and previous.version == entry.version:
                        previous.expires = entry.expires
                        entry = previous
                    current[entry.code] = entry
                self.unavailable = unavailable
                self.error = ""
                self.directory_limited = False
            except Exception as exc:
                if isinstance(exc, ResponseError) and str(exc) in (
                        'Directory item limit exceeded', 'Directory byte limit exceeded'):
                    # A rejected snapshot says nothing about removals. Known
                    # candidates still require the atomic HGET/lease recheck.
                    current = old
                    self.directory_limited = True
                    self.error = "代理目录超出 5000 项或 8 MiB 上限；等待完整目录恢复"
                else:
                    self.directory_limited = False
                    self.unavailable = {}
                    self.directory_unreadable = True
                    self.error = "无法读取代理目录，代理请求等待恢复"
                # Fail closed; Redis errors can contain command arguments with credentials.
            self.entries = current
            self.refreshed_at = monotonic()
            for entry in old.values():
                if current.get(entry.code) is not entry:
                    self.retired.append(entry)
            self.index.sync(self.entries, self.retired)
            self._wake(all_waiters=True)
        await self._reap(wait=False)

    async def _reap(self, *, wait=True):
        # A caller may be cancelled at any await. Ownership stays here until the
        # close task has actually completed, including while shutdown is draining.
        ready = []
        for entry in list(self.retired):
            if entry.busy or not any(old is entry for old in self.retired):
                continue
            if entry.client is None:
                self.retired[:] = [old for old in self.retired if old is not entry]
                continue
            identity = id(entry)
            task = self.close_tasks.get(identity)
            if task is None:
                task = asyncio.create_task(entry.client.aclose())
                self.close_tasks[identity] = task
            ready.append((entry, task))
        for entry, task in ready:
            if not wait and not task.done():
                continue
            identity = id(entry)
            try:
                if wait:
                    await asyncio.shield(task)
                else:
                    task.result()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Retain the endpoint for a later close attempt; no exception may
                # expose the proxy URL or terminate the discovery monitor.
                if self.close_tasks.get(identity) is task:
                    self.close_tasks.pop(identity)
                self.error = "代理连接回收暂未完成，将重试"
                continue
            if self.close_tasks.get(identity) is task:
                self.close_tasks.pop(identity)
            self.retired[:] = [old for old in self.retired if old is not entry]

    def _retire(self, entry):
        if self.entries.get(entry.code) is entry:
            self.entries.pop(entry.code)
        if not any(old is entry for old in self.retired):
            self.retired.append(entry)
        group = self.index.exits.get(entry.egress_identity, {})
        if group.get(entry.code) is entry:
            group.pop(entry.code)
        if entry.busy:
            self.index.retiring.add(entry.code)
        self.index.changed(entry.egress_identity)

    async def _validate_candidate(self, entry):
        self.candidate_checks += 1
        try:
            values = await self.redis.eval(CANDIDATE, 1, self.mapping_key, entry.code)
            current = self._parse(*values) if values else None
        except UnavailableCollector as exc:
            self.unavailable[entry.code] = {"code": entry.code, "center": exc.center, "reason": str(exc)}
            current = None
        except (ValueError, TypeError, OverflowError):
            current = None
            self.invalid += 1
        except Exception:
            self.directory_unreadable = True
            self.error = "无法核实代理目录，代理请求等待恢复"
            # Fail closed for all cached endpoints; fallback follows task policy.
            for candidate in list(self.entries.values()):
                self._retire(candidate)
            return False
        if self.closed or self.entries.get(entry.code) is not entry:
            return False
        if current is not None and current.version == entry.version:
            entry.expires = current.expires
            return True
        self._retire(entry)
        if current is not None:
            self.entries[current.code] = current
            self.index.exits.setdefault(current.egress_identity, {})[current.code] = current
            self.index.changed(current.egress_identity)
        return False

    def healthy_egress_count(self):
        return self.index.healthy_count()

    def healthy_count(self):
        return self.healthy_egress_count()

    def defer(self, entry, site, delay_ms):
        ready = monotonic() + delay_ms / 1000
        for candidate in self.index.exits.get(entry.egress_identity, {}).values():
            candidate.ready_at[site] = max(candidate.ready_at.get(site, 0), ready)
        self.index.site(site).update(entry.egress_identity, monotonic())
        self.index.site(site).compact(monotonic())

    async def acquire(self, *, fallback=False, site="", excluded=None, device_code=None):
        if device_code is not None and (not isinstance(device_code, str)
                or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', device_code)):
            raise ValueError('固定代理设备编号无效')
        excluded = excluded or set()
        self.waiting += 1
        try:
            while not self.closed:
                await self.refresh(waiting=True)
                if self.closed:
                    break
                now = monotonic()
                ready = self.index.site(site)
                entry = None
                if len(excluded) < 1000:
                    if device_code is None:
                        entry = ready.take(excluded, now)
                    else:
                        candidate = self.entries.get(device_code)
                        if (candidate and candidate.code not in excluded
                                and candidate.expires > now and candidate.cooldown <= now
                                and candidate.ready_at.get(site, 0) <= now
                                and not self.index.busy[site].get(candidate.egress_identity)
                                and candidate.code not in self.index.retiring):
                            entry = candidate
                if entry is not None:
                    entry.active_sites.add(site)
                    self.index.reserve(entry, site)
                    entry.last_used = now
                    if device_code is None:
                        self._wake(site)
                    try:
                        # Reserve synchronously before the Redis await: concurrent
                        # acquisition cannot select this exit IP again for this site.
                        if not await self._validate_candidate(entry):
                            await self.release(entry, site=site)
                            continue
                        if entry.client is None:
                            entry.client = self.factory(entry.url) if self.factory else self._create_client(entry)
                    except asyncio.CancelledError:
                        if site in entry.active_sites:
                            await self.release(entry, site=site)
                        raise
                    except Exception:
                        if site in entry.active_sites:
                            await self.release(entry, site=site)
                        self.failed(entry)
                        raise RuntimeError("代理客户端初始化失败，请检查代理协议支持") from None
                    return entry
                if device_code is not None:
                    candidate = self.entries.get(device_code)
                    eligible = bool(candidate and candidate.code not in excluded and
                        candidate.expires > now and candidate.cooldown <= now)
                elif excluded:
                    # Only failover consults the request's exclusion set. The
                    # normal allocation/health path never scans the directory.
                    eligible = len(excluded) < 1000 and any(e.code not in excluded and
                        e.expires > now and e.cooldown <= now for e in self.entries.values())
                else:
                    eligible = self.index.healthy_count() > 0
                if not eligible:
                    if device_code is not None:
                        self._wake(site, device_code=device_code)
                        raise httpx.ProxyError('绑定的代理设备当前不可用，不更换设备或退回直连')
                    if self.directory_unreadable or self.directory_limited:
                        self._wake(site)
                        raise httpx.ProxyError(self.error)
                    if self.invalid and not self.entries:
                        raise httpx.ProxyError("代理目录格式无效，无法确定可用出口")
                    if fallback:
                        self._wake(site)
                        return None
                    if excluded:
                        self._wake(site)
                        raise httpx.ProxyError("本次请求的可用代理设备已全部失败，当前任务禁止本机直连")
                deadline = ready.deadline()
                if device_code is not None:
                    candidate = self.entries.get(device_code)
                    deadline = (max(candidate.cooldown, candidate.ready_at.get(site, 0))
                                if candidate and not self.index.busy[site].get(candidate.egress_identity)
                                else float('inf'))
                await self._wait(site, max(.001, min(self.refreshed_at + 5, deadline) - now),
                                 device_code=device_code)
            raise RuntimeError("代理池已停止")
        finally:
            self.waiting -= 1

    def failed(self, entry):
        alternate = entry.alternate
        if alternate and self.entries.get(entry.code) is entry:
            self._retire(entry)
            alternate.expires = entry.expires
            alternate.ready_at.update(entry.ready_at)
            self.entries[entry.code] = alternate
            self.index.exits.setdefault(entry.egress_identity, {})[entry.code] = alternate
            self.index.changed(entry.egress_identity)
            return True
        entry.failures += 1
        entry.cooldown = monotonic() + min(120, 10 * 2 ** min(entry.failures - 1, 4))
        self.index.changed(entry.egress_identity)
        return False

    async def release(self, entry, *, site=""):
        if site not in entry.active_sites:
            raise RuntimeError("代理请求许可已释放")
        entry.active_sites.remove(site)
        self.index.release(entry, site)
        current = self.entries.get(entry.code)
        if current is not None and current.egress_identity != entry.egress_identity:
            self.index.changed(current.egress_identity)
        self._wake(site)
        for candidate in self.index.exits.get(entry.egress_identity, {}).values():
            self._wake(site, device_code=candidate.code)
        await self._reap(wait=False)

    async def snapshot(self):
        now = monotonic()
        return {"error": self.error, "waiting": self.waiting, "invalid": self.invalid,
                "unavailable": list(self.unavailable.values()),
                "directory_reads": self.directory_reads, "candidate_checks": self.candidate_checks,
                "online": sum(e.expires > now for e in self.entries.values()),
                "online_egresses": len({e.egress_identity for e in self.entries.values()
                                         if e.expires > now}),
                "devices": [{"code": e.code, "center": e.center, "proxy_address": e.proxy_address,
                    "protocol": e.protocol, "exit_ip": e.exit_ip,
                    "remaining_seconds": max(0, int(e.expires - now)),
                    "cooldown_seconds": max(0, int(e.cooldown - now)),
                    "busy": e.busy, "requests": e.requests, "failures": e.failures}
                    for e in self.entries.values()]}

    async def close(self):
        self.closed = True
        self.changed.set()
        self._wake(all_waiters=True)
        for entry in list(self.entries.values()):
            self._retire(entry)
        await self._reap()
        if self.retired:
            raise RuntimeError("代理池仍有未回收的请求或连接")


class ProxyPoolPlugin:
    manifest = PluginManifest("infra.proxy_pool", "动态代理池", requires=("redis.store", "mysql.store"),
        provides=("proxy.pool",), description="只读读取 RouterProxy 在线目录，自动处理上下线与故障隔离")

    def __init__(self):
        self.pool = None
        self.monitor = None

    async def start(self, context):
        redis = context.get("redis.store")
        keys = CenterKeys(SettingsStore(context.get("mysql.store"), redis.prefix))
        await keys.load()
        self.pool = ProxyPool(redis.client, keys=keys)
        await self.pool.refresh()

        async def monitor():
            while True:
                await asyncio.sleep(5)
                await self.pool.refresh()

        self.monitor = context.spawn(monitor(), name="proxy-discovery", critical=True)
        return {"proxy.pool": self.pool}

    async def stop(self):
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
        if self.pool:
            await self.pool.close()
        self.pool = None

    def health(self):
        return {"online": sum(e.expires > monotonic() for e in self.pool.entries.values()),
                "waiting": self.pool.waiting, "error": self.pool.error} if self.pool else {}
