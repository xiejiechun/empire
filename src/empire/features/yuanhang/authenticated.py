"""Bounded authenticated chart requests across eligible Yuanhang routes."""
import asyncio

import httpx

from empire.contracts.request_cost import add_cost
from empire.contracts.request_retry import retry_delay
from empire.features.yuanhang.node_selection import RouteFailures, select_node
from empire.plugins.collectors.support import wait_for_capacity
from empire.plugins.infra.sensitive_request import SensitiveRequestError
from empire.sources.yuanhang_auth import AuthenticationError, IdleConnectionError


async def authenticated(self, operation, *, reservation=None):
    failures, preferred, previous = {}, None, None
    routes = RouteFailures(self.request_retries)
    attempt = -1
    while attempt < self.request_retries:
        attempt += 1
        node = await select_node(self.identity, preferred, failures, last_error=previous, excluded=routes.nodes)
        try:
            session = await self.identity.login(node, project_id=self.project_id)
            for renewal in range(2):
                try:
                    await wait_for_capacity(self.ingest, self.stats)
                    result = await operation(session, reservation=reservation)
                    self.identity.sessions.confirm(node, session)
                    return result
                except AuthenticationError as exc:
                    if renewal or exc.stage != 'native-login' or exc.code is None:
                        if renewal:
                            self.identity.sessions.reject(node, session)
                        raise
                    session = await self.identity.login(node, project_id=self.project_id, rejected=session)
        except IdleConnectionError:
            if attempt >= self.request_retries:
                raise
            preferred = node
            add_cost('retries')
            await asyncio.sleep(retry_delay(attempt + 1))
        except (httpx.TransportError, SensitiveRequestError, TimeoutError) as exc:
            if isinstance(exc, SensitiveRequestError) and not exc.retryable_transport:
                raise
            failures[node] = failures.get(node, 0) + 1
            preferred, previous = node, exc
            if routes.switch(node):
                add_cost('retries')
                attempt -= 1
                continue
            if attempt >= self.request_retries:
                raise
            add_cost('retries')
            await asyncio.sleep(retry_delay(attempt + 1))
