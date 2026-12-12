from datetime import date, timedelta

import pytest

from empire.features.fx678_calendar.chart import layer
from empire.features.fx678_calendar.collector import plan
from empire.features.fx678_calendar.source import START, WeekMismatch, parse_week


def sample(day, *, data=None, holiday=None):
    def table(offset, body):
        d = day + timedelta(days=offset)
        return f'<table class="cjsj_tab"><tr><th>{d} 周</th></tr>{body}</table>'

    empty = "<tr><td>暂无数据</td></tr>"
    tables = [table(i, data if i == 0 and data else empty) for i in range(7)]
    tables.append(
        '<table class="cjsj_tab">' + (holiday or "<tr><td>暂无假期预告</td></tr>") + "</table>"
    )
    tables += [table(i, "<tr><td>暂无财经大事</td></tr>") for i in range(7)]
    return (f"本周（{day:%Y/%m/%d}-{day + timedelta(days=6):%Y/%m/%d}）" + "".join(tables)).encode()


def test_week_must_match_and_each_day_must_be_present():
    content = sample(START)
    assert parse_week(content, START) == []
    with pytest.raises(WeekMismatch):
        parse_week(content, START + timedelta(days=7))
    with pytest.raises(ValueError):
        parse_week(content.replace(b"2001-06-26", b"2001-06-25", 1), START)
    with pytest.raises(ValueError):
        parse_week(content.replace("暂无数据".encode(), b"", 1), START)


def test_preserves_source_values_date_precision_and_duplicate_indicators():
    cells = (
        '<td><a href="/id/123.html">美国   11月   消费者信心指数</a></td>'
        '<td>2<span><b>修正前</b><em>1</em></span></td><td></td><td id="123">0</td><td></td><td></td><td></td>'
    )
    first = (
        '<tr data-master="2" data-level="1"><td class="tab_time">20:30</td><td>旗</td>'
        + cells
        + "</tr>"
    )
    second = '<tr data-master="0" data-level="0">' + cells + "</tr>"
    holiday = '<tr><td>当天</td><td>中国</td><td>交易所</td><td><img src="/star_3.png"></td><td>休市</td></tr>'
    rows = parse_week(sample(START, data=first + second, holiday=holiday), START)
    assert len(rows) == 3
    assert [
        (row["clock"], row["previous"], row["unrevised"], row["actual"], row["forecast"])
        for row in rows[:2]
    ] == [("20:30", "2", "1", "0", None)] * 2
    assert rows[2]["event_date"] is None and rows[2]["importance"] == 3


def test_plans_full_weeks_then_refreshes_recent_and_rotates_history():
    today = date(2026, 12, 4)
    full, _ = plan(today, set(), "", False)
    assert full[0] == "2026-12-14" and full[-1] == START.isoformat()
    covered = set(map(date.fromisoformat, full))
    recent, first = plan(today, covered, "", False)
    assert len(recent) == 5 and first == START
    missing = date(2012, 2, 6)
    repaired, second = plan(today, covered - {missing}, first.isoformat(), False)
    assert missing.isoformat() in repaired and first != second


def test_policy_adjustments_require_comparable_values():
    row = dict(
        title="7天期逆回购操作利率", region="中国", category="data", actual="1.4", previous="1.40"
    )
    assert layer(row) is None
    assert layer(dict(row, actual=None)) is None
    assert layer(dict(row, actual="1.3")) == "利率"


def test_full_history_checkpoint_is_bounded_and_restores_the_same_order():
    from empire.features.fx678_calendar.collector import decode_weeks, encode_weeks

    weeks, _ = plan(date(2026, 12, 4), set(), "", False)
    for selected in (weeks, weeks[::2], weeks[-1:], []):
        encoded = encode_weeks(selected)
        assert len(encoded) < 512
        assert decode_weeks(encoded) == selected
