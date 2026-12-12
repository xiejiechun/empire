from datetime import date

from empire.features.observation_calendar.viewpoint import window_stats


def test_return_and_drawdown_include_previous_trade_close():
    days = [date(2026, 4, i) for i in (3, 7, 8)]
    result = window_stats(days, dict(zip(days, [100, 125, 100], strict=True)))
    assert result['returnPct'] == 0
    assert round(result['drawdown'], 5) == -20
    assert result['closes'] == [100, 125, 100]


def test_missing_day_cannot_be_used_for_complete_window():
    days = [date(2026, 4, i) for i in (3, 7, 8)]
    assert window_stats(days, {days[0]: 100, days[-1]: 110}) == {'missing': ['2026-04-07']}


def test_hsi_uses_its_own_trading_dates_and_reports_partial_window():
    from empire.features.observation_calendar.viewpoint import hong_kong_window
    days = [date(2026, 4, 30), date(2026, 5, 4), date(2026, 5, 5)]
    r = hong_kong_window(days[-1], date(2026, 6, 4), days, dict(zip(days, [90, 100, 110], strict=True)),
                         days[-1], date(2026, 5, 6))
    assert r['dates'] == ['2026-05-04', '2026-05-05']
    assert round(r['returnPct'], 2) == 10
    assert r['partial']


def test_running_industries_align_and_preserve_internal_gaps():
    from empire.features.observation_calendar.viewpoint import INDICES, industry_window
    days = [date(2026, 4, i) for i in (3, 7, 8, 9)]
    quotes = {c: dict(zip(days, [100, 102, 105, 110], strict=True)) for c, _, _ in INDICES}
    del quotes['399389'][days[-1]]
    del quotes['399393'][days[1]]
    stats, info = industry_window(days, quotes, True)
    assert info['end'] == '2026-04-08'
    assert round(info['baseline'], 2) == 5
    assert info['latest']['1B0693'] == '2026-04-09'
    assert stats['399393']['missing'] == ['2026-04-07']
    assert stats['1B0693']['dates'][-1] == '2026-04-08'
    assert industry_window(days, quotes, False)[0]['399389']['missing'] == ['2026-04-09']
