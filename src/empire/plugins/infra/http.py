from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import replace
from time import monotonic, time
from urllib.parse import urljoin

import httpx

from empire.contracts.collector import COLLECTION_PROJECT
from empire.contracts.download import CHUNK_BYTES, BufferedPolicy, FilePolicy
from empire.contracts.download_settings import (
    DEFAULTS,
    MAX_PARALLEL_DOWNLOADS,
    PROFILE_FIELDS,
    local_download_options,
)
from empire.contracts.plugin import PluginContext, PluginManifest
from empire.contracts.request_cost import add_cost
from empire.contracts.request_retry import MAX_REQUEST_RETRIES, request_timeout, retry_delay
from empire.core.config import user_data_dir
from empire.core.redaction import exception_text
from empire.plugins.infra.capacity import capacity
from empire.plugins.infra.download_admission import DownloadAdmission
from empire.plugins.infra.download_storage import DownloadStorage
from empire.plugins.infra.http_safety import (
    MAX_COOLDOWN_MS,
    parse_retry_after,
    redirect_options,
)
from empire.plugins.infra.rate_rules import RateRules
from empire.plugins.infra.request_activity import RequestRate
from empire.plugins.infra.resources import ByteBudget
from empire.plugins.infra.response_reader import (
    DownloadIncompleteError,
    DownloadReadError,
    read_response,
)
from empire.plugins.infra.routing import USE_PROXY, ProxyRouteError, routed_request, site_policy
from empire.plugins.infra.sensitive_request import SensitiveRequestError, failure_fields
from empire.plugins.infra.settings import SettingsStore

