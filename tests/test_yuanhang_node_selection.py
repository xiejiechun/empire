import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from empire.features.yuanhang import node_selection as module
from empire.plugins.infra.proxy_endpoint import Endpoint
from empire.sources.yuanhang_service import IdentityService


@pytest.fixture(autouse=True)
def proxy_only_selection():
    from empire.plugins.infra.routing import PROXY_FALLBACK, USE_PROXY
    use, fallback = USE_PROXY.set(True), PROXY_FALLBACK.set(False)
    try:
        yield
    finally:
        PROXY_FALLBACK.reset(fallback)
        USE_PROXY.reset(use)


def identity():
    return SimpleNamespace(get_profiles=AsyncMock(return_value={
        'one': SimpleNamespace(provisioned=True),
        'two': SimpleNamespace(provisioned=False)}), online_codes=lambda: set())


@pytest.fixture
def timer(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(module, 'monotonic', lambda: clock[0])
    async def sleep(seconds):
        clock[0] += seconds
    monkeypatch.setattr(module, 'sleep', sleep)
    return clock


async def test_cooldown_recovers_without_using_unprovisioned_online_identity(timer):
    service = identity()
    service.online_codes = lambda: {'two'} | ({'one'} if timer[0] >= 120 else set())
    assert await module.select_node(service, 'two', {'one': 1}) == 'one'
    assert timer[0] == 120


async def test_timeout_retains_cause_without_exposing_transport_credentials(timer):
    cause = httpx.ProxyError('user:secret@host')
    with pytest.raises(ValueError, match='125秒') as caught:
        await module.select_node(identity(), 'one', {}, last_error=cause)
    assert caught.value.__cause__ is cause
    assert 'ProxyError' in str(caught.value) and 'secret' not in str(caught.value)
    assert timer[0] == 125


async def test_cancel_wait_is_not_retried(monkeypatch):
    sleeping = asyncio.Event()
    async def sleep(seconds):
        sleeping.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(module, 'sleep', sleep)
    service = identity()
    task = asyncio.create_task(module.select_node(service, 'one', {}))
    await sleeping.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert service.get_profiles.await_count == 1


async def test_wait_uses_shared_snapshot_without_sql_reload_each_second(timer, monkeypatch):
    from empire.sources import yuanhang_service
    monkeypatch.setattr(yuanhang_service, 'monotonic', lambda: timer[0])
    registry = SimpleNamespace(load=AsyncMock(return_value={'one': SimpleNamespace(provisioned=True)}))
    service = IdentityService(registry, SimpleNamespace(entries={}), None)
    service.sessions.prune = lambda profiles: None
    with pytest.raises(ValueError, match='125秒'):
        await module.select_node(service, 'one', {})
    assert registry.load.await_count == 3  # t=0,60,120; no refresh on each poll


async def test_confirmation_does_not_switch_to_other_healthy_node(timer):
    service = identity()
    service.get_profiles.return_value['two'].provisioned = True
    service.online_codes = lambda: {'two'} | ({'one'} if timer[0] >= 10 else set())
    assert await module.select_node(service, 'two', {'one': 5}, required_node='one') == 'one'
    assert timer[0] == 10


async def test_concurrent_unpinned_requests_rotate_only_across_eligible_nodes(timer, monkeypatch):
    from empire.sources import yuanhang_service
    monkeypatch.setattr(yuanhang_service, 'monotonic', lambda: timer[0])
    profiles = {code: SimpleNamespace(provisioned=code != 'unready')
                for code in ('a', 'b', 'c', 'cooling', 'offline', 'unready')}
    entries = {code: Endpoint(code, '', '', 1000)
               for code in profiles if code != 'offline'}
    entries['cooling'].cooldown = 2
    service = IdentityService(None, SimpleNamespace(entries=entries), None)
    service.profiles, service.next_reload = profiles, 60
    requests = [module.select_node(service, None, {}) for _ in range(6)]
    assert await asyncio.gather(*requests) == ['a', 'b', 'c', 'a', 'b', 'c']
    assert await module.select_node(service, 'b', {}) == 'b'
    assert await module.select_node(service, None, {'a': 1}) == 'b'
    assert await module.select_node(service, None, {}, required_node='c') == 'c'
    assert await module.select_node(service, None, {}) == 'a'


def test_initial_choices_share_one_turn_per_exit_and_prefer_available_ths_routes(timer, monkeypatch):
    from empire.sources import yuanhang_service
    monkeypatch.setattr(yuanhang_service, 'monotonic', lambda: timer[0])
    entries = {code: Endpoint(code, '', '', 1000, exit_ip=ip)
               for code, ip in [('a', '192.0.2.1'), ('b', '192.0.2.1'), ('c', '192.0.2.2')]}
    service = IdentityService(None, SimpleNamespace(entries=entries), None)
    choose = service.next_collection_node
    assert [choose(set(entries)) for _ in range(6)] == ['a', 'c', 'b', 'c', 'a', 'c']
    entries['a'].active_sites.add('ths')
    assert choose(set(entries)) == 'c'
    entries['a'].active_sites.clear()
    entries['c'].ready_at['ths'] = 1
    assert choose(set(entries)) == 'b'
    assert choose(set(entries)) == 'a'
    timer[0] = 2
    entries['c'].active_sites.add('sina')
    assert choose(set(entries)) == 'c'
    entries['b'].exit_ip = '192.0.2.3'
    assert {choose(set(entries)) for _ in range(3)} == set(entries)
    choose = IdentityService(None, service.pool, None).next_collection_node
    entries['a'].ready_at['ths'] = entries['b'].ready_at['ths'] = 3
    assert [choose(set(entries)) for _ in range(3)] == ['c', 'a', 'b']


async def test_failure_evidence_keeps_states_binding_and_safe_cause(timer, monkeypatch):
    import json

    from empire.features.yuanhang import node_diagnostics
    from empire.plugins.collection.records import RecordsPlugin

    monkeypatch.setattr(node_diagnostics, 'monotonic', lambda: timer[0])
    service = identity()
    service.get_profiles.return_value.update({n: SimpleNamespace(provisioned=True)
        for n in ['expired', 'cooling', 'bound', 'missing']})
    service.pool = SimpleNamespace(entries={
        'expired': SimpleNamespace(expires=-1, cooldown=0),
        'cooling': SimpleNamespace(expires=1000, cooldown=200),
        'bound': SimpleNamespace(expires=1000, cooldown=0)},
        error='credential must never be copied', refreshed_at=0, invalid=2)
    service.online_codes = lambda: {'bound'}
    cause = httpx.ProxyError('user:secret@host')
    cause.__cause__ = OSError(10061, 'secret connection string')
    detail = dict(security='000001.SZ', failures=[node_diagnostics.failure('cooling', cause, 2)])
    with pytest.raises(ValueError) as caught:
        await module.select_node(service, 'cooling', {'cooling': 1}, last_error=cause,
                                 required_node='cooling', diagnostics=detail)
    error = caught.value
    assert '最后失败节点：cooling' in str(error) and '限定节点：cooling' in str(error)
    stored = RecordsPlugin()._bounded_metadata(error.yuanhang_diagnostics)
    assert stored['wait_finished']['counts'] == dict(missing_directory=2, identity_not_ready=1,
        lease_expired=1, cooldown=1, excluded_by_binding=1)
    assert stored['wait_started']['directory_age_seconds'] == 0
    assert stored['wait_finished']['directory_age_seconds'] == 125
    assert stored['wait_finished']['directory_error'] is True
    assert 'errno=10061' in stored['failures'][0]['causes'][1]
    assert 'secret' not in json.dumps(stored) and 'credential' not in json.dumps(stored)


def test_large_directory_is_bounded_and_retains_target_nodes(monkeypatch):
    from empire.features.yuanhang import node_diagnostics
    from empire.plugins.collection.records import RecordsPlugin

    monkeypatch.setattr(node_diagnostics, 'monotonic', lambda: 0)
    profiles = {f'node{i:04}': SimpleNamespace(provisioned=True) for i in range(1000)}
    service = SimpleNamespace(pool=SimpleNamespace(entries={}))
    detail = node_diagnostics.snapshot(service, profiles, 'node0999', 'node0998')
    assert detail['counts'] == {'missing_directory': 1000}
    assert len(detail['nodes']) == 4 and detail['omitted_nodes'] == 996
    stored = RecordsPlugin()._bounded_metadata(dict(wait_started=detail, wait_finished=detail,
        failures=[node_diagnostics.failure('node0998', httpx.ProxyError('secret'), i) for i in range(5)]))
    assert stored['wait_finished']['nodes'][-1]['node'] == 'node0999'
    assert stored['failures'][-1]['attempt'] == 4
