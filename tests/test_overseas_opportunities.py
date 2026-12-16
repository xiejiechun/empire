from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine

from empire.core.time import CHINA
from empire.features.observation_calendar import overseas_opportunities as ideas
from empire.features.us_ai.minutes import pack

DAY = date(2026, 12, 8)
NEXT = DAY + timedelta(days=1)


def stock():
    return dict(
        earnings=dict(
            revenue=125,
            previous_revenue=100,
            net_profit=20,
            previous_profit=10,
            operating_cashflow=10,
        ),
        valuation=dict(current=17, median=20),
    )


def mapping():
    stocks = {code: stock() for code in "ABC"}
    direct = [dict(kind="点名供货", role="供货", commercial=True)]
    peer = [dict(kind="产业对照", role="同业", commercial=False)]
    return dict(
        stocks=stocks,
        domestic_day=DAY,
        paths=[
            dict(
                name="服务器",
                members={
                    "NVDA": {"A": direct, "B": peer, "C": direct},
                    "AMD": {"A": direct, "C": peer},
                },
            )
        ],
    )


def screen(data=None, target=DAY, expected=DAY, crowded=False, moves=None):
    metrics = {
        code: dict(change=change, volume=1.2, valid=True)
        for code, change in zip("ABC", (3, 1, 2), strict=True)
    }
    return ideas.screen(
        data or mapping(),
        metrics,
        expected,
        DAY if target == NEXT else DAY - timedelta(days=1),
        target,
        crowded,
        {"AMD": 4, "NVDA": 2} if moves is None else moves,
    )


def test_issuers_deduplicated_and_no_peer_promotion_or_lookahead():
    b = screen(target=NEXT)
    assert b["state"] == "pending"
    rows = {r["code"]: r for r in b["rows"]}
    assert len(rows) == len(b["rows"]) == 3
    assert [(r["symbol"], r["stage"]) for r in rows["A"]["links"]] == [
        ("AMD", "dual"),
        ("NVDA", "dual"),
    ]
    assert rows["C"]["links"][0]["symbol"] == "NVDA"
    assert rows["B"]["links"][0]["stage"] == "related"
    assert {r["code"] for r in b["rows"] if r["financial"] == "priority"} == {"A", "C"}
    assert b["benchmark"] == 2 and b["quotes"] == 3
    confirmed = {r["code"]: r["links"][0] for r in screen()["rows"]}
    assert confirmed["A"]["stage"] == "confirmed" and confirmed["A"]["symbol"] == "AMD"
    assert confirmed["B"]["status"] == "outside" and confirmed["C"]["stage"] == "missed"


@pytest.mark.parametrize(
    ("overrides", "expected_status"),
    [
        ({"crowded": True}, "outside"),
        ({"expected": NEXT}, "missing"),
        ({"target": None}, "missing"),
        ({"moves": {"AMD": None, "NVDA": None}}, "missing"),
        ({"moves": {"AMD": 1.99, "NVDA": -2}}, "outside"),
    ],
)
def test_no_short_candidates_with_holiday_stale_unaligned_or_weak_evidence(
    overrides, expected_status
):
    rows = [row["links"][0] | {"code": row["code"]} for row in screen(**overrides)["rows"]]
    assert not any(r["status"] in ("priority", "watch") for r in rows)
    assert next(r for r in rows if r["code"] == "A")["status"] == expected_status


def test_profit_and_valuation_group_keeps_cashflow_risk_and_negative_base_distinct():
    data = mapping()
    data["stocks"]["A"]["earnings"]["operating_cashflow"] = 9.99
    data["stocks"]["C"]["earnings"]["previous_profit"] = -2
    rows = {r["code"]: r for r in screen(data)["rows"]}
    assert {code: r["financial"] for code, r in rows.items()} == {
        "A": "watch",
        "C": "outside",
        "B": "outside",
    }
    data["stocks"]["A"]["valuation"]["median"] = None
    assert next(r for r in screen(data)["rows"] if r["code"] == "A")["financial"] == "missing"
    data["stocks"]["A"]["valuation"].update(current=18, median=20)
    assert all(r["financial"] == "outside" for r in screen(data)["rows"])


