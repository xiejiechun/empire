"""绘制首次买到且触及和未触及目标的真实价量路径。"""
import argparse
import json
from datetime import date
from pathlib import Path

from sqlalchemy import text

from empire.core.config import load_config
from empire.core.redaction import redact
from empire.plugins.infra.mysql_store import make_engine

from . import candles, history_paths, local_factors, paired
from .replay import MORNING_END, OPEN, cents, unpack


def first_pair(panel, result):
    samples = {s['date']: {r['code']: r for r in s['records']} for s in panel['groups']['transfer']}
    for key in ('rolling_0955_base', 'dry_0955_base'):
        cases = {}
        for trade in result['groups']['transfer']['accounts'][key]['trades']:
            row = samples[trade['date']][trade['code']]
            if trade['buy'] and row['hit'] is not None and row['complete']:
                cases.setdefault(row['hit'], (row, trade))
        if len(cases) == 2:
            return key, [cases[True], cases[False]]
    raise ValueError('缺少可配对的已买入且标签完整案例')


def series(conn, panel, row, trade):
    code = row['code']
    day, due = date.fromisoformat(trade['date']), date.fromisoformat(trade['due'])
    timeline, prices, actions, _ = candles.daily_window(conn, [day, due], {code})
    daily, _ = candles.features(row, day, timeline[:20], prices, actions)
    settings = paired.report_settings(panel)
    points = []
    sql = text('SELECT frames,content_hash,opening_count FROM yuanhang_level1_day '
               'WHERE trade_date=:day AND unified_code=:code')
    for d in timeline[15:]:
        block, digest, count = conn.execute(sql, dict(day=d, code=code)).one()
        if panel['audit']['replay_hashes'][str(d)][code] != digest.hex():
            raise ValueError('个例五档版本已变更')
        _, tape = unpack((d, code, block, digest, count, settings, d == due))
        if d == due:
            if tape.peak != row['peak_fen']:
                raise ValueError('次日峰值不符')
            ticks = [q for q in tape.exits if q.price > 0 and q.volume > 0]
            x = [(q.second - OPEN) / 60 for q in ticks]
            points.append(dict(day=d, x=x, prices=[q.price for q in ticks], ref=row['next_reference_fen'],
                               sizes=row['morning_shares'], peak=(tape.peak_second - OPEN) / 60, bar=None))
            continue
        if d == day:
            if list(tape.path) != row['prices'] or list(tape.path_volume) != row['volumes']:
                raise ValueError('信号日量价不符')
            frame, ref, bar = row, row['reference_fen'], None
        else:
            frame = history_paths.full_session(tape, prices[d, code], settings.freshness)
            ref = cents(prices[timeline[timeline.index(d) - 1], code][3])
            bar = daily['bars'][timeline.index(d)][:4]
        v = frame['volumes']
        points.append(dict(day=d, x=range(len(v)), prices=frame['prices'], ref=ref,
                           sizes=[b - a for a, b in zip((0, *v[:-1]), v, strict=True)], bar=bar))
    return points


