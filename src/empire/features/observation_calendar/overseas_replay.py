"""Compare historical next-open outcomes with non-event days for the same pair."""

from collections import Counter
from datetime import timedelta
from statistics import median

from .overseas_pair import following_session


def response_days(days, calendar, asof):
    """One US close per A-share response. A holiday cluster cannot be assigned to one driver."""
    if not asof:
        return {}
    targets = {day: following_session(day, calendar, asof) for day in days}
    counts = Counter(targets.values())
    return {d: target for d, target in targets.items() if target and counts[target] == 1}


def open_returns(prices, volumes, actions, calendar):
    """A new position can only start at the response open, after the overseas close."""
    days = sorted(prices)
    results = {}
    for i, day in enumerate(days):
        first = prices[day]
        if not first["valid"] or not volumes.get(day) or day in actions:
            continue
        opening, high, low, _ = first["ohlc"]
        if high == low:
            continue
        prior = days[i - 1] if i else None
        comparable = (
            prior
            and volumes.get(prior)
            and all(prior + timedelta(days=n) in calendar for n in range((day - prior).days))
        )
        values = dict(
            gap=first["gap"] if comparable else None, session=first["session_move"], five=None
        )
        dates = days[i : i + 5]
        if (
            len(dates) == 5
            and all(prices[d]["valid"] and volumes.get(d) and d not in actions for d in dates)
            and all(day + timedelta(days=n) in calendar for n in range((dates[-1] - day).days + 1))
        ):
            values["five"] = 100 * (prices[dates[-1]]["ohlc"][3] / opening - 1)
        results[day] = values
    return results


def summarize(events, other, key):
    sample = [row[key] for row in events if row[key] is not None]
    baseline = [row[key] for row in other if row[key] is not None]
    return dict(
        count=len(sample),
        positive=sum(value > 0 for value in sample),
        median=median(sample) if sample else None,
        worst=min(sample, default=None),
        typical=median(baseline) if baseline else None,
        typical_count=len(baseline),
    )


def event_study(changes, responses, outcomes, threshold):
    events, other = [], []
    for day, move in changes.items():
        target = responses.get(day)
        if move is None or target not in outcomes:
            continue
        result = outcomes[target]
        if move >= threshold:
            events.append(dict(us_day=day, day=target, change=move, **result))
        else:
            other.append(result)
    return dict(
        session=summarize(events, other, "session"),
        five=summarize(events, other, "five"),
        gap=summarize(events, other, "gap")["median"],
        recent=events[-8:][::-1],
    )
