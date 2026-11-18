"""Frozen ETF identities; names and user selection apply at round boundaries."""
from empire.features.yuanhang.frozen_scope import decode_scope, encode_scope
from empire.features.yuanhang_etf.contract import ETF_LIMIT, MARKETS, digest, identity


def freeze(cursor, catalog):
    codes = [row['code'] for row in catalog]
    if not 1 <= len(codes) <= ETF_LIMIT:
        raise ValueError('ETF冻结名单数量无效')
    for row in catalog:
        identity(row['code'], row['native_market'])
    return {**cursor, 'scope_codes': encode_scope(codes), 'scope_hash': digest(codes)}


def work_scope(cursor):
    codes = decode_scope(cursor['scope_codes'], cursor['scope_hash'])
    if len(codes) > ETF_LIMIT:
        raise ValueError('ETF冻结名单超过5000只')
    markets = {suffix: native for native, suffix in MARKETS.items()}
    work = [[code, markets.get(code[-2:])] for code in codes]
    for code, market in work:
        identity(code, market)
    subset = cursor.get('work')
    if subset is not None:
        if (cursor['scope'] != 'backfill' or cursor['force'] or not isinstance(subset, list)
                or len(subset) > 64 or subset != [row for row in work if row in subset]):
            raise ValueError('ETF历史工作名单与冻结范围不符')
        work = subset
    index = cursor['next_index']
    if type(index) is not int or not 0 <= index <= len(work):
        raise ValueError('ETF冻结名单位置无效')
    if cursor.get('current_plan') and index == len(work):
        raise ValueError('ETF部分证券计划超出冻结范围')
    return codes, work


def replan_legacy(cursor, catalog, selection=None):
    """Explicit maintenance only, after confirming all previously queued pages."""
    if ('scope_codes' in cursor or cursor.get('phase') != 'collecting'
            or cursor.get('scope') != 'recent' or cursor.get('force') is not False
            or cursor.get('current_plan') or cursor.get('next_year') != 1900
            or cursor.get('work') is not None or cursor.get('selection_hash') != digest(selection)):
        raise ValueError('ETF旧断点维护仅支持近期完整证券边界且选择未变')
    if not cursor.get('batch_id') or any(type(cursor.get(k)) is not int or cursor[k] < 0
                                         for k in ('next_index', 'pages', 'collected')):
        raise ValueError('ETF旧断点身份或计数无效')
    # Preserve queued batch/page identities and cutoff; SQL proofs avoid fetching
    # confirmed securities when scanning this explicitly rebound scope from zero.
    return freeze({**cursor, 'pool_hash': digest(catalog), 'next_index': 0,
                   'source_gap_count': 0, 'source_gap_examples': []}, catalog)
