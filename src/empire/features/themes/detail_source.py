"""Anonymous detail reads through the shared downloader; no task registration."""
import hashlib
from uuid import uuid4

from empire.features.themes.detail_model import source_id
from empire.plugins.collectors.support import record_error_safely
from empire.plugins.datasets.source_compute import compute_source

URL = 'https://applhb.longhuvip.com/w1/api/index.php'
DOMAIN = 'longhuvip.com'


def request_options(theme_id):
    source_id(theme_id)
    return {'data': {'c': 'Theme', 'a': 'InfoGet', 'ID': theme_id,
                     'Version': '5.23.0.4', 'VerSion': '5.23.0.4',
                     'PhoneOS': '1', 'PhoneOSNew': '1', 'DeviceID': str(uuid4())}}


async def fetch_detail(http, theme_id, *, project_id, max_retries=1, reservation=None,
                       catalog=None, records=None, stats=None):
    source_id(theme_id)
    if not project_id:
        raise ValueError('题材详情请求必须声明项目')
    response = await http.request('POST', URL, allowed_domains=(DOMAIN,),
                                  max_redirects=0, project_id=project_id,
                                  policy=http.response_policy('generic'),
                                  max_retries=max_retries,
                                  reservation=reservation,
                                  strip_credentials=True,
                                  attempt_options=lambda: request_options(theme_id))
    try:
        computed = await compute_source(catalog, 'kaipanla.theme_detail', response.content, theme_id,
                                        None, reservation=reservation)
        try:
            return computed.value
        finally:
            computed.close()
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        if records is not None:
            raw = response.content
            exc.diagnostic_recorded = await record_error_safely(records, stats, project_id, exc,
                stage='theme_detail_parse', unavailable_message='题材详情诊断暂不可用',
                fields=dict(request_url=URL, status_code=response.status_code, raw_body=raw,
                    observed_bytes=len(raw), body_sha256=hashlib.sha256(raw).hexdigest(),
                    metadata=dict(theme_id=theme_id, structure=getattr(exc, 'structure', {}))))
        raise
    finally:
        response.close()
