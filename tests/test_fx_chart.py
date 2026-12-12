from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from empire.features.fx import chart
from empire.features.fx.planning import NativeCoverageGap, chart_start, native_payloads

CNY = 'USDCNY'
CNH = 'USDCNH'
CLOSE = ['2026-12-09', '6.67512', '6.68338', '6.67322', '6.67433']


@pytest.mark.parametrize('code', [CNY, CNH])
def test_native_chart_identity_and_prices(monkeypatch, code):
    decoded = {1: 20261209, **{k: Decimal(v) for k, v in zip((7, 8, 9, 11), CLOSE[1:], strict=True)}}
    table = {'extra': {5: 'UFXB' + code}, 'fields': [(k,) for k in decoded], 'rows': [decoded]}
    monkeypatch.setattr(chart, 'decode_response', lambda *a, **kw: [table])
    assert chart.decode_chart(b'', 8192, code, 20261208, 20261209) == [CLOSE]
    with pytest.raises(ValueError, match='identity'):
        chart.decode_chart(b'', 8192, CNY if code == CNH else CNH, 20261208, 20261209)
    with pytest.raises(ValueError, match='range'):
        chart.decode_chart(b'', 8192, code, 20261208, 20261208)


async def test_native_window_fills_new_day_without_dropping_known_day():
    prior = ['2026-12-08', *CLOSE[1:]]
    heads = {'2026': dict(last_date=prior[0], row_count=200, dates=[prior[0]], dates_from='2026-11-09')}
    start = chart_start(heads, CLOSE[0])
    assert start == '2026-11-09'
    query = AsyncMock()
    with pytest.raises(NativeCoverageGap):
        await native_payloads(query, CNH, heads, start, CLOSE[0], [CLOSE])
    [payload] = await native_payloads(query, CNH, heads, start, CLOSE[0], [prior, CLOSE])
    assert payload['mode'] == 'recent' and payload['source_count'] == 201
    query.history.assert_not_awaited()
