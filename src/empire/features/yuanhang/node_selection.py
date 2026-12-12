"""Bounded waiting on existing identity and proxy discovery snapshots."""
from asyncio import sleep
from time import monotonic

from empire.contracts.request_retry import request_timeout
from empire.features.yuanhang.node_diagnostics import snapshot
from empire.plugins.infra.routing import LOCAL_ROUTE, PROXY_FALLBACK, USE_PROXY


class NodeUnavailableError(ValueError):
    """A bounded selection window elapsed; the collector owns retry policy."""


class RouteFailures:
    """Transport-only exclusions for one native request across account-bound routes."""

    def __init__(self, retries):
        self.nodes = set()
        self.deadline = monotonic() + request_timeout(retries)

    def switch(self, node):
        if node == LOCAL_ROUTE or not USE_PROXY.get() or not PROXY_FALLBACK.get():
            return False
        if monotonic() >= self.deadline or len(self.nodes) >= 1000:
            raise TimeoutError("远航请求切换出口达到上限")
        self.nodes.add(node)
        return True


async def select_node(identity, preferred, failures, *, last_error=None, required_node=None, diagnostics=None, excluded=()):
    if not USE_PROXY.get():
        if required_node not in (None, LOCAL_ROUTE):
            raise ValueError("直连任务不能使用代理设备身份")
        return LOCAL_ROUTE
    if required_node == LOCAL_ROUTE:
        if not PROXY_FALLBACK.get():
            raise ValueError("仅代理任务不能使用本机身份")
        return LOCAL_ROUTE
    # The shared pool's maximum transport cooldown is 120 seconds. Allow its
    # five-second discovery tick, without bypassing leases or scanning Redis.
    deadline = monotonic() + 125
    initial = None
    recent = (diagnostics or {}).get('failures', [])
    last_node = recent[-1]['node'] if recent else None
    while True:
        profiles = await identity.get_profiles()
        provisioned = {code for code, profile in profiles.items() if profile.provisioned}
        nodes = (provisioned & identity.online_codes()).difference(excluded)
        if required_node is None and PROXY_FALLBACK.get() and not nodes:
            pool = identity.pool
            if pool.directory_unreadable or pool.directory_limited or (pool.invalid and not pool.entries):
                raise NodeUnavailableError("远航代理目录无法核实，保留当前断点")
            return LOCAL_ROUTE
        if required_node is not None:
            nodes &= {required_node}
        if nodes:
            if required_node is None and nodes - {last_node}:
                nodes -= {last_node}
            if len(nodes) > 1 and preferred is None and not failures:
                return identity.next_collection_node(nodes)
            return min(nodes, key=lambda code: (failures.get(code, 0), code != preferred, code))
        if initial is None:
            initial = snapshot(identity, profiles, required_node, last_node)
        if not provisioned:
            remaining = 0
        else:
            remaining = deadline - monotonic()
        if remaining <= 0:
            reason = f'；上次请求异常类型：{type(last_error).__name__}' if last_error else ''
            detail = dict(diagnostics or {})
            detail.update(preferred_node=preferred, required_node=required_node,
                          wait_started=initial, wait_finished=snapshot(identity, profiles, required_node, last_node))
            message = ('远航健康身份节点等待125秒仍不可用（离线或冷却中），保留当前断点' if provisioned
                       else '远航版没有已就绪的健康身份，保留当前断点')
            budget = (f'；尝试：{detail["attempt"]}/{detail["attempt_limit"]}'
                      f'；剩余重试：{detail["remaining_retries"]}' if 'attempt' in detail else '')
            error_type = NodeUnavailableError if provisioned else ValueError
            error = error_type(message + reason + f'；最后失败节点：{last_node or "unknown"}；限定节点：{required_node or "无"}' + budget)
            error.yuanhang_diagnostics = detail
            raise error from last_error
        await sleep(min(1, remaining))
