"""Explicit stopped-app recovery of a legacy ETF recent-round scope."""
import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from empire.__main__ import acquire_instance_lock
from empire.core.config import load_config
from empire.core.redaction import redact
from empire.features.yuanhang_etf.contract import PRICE_PROJECT, digest
from empire.features.yuanhang_etf.price_scope import replan_legacy
from empire.features.yuanhang_etf.query import CatalogQuery
from empire.plugins.infra.collection_state import CollectionState
from empire.plugins.infra.mysql_store import MySQLPlugin
from empire.plugins.infra.redis_store import create_client

JOB = PRICE_PROJECT + '-v1'


async def maintain(cfg, args):
    client, mysql = create_client(cfg['redis']), MySQLPlugin(cfg['mysql'])
    prefix = cfg['redis']['namespace']
    key, stream = prefix + ':checkpoint:' + JOB, prefix + ':ingest'
    try:
        await mysql.start(None)
        shared_pending = await client.xlen(stream)
        old = await client.hgetall(key)
        cursor = json.loads(old.get('cursor', '{}'))
        query = CatalogQuery(prefix)
        query.mysql = mysql
        catalog = await query.catalog()
        new = replan_legacy(cursor, catalog)
        redis = SimpleNamespace(client=client, prefix=prefix, stream=stream)
        if cursor['pages']:
            progress = await CollectionState(mysql, prefix).page_status(
                redis, 'ths_yuanhang', JOB, PRICE_PROJECT, cursor['batch_id'], cursor['pages'])
            if not progress or progress.get('status') != 'complete':
                raise ValueError('Original queued batch is not confirmed archived')
        if len(json.dumps(new, ensure_ascii=False).encode()) > 16384:
            raise ValueError('Frozen cursor exceeds shared bound')
        if args.apply:
            with Path(args.backup).open('x', encoding='utf-8') as file:
                json.dump(dict(project=PRICE_PROJECT, state=old), file, ensure_ascii=False, indent=2)
            changed = await client.eval("""
                if redis.call('XLEN',KEYS[2]) ~= tonumber(ARGV[4])
                    or redis.call('HGET',KEYS[1],'cursor') ~= ARGV[1]
                    or redis.call('HGET',KEYS[1],'revision') ~= ARGV[2] then return 0 end
                redis.call('HSET',KEYS[1],'cursor',ARGV[3],'revision',tonumber(ARGV[2])+1)
                return 1
            """, 2, key, stream, old['cursor'], old['revision'], json.dumps(new, ensure_ascii=False), shared_pending)
            if changed != 1:
                raise ValueError('Checkpoint or queue changed; maintenance refused')
            if json.loads(await client.hget(key, 'cursor')) != new:
                raise ValueError('Maintenance readback mismatch')
        return dict(project=PRICE_PROJECT, applied=args.apply, batch_id=cursor['batch_id'],
                    pages=cursor['pages'], through=cursor['through'],
                    previous_index=cursor['next_index'], new_index=new['next_index'],
                    catalog_count=len(catalog), scope_hash=digest([r['code'] for r in catalog]),
                    original_queued_pages_confirmed=True, pending_batch=0, shared_pending=shared_pending, sql_dml=0,
                    recovery='rescan identities using existing SQL coverage; preserve batch/pages/cutoff')
    finally:
        await mysql.stop()
        await client.aclose()


def run(args):
    cfg = load_config(args.config)
    lock = acquire_instance_lock()
    try:
        result = asyncio.run(maintain(cfg, args))
        with Path(args.output).open('x', encoding='utf-8') as file:
            json.dump(result, file, ensure_ascii=False, indent=2)
        print(json.dumps(result))
    finally:
        lock.unlock()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    try:
        run(args)
    except Exception as exc:
        raise SystemExit(redact(exc, load_config(args.config))) from None
