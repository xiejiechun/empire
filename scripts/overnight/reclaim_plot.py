"""绘制三池每日自然过关数和不同退出规则下的扣费权益。"""
import argparse
import json
from pathlib import Path

from .reclaim_check import LABELS
from .reclaim_panel import POOLS

LINES = (('timed_0955_base', '同日回落组第一名，09:55', '#84929e'),
         ('flow_0935_base', '主规则，09:35', '#ae6117'),
         ('flow_bid3_base', '主规则，买一达标后等 30 秒', '#147f77'),
         ('flow_0955_base', '主规则，09:55', '#294aa2'))


def render(study, output):
    import matplotlib.pyplot as plt

    plt.rcParams.update({'font.sans-serif': ['Microsoft YaHei'], 'axes.unicode_minus': False,
                         'text.color': '#162d41', 'axes.spines.top': False, 'axes.spines.right': False,
                         'axes.spines.left': False, 'axes.spines.bottom': False, 'font.size': 10})
    fig = plt.figure(figsize=(16, 7.8), facecolor='white')
    fig.text(.05, .93, '早盘回落后收复一半，午后上涨段成交股数占比至少 55%', fontsize=20, weight='bold')
    fig.text(.05, .878, '上图按信号日显示次日早盘结算权益相对初始资金的变化。下图保留排名前全部符合条件的股票，'
             '每个账户每天只模拟第一名。', fontsize=12, color='#526474')
    grid = fig.add_gridspec(2, 3, left=.058, right=.983, top=.73, bottom=.16, hspace=.13, wspace=.09,
                            height_ratios=[2.4, 1])
    top, lower = [], []
    for j, pool in enumerate(POOLS):
        group = study['groups'][pool]
        signals = group['signals']
        dates = [s['date'] for s in signals]
        split = dates.index(study['split'])
        ticks = [i for i, d in enumerate(dates) if not i or d[:7] != dates[i-1][:7]]
        ax = fig.add_subplot(grid[0, j], sharey=top[0] if top else None)
        bar = fig.add_subplot(grid[1, j], sharey=lower[0] if lower else None)
        top.append(ax)
        lower.append(bar)
        for axis in (ax, bar):
            axis.set_axisbelow(True)
            axis.grid(axis='y', color='#dde6ec', lw=.75)
            axis.axvline(split - .5, color='#899ca6', ls='--', lw=1)
            axis.tick_params(colors='#496277', length=0, labelleft=j == 0)
            axis.set_xlim(-1.5, len(dates))
        ax.axhline(0, color='#8296a4', lw=.8)
        for key, label, color in LINES:
            curve = group['accounts'][key]['equity']
            returns = [point['equity_fen'] / study['settings']['capital'] - 100 for point in curve]
            ax.plot(range(-1, len(dates)), [0, *returns], lw=2 if key == 'flow_0955_base' else 1.5,
                    label=label, color=color, drawstyle='steps-post')
        ax.set_xticks([])
        counts = [len(s['passed']['flow']) for s in signals]
        stats = group['funnel']['flow']
        ax.set_title(f"成交额{LABELS[pool]}名    ·    {stats['chosen']} 天有目标，{stats['bought']} 天买到",
                     fontsize=12, color='#213c53', pad=12)
        bar.bar(range(len(dates)), counts, color='#527ea1', width=.86)
        bar.set_xticks(ticks, [dates[i][5:] for i in ticks])
        bar.set_xlabel(f"零只 {stats['zero']} 天    一只 {stats['one']} 天    多只 {stats['multiple']} 天",
                       labelpad=10, fontsize=11, color='#213c53')
    top[0].set_ylabel('账户累计净收益（%）')
    lower[0].set_ylabel('自然过关（只）')
    fig.legend(*top[0].get_legend_handles_labels(), loc='upper left', bbox_to_anchor=(.045, .855),
               ncol=4, frameon=False, fontsize=11)
    fig.text(.055, .039, '虚线为 09-28 分期。早卖以 09:30 至 09:39:59 买一较参考前收上涨 3% 为触发，'
             '未触发则 09:55 卖出。三池之间可跨日换股，模拟账户分别计算。', color='#526474')
    with output.open('xb') as stream:
        fig.savefig(stream, format='png', dpi=140)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('study', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    render(json.loads(args.study.read_bytes()), args.output)
