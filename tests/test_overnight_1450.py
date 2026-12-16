import hashlib
import sqlite3
import struct
import zlib
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from empire.core.time import CHINA
from empire.features.yuanhang_level1.codec import FORMAT
from scripts.overnight.portfolio import Account, buy
from scripts.overnight.replay import (
    CLOSE,
    DEADLINE,
    OPEN,
    SIGNAL,
    Market,
    Quote,
    Settings,
    Tape,
    calendar,
    suspensions,
    unpack,
)
from scripts.overnight.signals import select

CODE = '600000.SH'
FRIDAY = date(2026, 12, 4)
MONDAY = date(2026, 12, 7)
OPTIONS = Settings(count=1, capital=10100, min_amount=0)
SELL = OPEN + 300


def quote(second, price=1000, volume=5000):
    return Quote(second, price, volume, volume * 1000,
                 tuple((price - i, 800) for i in range(5)),
                 tuple((price + i + 1, 800) for i in range(5)))


def make_market(day=FRIDAY, code=CODE):
    anchors = (quote(SIGNAL - 1200, 989, 1000), quote(SIGNAL - 600, 990, 2000), quote(SIGNAL))
    tape = Tape(anchors, quote(SIGNAL + 60), [quote(SELL, 1010)], quote(DEADLINE - 2), True)
    market = code[-2:]
    rates = {('limit_rules', 'SH', 'MAIN', 'limit_ratio'): Decimal('0.1'),
             ('limit_rules', 'SH', 'STAR', 'limit_ratio'): Decimal('0.2'),
             ('limit_rules', 'BJ', 'ALL', 'limit_ratio'): Decimal('0.3'),
             ('limit_rules', 'SZ', 'CHINEXT', 'limit_ratio'): Decimal('0.2')}
    for key in ('buy_rate', 'sell_rate'):
        rates['transfer_fee', market, 'ALL', key] = Decimal('0.00001')
        rates['stamp_duty', 'CN', 'ALL', key] = Decimal('0.0005') if key == 'sell_rate' else Decimal(0)
    return Market(day, {code: tape}, {code: Decimal('9.99')}, {code: date(2010, 1, 1)},
                  date(2026, 11, 27), set(), {}, {}, rates, {})


def invested():
    market = make_market()
    account = Account(OPTIONS)
    account.enter(market, select(market, OPTIONS)[1]['composite'], MONDAY)
    return account


def archived(quotes):
    midnight = int(datetime.combine(FRIDAY, time(), CHINA).timestamp())
    rows = []
    for q in quotes:
        rows.append([midnight + q.second, q.price * 100, q.volume, q.amount,
                     *(v for p, n in q.bids + q.asks for v in (p * 100, n))])
    raw = b''.join(struct.pack(f'<{len(rows)}q', *col) for col in zip(*rows, strict=True))
    block = FORMAT + zlib.compress(raw)
    return FRIDAY, CODE, block, hashlib.sha256(raw).digest(), 0


@pytest.mark.parametrize('delay, volume, expected', [
    (3, 35000, 3), (15, 35000, 15), (16, 35000, 0), (3, 4000, 3),
])
def test_closing_print_skips_unchanged_volume_not_invalid_updates(delay, volume, expected):
    quotes = [quote(OPEN, 980, 100), quote(CLOSE - 3), quote(CLOSE),
              quote(CLOSE + delay, 1001, volume), quote(CLOSE + delay + 1, 1002, 40000)]
    _, tape = unpack((*archived(quotes), replace(OPTIONS, auction=True), False))
    assert tape.pre_close == quotes[1]
    assert tape.close == quotes[3 if expected else 2]


def test_archived_columns_cutoffs_missing_auction_and_hash():
    seconds = [OPEN, SELL - 1, SELL + 2, DEADLINE, SIGNAL - 1200, SIGNAL - 600,
               SIGNAL - 1, SIGNAL, SIGNAL + 1, SIGNAL + 59, SIGNAL + 62, 54000]
    quotes = [quote(s, 950 + i, 1000 + i) for i, s in enumerate(seconds)]
    valid = *archived(quotes), OPTIONS, True
    _, tape = unpack(valid)
    assert tape.missing_auction and tape.anchors[-1].price == 957
    assert tape.anchors[-1].bids[0] == (957, 800)
    assert tape.entry.second == SIGNAL + 62
    assert tape.exits == [quote(SELL + 2, 952, 1002)]
    assert tape.mark == tape.exits[0]
    _, auction = unpack((*valid[:5], replace(OPTIONS, auction=True), True))
    assert auction.entry is None and auction.bid_0935 == tape.exits[0]
    assert auction.high_1450 == 957
    assert [q.second for q in auction.exits] == [OPEN, SELL - 1, SELL + 2]
    assert auction.close.second == 54000 and auction.pre_close.second == SIGNAL + 62
    assert auction.mark.second < DEADLINE
    with pytest.raises(ValueError, match='摘要'):
        unpack((*valid[:3], b'invalid', 0, OPTIONS, True))


