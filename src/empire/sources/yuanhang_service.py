"""Runtime discovery and durable guest provisioning over the shared proxy pool."""
import asyncio
from collections import Counter
from time import monotonic

from empire.contracts.plugin import PluginManifest
from empire.core.protected_values import WindowsProtection
from empire.plugins.collection.identity_runs import IdentityRuns
from empire.plugins.infra.routing import LOCAL_ROUTE, PROXY_FALLBACK, USE_PROXY
from empire.plugins.infra.settings import SettingsStore
from empire.sources.yuanhang_client import ApplicationDeferred, login_profile, provision_guest
from empire.sources.yuanhang_profiles import ProfileRegistry, node_code
from empire.sources.yuanhang_sessions import NodeSessions

PROJECT = 'ths-yuanhang-identity'
BLOCKED = {'requested', 'rejected', 'unknown'}


class IdentityService:
    def __init__(self, registry, pool, http, records=None):
        self.registry, self.pool, self.http = registry, pool, http
        self.profiles = {}
        self.error = ''
        self.current = None
        self.next_reload = 0
        self.closed = False
        self.lock = asyncio.Lock()
        self.local_lock = asyncio.Lock()
        self.reload_lock = asyncio.Lock()
        self.reload_failed = False
        self.inflight = set()
        self.runs = IdentityRuns(records, PROJECT)
        self.sessions = NodeSessions()
        self.selected_exits = set()
        self.last_node_by_exit = {}

    def online_codes(self):
        # Consume the existing discovery cache; never scan RouterProxy again.
        now = monotonic()
        return {e.code for e in self.pool.entries.values()
                if e.expires > now and e.cooldown <= now}

    def next_collection_node(self, candidates):
        """Give each eligible exit one turn, then rotate its bound identities."""
        now = monotonic()
        groups = {}
        busy, deferred = set(), set()
        for code in candidates:
            entry = self.pool.entries[code]
            exit_id = entry.egress_identity
            groups.setdefault(exit_id, []).append(code)
            if 'ths' in entry.active_sites:
                busy.add(exit_id)
            if entry.ready_at.get('ths', 0) > now:
                deferred.add(exit_id)

        # Several tasks can choose an identity before the first reaches the pool.
        # Give that exit only one turn even when its permit still looks ready.
        idle = groups.keys() - busy or set(groups)
        self.selected_exits.intersection_update(groups)
        choices = idle - self.selected_exits
        if not choices:
            self.selected_exits.clear()
            choices = idle
        selected = min(choices - deferred or choices)
        self.selected_exits.add(selected)
        if len(self.last_node_by_exit) > len(groups):
            self.last_node_by_exit = {key: value for key, value in self.last_node_by_exit.items()
                                      if key in groups}
        previous = self.last_node_by_exit.get(selected, "")
        node = min(groups[selected], key=lambda code: (code <= previous, code))
        self.last_node_by_exit[selected] = node
        return node

    async def reload(self, *, if_expired=False):
        async with self.reload_lock:
            if self.closed:
                raise RuntimeError('远航身份服务已停止')
            if if_expired and monotonic() < self.next_reload:
                return
            try:
                profiles = await self.registry.load()
            except BaseException:
                self.reload_failed = True
                self.next_reload = monotonic() + 5
                raise
            if self.closed:
                raise RuntimeError('远航身份服务已停止')
            self.profiles = profiles
            self.sessions.prune(profiles)
            self.reload_failed = False
            self.next_reload = monotonic() + 60

    async def get_profiles(self):
        """One bounded snapshot shared by collection, login and management."""
        if self.closed:
            raise RuntimeError('远航身份服务已停止')
        if monotonic() >= self.next_reload:
            await self.reload(if_expired=True)
        if self.reload_failed:
            raise RuntimeError('远航身份配置核验失败，等待刷新后重试')
        return dict(self.profiles)

    async def reconcile(self):
        """One serialized pass; persisted intent arbitrates other processes too."""
        task = asyncio.current_task()
        self.inflight.add(task)
        tokens = USE_PROXY.set(True), PROXY_FALLBACK.set(False)
        try:
            async with self.lock:
                if self.closed:
                    return
                if monotonic() >= self.next_reload:
                    await self.reload(if_expired=True)
                if self.reload_failed:
                    return
                missing = self.online_codes() - self.profiles.keys()
                if missing:
                    self.profiles = await self.registry.ensure(missing)
                self.error = ''
                for code in sorted(self.online_codes()):
                    if self.closed:
                        return
                    profile = self.profiles[code]
                    if profile.registration != 'unrequested' or code not in self.online_codes():
                        continue
                    self.current = code
                    try:
                        async with self.runs.operation(code, 'application'):
                            self.profiles[code] = await provision_guest(
                                self.http, self.registry, code, project_id=PROJECT)
                        await self.reload()
                    except ApplicationDeferred:
                        continue
                    except Exception:
                        # Never retain exception text containing credentials. Reload
                        # durable intent before allowing any other application.
                        self.next_reload = 0
                        await self.reload()
                        if self.profiles[code].registration == 'unrequested':
                            self.error = '申请前置步骤未完成，已暂停本轮自动申请；请检查配置及运行记录'
                            return
                    finally:
                        self.current = None
        except Exception:
            self.reload_failed = True
            self.next_reload = monotonic() + 5
            self.error = '身份配置暂不可用，保留档案并暂停申请，等待恢复'
        finally:
            USE_PROXY.reset(tokens[0])
            PROXY_FALLBACK.reset(tokens[1])
            self.inflight.discard(task)

    async def recover(self, code, profile_id):
        task = asyncio.current_task()
        self.inflight.add(task)
        tokens = USE_PROXY.set(True), PROXY_FALLBACK.set(False)
        try:
            async with self.lock:
                if self.closed or code == LOCAL_ROUTE or code not in self.online_codes():
                    raise ValueError('恢复需要服务运行且原节点在线、未冷却')
                try:
                    async with self.runs.operation(code, 'application'):
                        await provision_guest(self.http, self.registry, code, project_id=PROJECT,
                                              recovery_profile=profile_id)
                finally:
                    self.next_reload = 0
                try:
                    await self.login(code, project_id=PROJECT)
                except Exception as exc:
                    raise RuntimeError('账号已保存，登录验证未通过，请查看登录记录') from exc
                return {'message': '原节点申请成功，已验证登录'}
        finally:
            USE_PROXY.reset(tokens[0])
            PROXY_FALLBACK.reset(tokens[1])
            self.inflight.discard(task)

    async def watch(self):
        while True:
            await self.reconcile()
            await asyncio.sleep(5)

    async def ensure_local_profile(self, project_id):
        async with self.local_lock:
            profiles = await self.get_profiles()
            profile = profiles.get(LOCAL_ROUTE)
            if profile is None:
                profiles = await self.registry.ensure([LOCAL_ROUTE])
                profile = profiles[LOCAL_ROUTE]
            if not profile.provisioned:
                async with self.runs.operation(LOCAL_ROUTE, 'application'):
                    try:
                        await provision_guest(self.http, self.registry, LOCAL_ROUTE, project_id=project_id)
                    finally:
                        self.next_reload = 0
                await self.reload()

    async def login(self, code, *, project_id, rejected=None):
        """Share node sessions across collectors and rounds, renewing on rejection.

        No speculative session expiry, background login or retry/registration on
        authentication failure. Every auth and later native request is node-bound.
        """
        node_code(code)
        if code == LOCAL_ROUTE:
            if USE_PROXY.get() and not PROXY_FALLBACK.get():
                raise ValueError("仅代理任务不能申请本机身份")
            await self.ensure_local_profile(project_id)
        if self.closed:
            raise RuntimeError('远航身份服务已停止')
        task = asyncio.current_task()
        self.inflight.add(task)
        tokens = USE_PROXY.set(code != LOCAL_ROUTE), PROXY_FALLBACK.set(False)
        try:
            profiles = await self.get_profiles()
            profile = profiles.get(code)
            if profile is None or not profile.provisioned:
                raise ValueError('该节点身份尚未就绪，请查看远航节点身份服务状态')
            async def authenticate():
                async with self.runs.operation(code, 'login'):
                    return await login_profile(self.http, profile, project_id=project_id)
            return await self.sessions.get(code, profile, authenticate, rejected=rejected)
        finally:
            USE_PROXY.reset(tokens[0])
            PROXY_FALLBACK.reset(tokens[1])
            self.inflight.discard(task)

    async def close(self):
        self.closed = True
        tasks = [t for t in self.inflight if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.profiles.clear()
        self.sessions.entries.clear()

    def health(self):
        blocked = {code: p.registration for code, p in self.profiles.items()
                   if p.registration in BLOCKED}
        paused = bool(self.reload_failed or self.error)
        return {'status': 'error' if paused else 'degraded' if blocked else 'ok',
                'profiles': len(self.profiles), 'online': len(self.online_codes()),
                'states': dict(Counter(p.registration for p in self.profiles.values())),
                'applying': self.current, 'blocked_nodes': blocked,
                'automatic_application_paused': paused, 'error': self.error,
                'record_error': self.runs.error, 'active_runs': list(self.runs.active.values())}


class YuanhangIdentityPlugin:
    manifest = PluginManifest('source.yuanhang_identity', '远航节点身份',
        requires=('mysql.store', 'redis.store', 'proxy.pool', 'http.fetch', 'collection.records'),
        provides=('yuanhang.identity',),
        description='自动发现代理节点、持久建档、首次申请及固定账号复用；异常不重新注册')

    def __init__(self):
        self.service = self.monitor = None

    async def start(self, context):
        registry = ProfileRegistry(SettingsStore(context.get('mysql.store'),
            context.get('redis.store').prefix), WindowsProtection())
        self.service = IdentityService(registry, context.get('proxy.pool'), context.get('http.fetch'),
                                       context.get('collection.records'))
        try:
            await self.service.reload()
        except Exception:
            raise RuntimeError('远航身份配置读取失败；保留原配置，未开始申请') from None
        self.monitor = context.spawn(self.service.watch(), name='node-identities', critical=True)
        return {'yuanhang.identity': self.service}

    async def stop(self):
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
            self.monitor = None
        if self.service:
            await self.service.close()
            self.service = None

    def health(self):
        return self.service.health() if self.service else {}
