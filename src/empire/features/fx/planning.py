"""Plan from trusted annual heads and the bounded recent date window."""
from datetime import date, timedelta


class NativeCoverageGap(ValueError):
    """The chart did not reproduce the existing dates in its requested range."""


def chart_start(heads, cutoff, *, fresh=False):
    if fresh or not heads:
        return '1900-01-01'
    years = sorted(map(int, heads))
    if len(years) != years[-1] - years[0] + 1:
        return '1900-01-01'
    latest = max(head['last_date'] for head in heads.values())
    return (min(date.fromisoformat(cutoff), date.fromisoformat(latest)) - timedelta(days=29)).isoformat()


async def native_payloads(query, code, heads, start, cutoff, rows):
    from itertools import groupby

    by_year = {year: list(values) for year, values in groupby(rows, key=lambda row: row[0][:4])}
    known = {}
    for year, head in heads.items():
        if head['last_date'] < start or year > cutoff[:4]:
            continue
        candidates = head['dates']
        if start < head['dates_from']:
            candidates = [row[0] for row in await query.history(code, int(year))]
        expected = {day for day in candidates if start <= day <= cutoff}
        if not expected <= {row[0] for row in by_year.get(year, ())}:
            raise NativeCoverageGap(f'{code}: 远航日K缺少已归档日期')
        known[year] = expected
    payloads = []
    for year, points in by_year.items():
        head = heads.get(year)
        if head and head['last_date'] > cutoff:
            continue
        full = not head or start <= year + '-01-01'
        count = len(points) if full else head['row_count'] + sum(
            row[0] not in known.get(year, ()) for row in points)
        payloads.append(dict(year=int(year), mode='native_full' if full else 'recent',
                             source_count=count, start=points[0][0], end=points[-1][0], rows=points))
    return payloads
