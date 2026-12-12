from datetime import date, timedelta

from empire.features.observation_calendar.index_events import assemble, expiry


def test_expiry_requires_continuous_calendar_evidence():
    first = date(2026, 11, 1)
    friday = first.replace(day=20)
    calendar = {friday: False, first.replace(day=22): False, first.replace(day=23): True}
    assert expiry(calendar, first, 4, 3) is None
    calendar[first.replace(day=21)] = False
    assert expiry(calendar, first, 4, 3) == first.replace(day=23)


def test_overlays_follow_family_and_break_after_missing_quote():
    first = date(2026, 11, 1)
    day = date(2026, 9, 1)
    calendar, prices = {}, {}
    while day < date(2026, 12, 1):
        calendar[day] = day.weekday() < 5
        if calendar[day] and day.day != 19:
            prices[day.isoformat()] = dict(open=10, high=12, low=9, close=11,
                                           price_relation_valid=True, volume=5)
        day += timedelta(days=1)
    def rows(code):
        return {r['day']: r for r in assemble(code, first, day-timedelta(days=1), calendar, prices)}
    series = rows('1B0300')
    assert series['2026-11-18']['ma'] == series['2026-11-18']['upper'] == 11
    assert series['2026-11-19']['close'] is None
    assert series['2026-11-20']['ma'] is None
    assert series['2026-11-20']['events'] == ['IF 期货交割', 'IO 股指期权到期']
    assert series['2026-11-25']['events'] == ['ETF期权到期']
    assert rows('1B0852')['2026-11-25']['events'] == []
    assert rows('1B0905')['2026-11-20']['events'] == ['IC 期货交割']

def test_buyout_events_include_each_leg_on_its_own_date():
    from sqlalchemy import create_engine

    from empire.features.observation_calendar.index_events import buyout_events

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE pbc_buyout_tender (notice_id, operation_on, nominal_due_on, amount_yi, term_days)")
            conn.exec_driver_sql("INSERT INTO pbc_buyout_tender VALUES (?,?,?,?,?)", [
                ("2025-3", "2025-07-15", "2025-10-14", 8000, 91),
                ("2025-3", "2025-07-15", "2026-01-13", 6000, 182),
                ("2026-22", "2026-11-16", "2027-05-15", 2000, 180),
            ])
        def events(day):
            return [(r["kind"], r["amount_yi"], r["term_days"]) for r in buyout_events(engine, day, day)]
        assert events("2025-07-15") == [("operation", 8000, 91), ("operation", 6000, 182)]
        assert events("2027-05-15") == [("maturity", 2000, 180)]
        assert events("2027-05-17") == []
    finally:
        engine.dispose()
