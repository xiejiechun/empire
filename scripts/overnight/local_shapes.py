"""Fixed local shape definitions; no outcome field is read here."""
from statistics import fmean, median

from .replay import PATH_CLOCKS

FACTORS = ('pullback', 'tight', 'retest', 'dry_expand', 'rise_dry', 'flat_active',
           'high5', 'high10', 'high20', 'morning_fade', 'afternoon_base', 'late_mild')
COMBOS = dict(recovery=('pullback', 'afternoon_base', 'late_mild'),
              break_retest=('retest', 'afternoon_base'),
              coil_expand=('tight', 'dry_expand', 'late_mild'))


def features(row, prior, library, bars):
    if len(bars) != 20 or len(prior) != 5 or bars[-1][3] != row['reference_fen']:
        raise ValueError('需要对齐的20根日K及5日分时')
    p, v = row['prices'], row['volumes']
    if len(p) != len(PATH_CLOCKS) or len(v) != len(p) or p[-1] != row['price_fen']:
        raise ValueError('需要截至14:50完整分时')
    if any(x > y for x, y in zip((0, *v[:-1]), v)) or v[-1] <= 0:
        raise ValueError('累计成交量非法')
    closes = [b[3] for b in bars]
    volumes = [b[4] for b in bars]
    change = closes[-1] / closes[-4] - 1
    volume_ratio = fmean(volumes[-3:]) / fmean(volumes[-8:-3])

    def span(part):
        return max(b[1] for b in part) / min(b[2] for b in part) - 1

    positions = {}
    for n in (5, 10, 20):
        high, low = max(b[1] for b in bars[-n:]), min(b[2] for b in bars[-n:])
        positions[f'position{n}'] = (p[-1] - low) / (high - low) if high > low else None
    levels = [max(b[1] for b in bars[j - 5:j]) for j in range(15, 20)
              if closes[j] > max(b[1] for b in bars[j - 5:j])]
    retest = any(.99 <= p[-1] / level <= 1.02 and closes[-1] >= .98 * level for level in levels)
    historical = []
    for day in prior:
        frame = library[day][row['code']]
        if len(frame['volumes']) != 48 or len(frame['prices']) != 48:
            raise ValueError('历史分时不完整')
        historical.append(frame['volumes'][45])
    same_clock_volume = v[-1] / median(historical)
    am_peak = max(p[:24])
    pm = p[24:]
    # 14:10, 14:30 and 14:50: two non-overlapping twenty-minute increments.
    earlier, later = v[-5] - v[-9], v[-1] - v[-5]
    late_ratio = later / earlier if earlier > 0 else None
    flags = dict(
        pullback=-.08 <= change <= -.01 and sum(a > b for a, b in zip(closes[-4:-1], closes[-3:])) >= 2
                 and volume_ratio <= .8,
        tight=span(bars[-3:]) <= .05 and span(bars[-3:]) <= .7 * span(bars[-8:-3]),
        retest=retest, dry_expand=volume_ratio <= .8 and same_clock_volume >= 1.2,
        rise_dry=change >= .02 and volume_ratio <= .8,
        flat_active=abs(change) <= .01 and volume_ratio >= 1.2,
        morning_fade=am_peak >= 1.02 * row['reference_fen'] and p[23] <= .99 * am_peak,
        afternoon_base=max(pm) <= 1.02 * min(pm) and pm[-1] >= pm[0],
        late_mild=late_ratio is not None and 1.2 <= late_ratio <= 2 and 1 <= p[-1] / p[-5] <= 1.01)
    flags.update({f'high{n}': positions[f'position{n}'] >= .7 if positions[f'position{n}'] is not None else None
                  for n in (5, 10, 20)})
    flags.update({name: all(flags[k] is True for k in keys) for name, keys in COMBOS.items()})
    return dict(flags=flags, values=dict(change3=change, volume_ratio=volume_ratio,
                same_clock_volume=same_clock_volume, late_ratio=late_ratio, **positions))
