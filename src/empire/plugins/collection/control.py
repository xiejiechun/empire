from __future__ import annotations

import asyncio
import copy
import json
import time
from datetime import datetime, timedelta
from uuid import uuid4

from empire.contracts.collector import (
    COLLECTION_ORIGIN,
    COLLECTION_PROJECT,
    NEXT_MAINTENANCE_DUE,
    CollectionSourceGap,
)
from empire.contracts.plugin import PluginManifest
from empire.contracts.request_retry import MAX_REQUEST_RETRIES
from empire.contracts.task import normalize_daily_time
from empire.core.identity import safe_project_id
from empire.core.time import CHINA
from empire.plugins.collection.progress import display_snapshot
from empire.plugins.infra.routing import PROXY_FALLBACK, ROUTE_ACTIVITY, ROUTE_COUNTS, USE_PROXY
from empire.plugins.infra.settings import SettingsStore

HISTORY_PER_TASK = 100


def retain_task_history(records):
    """Keep each task's newest records independently; this is Redis-only control data."""
    counts, retained = {}, []
    for record in sorted(records, key=lambda item: item["finished_at"], reverse=True):
        ident = record["task_id"]
        count = counts.get(ident, 0)
        if count < HISTORY_PER_TASK:
            retained.append(record)
            counts[ident] = count + 1
    return retained


def validate_policy(value):
    result = dict(value)
    if result.get("mode") not in ("manual", "interval", "daily"):
        raise ValueError("请选择手动、固定间隔或每天执行")
    if "interval_minutes" in result or "interval_seconds" not in result:
        raise ValueError("采集间隔必须使用秒；旧配置请通过维护入口迁移")
    if type(result["interval_seconds"]) is not int or not 1 <= result["interval_seconds"] <= 2592000:
        raise ValueError("采集间隔须为 1～2592000 秒（最多 30 天）")
    result["daily_time"] = normalize_daily_time(result.get("daily_time"))
    if type(result.get("request_retries")) is not int or not 0 <= result["request_retries"] <= MAX_REQUEST_RETRIES:
        raise ValueError(f"单次请求重试次数须为 0～{MAX_REQUEST_RETRIES}")
    if type(result.get("enabled")) is not bool:
        raise ValueError("任务开关无效")
    result.setdefault('archived', False)
    if type(result['archived']) is not bool:
        raise ValueError('任务归档状态无效')
    for field, default in (("use_proxy", True), ("proxy_fallback", True)):
        result.setdefault(field, default)
        if type(result[field]) is not bool:
            raise ValueError("代理采集开关无效")
    return {k: result[k] for k in ("mode", "interval_seconds", "daily_time", "request_retries", "enabled",
                                 "use_proxy", "proxy_fallback", "archived")}


def next_due(policy, now):
    if policy.get('archived') or not policy["enabled"] or policy["mode"] == "manual":
        return None
    if policy["mode"] == "interval":
        return now + validate_policy(policy)["interval_seconds"]
    current = datetime.fromtimestamp(now, CHINA)
    slots = policy["daily_time"].split(",")  # Validated policies are in clock order.
    minute_now = current.strftime("%H:%M")
    slot = next((value for value in slots if value > minute_now), None)
    if slot is None:
        current += timedelta(days=1)
        slot = slots[0]
    hour, minute = map(int, slot.split(":"))
    return current.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()


