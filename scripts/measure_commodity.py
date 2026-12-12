"""Independent five-year commodity SQL capacity; no production business writes."""
import argparse
import asyncio
import hashlib
import json
import platform
import re
import sys
import time
import tracemalloc
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import event, text

from empire.contracts.data import make_envelope
from empire.core.config import load_config
from empire.features.commodity import contract
from empire.features.commodity import dataset as commodity_dataset
from empire.features.commodity.contract import SOURCE
from empire.features.commodity.query import PriceQuery
from empire.features.repo_market import contract as repo_contract
from empire.features.repo_market import dataset as repo_dataset
from empire.features.repo_market.tasks import PriceQuery as RepoQuery
from empire.features.us_ai import contract as us_contract
from empire.features.us_ai import dataset as us_dataset
from empire.features.us_ai.tasks import PriceQuery as UsQuery
from empire.features.world_index import contract as index_contract
from empire.features.world_index import dataset as index_dataset
from empire.features.world_index.tasks import PriceQuery as IndexQuery
from scripts.capacity_session import CapacitySession
from scripts.schema_evidence_scope import objects

INPUTS = tuple('src/empire/features/commodity/' + n + '.py' for n in ('contract', 'native', 'dataset', 'query')) + ('scripts/measure_commodity.py',)


async def run(args):
    root = Path(__file__).resolve().parents[1]
    index = args.market == "world_index"
    market, dataset, query_class = (index_contract, index_dataset, IndexQuery) if index else (contract, commodity_dataset, PriceQuery)
    if args.market == "repo_market":
        market, dataset, query_class = repo_contract, repo_dataset, RepoQuery
    if args.market == "us_ai":
        market, dataset, query_class = us_contract, us_dataset, UsQuery
    PRODUCTS, TABLES, DATASET, DAILY, identity = market.PRODUCTS, market.TABLES, market.DATASET, market.DAILY, market.identity
    security = identity(next(iter(PRODUCTS)))
    inputs = INPUTS + (tuple("src/empire/features/world_index/" + name + ".py" for name in ("contract", "dataset", "tasks")) if index else ())
    if args.market == "repo_market":
        inputs += tuple("src/empire/features/repo_market/" + n + ".py" for n in ("contract", "dataset", "tasks"))
    if args.market == "us_ai":
        inputs += tuple("src/empire/features/us_ai/" + n + ".py" for n in ("contract", "dataset", "tasks"))
    session = CapacitySession(load_config()['mysql'], json.loads(Path(args.test_settings).read_text('utf8')),
        root=root, subject='preview', output=args.report, input_paths=inputs)
    schema = (root / 'sql/schema.sql').read_text('utf8')
    statements = {t: re.search(r'CREATE TABLE IF NOT EXISTS ' + t + r'\s*\([\s\S]*?;', schema)[0] for t in TABLES}
    fixtures, writes = [], []
    for code in PRODUCTS:
        for year in range(2020, 2025):
            start, end = date(year, 1, 1), date(year, 12, 31)
            rows = [[(start + timedelta(days=i)).isoformat(), '6.1', '7', '5', '6.9', '100', None] for i in range((end - start).days + 1)]
            e = make_envelope(source=SOURCE, dataset=DATASET, business_key=f'{identity(code)}:{year}', job_key=DAILY+'-v1',
                batch_id='capacity', run_id='capacity', payload=dict(page=len(fixtures) + 1, code=code, origin='2020-01-01', start=start.isoformat(), through=end.isoformat(), rows=rows))
            fixtures.append((e, dataset.normalize(e)))
    def capture(conn, cursor, sql, *args):
        if sql.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) and any(t in sql for t in TABLES):
            writes.append(sql)
    with session:
        engine = session.engine
        with engine.begin() as conn:
            for ddl in statements.values():
                conn.exec_driver_sql(ddl)
        tracemalloc.start()
        started = time.perf_counter()
        for e, data in fixtures:
            with engine.begin() as conn:
                dataset.write(conn, e, dict(data, archive_state={}))
        imported = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        event.listen(engine, 'before_cursor_execute', capture)
        for e, data in fixtures:
            with engine.begin() as conn:
                dataset.write(conn, e, dict(data, archive_state={}))
        repeated = len(writes)
        e, data = fixtures[0]
        revised = {**data, 'rows': [list(r) for r in data['rows']], 'archive_state': {}}
        revised['rows'][0][4] = '6.8'
        with engine.begin() as conn:
            dataset.write(conn, e, revised)
        revision_dml = len(writes) - repeated
        event.remove(engine, 'before_cursor_execute', capture)
        q = query_class()
        async def read(fn, *args):
            return fn(*args)
        q.mysql = SimpleNamespace(read_engine=engine, read=read)
        pages, coverage, years = [], [], []
        for _ in range(10):
            at = time.perf_counter()
            page = await q.browse(start='2024-01-01', end='2024-12-31', limit=200)
            pages.append((time.perf_counter() - at) * 1000)
            at = time.perf_counter()
            await q.plans(list(PRODUCTS),'2024-12-31',False)
            coverage.append((time.perf_counter() - at) * 1000)
            at = time.perf_counter()
            with engine.connect() as conn:
                annual = dataset.sql_rows(conn, security, 2024)
            years.append((time.perf_counter() - at) * 1000)
        plans = {}
        with engine.connect() as conn:
            for label, sql in dict(
                page = f"SELECT * FROM {market.PRICE} WHERE trade_date BETWEEN '2024-01-01' AND '2024-12-31' ORDER BY trade_date DESC,unified_code LIMIT 200",
                security = f"SELECT * FROM {market.PRICE} WHERE unified_code='{security}' AND trade_date BETWEEN '2024-01-01' AND '2024-12-31' ORDER BY trade_date LIMIT 366",
                analysis = f"SELECT trade_date,AVG(close) FROM {market.PRICE} WHERE trade_date BETWEEN '2024-01-01' AND '2024-12-31' GROUP BY trade_date",
            ).items():
                plans[label] = [dict(r) for r in conn.exec_driver_sql('EXPLAIN ' + sql).mappings()]
                plans[label + '_actual'] = [r[0] for r in conn.exec_driver_sql('EXPLAIN ANALYZE ' + sql)]
                plans[label + '_returned'] = len(conn.exec_driver_sql(sql).all())
            conn.exec_driver_sql('ANALYZE TABLE ' + ','.join(TABLES)).all()
            allocation = [dict(r) for r in conn.execute(text('SELECT table_name,data_length,index_length FROM information_schema.tables WHERE table_schema=:db'), dict(db=session.database)).mappings()]
        measured = dict(import_seconds=imported, repeated_business_dml=repeated,
            revision_dml=revision_dml, page_max_ms=max(pages), coverage_max_ms=max(coverage),
            annual_max_ms=max(years), allocated_bytes=sum(int(r['DATA_LENGTH']) + int(r['INDEX_LENGTH']) for r in allocation),
            peak_python_bytes=peak, page_bytes=len(json.dumps(page, default=str).encode()), annual_rows=len(annual))
        limits = dict(import_seconds=30, repeated_business_dml=0, revision_dml=2,
            page_max_ms=300, coverage_max_ms=300, annual_max_ms=300,
            allocated_bytes=16 * 1024**2, peak_python_bytes=32 * 1024**2, page_bytes=262144, annual_rows=366)
        session.report.update(dataset=DATASET, measurements=measured, limits=limits,
            bindings=session.frozen_inputs, ddl_scopes={t: hashlib.sha256(v.encode()).hexdigest() for t, v in statements.items()},
            schema_objects=objects(schema, json.loads((root / 'sql/schema-contract.json').read_text('utf8')),
                json.loads((root / 'sql/business-schema.json').read_text('utf8')), TABLES),
            explain=plans, conditions=dict(platform=platform.platform(), mysql=session.identity,
                synthetic=True, unit_count=len(fixtures), rows=sum(len(d['rows']) for _, d in fixtures),
                allocation=allocation, cache='First query not forced cold; nine warm; reported maximum of ten',
                peak='tracemalloc, excludes fixtures and driver/native RSS', real_sample='NVDA checked separately' if args.market == 'us_ai' else 'DJI and NK0W checked separately' if index else ('Shanghai/Shenzhen overnight checked separately' if args.market == 'repo_market' else 'HG0W checked separately')),
            reviewed_tradeoffs='Typed OHLC with range indexes; one annual proof per symbol/year; no minute storage; five-year synthetic calendar is capacity stress, not market calendar.')
        if repeated or revision_dml != 2 or any(measured[k] > v for k, v in limits.items()):
            raise ValueError('Commodity capacity budget failed')
        session.measurements_complete = True
    print('PASS commodity capacity', measured)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--test-settings', required=True)
    p.add_argument('--market', choices=('commodity', 'world_index', 'repo_market', 'us_ai'), default='commodity')
    p.add_argument('--report', required=True)
    asyncio.run(run(p.parse_args()))