def draw(key, cases, output):
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    plt.rcParams.update({'font.sans-serif': ['Microsoft YaHei'], 'axes.unicode_minus': False,
                         'text.color': '#172e43', 'axes.spines.top': False, 'axes.spines.right': False,
                         'axes.spines.left': False, 'axes.spines.bottom': False, 'font.size': 10})
    fig = plt.figure(figsize=(16, 9), facecolor='white')
    name = '滚动缩量后放量' if key.startswith('rolling') else '固定缩量后放量'
    fig.text(.055, .946, f'{name}    |    首笔触及与首笔未触及 +3% 的模拟买入', fontsize=20, weight='bold')
    fig.text(.055, .903, '前五天叠加日 K，曲线取五分钟末价，涨幅相对各日前收。信号日只到 14:50。'
             '右侧用次日五档快照，阴影为开盘十分钟。', color='#496277', fontsize=12)
    for i, (row, trade, points) in enumerate(cases):
        top = .799 - .405 * i
        label = '触及' if row['hit'] else '未触及'
        net = f"{trade['net_fen'] / 100:+,.2f} 元" if 'net_fen' in trade else '未清仓'
        v = row['shape']['values']
        fig.text(.055, top + .049, f"{trade['code']}    {label}    ·    3 日 / 此前 5 日均量 {v['volume_ratio']:.2f} 倍"
                 f"    ·    14:50 同钟量 {v['same_clock_volume']:.2f} 倍    ·    次日十分钟峰值 "
                 f"{row['peak_fen']/row['next_reference_fen']-1:+.2%}    ·    09:55 起卖出净损益 {net}",
                 fontsize=13, weight='bold')
        grid = fig.add_gridspec(2, 7, left=.057, right=.977, top=top, bottom=top-.265, wspace=.11,
                                hspace=.08, width_ratios=[1]*6+[1.7], height_ratios=[2.7, 1])
        axes, volumes = [], []
        for j, part in enumerate(points):
            ax = fig.add_subplot(grid[0, j], sharey=axes[0] if axes else None)
            vol = fig.add_subplot(grid[1, j], sharey=volumes[0] if volumes else None)
            axes.append(ax)
            volumes.append(vol)
            ticks = j == 6
            color = ('#087c73', '#bf6916', '#345ca5')[0 if j < 5 else j - 4]
            ref = part['ref']
            returns = [(p / ref - 1) * 100 for p in part['prices']]
            ax.plot(part['x'], returns, lw=1.6, color=color)
            ax.axhline(0, color='#8b9dac', lw=.7)
            if part['bar']:
                o, h, low, c = [(p / ref - 1) * 100 for p in part['bar']]
                shade = '#c24835' if c >= o else '#28775b'
                ax.vlines(-5, low, h, color=shade)
                ax.add_patch(Rectangle((-6.5, min(c, o)), 3, max(.07, abs(c - o)), color=shade))
            if ticks:
                ax.axvspan(0, (MORNING_END - OPEN) / 60, color='#e6efff')
                ax.hlines(3, 0, 10, color='#c24835', ls='--', lw=1)
                ax.scatter([part['peak']], [100 * (row['peak_fen'] / ref - 1)], s=26, zorder=3, color='#c24835')
            x = [2.5 + 5 * k for k in range(6)] if ticks else part['x']
            sizes = [n * 100 / row['typical_shares'] if n is not None else float('nan') for n in part['sizes']]
            vol.bar(x, sizes, color=color, width=4.4 if ticks else .82, alpha=.8)
            title = part['day'].strftime('%m-%d') + ('  信号日' if j == 5 else '  次日' if ticks else '')
            ax.set_title(title, fontsize=11, color=color)
            ax.set_xticks([])
            vol.set_xticks([0, 10, 25] if ticks else [0, 23, len(x)-1],
                           ['09:30', '09:40', '09:55'] if ticks else ['09:35', '11:30', '14:50' if j == 5 else '15:00'])
            for plot in (ax, vol):
                plot.set_xlim((0, 30) if ticks else (-8, 49))
                plot.tick_params(length=0, colors='#496277', labelsize=8, labelleft=j == 0)
                plot.grid(axis='y', color='#d8e2ea', lw=.6)
                plot.set_axisbelow(True)
        axes[0].set_ylabel('涨幅 (%)')
        volumes[0].set_ylabel('量 (%)')
    fig.text(.055, .04, '每根量柱为五分钟成交股数占信号日前 20 日全日量中位数的比例，首柱含开盘竞价。'
             '第 121 至 360 名，按日期取首个十分钟回放完整的已买入案例。', color='#496277')
    with output.open('xb') as stream:
        fig.savefig(stream, format='png', dpi=140)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panel', type=Path)
    parser.add_argument('study', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = json.loads(args.study.read_bytes())
    if args.output.exists() or result['panel_sha256'] != local_factors.digest(args.panel):
        parser.error('须提供同源样本与回测，以及新图片文件名')
    panel = json.loads(args.panel.read_bytes())
    key, chosen = first_pair(panel, result)
    cfg = load_config()
    engine = make_engine(cfg['mysql'], pool_size=1)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            cases = [(r, t, series(conn, panel, r, t)) for r, t in chosen]
    except Exception as exc:
        raise SystemExit(redact(exc, cfg)) from None
    finally:
        engine.dispose()
    draw(key, cases, args.output)
    print(key, [(t['date'], t['code']) for _, t in chosen])


if __name__ == '__main__':
    main()
