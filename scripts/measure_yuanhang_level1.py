"""Measure full-size L1 blocks and keyset queries in an isolated schema."""
import argparse
import base64
import hashlib
import json
import random
import struct
import time
import zlib
from datetime import date, datetime
from pathlib import Path

from capacity_session import CapacitySession
from create_name_change_schema import ddl
from release_test_preflight import settings
from schema_evidence_scope import objects

from empire.contracts.data import make_envelope
from empire.core.config import load_config
from empire.core.time import CHINA
from empire.features.yuanhang_level1 import dataset
from empire.features.yuanhang_level1.codec import FIELDS, FORMAT, frames


def fixture(day):
    rng = random.Random(20261212)
    midnight = int(datetime.combine(day, datetime.min.time(), CHINA).timestamp())
    seconds = [*range(33300, 33900, 3), *range(34200, 41400, 3), *range(46800, 54001, 3)]
    columns = [[midnight + t for t in seconds]]
    for _ in FIELDS[1:]:
        columns.append([rng.randrange(1, 1000000) for _ in seconds])
    raw = b''.join(struct.pack(f'<{len(col)}q', *col) for col in columns)
    return FORMAT + zlib.compress(raw, 3)


def measure(args):
    root = Path(__file__).resolve().parents[1]
    paths = ['src/empire/features/yuanhang_level1/' + n + '.py' for n in ('codec', 'dataset', 'query')]
    paths += ['scripts/measure_yuanhang_level1.py', 'src/empire/sources/yuanhang_level1.py']
    session = CapacitySession(load_config()['mysql'], settings(args.test_settings), root=root,
                              subject='preview', output=args.report, input_paths=paths)
    table = dataset.TABLE
    day = date(2026, 3, 6)
    block = fixture(day)
    payload = base64.b64encode(block).decode('ascii')
    with session:
        with session.engine.begin() as conn:
            conn.exec_driver_sql(ddl(table))
            started = time.perf_counter()
            for index in range(100):
                code = f'{600000 + index}.SH'
                env = make_envelope(source=dataset.SOURCE, dataset=dataset.DATASET,
                    business_key=f'{code}:{day}', job_key=dataset.DAILY + '-v1',
                    batch_id='capacity', run_id='capacity',
                    payload=dict(code=code, day=str(day), page=index+1, block=payload))
                data = dataset.normalize(env)
                assert dataset.write(conn, env, data)['written_count'] == 1
            seconds = time.perf_counter() - started
            repeated = dataset.write(conn, env, data)['written_count']
        with session.engine.connect() as conn:
            query = "SELECT unified_code,trade_date,frame_count FROM yuanhang_level1_day ORDER BY trade_date,unified_code LIMIT 50"
            plans = [r[0] for r in conn.exec_driver_sql('EXPLAIN ANALYZE ' + query)]
            started = time.perf_counter()
            assert len(conn.exec_driver_sql(query).all()) == 50
            page = time.perf_counter() - started
            started = time.perf_counter()
            row = conn.exec_driver_sql("SELECT frames,content_hash FROM yuanhang_level1_day "
                                       "WHERE unified_code='600000.SH' AND trade_date='2026-03-06'").one()
            count = len(frames(row.frames, day, row.content_hash))
            replay = time.perf_counter() - started
        results = dict(import_seconds=seconds, page_seconds=page, replay_seconds=replay,
                       repeated_dml=repeated, block_bytes=len(block))
        limits = dict(import_seconds=30, page_seconds=0.3, replay_seconds=1,
                      repeated_dml=0, block_bytes=1048576)
        schema = (root/'sql/schema.sql').read_text('utf8')
        session.report.update(measurements=results, limits=limits, bindings=session.frozen_inputs,
            conditions=dict(synthetic=True, securities=100, snapshots_per_stock=count, mysql=session.identity),
            reviewed_tradeoffs='One day decompressed for replay. Indexed summaries omit all BLOBs.',
            explain=plans, ddl_scopes={table: hashlib.sha256((ddl(table)+';').encode()).hexdigest()},
            schema_objects=objects(schema, json.loads((root/'sql/schema-contract.json').read_text('utf8')),
                                   json.loads((root/'sql/business-schema.json').read_text('utf8')), [table]))
        if any(results[k] > v for k, v in limits.items()):
            raise ValueError('L1 capacity budget exceeded')
        session.measurements_complete = True
    print(results)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--test-settings', required=True)
    parser.add_argument('--report', required=True)
    measure(parser.parse_args())