class CollectionControl:
    def __init__(self, definitions):
        definitions = tuple(definitions)
        self.definitions = {item.id: item for item in definitions}
        if len(self.definitions) != len(definitions):
            raise ValueError("采集任务贡献 ID 重复")
        for item in definitions:
            if safe_project_id(item.id) != item.id or not item.capability:
                raise ValueError("采集任务贡献身份无效")
        self.manifest = PluginManifest(
            "collection.control", "采集任务管理",
            requires=("redis.store", "mysql.store", "http.fetch", "collection.records"),
            provides=("collection.control",),
            description="统一执行计划、断点续采、网站频控和运行记录",
        )
        self.tasks = {}
        self.route_activity = {}
        self.state = {}
        self.encoded_history = None
        self.history_entries = {}
        self.history_json = "[]"
        self.lock = asyncio.Lock()
        self.error = ""
        self.loop = None

    async def start(self, context):
        self.context = context
        store = context.get("redis.store")
        self.redis, self.key = store.client, f"{store.prefix}:collection:control:v1"
        self.http = context.get("http.fetch")
        self.records = context.get("collection.records")
        self.settings = SettingsStore(context.get("mysql.store"), store.prefix)
        policies = await self.settings.load("task")
        raw = await self.redis.get(self.key)
        self.state = json.loads(raw) if raw else {"jobs": {}, "history": []}
        for ident in self.definitions:
            self.state["jobs"].setdefault(ident, {
                "policy": {"enabled": self.definitions[ident].default_enabled, "mode": "manual", "interval_seconds": self.definitions[ident].interval_seconds,
                           "daily_time": "18:00", "request_retries": 2},
                "next_due": None, "active": None, "last_status": "idle",
            })
            job = self.state["jobs"][ident]
            cached = validate_policy(job["policy"])
            default = {
                "enabled": self.definitions[ident].default_enabled, "mode": "manual",
                "interval_seconds": self.definitions[ident].interval_seconds,
                "daily_time": "18:00", "request_retries": 2}
            recommendation = self.definitions[ident].default_schedule
            policy = validate_policy(policies.get(ident, recommendation.policy(default) if recommendation else default))
            job["policy"] = policy
            if cached != policy or (job["next_due"] is None and not job["active"]):
                job["next_due"] = next_due(policy, time.time())
        await self._persist()
        self.loop = context.spawn(self._schedule(), name="collection-schedules", critical=True)
        return {"collection.control": self}

    async def _persist(self):
        # One atomic Redis SET saves progress and bounded run history together.
        # Never publish operational history into the archival data stream.
        history = self.state["history"]
        if history is not self.encoded_history:
            history = retain_task_history(history)
            entries = {}
            for record in history:
                # Completed runs are immutable; keep the reference with its encoding
                # so replacing a row cannot accidentally reuse a freed object's id.
                entry = self.history_entries.get(id(record))
                if entry is None:
                    entry = (record, json.dumps(record, ensure_ascii=False))
                entries[id(record)] = entry
            self.history_json = "[" + ", ".join(entries[id(row)][1] for row in history) + "]"
            self.history_entries = entries
            self.encoded_history = self.state["history"] = history
        fields = {key: value for key, value in self.state.items() if key != "history"}
        state = json.dumps(fields, ensure_ascii=False)
        field_separator = ", " if fields else ""
        await self.redis.set(self.key, state[:-1] + field_separator + '"history": ' + self.history_json + "}")

    def _add_history(self, record):
        self.state["history"] = [record, *self.state["history"]]

    async def clear_history(self, project_id):
        import re
        if not isinstance(project_id, str) or (project_id != '*' and
                not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', project_id)):
            raise ValueError('Invalid collection project ID')
        async with self.lock:
            previous = self.state['history']
            self.state['history'] = [r for r in previous
                if project_id != '*' and r['task_id'] != project_id]
            try:
                await self._persist()
            except Exception:
                self.state['history'] = previous
                raise
            return len(previous) - len(self.state['history'])

    async def configure(self, ident, policy):
        policy = validate_policy(policy)
        async with self.lock:
            job = self.state["jobs"][ident]
            policy['archived'] = job['policy'].get('archived', False)
            await self.settings.save("task", ident, policy)
            job["policy"] = policy
            job["next_due"] = next_due(policy, time.time())
            try:
                await self._persist()
            except Exception:
                return "设置已保存到 MySQL 并生效；Redis 运行状态同步失败，重启后将按已保存配置重建计划"
        return "设置已保存到 MySQL；执行计划立即生效，重试和代理策略在下次运行生效"

    async def run(self, ident, fresh=False, origin="manual", request=None):
        async with self.lock:
            job = self.state["jobs"][ident]
            if job['policy'].get('archived'):
                raise ValueError('任务已归档，请先从已归档任务中还原')
            if not job["policy"]["enabled"]:
                raise ValueError("任务已禁用，请先启用并保存")
            if ident in self.tasks and not self.tasks[ident].done():
                raise ValueError("任务正在执行，不能重复启动")
            previous = copy.deepcopy(job)
            # An interrupted active record is reused, including its run identifier.
            active = job["active"]
            if active and request is None:
                request = active.get('request')
            collector = self.context.optional(self.definitions[ident].capability)
            if request is not None:
                validate = getattr(collector, 'validate_request', None)
                if not callable(validate):
                    raise ValueError('该任务不支持显式运行范围')
                request = validate(request)
            if active and active.get('request') != request:
                raise ValueError('待恢复任务的范围不同，不能覆盖原活动记录')
            if not active:
                collector = self.context.optional(self.definitions[ident].capability)
                if collector is None:
                    raise ValueError("该采集插件当前未启用，请先在插件管理中启用")
                baseline = await collector.checkpoint_revision()
                active = {"run_id": uuid4().hex, "task_id": ident,
                    "started_at": time.time(), "origin": origin, "fresh": fresh,
                    "baseline_revision": baseline}
                if request is not None:
                    active['request'] = request
            if job["active"] and fresh:
                raise ValueError("存在待恢复任务，请先停止后再重新采集")
            job.update(active=active, last_status="running", error="", notice="")
            try:
                await self._persist()
            except Exception:
                self.state["jobs"][ident] = previous
                raise
            self.tasks[ident] = self.context.spawn(self._execute(ident), name=ident)
        return active["run_id"]

    async def batch(self, operation, identifiers):
        from empire.plugins.collection.batch import execute_batch
        return await execute_batch(self, operation, identifiers)

    async def _execute(self, ident):
        job = self.state["jobs"][ident]
        active = dict(job["active"])
        collector = self.context.optional(self.definitions[ident].capability)
        if collector is None:
            status, error = "unavailable", "采集插件在任务开始前已停用"
            async with self.lock:
                job.update(active=None, last_status=status, error=error,
                           next_due=next_due(job["policy"], time.time()))
                self._add_history({**active, "finished_at": time.time(),
                    "status": status, "error": error, "result": {}})
                await self._persist()
            return
        status, error, notice, result = "complete", "", "", {}
        proxy_token = USE_PROXY.set(job["policy"]["use_proxy"])
        fallback_token = PROXY_FALLBACK.set(job["policy"].get("proxy_fallback", True))
        activity = {}
        self.route_activity[ident] = activity
        activity_token = ROUTE_ACTIVITY.set(activity)
        network_counts = {}
        counts_token = ROUTE_COUNTS.set(network_counts)
        run_policy = copy.deepcopy(job['policy'])
        maintenance_token = NEXT_MAINTENANCE_DUE.set(lambda stamp: next_due(run_policy, stamp))
        project_token = COLLECTION_PROJECT.set(ident)
        origin_token = COLLECTION_ORIGIN.set(active.get('origin', 'manual'))
        active["use_proxy"] = USE_PROXY.get()
        active["proxy_fallback"] = PROXY_FALLBACK.get()
        try:
            collector.request_retries = job["policy"]["request_retries"]
            options = {'request': active['request']} if 'request' in active else {}
            result = await collector.execute(fresh=active["fresh"],
                                             baseline_revision=active["baseline_revision"], **options)
        except asyncio.CancelledError:
            status = "paused"
        except CollectionSourceGap as exc:
            status, notice = "source_gap", self.records.sanitize_text(exc)
        except Exception as exc:
            status, error = "error", self.records.sanitize_text(exc)
        finally:
            self.route_activity.pop(ident, None)
            ROUTE_ACTIVITY.reset(activity_token)
            USE_PROXY.reset(proxy_token)
            PROXY_FALLBACK.reset(fallback_token)
            ROUTE_COUNTS.reset(counts_token)
            NEXT_MAINTENANCE_DUE.reset(maintenance_token)
            COLLECTION_PROJECT.reset(project_token)
            COLLECTION_ORIGIN.reset(origin_token)
        active["network"] = network_counts
        result = {**display_snapshot(collector.health()), **result}
        async with self.lock:
            job = self.state["jobs"][ident]
            job.update(active=None, last_status=status, error=error, notice=notice,
                       next_due=next_due(job["policy"], time.time()))
            self._add_history({**active, "finished_at": time.time(),
                "status": status, "error": error, "notice": notice, "result": result})
            await self._persist()

    async def pause(self, ident):
        # Pause the plan as well, so the next timer tick cannot restart it.
        policy = {**self.state["jobs"][ident]["policy"], "enabled": False}
        await self.configure(ident, policy)
        task = self.tasks.get(ident)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        async with self.lock:
            job = self.state["jobs"][ident]
            if job["active"]:
                self._add_history({**job["active"], "finished_at": time.time(),
                    "status": "paused", "error": "", "result": {}})
                job.update(active=None, last_status="paused")
                await self._persist()
        return "任务与执行计划已暂停，采集断点保留"

    async def set_archived(self, ident, archived=True):
        if type(archived) is not bool:
            raise ValueError('任务归档状态无效')
        async with self.lock:
            job = self.state['jobs'][ident]
            policy = validate_policy({**job['policy'], 'archived': archived})
            await self.settings.save('task', ident, policy)
            job.update(policy=policy, next_due=next_due(policy, time.time()))
            try:
                await self._persist()
            except Exception:
                self.error = '归档状态已保存到 MySQL；Redis 同步失败，重启后恢复'
        task = self.tasks.get(ident)
        if archived and task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if archived:
            async with self.lock:
                job = self.state['jobs'][ident]
                if job['active']:
                    self._add_history({**job['active'], 'finished_at': time.time(),
                        'status': 'paused', 'error': '', 'result': {}})
                    job.update(active=None, last_status='paused')
                    await self._persist()
        return ('任务已归档，配置、断点和业务数据保留' if archived else
                '任务已还原，继续使用原执行计划；原先停用的任务仍保持停用')

    async def _schedule(self):
        while True:
            try:
                for ident, job in self.state["jobs"].items():
                    if (ident not in self.definitions or job['policy'].get('archived') or not job["policy"]["enabled"]
                            or self.context.optional(self.definitions[ident].capability) is None):
                        continue
                    if ident in self.tasks and not self.tasks[ident].done():
                        continue
                    if job["active"] or (job["next_due"] and job["next_due"] <= time.time()):
                        await self.run(ident, origin="schedule")
                self.error = ""
            except Exception as exc:
                self.error = self.records.sanitize_text(exc)
            await asyncio.sleep(1)

    async def workspace(self, section="tasks", query="", category="", source="",
                        status="", offset=0, limit=25, project="", focus_task_id=""):
        """All matching tasks; other views page their records independently."""
        if section not in ("tasks", "sites", "history", "overview"):
            raise ValueError("未知工作区")
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("分页范围无效")
        query = query.strip().casefold()
        if len(query) > 100:
            raise ValueError("搜索最多 100 字")
        if not isinstance(focus_task_id, str) or len(focus_task_id) > 100:
            raise ValueError("定位任务 ID 无效")
        specs = list(self.definitions.values())
        projects = [{"id": d.id, "name": d.name} for d in specs]
        counts = {"total": len(specs), "running": 0, "error": 0, "source_gap": 0, "disabled": 0, 'archived': 0}
        candidates = []
        for spec in specs:
            job = self.state["jobs"][spec.id]
            state = 'archived' if job['policy'].get('archived') else "running" if job["active"] else (
                "disabled" if not job["policy"]["enabled"] else job["last_status"])
            if state in counts:
                counts[state] += 1
            if state == 'archived' and status != 'archived':
                continue
            if (query and query not in " ".join((spec.id, spec.name, spec.description,
                                                 spec.source_name, spec.rate_group)).casefold()):
                continue
            if category and spec.category != category:
                continue
            if source and spec.rate_group != source:
                continue
            if status and state != status:
                continue
            candidates.append(spec)
        base = {"jobs": [], "sites": [], "history": [], "projects": projects,
                "counts": counts, "error": self.error,
                "categories": sorted({d.category for d in specs}),
                "source_names": {d.rate_group: d.source_name or d.rate_group for d in specs},
                "sources": sorted({d.rate_group for d in specs})}
        if section == "overview":
            base["history"] = copy.deepcopy(self.state["history"][:5])
            return base
        if section == "history":
            records = [h for h in self.state["history"]
                       if (not project or h["task_id"] == project)
                       and (not status or h["status"] == status)]
            total = len(records)
            offset = min(offset, max(0, (total - 1) // limit * limit))
            base.update(history=copy.deepcopy(records[offset:offset + limit]),
                        total=total, offset=offset, limit=limit)
            return base
        if section == "sites":
            sites = [s for s in await self.http.settings()
                     if not query or query in (s["name"] + " ".join(s["domains"])).casefold()]
            total = len(sites)
            offset = min(offset, max(0, (total - 1) // limit * limit))
            for site in sites[offset:offset + limit]:
                associated = [d.name for d in specs if d.rate_group == site["name"]]
                site["task_count"] = len(associated)
                site["task_names"] = associated[:5]
                base["sites"].append(site)
            base.update(total=total, offset=offset, limit=limit)
            return base
        if focus_task_id:
            focused = self.definitions.get(focus_task_id)
            candidates = [focused] if focused is not None else []
            base["focused_task_id"] = focus_task_id
            base["focus_missing"] = focused is None
        total = len(candidates)
        candidates.sort(key=lambda spec: (spec.source_name or spec.rate_group, spec.rate_group, spec.name, spec.id))
        if status == 'archived':
            offset = min(offset, max(0, (total - 1) // limit * limit))
            page = candidates[offset:offset + limit]
        else:
            offset = 0
            page = candidates
        site_limits = {site["name"]: site for site in await self.http.settings()}
        for spec in page:
            base["jobs"].append({**copy.deepcopy(self.state["jobs"][spec.id]),
                "id": spec.id, "name": spec.name, "description": spec.description,
                "unit_name": spec.unit_name,
                "rate_group": spec.rate_group, "category": spec.category,
                "source_name": spec.source_name or spec.rate_group,
                "parallel_downloads": spec.parallel_downloads,
                "fresh_description": spec.fresh_description,
                "default_schedule": spec.default_schedule.description if spec.default_schedule else None,
                "network_capacity": site_limits.get(spec.rate_group, {}),
                "progress": (self.context.optional(spec.capability).health()
                             if self.context.optional(spec.capability) else {"status": "unavailable"})})
        pending = {d.id for d in page}
        for record in self.state["history"]:
            if record["task_id"] in pending:
                base["history"].append(copy.deepcopy(record))
                pending.remove(record["task_id"])
            if not pending:
                break
        base.update(total=total, offset=offset, limit=limit if status == 'archived' else total)
        return base

    async def configure_site(self, name, values):
        if not isinstance(values, dict):
            raise ValueError("网站访问规则必须使用完整策略")
        return await self.http.configure_site(name, values)

    async def stop(self):
        if self.loop:
            self.loop.cancel()
            await asyncio.gather(self.loop, return_exceptions=True)
        for task in self.tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    def health(self):
        return {"tasks": len(self.definitions), "running": sum(not t.done() for t in self.tasks.values()),
                "error": self.error}
