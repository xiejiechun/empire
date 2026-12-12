"""Validate a single directory entry and describe its available protocols."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from time import monotonic

import httpx

from empire.plugins.infra.router_auth import IDENTIFIER


@dataclass
class Endpoint:
    code: str
    url: str = field(repr=False)
    version: str = field(repr=False)
    expires: float
    protocol: str = "SOCKS5"
    exit_ip: str = ""
    proxy_address: str = ""
    active_sites: set[str] = field(default_factory=set, repr=False)
    alternate: Endpoint | None = field(default=None, repr=False)
    cooldown: float = 0
    failures: int = 0
    requests: int = 0
    last_used: float = 0
    ready_at: dict[str, float] = field(default_factory=dict, repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    center: str = ""

    @property
    def egress_identity(self):
        return self.exit_ip or self.code

    @property
    def busy(self):
        return len(self.active_sites)


class UnavailableCollector(ValueError):
    def __init__(self, center, reason="未发布采集入口"):
        super().__init__(reason)
        self.center = center


SCHEMES = {"https": "HTTPS", "http": "HTTP", "socks5h": "SOCKS5"}


def parse_endpoint(code, raw, remaining):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", code):
        raise ValueError("无效设备编号")
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if not isinstance(raw, str) or len(raw.encode('utf-8')) > 4096:
        raise ValueError("代理目录格式无效")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("代理目录必须为 JSON 对象") from None
    if not isinstance(payload, dict) or payload.get("code") != code:
        raise ValueError("代理目录字段无效")
    center = payload.get("centerId")
    if not isinstance(center, str) or not IDENTIFIER.fullmatch(center):
        raise ValueError("代理目录缺少有效中心")
    collector = payload.get("collector")
    if not isinstance(collector, dict):
        raise UnavailableCollector(center)
    host, port, protocols = (collector.get(k) for k in ("host", "port", "protocols"))
    if (not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535
            or not isinstance(protocols, list) or not all(isinstance(p, str) for p in protocols)):
        raise UnavailableCollector(center)
    declared = set(protocols)
    if "socks5" in declared:
        declared.add("socks5h")
    schemes = [scheme for scheme in SCHEMES if scheme in declared]
    if not schemes:
        raise UnavailableCollector(center)
    try:
        address = ip_address(host)
        host = f"[{address}]" if address.version == 6 else str(address)
    except ValueError:
        if len(host) > 253 or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                                      for label in host.split(".")):
            raise UnavailableCollector(center) from None
    raw_ip = payload.get("exitIp") or payload.get("exit_ip")
    exit_ip = ip_address(raw_ip).compressed if raw_ip else ""
    address = f"{host}:{port}"
    version = hashlib.sha256(json.dumps([center, code, address, schemes, exit_ip,
                                         payload.get("deviceId"), payload.get("revision")]).encode()).hexdigest()
    expires = monotonic() + float(remaining)
    entries = [Endpoint(code, f"{scheme}://{address}", version, expires, SCHEMES[scheme],
                        exit_ip, address, center=center) for scheme in schemes]
    for current, alternate in zip(entries, entries[1:]):
        current.alternate = alternate
    return entries[0]
