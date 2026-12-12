"""Site membership and rate-group configuration for shared HTTP requests."""
from dataclasses import dataclass
from urllib.parse import urlsplit

from empire.contracts.download_settings import MAX_PARALLEL_DOWNLOADS


def normalize_host(host: str) -> str:
    return host.rstrip(".").encode("idna").decode("ascii").lower()


def matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


@dataclass(frozen=True)
class RateGroup:
    name: str
    domains: tuple[str, ...]
    min_interval_ms: int = 2000
    max_concurrency: int = 1
    proxy_interval_ms: int = 2000
    total_interval_ms: int = 500
    scaling_mode: str = "fixed"
    max_rps: int = 0


class RateRules:
    def __init__(self, config: dict) -> None:
        self.groups = []
        seen: set[str] = set()
        for name, values in config.items():
            domains = tuple(normalize_host(d) for d in values["domains"])
            if any(domain in seen for domain in domains):
                raise ValueError("A domain cannot belong to multiple rate groups")
            seen.update(domains)
            group = RateGroup(name, domains, int(values.get("min_interval_ms", 2000)),
                              int(values.get("max_concurrency", 1)),
                              int(values.get("proxy_interval_ms", values.get("min_interval_ms", 2000))),
                              int(values.get("total_interval_ms", min(500, values.get("min_interval_ms", 2000)))),
                              values.get("scaling_mode", "fixed"), int(values.get("max_rps", 0)))
            if min(group.min_interval_ms, group.proxy_interval_ms, group.total_interval_ms) < 1 or not 0 <= group.max_concurrency <= MAX_PARALLEL_DOWNLOADS:
                raise ValueError("Rate limit settings must be positive")
            if group.scaling_mode not in ("fixed", "auto") or not 0 <= group.max_rps <= 100:
                raise ValueError("Invalid automatic scaling limits")
            self.groups.append(group)

    def resolve(self, url: str, allowed_domains: tuple[str, ...]) -> RateGroup:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("Only HTTP(S) collection URLs are supported")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Credentials in source URLs are not supported")
        host = normalize_host(parsed.hostname)
        if not any(matches(host, normalize_host(d)) for d in allowed_domains):
            raise ValueError(f"Source domain is not declared: {host}")
        candidates = [(len(d), g) for g in self.groups for d in g.domains if matches(host, d)]
        if candidates:
            return max(candidates, key=lambda item: item[0])[1]
        return RateGroup(f"host:{host}", (host,))
