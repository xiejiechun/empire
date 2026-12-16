import struct
from datetime import date, datetime

import pytest

from empire.features.us_ai import minutes


def response(day, code="UNQQAMD", *, count=391, tagged=True, price=101):
    fields = b"".join(struct.pack("<IBBH", field, 4 if field == 1 else 2, 0, 4)
                      for field in (1, 10, 13, 19))
    extra = struct.pack("<IBBH16s", 5, 1, 0, 16, code.encode())
    stamps = [2**31 + int(day.strftime("%Y%m%d"))] if tagged else []
    base = ((day.year - 1900) << 20) | (day.month << 16) | (day.day << 11)
    stamps.extend(base | ((t // 60) << 6) | (t % 60) for t in range(570, 570 + count))
    body = b"".join(struct.pack("<4I", stamp, price, i, i*100) for i, stamp in enumerate(stamps))
    table = b"hx1.0\0" + struct.pack("<iIHHI", len(stamps), 54, 16, 4, len(extra))
    table += fields + body + extra
    return struct.pack("<HiIHiBI", 17, 1, 207, 1, len(table)+4, 1, len(table)) + table


@pytest.mark.parametrize("tagged", [True, False])
def test_native_minute_identity_grid_and_sampling_cutoff(tagged):
    day = date(2021, 1, 4)
    body = response(day, tagged=tagged)
    rows = minutes.parse(body, "AMD", day)
    assert len(rows) == 391 and rows[-1][:2] == [960, "101"]
    assert minutes.parse(body, "AMD", day, 572) == rows[:3]
    assert minutes.unpack(*minutes.pack(rows)) == rows
    with pytest.raises(ValueError):
        minutes.unpack(minutes.pack(rows)[0], bytes(32))
    with pytest.raises(ValueError):
        minutes.parse(body, "NVDA", day)
    with pytest.raises(ValueError):
        minutes.parse(body, "AMD", date(2021, 1, 5))
    with pytest.raises(ValueError):
        minutes.parse(response(day, count=390), "AMD", day)
    rows[1] = rows[0]
    with pytest.raises(ValueError):
        minutes.validate(rows)


def test_new_york_date_retained_across_beijing_midnight():
    for instant in ("2026-12-12T04:59:59+08:00", "2026-06-12T03:59:59+08:00"):
        local = minutes.local_time(datetime.fromisoformat(instant))
        assert (local.day, local.hour, local.minute) == (11, 15, 59)


def test_missing_opening_print_retains_minute_without_filling():
    day = date(2026, 7, 29)
    body = response(day, "UNYNANET")
    opening = struct.pack("<3I", 101, 1, 100)
    assert body.count(opening) == 1
    rows = minutes.parse(body.replace(opening, bytes([255])*12), "ANET", day)
    assert minutes.unpack(*minutes.pack(rows))[0] == [570, None, None, None]
    with pytest.raises(ValueError, match="缺少所有价格"):
        minutes.validate([[r[0], None, None, None] for r in rows])


@pytest.mark.parametrize("day,expected,wrong", [
    (date(2022, 6, 8), "UNQQFB", "UNQQMETA"),
    (date(2022, 6, 9), "UNQQMETA", "UNQQFB"),
])
def test_meta_listing_time_symbol(day, expected, wrong):
    assert len(minutes.parse(response(day, expected), "META", day)) == 391
    with pytest.raises(ValueError, match="证券身份"):
        minutes.parse(response(day, wrong), "META", day)