def test_partial_pool_does_not_confirm_broad_market_and_no_commercial_link_does_not_lead():
    data = mapping()
    metrics = {"A": {"valid": True, "change": 4, "volume": 2}}
    b = ideas.screen(data, metrics, DAY, DAY - timedelta(days=1), DAY, False, {"AMD": 0, "NVDA": 3})
    assert b["benchmark"] is None and all(
        link["status"] not in ("priority", "watch") for r in b["rows"] for link in r["links"]
    )
    assert next(r for r in b["rows"] if r["code"] == "A")["links"][0]["symbol"] == "NVDA"
    empty = ideas.screen(
        dict(stocks={}, paths=[], domestic_day=None), {}, None, None, None, False, {}
    )
    assert empty["rows"] == []


def test_volume_uses_previous_twenty_sessions_and_corporate_actions_suppress_response():
    pool = create_engine("sqlite://", native_datetime=True, connect_args={"detect_types": 1})
    dates = [DAY - timedelta(days=i) for i in reversed(range(21))]
    calendar = dict.fromkeys(dates, 1)
    with pool.connect() as c:
        c.exec_driver_sql(
            "CREATE TABLE yuanhang_daily_price(unified_code,trade_date DATE,open,high,low,close,volume_shares)"
        )
        c.exec_driver_sql("CREATE TABLE yuanhang_corporate_action(unified_code,ex_date DATE)")
        for i, d in enumerate(dates):
            c.exec_driver_sql(
                "INSERT INTO yuanhang_daily_price VALUES('A',?,10,12,10,?,?)",
                (d.isoformat(), 11 if i == 20 else 10, 100 + i),
            )

        def read():
            return ideas.domestic_metrics(c, ["A"], DAY, calendar)["A"]

        assert read()["change"] == pytest.approx(10) and read()["volume"] == pytest.approx(
            120 / 109.5
        )
        assert read()["next_volume"] == pytest.approx(110.5 * 1.2)
        c.exec_driver_sql(
            "INSERT INTO yuanhang_corporate_action VALUES ('A',?)", (DAY.isoformat(),)
        )
        assert read()["change"] is None and read()["ex_date"]
        c.exec_driver_sql(
            "DELETE FROM yuanhang_daily_price WHERE trade_date=?", (dates[3].isoformat(),)
        )
        assert read()["volume"] is None
        c.exec_driver_sql(
            "UPDATE yuanhang_daily_price SET high=9 WHERE trade_date=?", (DAY.isoformat(),)
        )
        assert not read()["valid"]


def test_us_latest_verified_close_only_with_missing_anomalous_and_future_bars():
    prev = DAY - timedelta(days=1)
    prices = dict(
        days=[prev, DAY, NEXT],
        rows=[
            dict(symbol="AMD", warnings=[], closes=[Decimal(100), Decimal(103), Decimal(150)]),
            dict(symbol="NVDA", warnings=[prev], closes=[100, 120, 130]),
            dict(symbol="MU", warnings=[], closes=[None, 100, 130]),
        ],
    )
    calendar = {DAY: 1, NEXT: 1}
    with create_engine(
        "sqlite://", native_datetime=True, connect_args={"detect_types": 1}
    ).connect() as c:
        c.exec_driver_sql(
            "CREATE TABLE us_ai_price_year(unified_code,verified_through DATE,quote_year)"
        )
        last, target, crowded, moves, closes, drivers, days = ideas.overseas_session(
            c, DAY, calendar, prices
        )
        assert drivers["AMD"]["closes"] == [Decimal(100), Decimal(103)] and days[-1] == DAY
        assert (last, target, crowded) == (DAY, NEXT, False) and moves["AMD"] == pytest.approx(3)
        assert moves.get("NVDA") is None and moves["MU"] is None
        assert closes == {"AMD": Decimal(103), "NVDA": 120, "MU": 100}
        prices["days"].pop()
        for row in prices["rows"]:
            row["closes"].pop()
        assert not ideas.overseas_session(c, NEXT, calendar, prices)[3]


