"""Market breadth over consecutive archived A-share trading sessions."""
from collections import deque

from .study_quotes import daily_quotes


def breadth_series(conn, days, stopped=lambda: False):
    """One bounded closing-price window per security. A missing quote breaks its streak."""
    windows = {}
    results = {}
    for day, quotes in daily_quotes(conn, days, stopped):
        current = {}
        quoted = valid = above = 0
        for code, close in quotes:
            quoted += 1
            if close is None or close <= 0:
                continue
            prices = windows.get(code)
            if prices is None:
                prices = deque(maxlen=20)
            prices.append(close)
            current[code] = prices
            if len(prices) == 20:
                valid += 1
                above += int(close * 20 > sum(prices))
        windows = current
        state = 'unknown' if not valid else ('broad' if above * 2 >= valid else 'narrow')
        results[day] = dict(state=state, above=above, valid=valid, quoted=quoted,
                            percent=100 * above / valid if valid else None)
    return results
