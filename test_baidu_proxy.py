"""通过 RouterProxy 动态认证代理请求百度，输出状态码与正文。"""
import argparse
import asyncio
import sys
from time import monotonic
from types import SimpleNamespace

# 项目锁定环境中的 pip 已包含 Requests，此诊断脚本无需另装依赖。
from pip._vendor import requests

from empire.core.config import load_config
from empire.plugins.infra.mysql_store import make_engine
from empire.plugins.infra.proxy_pool import CANDIDATE, ProxyPool, parse_endpoint
from empire.plugins.infra.redis_store import create_client
from empire.plugins.infra.router_auth import CenterKeys, password
from empire.plugins.infra.settings import SettingsStore


class DiagnosticError(Exception):
    pass


async def credentials(config_path, code):
    config = load_config(config_path)
    redis = create_client(config["redis"])
    pool = ProxyPool(redis)
    engine = make_engine(config["mysql"])
    try:
        store = SettingsStore(SimpleNamespace(engine=engine, control=asyncio.to_thread),
                              config["redis"].get("namespace", "empire:dev"))
        keys = CenterKeys(store)
        await keys.load()
        if code is None:
            await pool.refresh()
            if pool.error:
                raise DiagnosticError(pool.error)
            code = next((e.code for e in sorted(pool.entries.values(), key=lambda e: e.code)
                         if e.center in keys.keys and e.expires > monotonic()), None)
            if code is None:
                raise DiagnosticError("未找到已配置中心密钥的在线设备。")
        row = await redis.eval(CANDIDATE, 1, pool.mapping_key, code)
        if not row or float(row[2]) <= 0:
            raise DiagnosticError("指定设备不在线或目录记录已过期。")
        endpoint = parse_endpoint(*row)
        key = keys.keys.get(endpoint.center)
        if key is None:
            raise DiagnosticError("无法读取该中心的共享密钥，请检查采集出口的密钥配置。")
        return endpoint, key
    finally:
        await redis.aclose()
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code", help="设备编号，默认选择一个已配置密钥的在线设备")
    parser.add_argument("--config", help="Empire 配置文件，默认使用项目根目录 config.toml")
    args = parser.parse_args()
    try:
        endpoint, key = asyncio.run(credentials(args.config, args.code))
    except DiagnosticError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"读取配置、目录或密钥失败（{type(exc).__name__}）。")

    print(f"设备 {endpoint.code}，中心 {endpoint.center}，代理 {endpoint.proxy_address}",
          file=sys.stderr, flush=True)
    token = password(key, endpoint.center, endpoint.code)
    scheme = endpoint.url.split("://", 1)[0]
    proxy = f"{scheme}://{endpoint.code}:{token}@{endpoint.proxy_address}"
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.get("https://www.baidu.com/", proxies={"http": proxy, "https": proxy},
                                   verify=True, timeout=10, allow_redirects=False)
            print(response.status_code)
            print(response.text)
    except requests.RequestException as exc:
        # Requests 异常文本可能包含带认证信息的代理 URL。
        sys.exit(f"请求失败（{type(exc).__name__}），未取得百度响应。")


if __name__ == "__main__":
    main()