def test_event_replay_excludes_overnight_gap_holiday_clusters_and_incomplete_horizons():
    from empire.features.observation_calendar.overseas_pair import market_series
    from empire.features.observation_calendar.overseas_replay import (
        event_study,
        open_returns,
        response_days,
    )

    days = [DAY + timedelta(days=i) for i in range(12)]
    cal = dict.fromkeys(days, 1)
    cal[days[1]] = cal[days[2]] = 0
    responses = response_days(days[:10], cal, days[9])
    assert not set(days[:3]).intersection(responses)
    assert days[9] not in responses
    bars = {d: [100, 112, 90, 100] for d in days if cal[d]}
    bars[days[4]] = [110, 121, 100, 115]
    bars[days[8]] = [110, 122, 100, 121]
    prices = market_series(bars, bars)
    volumes = dict.fromkeys(bars, 1)
    outcomes = open_returns(prices, volumes, set(), cal)
    assert outcomes[days[4]]["gap"] == pytest.approx(10)
    assert outcomes[days[4]]["session"] == pytest.approx(100 * (115 / 110 - 1))
    assert outcomes[days[4]]["five"] == pytest.approx(10)
    assert outcomes[days[-1]]["five"] is None
    result = event_study(
        {days[0]: 9, days[3]: 2, days[4]: 1, days[7]: None, days[8]: 4}, responses, outcomes, 2
    )
    assert result["session"]["count"] == 2 and result["session"]["positive"] == 1
    assert result["five"]["count"] == 1 and result["session"]["typical_count"] == 1
    assert result["recent"][0]["day"] == days[9]
    excluded = open_returns(prices, volumes, {days[6]}, cal)
    assert excluded[days[4]]["five"] is None and days[6] not in excluded
    del volumes[days[6]]
    assert open_returns(prices, volumes, set(), cal)[days[4]]["five"] is None
    del cal[days[1]]
    assert days[0] not in response_days(days[:1], cal, days[-1])


def test_downside_and_missing_reports_are_explicit():
    b = screen(target=NEXT, moves={"AMD": -3, "NVDA": -4})
    assert [r["links"][0]["stage"] for r in b["rows"] if r["code"] != "B"] == ["risk", "risk"]
    data = mapping()
    data["stocks"]["A"]["earnings"] = None
    first = next(r for r in screen(data, target=NEXT)["rows"] if r["code"] == "A")
    assert first["links"][0]["stage"] == "event" and first["financial"] == "missing"


def test_missing_quote_and_ex_date_do_not_become_opportunities_or_misses():
    for target, metrics in [(NEXT, {}), (DAY, {"valid": True, "ex_date": True})]:
        b = ideas.screen(mapping(), {"A": metrics}, DAY, DAY, target, False, {"AMD": 2})
        first = next(r for r in b["rows"] if r["code"] == "A")
        link = next(item for item in first["links"] if item["symbol"] == "AMD")
        assert link["stage"] == ("quality" if metrics.get("valid") else "missing")
        assert link["status"] == "missing"
    assert ideas.growth(102, 100) == 2
    assert ideas.growth(98, 100) == -2