def test_calendar_requires_contiguous_days_and_real_next_session():
    with create_engine('sqlite://').begin() as conn:
        conn.execute(text('CREATE TABLE trade_calendar(trade_date TEXT PRIMARY KEY, is_trade INTEGER)'))
        conn.execute(text("INSERT INTO trade_calendar VALUES ('2026-12-04',1),('2026-12-05',0),"
                          "('2026-12-06',0),('2026-12-07',1)"))
        assert calendar(conn, FRIDAY, FRIDAY, False) == [FRIDAY, MONDAY]
        assert calendar(conn, MONDAY, MONDAY, True) == [MONDAY]
        conn.execute(text("DELETE FROM trade_calendar WHERE trade_date='2026-12-06'"))
        with pytest.raises(ValueError, match='下一交易日'):
            calendar(conn, FRIDAY, FRIDAY, False)
        with pytest.raises(ValueError, match='缺日'):
            calendar(conn, FRIDAY, MONDAY, True)


def test_later_resumption_record_is_not_used_before_it_appears():
    engine = create_engine('sqlite://', connect_args={'detect_types': sqlite3.PARSE_DECLTYPES})
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE suspension_event(unified_code TEXT, suspended_at TIMESTAMP, '
                          'resumed_at TIMESTAMP, resume_key TEXT, record_key TEXT)'))
        conn.execute(text('CREATE TABLE suspension_source_date(unified_code TEXT, suspended_at TIMESTAMP, '
                          'resume_key TEXT, record_key TEXT, source_date TEXT)'))
        conn.execute(text("INSERT INTO suspension_event VALUES "
                          "('600000.SH','2026-12-04 09:30:00',NULL,'a','1'),"
                          "('600000.SH','2026-12-04 09:30:00','2026-12-08 09:30:00','b','2')"))
        conn.execute(text("INSERT INTO suspension_source_date VALUES "
                          "('600000.SH','2026-12-04 09:30:00','a','1','2026-12-04'),"
                          "('600000.SH','2026-12-04 09:30:00','b','2','2026-12-08')"))
        assert suspensions(conn, FRIDAY)[CODE] == {(OPEN, 86400)}
        assert CODE not in suspensions(conn, MONDAY)


def test_signal_cannot_see_execution_or_next_day_and_quotes_must_be_fresh():
    market = make_market()
    info, picks = select(market, OPTIONS)
    row = picks['composite'][0]
    assert info['eligible'] == 1 and info['breadth'] == 1
    assert row['volume_ratio'] == row['amount_ratio'] == 3
    assert row['imbalance'] == 0 and row['composite'] == 0.5
    tape = market.tapes[CODE]
    tape.entry, tape.mark, tape.exits = None, None, []
    tape.missing_auction = False
    assert select(market, OPTIONS) == (info, picks)
    for shift in (-16, 1):
        tape.anchors = (*tape.anchors[:2], quote(SIGNAL + shift))
        info, picks = select(market, OPTIONS)
        assert info['stale_1450'] == 1 and not picks['composite']


def test_rank_is_deterministic_and_breadth_gate_uses_only_current_cross_section():
    market = make_market()
    other = '600001.SH'
    market.tapes[other] = market.tapes[CODE]
    market.previous.update({CODE: 10, other: 10})
    market.listings[other] = market.listings[CODE]
    info, picks = select(market, OPTIONS)
    assert info['breadth'] == 0 and not picks['broad_market']
    assert picks['composite'][0]['code'] == CODE
    market.restricted.add(CODE)
    assert select(market, OPTIONS)[1]['composite'][0]['code'] == other
    market.listings[other] = FRIDAY
    assert select(market, OPTIONS)[0]['rejected'] == {'st_or_listing_event': 1, 'new_listing': 1}


@pytest.mark.parametrize(('code', 'low', 'high'), [
    (CODE, 899, 1099), ('688001.SH', 799, 1199), ('301001.SZ', 799, 1199),
    ('302132.SZ', 799, 1199), ('920001.BJ', 699, 1299)])
