"""Measure US minute blocks and keyset queries in an isolated schema."""
import argparse
import hashlib
import json
import random
import time
from datetime import date, timedelta
from pathlib import Path

from capacity_session import CapacitySession
from create_name_change_schema import ddl
from release_test_preflight import settings
from schema_evidence_scope import objects

from empire.contracts.data import make_envelope
from empire.core.config import load_config
from empire.features.us_ai import minute_dataset as dataset
from empire.features.us_ai import minutes


def fixture():
    rng = random.Random(20261214)
    return [[t, str(rng.randrange(10000, 20000)), str(100000 * t + rng.randrange(10000)),
             str(100000000 * t + rng.randrange(1000000))] for t in range(570, 961)]


def measure(args):
    root = Path(__file__).resolve().parents[1]
    paths = ['src/empire/features/us_ai/' + n + '.py' for n in ('minutes', 'minute_dataset', 'minute_query')]
    paths += ['scripts/measure_us_ai_minutes.py']
    session = CapacitySession(load_config()['mysql'], settings(args.test_settings), root=root,
                              subject='preview', output=args.report, input_paths=paths)
    table = dataset.TABLE
    day = date(2026, 3, 6)
    payload = fixture()
    block, _ = minutes.pack(payload)
    with session:
        with session.engine.begin() as conn:
            conn.exec_driver_sql(ddl(table))
            started = time.perf_counter()
            for index in range(100):
                trade_day = day - timedelta(days=index)
                env = make_envelope(source=dataset.SOURCE, dataset=dataset.DATASET,
                    business_key=f'UNQQAMD:{trade_day}', job_key=dataset.PROJECT + '-v1',
                    batch_id='capacity', run_id='capacity',
                    payload=dict(code='AMD', day=str(trade_day), page=index+1, rows=payload))
                data = dataset.normalize(env)
                assert dataset.write(conn, env, data)['written_count'] == 1
            seconds = time.perf_counter() - started
            repeated = dataset.write(conn, env, data)['written_count']
        with session.engine.connect() as conn:
            query = "SELECT unified_code,trade_date,frame_count FROM us_ai_minute_day ORDER BY trade_date,unified_code LIMIT 50"
            plans = [r[0] for r in conn.exec_driver_sql('EXPLAIN ANALYZE ' + query)]
            started = time.perf_counter()
            assert len(conn.exec_driver_sql(query).all()) == 50
            page = time.perf_counter() - started
            started = time.perf_counter()
            row = conn.exec_driver_sql("SELECT frames,content_hash FROM us_ai_minute_day "
                                       "WHERE unified_code='UNQQAMD' AND trade_date='2026-03-06'").one()
            count = len(minutes.unpack(row.frames, row.content_hash))
            replay = time.perf_counter() - started
        results = dict(import_seconds=seconds, page_seconds=page, replay_seconds=replay,
                       repeated_dml=repeated, block_bytes=len(block))
        limits = dict(import_seconds=30, page_seconds=0.3, replay_seconds=1,
                      repeated_dml=0, block_bytes=49152)
        schema = (root/'sql/schema.sql').read_text('utf8')
        session.report.update(measurements=results, limits=limits, bindings=session.frozen_inputs,
            conditions=dict(synthetic=True, security_days=100, minutes_per_day=count, mysql=session.identity),
            reviewed_tradeoffs='One day decompressed for replay. Indexed summaries omit all BLOBs.',
            explain=plans, ddl_scopes={table: hashlib.sha256((ddl(table)+';').encode()).hexdigest()},
            schema_objects=objects(schema, json.loads((root/'sql/schema-contract.json').read_text('utf8')),
                                   json.loads((root/'sql/business-schema.json').read_text('utf8')), [table]))
        if any(results[k] > v for k, v in limits.items()):
            raise ValueError('Minute capacity budget exceeded')
        session.measurements_complete = True
    print(results)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--test-settings', required=True)
    parser.add_argument('--report', required=True)
    measure(parser.parse_args())