@pytest.mark.parametrize("month", [7, 12])
def test_a_share_review_holds_friday_through_weekend_and_monday_open(monkeypatch, month):
    # Both months have a Friday in the second week. Exercise EDT and EST.
    friday = date(2026, month, 10 if month == 7 else 11)
    thursday = friday - ideas.DAY
    monday = friday + 3 * ideas.DAY
    data = mapping()
    data["domestic_day"] = friday
    prices = dict(
        days=[thursday - ideas.DAY, thursday, friday],
        rows=[dict(symbol=symbol, warnings=[], closes=[100, 94, 98]) for symbol in ("AMD", "NVDA")],
    )
    monkeypatch.setattr(ideas, "read_overseas", lambda conn, *, limit: prices)
    monkeypatch.setattr(ideas, "read_mapping", lambda conn, day: dict(data))

    def metrics(conn, codes, day, calendar):
        return {
            code: dict(valid=True, volume=2, change=3 if code == "A" else 0, outcomes={})
            for code in codes
        }

    monkeypatch.setattr(ideas, "domestic_metrics", metrics)
    with create_engine(
        "sqlite://", native_datetime=True, connect_args={"detect_types": 1}
    ).connect() as c:
        c.exec_driver_sql("CREATE TABLE trade_calendar(trade_date DATE,is_trade)")
        c.exec_driver_sql(
            "CREATE TABLE us_ai_price_year(unified_code,verified_through DATE,quote_year)"
        )
        c.exec_driver_sql(
            "CREATE TABLE us_ai_minute_day(unified_code,trade_date DATE,frame_count,frames,content_hash)"
        )
        for session, last in [(thursday, "93"), (friday, "99")]:
            frames = [[m, "100", str(m), None] for m in range(570, 961)]
            frames[-1][1] = last
            c.exec_driver_sql(
                "INSERT INTO us_ai_minute_day VALUES ('UNQQAMD', ?, 391, ?, ?)",
                (session.isoformat(), *pack(frames)),
            )
        for i in range(-2, 5):
            day = friday + i * ideas.DAY
            c.exec_driver_sql(
                "INSERT INTO trade_calendar VALUES (?,?)", (day.isoformat(), int(i not in (1, 2)))
            )

        def read(day, hour):
            return ideas.read_board(c, datetime(day.year, day.month, day.day, hour, tzinfo=CHINA))

        original = read(friday, 16)["board"]
        assert original["state"] == "closed"
        assert original["us_day"] == thursday and original["target"] == friday
        assert original["drivers"]["AMD"]["change"] == -6
        assert original["drivers"]["AMD"]["minute"]["tail"] == -7
        assert original["drivers"]["NVDA"]["minute"] is None
        assert original["rows"][0]["links"][0]["stage"] == "risk"
        assert read(friday, 23)["upcoming"] is None
        for day in (friday + ideas.DAY, friday + 2 * ideas.DAY, monday):
            result = read(day, 10)
            assert result["board"] == original
            assert result["live_context"]["archive_day"] == friday
            preview = result["upcoming"]
            assert preview["drivers"]["AMD"]["minute"]["tail"] == -1
            assert preview["drivers"]["AMD"]["minute"]["curve"][-1] == 5.3191
            assert (preview["us_day"], preview["target"], preview["state"]) == (
                friday,
                monday,
                "pending",
            )
            assert preview["rows"][0]["links"][0]["stage"] == "dual"
        assert read(monday, 16)["board"]["state"] == "stale"
        data["domestic_day"] = monday
        result = read(monday, 16)
        assert result["board"]["state"] == "closed" and result["board"]["us_day"] == friday
        assert result["upcoming"] is None


def test_review_keeps_previous_close_as_reference_only_during_us_holiday():
    b = ideas.screen(
        mapping(),
        {"A": dict(valid=True, change=5, volume=2)},
        DAY,
        DAY - 2 * ideas.DAY,
        DAY - ideas.DAY,
        False,
        {"NVDA": 5, "AMD": -3},
    )
    assert b["state"] == "carried"
    assert not any(
        link["stage"] in ("risk", "confirmed", "event", "dual", "missed")
        for r in b["rows"]
        for link in r["links"]
    )


def test_minute_profile_requires_prices_and_late_volume():
    rows = [[m, "10", "300", None] for m in range(570, 961)]
    assert ideas.minute_profile(rows, 10) is None
    rows[-1][2] = "400"
    rows[40][1] = None
    assert ideas.minute_profile(rows, 10) is None
