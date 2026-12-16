"""Explicit adapters; no renderer-selected Python method names."""
from dataclasses import asdict

from empire.contracts.download_settings import FIELDS
from empire.plugins.collection.management_query import event_page, record_page, task_page
from empire.plugins.collection.rules import rule_details


async def execute(runtime, operation, params):
    registry = runtime.manager.registry
    if operation == 'stocks.factors':
        return registry.get('market.review.query').factors()
    if operation == 'stocks.research':
        from .preview import wire
        return wire(await registry.get('market.review.query').research(**params))
    if operation == 'stocks.compare_volume':
        from .preview import wire
        return wire(await registry.get('market.review.query').compare_volume(**params))
    if operation == 'stocks.chart':
        from .preview import wire
        return wire(await registry.get('market.review.query').chart(**params))
    if operation == 'stocks.screen':
        from .preview import wire
        return wire(await registry.get('market.review.query').screen(**params))
    if operation == 'review.market':
        from .preview import wire
        return wire(await registry.get('market.review.query').market(**params))
    if operation.startswith('observation.'):
        from .preview import wire
        service = registry.get('observation.query')
        if operation == 'observation.overseasPair':
            return wire(await service.overseas_pair(**params))
        if operation == 'observation.episodes':
            return wire(await service.episodes())
        if operation == 'observation.episodeReturns':
            return wire(await service.episode_returns(**params))
        if operation == 'observation.stockCycles':
            return wire(await service.stock_cycles(**params))
        if operation == 'observation.remainingReturns':
            return wire(await service.remaining_returns(**params))
        if operation == 'observation.themeLive':
            return wire(await service.theme_live())
        if operation == 'observation.climate':
            return wire(await service.climate())
        if operation in ('observation.themeDirectory', 'observation.theme'):
            return wire(await service.thematic(**params))
        if operation == 'observation.viewpoint':
            return wire(await service.viewpoint())
        if operation == 'observation.cycles':
            return wire(await service.cycles())
        if operation == 'observation.events':
            return wire(await service.events(**params))
        if operation == 'observation.catalog':
            return wire(await service.catalog())
        if operation == 'observation.read':
            return wire(await service.month(**params))
        if operation == 'observation.live':
            return wire(await service.live(**params))
        raise ValueError('未知观察操作')
    if operation == 'health.read':
        return runtime.snapshot()
    if operation == 'exits.key.save':
        pool = registry.get('proxy.pool')
        await pool.keys.save(params['center'], params['key_hex'])
        return {'message': '共享密钥已保存，新建连接使用新密钥'}
    if operation == 'exits.read':
        snapshot = await registry.get('proxy.pool').snapshot()
        # Deliberately omit connection addresses as well as credential-bearing objects.
        keys = ('code', 'center', 'exit_ip', 'protocol', 'remaining_seconds', 'cooldown_seconds', 'busy', 'requests', 'failures')
        return {**{k: snapshot.get(k) for k in ('error', 'online', 'online_egresses', 'waiting', 'invalid', 'unavailable')},
                'configured_centers': sorted(registry.get('proxy.pool').keys.keys),
                'devices': [{k: row.get(k) for k in keys} for row in snapshot['devices']]}
    if operation.startswith('resources.'):
        service = registry.get('download.settings')
        if operation == 'resources.read':
            http = registry.optional('http.fetch')
            catalog = registry.optional('dataset.catalog')
            archive = registry.optional('archive.worker')
            compute = catalog.compute_lane.health() if catalog and catalog.compute_lane else None
            archive_metrics = None
            if archive is not None:
                health = archive.health()
                archive_metrics = {key: health[key] for key in (
                    'ready_pending', 'staging_batches', 'queue_sample_age_seconds', 'blocked')
                    if key in health}
                archive_metrics['blocked_project_count'] = len(health.get('blocked_projects', ()))
            live = None if http is None else {
                **http.admission.snapshot(),
                'active_requests': http.global_active,
                'buffer_reserved_bytes': http.buffer_budget.used,
                'buffer_limit_bytes': http.buffer_budget.limit,
                'waiting': http.buffer_budget.waiting + sum(
                    row.get('waiting_reasons', {}).get('global', 0) for row in http.stats.values()),
            }
            snapshot = await service.snapshot()
            mysql = registry.optional('mysql.store')
            if mysql and mysql.read_lane:
                active = dict(snapshot['active'] or {})
                workers = mysql.read_lane.workers
                active['mysql_read_workers'] = workers
                snapshot.update(active=active, pending_restart=any(
                    snapshot['saved'][key] != value for key, value in active.items()))
            return {**snapshot, 'live': live, 'compute': compute, 'archive': archive_metrics,
                    'fields': [asdict(f) for f in FIELDS if f.key in
                               {'max_parallel_downloads', 'buffer_budget_bytes', 'mysql_read_workers'}]}
        if operation == 'resources.save':
            return await service.save_limits(params['values'])
        raise ValueError('未知下载资源操作')
    if operation == 'identity.yuanhang.recover':
        return await registry.get('yuanhang.identity').recover(**params)
    if operation.startswith('identities.') or operation == 'identity.service':
        service = registry.get('identities.query')
        if operation == 'identities.catalog':
            return await service.catalog()
        if operation == 'identities.read':
            return await service.snapshot(**params)
        platforms = {p['id']: p for p in await service.catalog()}
        if params['platform'] not in platforms:
            raise ValueError('Unknown identity platform')
        # Keep the same Runtime.command path, including preference persistence.
        import asyncio
        await asyncio.wrap_future(runtime.command(params['action'], platforms[params['platform']]['plugin_id']))
        return {'message': '平台服务操作已完成'}
    control = registry.get('collection.control')
    if 'ident' in params and params['ident'] not in control.definitions:
        raise ValueError('Unknown collection task')
    if operation == 'preview.catalog':
        from .preview import catalog
        return catalog(params['ident'])
    if operation == 'preview.read':
        import json

        from .preview import read
        return await read(registry, **{**params, 'cursor': json.loads(params['cursor'])})
    if operation == 'tasks.list':
        return task_page(control, **params)
    if operation == 'task.read':
        data = await control.workspace(focus_task_id=params['ident'])
        if not data['jobs']:
            return None
        archive = registry.optional('archive.worker')
        return {**data['jobs'][0], 'latest_run': data['history'][0] if data['history'] else None,
                'archive_metrics': archive.metrics.snapshot(params['ident']) if archive else None}
    if operation == 'collection.rules.read':
        return rule_details(params['ident'], runtime.cfg)
    if operation == 'collection.policy.save':
        return {'message': await control.configure(**params)}
    if operation == 'collection.run':
        return {'run_id': await control.run(**params), 'message': '已接收运行请求；完成状态以实际进度为准'}
    if operation == 'collection.pause':
        return await control.pause(**params)
    if operation == 'collection.batch':
        return await control.batch(**params)
    if operation == 'collection.archive':
        return await control.set_archived(**params)
    if operation == 'sites.list':
        return await control.workspace(section='sites', **params)
    if operation == 'sites.save':
        return await control.configure_site(**params)
    records = registry.get('collection.records')
    if operation == 'run.events':
        return await event_page(control, records, **params)
    if operation == 'records.list':
        return await record_page(control, records, **params)
    if operation == 'error.read':
        return await records.get_error(params['ident'], params['record_id'])
    if operation == 'errors.clear':
        return {'removed': await records.clear_errors(params['ident'], params['record_ids'])}
    raise ValueError('Operation is not implemented')