def test_limits_and_lot(code, low, high):
    market = make_market(code=code)
    assert market.limits(code) == (low, high)
    result, status = buy(market, code, 110000, OPTIONS)
    if code == '688001.SH':
        assert result is None and status == 'insufficient_cash'
    else:
        assert result['shares'] == 100
    market.tapes[code].entry = replace(quote(SIGNAL + 60, high), asks=())
    assert buy(market, code, 200000, OPTIONS) == (None, 'limit_locked')
    tape = market.tapes[code]
    tape.anchors = (*tape.anchors[:2], quote(SIGNAL, high))
    info, picks = select(market, OPTIONS)
    assert info['at_upper_1450'] == [dict(code=code, upper_fen=high, age_seconds=0)]
    assert not any(picks.values())
    tape.anchors = (*tape.anchors[:2], quote(SIGNAL, low))
    assert select(market, OPTIONS)[0]['at_upper_1450'] == []


def test_limit_prices_are_rounded_independently():
    market = make_market()
    market.previous[CODE] = Decimal('10.05')
    assert market.limits(CODE) == (905, 1106)


@pytest.mark.parametrize('delay', [0, 59, 76, 420])
def test_no_entry_before_ready_or_on_late_quote(delay):
    market = make_market()
    market.tapes[CODE].entry = quote(SIGNAL + delay)
    assert buy(market, CODE, 200000, OPTIONS) == (None, 'no_timely_ask')


def test_five_levels_commission_slippage_and_net_reconcile():
    account = invested()
    order = account.orders[0]['buy']
    assert order['shares'] == 1000 and order['value_fen'] == 1003000
    assert order['fees_fen'] == dict(commission=500, transfer=10, stamp=0, slippage=201)
    assert account.cash == 6289
    account.morning(make_market(MONDAY))
    report = account.report()
    summary = report['summary']
    assert report['trades'][0]['sales'][0]['fees_fen']['stamp'] == 504
    assert summary['net_fen'] == 5000 - 711 - 500 - 10 - 202 - 504
    assert summary['closed_pnl_fen'] == summary['net_fen']
    assert summary['closed_gross_fen'] == 5000
    assert summary['buy_value_fen'] == 1003000
    assert summary['closed_net_per_yuan'] == summary['net_fen'] / 1003000
    assert summary['exit_rate'] == summary['share_exit_rate'] == 1
    assert report['trades'][0]['exit_missing_auction'] is True


@pytest.mark.parametrize('status', ['missing_replay', 'suspended', 'no_timely_bid', 'limit_locked'])
def test_failed_exit_stays_in_account_and_denominator(status):
    account = invested()
    market = make_market(MONDAY)
    if status == 'missing_replay':
        market.tapes.clear()
    elif status == 'suspended':
        market.halts[CODE] = {(OPEN, 86400)}
    elif status == 'no_timely_bid':
        market.tapes[CODE].exits = [quote(SELL - 1), quote(DEADLINE)]
    else:
        market.tapes[CODE].exits = [replace(quote(SELL, 899), bids=())]
    account.morning(market)
    report = account.report()
    assert report['trades'][0]['status'] == status
    assert report['summary']['exit_rate'] == 0
    assert report['summary']['unsold_shares'] == 1000
    assert report['summary']['closed_net_per_yuan'] is None
    assert report['summary']['max_drawdown'] > 0
    account.morning(make_market(date(2026, 12, 8)))
    assert account.cash == 6289 and CODE in account.holdings


def test_partial_sale_duplicate_book_cannot_be_spent_twice_or_replaced():
    account = invested()
    market = make_market(MONDAY)
    first = replace(quote(SELL), bids=((1000, 600),))
    market.tapes[CODE].exits = [first, replace(first, second=SELL + 60), quote(DEADLINE)]
    account.morning(market)
    assert account.orders[0]['remaining'] == 850 and account.orders[0]['status'] == 'partial'
    assert account.report()['summary']['share_exit_rate'] == pytest.approx(0.15)
    account.enter(market, select(market, OPTIONS)[1]['composite'], date(2026, 12, 8))
    assert account.orders[-1]['status'] == 'already_held'


def test_cash_distribution_is_receivable_and_share_event_blocks_return():
    market = make_market(MONDAY)
    account = invested()
    market.actions[CODE] = Decimal('0.05'), 0, 0, 0
    account.morning(market)
    assert account.receivable == 5000
    assert market.reference(CODE) == 994
    assert account.report()['summary']['net_fen'] == account.orders[0]['net_fen']
    market.actions[CODE] = 0, Decimal('0.1'), 0, 0
    with pytest.raises(ValueError, match='送转'):
        invested().morning(market)


@pytest.mark.parametrize('kwargs', [dict(count=0), dict(lag=0), dict(freshness=60),
                                    dict(sell_minute=60), dict(depth_pct=101),
                                    dict(slippage_bps=Decimal('NaN'))])
def test_invalid_experiment_settings(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)
