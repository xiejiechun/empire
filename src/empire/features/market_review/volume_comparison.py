"""Compare volume cohorts over a historical window or a fixed prospective period."""
from datetime import date as Date
from datetime import datetime, time, timedelta
from decimal import Decimal
from statistics import mean

from sqlalchemy import text

from empire.contracts.stock_factors import FACTORS, VOLUME_WATCH_V1
from empire.core.time import CHINA

from .breadth import breadth_series
from .factor_formula import compile_formula
from .forward_prices import observation_window
from .screener import sessions
from .study_quotes import signal_rows


def _closed_through():
    now = datetime.now(CHINA)
    return (now.date() if now.time() >= time(15, 30) else now.date() - timedelta(days=1)).isoformat()


def _period(conn, anchor, count, lookback, forward, example, pinned_end):
    steps = 1
    if example:
        pin = ' AND trade_date=:pinned' if pinned_end else ''
        end = conn.execute(text('SELECT MAX(trade_date) FROM yuanhang_daily_price '
                                'WHERE trade_date<:anchor AND trade_date<=:closed' + pin),
                           dict(anchor=anchor, closed=_closed_through(), pinned=pinned_end)).scalar()
        if not end:
            raise ValueError('没有可用于此次示例的历史日线，请稍后重开记录')
        anchor, count, steps = str(end), 1, 2
    elif forward:
        dates = sessions(conn, anchor, count + 2, forward=True)
        closed = _closed_through()
        latest = conn.execute(text('SELECT MAX(trade_date) FROM yuanhang_daily_price WHERE trade_date<=:closed'),
                              dict(closed=closed)).scalar()
        latest = str(latest) if latest else ''
        signals = [day for day in dates[:count] if str(day) <= closed]
        prefix = list(reversed(sessions(conn, dates[0], lookback))) if signals else []
        info = dict(first=next(iter(dates), None), last=dates[count-1] if len(dates) >= count else None,
                    first_exit=dates[2] if len(dates) >= 3 else None, latest=latest or None,
                    calendar_complete=len(dates) == count + 2)
        return prefix + dates, len(prefix), len(signals), latest, info
    end = (Date.fromisoformat(anchor) + timedelta(days=1)).isoformat()
    dates = list(reversed(sessions(conn, end, count + steps + lookback)))
    if len(dates) < count + steps:
        raise ValueError('截至该日的连续交易日历不足，请缩短区间或更换日期')
    return dates, len(dates) - count - steps, count, anchor, {}


PAGE_SIZE = 25


def _net_gain(gain):
    return 100 * ((1 + float(gain) / 100) * 0.999 / 1.001 - 1) if gain is not None else None


def _measure(rows, window, floors, row, detail, members):
    target_group, offset = None, 0
    if detail:
        target_group = 0 if detail['group'] == 'reached' else 1
        offset = (detail['page'] - 1) * PAGE_SIZE
    gains = [[], []]
    for momentum, ratio, gain, *quotes in rows:
        if momentum is None or Decimal(str(momentum)) < floors[0]:
            continue
        if ratio is None:
            row['volume_missing'] += 1
            continue
        group = 0 if Decimal(str(ratio)) >= floors[1] else 1
        row['selected'][group] += 1
        if gain is not None:
            gains[group].append(float(gain))
        if group == target_group and offset < row['selected'][group] <= offset + PAGE_SIZE:
            code, name, entry, entry_volume, end_price, exit_volume, bad_entry, bad_exit = quotes
            members.append(dict(code=code, name=name, momentum=momentum, ratio=ratio, entry=entry,
                                exit=end_price, entry_volume=entry_volume, exit_volume=exit_volume, gain=gain,
                                invalid_entry=bool(bad_entry), invalid_exit=bool(bad_exit),
                                net=_net_gain(gain) if window[0] == 2 else None))
    if not rows:
        row['status'] = 'no_quotes'
    row['observed'] = [len(group) for group in gains]
    row['average'] = [mean(group) if group else None for group in gains]
    if all(gains):
        row['spread'] = row['average'][0] - row['average'][1]


def compare_volume(conn, date, count, market, environment, momentum_min, volume_cut, stopped, mode='history', detail=None):
    forward = mode == 'forward_v1'
    example = bool(detail and detail['signal'] is None)
    catalog = {f['key']: f for f in FACTORS}
    factors = VOLUME_WATCH_V1 if forward else (catalog['momentum'], catalog['volume_ratio'])
    trend, volume = [compile_formula(f['formula'], f['period']) for f in factors]
    lookback = max(n for _, n in trend.windows | volume.windows)
    calendar, start, n_days, latest, info = _period(conn, date, count, max(19, lookback), forward, example,
                                                   detail.get('example_end') if detail else None)
    if detail and not example:
        signals = [str(d) for d in calendar[start:start+n_days]]
        if detail['signal'] not in signals:
            raise ValueError('所选信号日不在本次可查看的日期内')
        start += signals.index(detail['signal'])
        n_days = 1
    history_days = [d for d in calendar[max(0, start-19):start+n_days] if str(d) <= latest]
    breadth = breadth_series(conn, history_days, stopped) if environment != 'all' and n_days else {}
    window = observation_window('open_to_open' if forward else 'intraday', security='q.unified_code',
                                exit_date='d.exit_day')
    floors = Decimal(str(momentum_min)), Decimal(str(volume_cut))
    days, members, signals = [], [], []
    measures = {}
    for index in range(start, start+n_days):
        if stopped():
            raise InterruptedError('多日对照已取消')
        day = calendar[index]
        subsequent = calendar[index+1:index+window[0]+1]
        following = next(iter(subsequent), None)
        exit_day = subsequent[-1] if len(subsequent) == window[0] else None
        row = dict(date=day, following=following, exit_day=exit_day, status='ok', selected=[0, 0], observed=[0, 0],
                   average=[None, None], spread=None, volume_missing=0)
        days.append(row)
        if forward and str(day) > latest:
            row['status'] = 'awaiting_signal'
            continue
        if environment != 'all' and breadth[day]['state'] != environment:
            row['status'] = 'environment_unknown' if breadth[day]['state'] == 'unknown' else 'environment'
            continue
        ready = exit_day is not None and str(exit_day) <= latest
        if forward and not ready:
            row['status'] = 'awaiting_exit' if exit_day else 'calendar_gap'
        entry = following if following is not None and str(following) <= latest else None
        signals.append((index, entry, exit_day if ready else None))
        measures[day] = row
    for day, rows in signal_rows(conn, calendar, signals, [trend, volume], market, window, stopped, detail=bool(detail)):
        _measure(rows, window, floors, measures[day], detail, members)
    if detail:
        return dict(day=days[0], members=members, page=detail['page'], page_size=PAGE_SIZE, latest=latest,
                    example=example)
    paired = [r for r in days if r['spread'] is not None]
    average = [mean(r['average'][i] for r in paired) if paired else None for i in range(2)]
    if forward:
        # Scenario only: 10 basis points on each leg, applied to its own notional.
        info['net_average'] = [_net_gain(v) for v in average]
    return dict(days=days, paired=len(paired), leading=sum(r['spread'] > 0 for r in paired), average=average,
                spread=mean(r['spread'] for r in paired) if paired else None, **info)
