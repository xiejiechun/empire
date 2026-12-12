"""RouterProxy per-center signing and per-connection proxy authentication."""
import asyncio
import base64
import hmac
import re
import time

import httpcore
import httpx

from empire.core.protected_values import WindowsProtection

IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,100}")
KIND = "routerproxy"


def password(key, center, code, now_ms=None):
    now_ms = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    message = f"routerproxy-collector-v1\n{center}\n{code}\n{now_ms // 180000}"
    return hmac.digest(key, message.encode(), "sha256").hex()


class CenterKeys:
    def __init__(self, store):
        self.store = store
        self.keys = {}
        self.lock = asyncio.Lock()
        self.protection = WindowsProtection()

    def context(self, center):
        return f"{self.store.namespace}/routerproxy/{center}".encode()

    async def load(self):
        for center, row in (await self.store.load(KIND)).items():
            try:
                key = self.protection.open(base64.b64decode(row["protected"], validate=True), self.context(center))
                if len(key) == 32:
                    self.keys[center] = key
            except (ValueError, KeyError, TypeError):
                continue  # The management page can replace an unreadable center key.

    async def save(self, center, value):
        if not IDENTIFIER.fullmatch(center) or not re.fullmatch("[0-9a-fA-F]{64}", value):
            raise ValueError("中心编号或共享密钥格式无效")
        key = bytes.fromhex(value)
        async with self.lock:
            if self.keys.get(center) == key:
                return
            protected = self.protection.seal(key, self.context(center))
            await self.store.save(KIND, center, {"protected": base64.b64encode(protected).decode()})
            self.keys[center] = key


class SignedHTTPPool(httpcore.AsyncHTTPProxy):
    def create_connection(self, origin):
        self._proxy_headers = [(b"Proxy-Authorization", self.authorization())]
        return super().create_connection(origin)


class SignedSOCKSPool(httpcore.AsyncSOCKSProxy):
    def create_connection(self, origin):
        self._proxy_auth = self.credentials()
        return super().create_connection(origin)


class SignedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, endpoint, credentials, ssl_context, maximum, idle):
        options = dict(proxy_url=endpoint.url, ssl_context=ssl_context, max_connections=maximum,
                       max_keepalive_connections=idle, keepalive_expiry=5)
        self.forward = endpoint.protocol in ("HTTP", "HTTPS")
        if endpoint.protocol == "HTTPS":
            options["proxy_ssl_context"] = ssl_context
        if self.forward:
            def authorization():
                return b"Basic " + base64.b64encode(b":".join(credentials()))
            self._pool = SignedHTTPPool(**options)
            self._pool.authorization = authorization
        else:
            self._pool = SignedSOCKSPool(**options)
            self._pool.credentials = credentials

    async def handle_async_request(self, request):
        # Forward proxies authenticate each plain HTTP request, including keep-alive.
        if self.forward and request.url.scheme == "http":
            request = httpx.Request(request.method, request.url, headers=request.headers,
                                    stream=request.stream, extensions=request.extensions)
            request.headers["Proxy-Authorization"] = self._pool.authorization().decode("ascii")
        return await super().handle_async_request(request)
