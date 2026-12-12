"""Credential-free Yuanhang projection for the platform identity catalog."""
from time import monotonic

from empire.core.protected_values import WindowsProtection
from empire.plugins.infra.routing import LOCAL_ROUTE
from empire.plugins.infra.settings import SettingsStore
from empire.sources.yuanhang_auth import VERSION
from empire.sources.yuanhang_profiles import ProfileRegistry
from empire.sources.yuanhang_service import PROJECT


class YuanhangManagement:
    id, name, plugin_id = 'ths-yuanhang', '同花顺远航版', 'source.yuanhang_identity'

    def __init__(self, context):
        self.context = context
        self.registry = ProfileRegistry(SettingsStore(context.get('mysql.store'),
            context.get('redis.store').prefix), WindowsProtection())
        self.records = context.get('collection.records')

    async def snapshot(self, offset, limit):
        service = self.context.optional('yuanhang.identity')
        health = service.health() if service else {}
        active = {r['id']: r for r in health.get('active_runs', [])}
        warning = []
        if health.get('automatic_application_paused'):
            warning.append(health.get('error') or '身份配置核验失败，自动申请暂时暂停')
        elif health.get('blocked_nodes'):
            warning.append(f"{len(health['blocked_nodes'])}个节点申请待核查，暂不重复申请；结果未知的在线节点可在“参数与诊断”中重试一次；其他在线待申请节点继续自动申请")
        profiles_known = True
        try:
            profiles = await service.get_profiles() if service else await self.registry.load()
        except Exception:
            profiles_known = False
            profiles = {}
            warning.append('身份配置读取失败；可能需显式迁移或无法解密，原档案保留')
        try:
            history = await self.records.list_identity_runs(PROJECT)
        except Exception:
            history = []
            warning.append('Redis运行记录读取失败，不能判断上轮结果')
        # Records are ordered by completion/last write, not source timestamps.
        completed = [r for r in history if r['status'] != 'running']
        last_by_code = {}
        for row in completed:
            last_by_code.setdefault(row['code'], row)
        unfinished = [dict(r, status='unconfirmed', message='操作未确认结束；程序可能中断')
                      for r in history if r['status'] == 'running' and r['id'] not in active]
        pool = self.context.optional('proxy.pool')
        now = monotonic()
        directory_known = pool is not None and not (pool.directory_unreadable or pool.directory_limited)
        devices = {code: entry for code, entry in pool.entries.items()
                   if entry.expires > now} if directory_known else {}
        if not directory_known:
            warning.append('当前代理目录不可用，无法确认设备在线状态')
        elif pool.invalid:
            warning.append('代理目录含无效条目，无法确认未匹配档案的目录状态')

        codes = sorted(set(profiles) | devices.keys(), key=lambda code: (code not in devices, code))
        offset = min(offset, max(0, (len(codes) - 1) // limit * limit))
        rows = []
        for code in codes[offset:offset + limit]:
            profile = profiles.get(code)
            entry = devices.get(code)
            if code == LOCAL_ROUTE:
                directory_status = 'local'
            elif entry is not None:
                directory_status = 'cooling' if entry.cooldown > now else 'online'
            elif directory_known and not pool.invalid:
                directory_status = 'offline'
            else:
                directory_status = 'unknown'
            registration = profile.registration if profile else ('待建档' if profiles_known else '档案状态未知')
            rows.append(dict(code=code, profile_id=profile.profile_id if profile else None,
                registration=registration, recovery_at=profile.recovery_at if profile else None, rejection_code=profile.rejection_code if profile else None,
                directory_status=directory_status,
                creation=dict(profile.creation) if profile else None, last_run=last_by_code.get(code),
                current=[r for r in active.values() if r['code'] == code],
                unconfirmed=[r for r in unfinished if r['code'] == code]))
        return dict(platform=self.id, running=service is not None, rows=rows, total=len(codes), offset=offset,
                    profile_count=len(profiles) if profiles_known else None,
                    online_count=len(devices) if directory_known else None,
                    current=list(active.values()), last_run=completed[0] if completed else None,
                    unconfirmed=unfinished, history=history, protocol_version=VERSION,
                    warning='；'.join(warning), health=health)