COOLDOWN_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local old = tonumber(redis.call('HGET', KEYS[1], 'cooldown') or '0')
local until_at = math.min(9007199254740991, math.max(old, now + tonumber(ARGV[1])))
redis.call('HSET', KEYS[1], 'cooldown', string.format('%.0f', until_at))
return until_at
"""


class HttpService:
    def __init__(self, redis, prefix: str, groups: dict, *, transport=None, records=None, settings=None, pool=None, resources=None, buffer_budget=None) -> None:
        self.redis = redis
        self.prefix = prefix
        self.records = records
        self.setting_store = settings
        self.pool = pool
        resources = {**DEFAULTS, **(resources or {})}
        self.resource_values = dict(resources)
        global_limit = resources["max_parallel_downloads"]
        if type(global_limit) is not int or not 1 <= global_limit <= MAX_PARALLEL_DOWNLOADS:
            raise ValueError(f"全局最多同时下载须为 1～{MAX_PARALLEL_DOWNLOADS} 的整数")
        self.buffer_budget = buffer_budget if buffer_budget is not None else ByteBudget(resources["buffer_budget_bytes"])
        self.storage = DownloadStorage(resources.get("download_directory", user_data_dir() / "downloads"),
            quota_bytes=resources["download_quota_bytes"],
            min_free_bytes=resources["disk_free_margin_bytes"], concurrency=resources["file_concurrency"])
        self.responses = set()
        self.global_limit = global_limit
        self.global_active = 0
        self.global_peak = 0
        self.admission = DownloadAdmission(global_limit)
        self.admission_changed = asyncio.Event()
        self.active = {}
        self.direct_active = {}
        self.recent_requests = defaultdict(RequestRate)
        self.rules = RateRules(groups)
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(30, connect=10), follow_redirects=False, transport=transport, trust_env=False,
            headers={"User-Agent": "EmpireResearch/0.1 personal-research"},
        )
        self.stats: dict[str, dict] = {}
        self.inflight: set[asyncio.Task] = set()
        self.closed = False
        from empire.plugins.infra.native_connections import NativeConnections
        self.native_connections = NativeConnections(self)

    async def _record_failure(self, project_id, method, url, error, response=None, attempt=1, *, sensitive=False):
        if self.records is None or getattr(error, "diagnostic_recorded", False):
            return
        if sensitive:
            await self.records.add_error(project_id, stage='http',
                **failure_fields(method, url, error, response, attempt))
            error.diagnostic_recorded = True
            return
        incomplete = isinstance(error, DownloadReadError)
        extra = {"raw_body_complete": False, "observed_bytes": error.observed_bytes} if incomplete else {}
        await self.records.add_error(
            project_id, stage="http", error=exception_text(error),
            raw_body=error.sample if incomplete else response.content if response is not None else None,
            request_url=str(response.url) if response is not None else str(url),
            status_code=error.status_code if incomplete else response.status_code if response is not None else None,
            metadata={"method": method.upper(), "attempt": attempt}, **extra,
        )
        error.diagnostic_recorded = True

    async def _one(self, method: str, url: str, allowed: tuple[str, ...], **kwargs):
        return await routed_request(self, method, url, allowed, **kwargs)

    async def request_stream(self, target, protocol, **kwargs):
        from empire.plugins.infra.stream_exchange import request

        return await request(self, target, protocol, **kwargs)

    async def transfer(self, client, method, url, *, key, stats, policy, **kwargs):
        async def headers(response):
            if response.status_code == 429:
                await self.cooldown(key, response, stats)
        return await read_response(client, method, url, policy=policy,
                                   storage=self.storage, on_headers=headers, **kwargs)

    def response_policy(self, profile="generic"):
        if profile not in PROFILE_FIELDS:
            raise ValueError('未知响应类别')
        size = max(1, (self.buffer_budget.limit - 4 * CHUNK_BYTES) // 3)
        return BufferedPolicy(max_body_bytes=size, max_wire_bytes=self.buffer_budget.limit)

    def file_policy(self, *, filename, signature=b"", expected_sha256=None):
        size = self.resource_values["file_response_bytes"]
        return FilePolicy(max_body_bytes=size, max_wire_bytes=size, filename=filename,
                          signature=signature, expected_sha256=expected_sha256)

    @asynccontextmanager
    async def admit_request(self, url, allowed_domains, project_id=None):
        group = self.rules.resolve(url, allowed_domains)
        task = asyncio.current_task()
        self.inflight.add(task)
        acquired = False
        stats = self.stats.setdefault(group.name, dict(requests=0, waiting=0, last_status=None))
        waits = stats.setdefault('waiting_reasons', {})
        waiting = self.admission.active >= self.admission.limit
        if waiting:
            stats['waiting'] += 1
            waits['global'] = waits.get('global', 0) + 1
        try:
            try:
                await self.admission.acquire(group.name, project_id or COLLECTION_PROJECT.get() or '__anonymous__')
            finally:
                if waiting:
                    stats['waiting'] -= 1
                    waits['global'] -= 1
            acquired = True
            yield
        finally:
            if acquired:
                self.admission.release()
            self.inflight.discard(task)

    async def request(self, method, url, *, policy=None, reservation=None, **kwargs):
        retries = kwargs.get('max_retries', 2)
        if type(retries) is not int or not 0 <= retries <= MAX_REQUEST_RETRIES:
            raise ValueError('Invalid retry limit')
        timeout = kwargs.get('total_timeout')
        async with asyncio.timeout(request_timeout(retries) if timeout is None else timeout):
            async with self.admit_request(url, kwargs['allowed_domains'], kwargs.get('project_id')):
                return await self._buffered_request(method, url, policy=policy, reservation=reservation, **kwargs)

    async def _buffered_request(self, method, url, *, policy=None, reservation=None, **kwargs):
        """Close the returned response after consumption; files stream to a quota'd sink."""
        lease, file_slot = None, False
        try:
            if self.closed:
                raise RuntimeError("HTTP plugin has stopped")
            policy = policy if policy is not None else self.response_policy()
            if isinstance(policy, FilePolicy):
                ceiling = self.resource_values["file_response_bytes"]
                policy = replace(policy, max_body_bytes=min(policy.max_body_bytes, ceiling),
                                 max_wire_bytes=min(policy.max_wire_bytes, ceiling))
                await self.storage.slots.acquire()
                file_slot = True
            if reservation is not None:
                if (reservation.budget is not self.buffer_budget or reservation.released
                        or (reservation.size < policy.reservation_bytes if isinstance(policy, BufferedPolicy)
                            else reservation.size != policy.reservation_bytes)):
                    raise ValueError("响应缓冲预留与请求策略不一致")
                lease = reservation
            else:
                lease = await self.buffer_budget.reserve(policy.reservation_bytes)
            response = await self._request(method, url, policy=policy,
                                           buffer_lease=lease if isinstance(policy, BufferedPolicy) else None, **kwargs)
            if response.artifact is None:
                response.reservation, lease = lease, None
                self.responses.add(response)
                response.on_close = self.responses.discard
            return response
        finally:
            if lease and reservation is None:
                lease.release()
            if file_slot:
                self.storage.slots.release()

    async def _request(
        self, method: str, url: str, *, allowed_domains: tuple[str, ...],
        max_retries: int = 2, max_redirects: int = 5, total_timeout: float | None = None,
        project_id: str | None = None, attempt_options=None, allow_not_found: bool = False,
        retry_not_found: bool = False, retry_empty_body: bool = False, sensitive: bool = False,
        retry_response=None,
        **kwargs,
    ) -> httpx.Response:
        if self.closed:
            raise RuntimeError("HTTP plugin has stopped")
        if type(max_retries) is not int or not 0 <= max_retries <= MAX_REQUEST_RETRIES:
            raise ValueError(f"单次请求重试次数须为 0～{MAX_REQUEST_RETRIES}")
        if total_timeout is None:
            total_timeout = request_timeout(max_retries)
        if type(allow_not_found) is not bool:
            raise ValueError('allow_not_found must be boolean')
        if retry_response is not None and not callable(retry_response):
            raise ValueError('retry_response must be a source response predicate')
        if type(retry_empty_body) is not bool or (retry_empty_body and method.upper() == 'HEAD'):
            raise ValueError('retry_empty_body requires a boolean and a body-bearing request')
        if type(retry_not_found) is not bool or (retry_not_found and allow_not_found):
            raise ValueError('retry_not_found must be boolean and cannot allow missing responses')
        if type(sensitive) is not bool or (sensitive and max_redirects != 0):
            raise ValueError('Sensitive requests require an explicit no-redirect contract')
        if method.upper() not in ("GET", "HEAD", "POST"):
            raise ValueError("Unsupported collection request method")
        if self.records is not None and not project_id:
            raise ValueError("采集 HTTP 请求必须声明 project_id，用于按项目保存错误记录")
        retries = redirects = 0
        excluded_proxies: set[str] = set()
        if attempt_options is not None and (not callable(attempt_options) or max_redirects != 0):
            raise ValueError('动态请求字段必须使用无重定向的显式请求契约')
        response = None
        try:
            async with asyncio.timeout(total_timeout):
                while True:
                    response = None
                    try:
                        options = dict(kwargs)
                        if attempt_options is not None:
                            generated = attempt_options()
                            if not isinstance(generated, dict) or set(generated) - {'data', 'headers'}:
                                raise ValueError('动态请求字段只允许正文 data 与请求头 headers')
                            options.update(generated)
                        response = await self._one(method, url, allowed_domains,
                                                   excluded_proxies=excluded_proxies, **options)
                    except ProxyRouteError as exc:
                        await self._record_failure(project_id, method, url, exc, attempt=retries + 1, sensitive=sensitive)
                        if kwargs.get('before_send') is not None:
                            raise
                        excluded_proxies.add(exc.code)
                        add_cost('retries')
                        # Device switching is bounded by unique device IDs and the
                        # same total timeout; source/direct retries keep their budget.
                        continue
                    except (httpx.TransportError, DownloadIncompleteError) as exc:
                        await self._record_failure(project_id, method, url, exc, attempt=retries + 1, sensitive=sensitive)
                        if retries >= max_retries:
                            raise
                        retries += 1
                        add_cost('retries')
                        await asyncio.sleep(retry_delay(retries))
                        continue
                    if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
                        if redirects >= max_redirects:
                            raise httpx.TooManyRedirects("Collection redirect limit reached")
                        target = urljoin(str(response.url), response.headers["location"])
                        self.rules.resolve(target, allowed_domains)
                        redirect_options(response.url, target, kwargs)
                        kwargs.pop("params", None)
                        if response.status_code == 303 or (
                            response.status_code in (301, 302) and method.upper() == "POST"
                        ):
                            method = "GET"
                            for field in ("json", "data", "content"):
                                kwargs.pop(field, None)
                        url = target
                        redirects += 1
                        response.close()
                        continue
                    try:
                        if response.status_code != 404 or not allow_not_found:
                            response.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        await self._record_failure(project_id, method, url, exc, response, retries + 1, sensitive=sensitive)
                        retryable = response.status_code in (429, 502, 503, 504) or (
                            response.status_code == 404 and retry_not_found
                        )
                        if retryable and retries < max_retries:
                            retries += 1
                            add_cost('retries')
                            response.close()
                            await asyncio.sleep(retry_delay(retries))
                            continue
                        raise
                    if retry_empty_body and response.status_code == 200 and not response.content:
                        exc = DownloadIncompleteError('来源返回 HTTP 200 空正文，必要响应未取得')
                        await self._record_failure(project_id, method, url, exc, response, retries + 1, sensitive=sensitive)
                        if retries >= max_retries:
                            raise exc
                        retries += 1
                        add_cost('retries')
                        response.close()
                        await asyncio.sleep(retry_delay(retries))
                        continue
                    # Source-declared transient business failures use the same
                    # transport budget, timeout, routing and backoff. Exhaustion
                    # returns the last response for the source's strict parser.
                    if (retry_response is not None and response.status_code == 200
                            and retry_response(response) and retries < max_retries):
                        exc = ValueError('来源声明的暂时业务失败，按共享请求预算重试')
                        await self._record_failure(project_id, method, url, exc, response,
                                                   retries + 1, sensitive=sensitive)
                        retries += 1
                        add_cost('retries')
                        response.close()
                        await asyncio.sleep(retry_delay(retries))
                        continue
                    return response
        except BaseException as exc:
            try:
                if isinstance(exc, Exception):
                    await self._record_failure(project_id, method, url, exc, response, retries + 1, sensitive=sensitive)
            finally:
                if response is not None:
                    response.close()
            if sensitive and isinstance(exc, Exception):
                raise SensitiveRequestError(exc) from None
            raise

    async def cooldown(self, key, response, stats):
        delay = parse_retry_after(response.headers.get("Retry-After"))
        deadline = await self.redis.eval(COOLDOWN_LUA, 1, key, delay.milliseconds)
        stats["cooldown_seconds"] = delay.milliseconds / 1000
        stats["cooldown_saturated"] = delay.saturated or deadline >= MAX_COOLDOWN_MS
        stats["cooldown_note"] = (
            "Retry-After 超出可表示范围，网站保持长期冷却，需核查来源响应"
            if stats["cooldown_saturated"] else
            "Retry-After 无效，按默认 30 秒冷却" if delay.invalid else ""
        )

    def activity_snapshot(self, name):
        stats = self.stats.get(name, {})
        return {**stats, "waiting_reasons": dict(stats.get("waiting_reasons", {}))}

    async def settings(self):
        return [{"name": g.name, "domains": list(g.domains),
                 "min_interval_ms": g.min_interval_ms, "max_concurrency": g.max_concurrency,
                 "proxy_interval_ms": g.proxy_interval_ms, "total_interval_ms": g.total_interval_ms,
                 "scaling_mode": g.scaling_mode, "max_rps": g.max_rps,
                 "active_requests": self.active.get(g.name, 0),
                 "recent_rps": self.recent_requests[g.name].rate(),
                 "global_active_requests": self.global_active,
                 "buffer_limit_bytes": self.buffer_budget.limit,
                 "buffer_reserved_bytes": self.buffer_budget.used,
                 "buffer_available_bytes": self.buffer_budget.limit - self.buffer_budget.used,
                 "response_reservation_bytes": {name: self.response_policy(name).reservation_bytes
                                                for name in PROFILE_FIELDS},
                 **self.admission.snapshot(),
                 **capacity(g, self.pool.healthy_count() if self.pool else 0, self.global_limit),
                 **self.activity_snapshot(g.name)} for g in self.rules.groups]

    async def parallelism(self, url, allowed_domains):
        """Collectors opt in only when their pages can be independently fetched."""
        if not USE_PROXY.get() or self.pool is None:
            return 1
        await self.pool.refresh(waiting=True)
        group = self.rules.resolve(url, allowed_domains)
        healthy = self.pool.healthy_count()
        return max(1, min(healthy, self.admission.limit,
                         capacity(group, healthy, self.global_limit)["effective_concurrency"]))

    async def configure_site(self, name, values):
        group = next((g for g in self.rules.groups if g.name == name), None)
        if group is None:
            raise ValueError("未知网站组")
        existing = {key: getattr(group, key) for key in site_policy({})}
        policy = site_policy(values, existing)
        if self.setting_store is None:
            raise RuntimeError("MySQL 配置存储未就绪")
        await self.setting_store.save("site", name, policy)
        self.rules.groups = [replace(g, **policy) if g.name == name else g for g in self.rules.groups]
        self.admission_changed.set()
        return "网站间隔已保存到 MySQL，对下一次申请的请求生效；已有冷却时间继续保留"

    async def close(self) -> None:
        self.closed = True
        self.admission.close()
        tasks = [t for t in self.inflight if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for response in list(self.responses):
            response.close()
        await self.native_connections.close()
        await self.client.aclose()


class HttpPlugin:
    manifest = PluginManifest(
        "infra.http", "共享 HTTP / 站点频控",
        requires=("redis.store", "mysql.store", "collection.records", "proxy.pool", "download.settings"),
        provides=("http.fetch",), description="跨采集插件共享域名组频率、重试和冷却",
    )

    def __init__(self, groups: dict, resources=None) -> None:
        self.groups = groups
        self.local_options = local_download_options(resources or {})
        self.download_settings = None
        self.service: HttpService | None = None
        self.monitor = None

    async def start(self, context: PluginContext) -> dict:
        store = context.get("redis.store")
        settings = SettingsStore(context.get("mysql.store"), store.prefix)
        values = await settings.load("site")
        groups = {name: dict(value) for name, value in self.groups.items()}
        for name, value in values.items():
            if name in groups:
                groups[name].update(site_policy(value, {
                    k: v for k, v in groups[name].items() if k in site_policy({})}))
        self.download_settings = context.get("download.settings")
        budget = self.download_settings.shared_budget()
        resources = dict(self.download_settings.active)
        self.service = HttpService(store.client, store.prefix, groups,
            records=context.get("collection.records"), settings=settings, pool=context.get("proxy.pool"),
            resources={**resources, **self.local_options}, buffer_budget=budget)
        self.download_settings.activate(resources)
        async def monitor():
            previous_ack = 0
            previous_time = monotonic()
            while True:
                expected = monotonic() + 1
                await asyncio.sleep(1)
                wake_lag_ms = max(0, monotonic() - expected) * 1000
                archive = context.optional('archive.worker')
                redis_headroom = False
                stats = None
                if archive is not None:
                    try:
                        stats = await archive.download_pressure()
                        ingest = context.optional('ingest.publish')
                        if ingest and stats.get('ready_pending'):
                            redis_headroom = await ingest.has_buffer_headroom()
                    except Exception:
                        stats = None  # Missing observations must reduce admission, including on Redis errors.
                current_time = monotonic()
                elapsed = max(.001, current_time - previous_time)
                ack = sum(row['acknowledged'] for row in archive.metrics.projects.values()) if archive else 0
                rate = max(0, ack - previous_ack) / elapsed
                previous_ack, previous_time = ack, current_time
                if stats is None:
                    self.service.admission.sample(monitored=False, elapsed_seconds=elapsed)
                    continue
                oldest = stats.get('ready_oldest_ms')
                now = time()
                age = max(0, now - oldest / 1000) if oldest is not None else 0
                unread = stats.get('unscanned_oldest_ms')
                self.service.admission.sample(pending=stats.get('ready_pending', 0),
                    oldest_seconds=age, oldest_timestamp_ms=oldest, redis_headroom=redis_headroom,
                    buffer_ratio=self.service.buffer_budget.used / self.service.buffer_budget.limit,
                    lag_ms=wake_lag_ms,
                    archived_per_second=rate,
                    elapsed_seconds=elapsed,
                    scan_stalled=(unread is not None and now - unread / 1000 >= 3
                                  and stats['queue_sample_age_seconds'] > 3 and not rate),
                    archive_failed=(stats.get('blocked') or stats.get('scan_failed') or
                                    stats.get('status') == 'degraded' and not stats.get('blocked_projects')))

        self.monitor = context.spawn(monitor(), name='download-feedback', critical=True)
        return {"http.fetch": self.service}

    async def stop(self) -> None:
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
            self.monitor = None
        if self.service:
            await self.service.close()
            self.service = None
        if self.download_settings:
            self.download_settings.deactivate()
            self.download_settings = None

    def health(self) -> dict:
        return {"groups": {name: self.service.activity_snapshot(name) for name in self.service.stats}
                          if self.service else {},
                "global_active_requests": self.service.global_active if self.service else 0,
                "global_concurrency_limit": self.service.global_limit if self.service else 0,
                **(self.service.admission.snapshot() if self.service else {}),
                "buffer": self.service.buffer_budget.health() if self.service else {}}
