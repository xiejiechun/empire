"""One independently replayable stock trading day."""
import base64
from datetime import UTC, date, time

from sqlalchemy import text

from empire.contracts.archive_version import ArchiveVersion
from empire.contracts.business_schema import require_fixed_source
from empire.core.time import CHINA, mysql_time
from empire.features.yuanhang_level1.codec import MAX_BLOCK, read_block
from empire.plugins.infra.collection_state import confirmed_page
from empire.sources.yuanhang_history import security_identity
from empire.sources.yuanhang_level1 import FIRST_DAY

SOURCE = 'ths_yuanhang'
DAILY = 'ths-yuanhang-level1-daily'
LIVE = 'ths-yuanhang-level1-live'
DATASET = 'yuanhang.level1.day'
DATASETS = {DATASET}
TABLE = 'yuanhang_level1_day'
KEYS = {TABLE: ['unified_code', 'trade_date']}
TABLES = {TABLE: {*KEYS[TABLE], 'frame_count', 'first_second', 'last_second', 'opening_count',
                  'closing_count', 'content_hash', 'frames', 'version_observed_at'}}
FINGERPRINT_NAMESPACE = 'yuanhang_level1_day_v1'
FINGERPRINT_VERSION = ArchiveVersion(('utc',), observed_index=0)


def normalize(envelope):
    p = envelope.raw_payload
    if set(p) != {'code', 'day', 'block', 'page'} or not isinstance(p['day'], str):
        raise ValueError('五档消息字段不符')
    security_identity(p['code'])
    day = date.fromisoformat(p['day'])
    observed = envelope.observed_at.astimezone(CHINA)
    key = f"{p['code']}:{day}"
    if (envelope.job_key != DAILY + '-v1' or envelope.source != SOURCE or envelope.business_key != key
            or not FIRST_DAY <= day <= observed.date() or day.isoformat() != p['day']
            or day == observed.date() and observed.time() < time(15, 30)
            or type(p['page']) is not int or p['page'] < 1
            or not isinstance(p['block'], str) or len(p['block']) > 4 * ((MAX_BLOCK + 2) // 3)):
        raise ValueError('五档身份、日终边界或大小无效')
    block = base64.b64decode(p['block'], validate=True)
    meta, _ = read_block(block, day)
    return dict(key=key, page=p['page'], unified_code=p['code'], trade_date=day,
                row_count=meta['frame_count'], rows=block, **meta)


def canonical_payload(envelope, data):
    return envelope.raw_payload


def fingerprint_plan(envelope, data):
    version = envelope.observed_at.astimezone(UTC).isoformat(timespec='microseconds')
    return FINGERPRINT_NAMESPACE, {data['key']: ([data['content_hash'].hex()], [version])}


def fingerprint_subset(data, identities):
    return data


def write(conn, envelope, data):
    require_fixed_source(TABLE, envelope.source)
    version = mysql_time(envelope.observed_at)
    old = conn.execute(text('SELECT content_hash,version_observed_at,opening_count FROM yuanhang_level1_day '
                            'WHERE unified_code=:unified_code AND trade_date=:trade_date FOR UPDATE'),
                       data).first()
    outcome = dict(status='complete', row_count=data['row_count'], written_count=0, confirmed=[])
    if old and old.version_observed_at > version:
        return outcome
    if old and old.opening_count and not data['opening_count']:
        return outcome
    if not old or old.content_hash != data['content_hash']:
        if old and old.version_observed_at == version:
            raise ValueError('五档同版本内容冲突')
        values = dict(data, frames=data['rows'], version_observed_at=version)
        fields = sorted(TABLES[TABLE])
        updates = ','.join(f'{k}=:{k}' for k in fields if k not in KEYS[TABLE])
        conn.execute(text(f"INSERT INTO {TABLE} ({','.join(fields)}) VALUES "
                          f"({','.join(':'+k for k in fields)}) ON DUPLICATE KEY UPDATE {updates}"), values)
        outcome['written_count'] = 1
    outcome['confirmed'] = [data['key']]
    return outcome


def archive_state(envelope, data, outcome, previous):
    return dict(progress=confirmed_page(envelope, data, previous))
