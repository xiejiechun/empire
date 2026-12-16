# 多档冲高、低开风险与次晨卖点

## 2026-12-16 回放前登记

本轮复用[上轮三段回放](overnight-contrast.md)的 14:50 候选、收盘委托和次晨双模型，分别检验 2%、2.5%、3%、3.5%、4%、4.5%、5%、5.5%、6% 和 8%。三段行情都已看过。研究区分信号日 09:35 涨幅至少 3% 的原有入池条件与次晨前十分钟的目标，固定原候选以单独检验次晨阈值。

- 逐股复核次日 09:30:00 至 09:39:59 最新成交价快照、缺段、开盘竞价、首个达到各档的有效买一。涨幅相对除权参考前收，以整数分比较。正例只需实际观察到，未触及且最大行情间隔超过 60 秒记未知。对照目标股票所有模拟买单，不用次晨可交易性筛选。
- 14:50 预测只使用此前 20 个完整日 K、截至当时分时量价和市场上涨比例。按此前最多 60 日已揭晓资料、交易日等权，逐日拟合各档触及与竞价低开至少 2% 的岭回归分数。每段预热 20 个交易日，包含市场条件未通过日的历史强势股。比较各档第一名，主选法为十档分数等权平均后减低开风险分数，另看等权平均以及仅在预测低开风险不高于历史均值时买入原涨幅第一。分数打平保留原涨幅排序。未知标签逐项排除。所有选法均保留原 14:57:40 复核、14:58 限价、买不到不替补、次晨动态卖出。
- 固定原买单，分别在各档首次出现有效买一时发卖出指令，并与原双模型较早者优先。五档逐帧检查，手动延迟 30 秒，另测 60 秒和单边 5 基点。再看每分钟观察买一达到对应档后，回落且双模型确认才提前卖出。原双模型始终优先执行已发出的指令，最迟 09:54 发起，09:55:00 截止。另测过去 60 个评估日中对原目标已知净改善最高的逐帧档位，至少 20 日观察后才可启用，整段无改善时保留原卖法。每次选择只读已结束的早盘。
- 基准为涨幅第一加原动态卖出。每段本金 10 万元，固定 2 万元名额。报告实际成交、净损益、回撤、未结算、同日差额及去最有利三日。单一档位的样本内最大收益只作观察。各段扣费后均改善且去极端和延迟后仍能保持，才考虑继续验证。

## 看到三段次晨分档后追加

单独检查信号日 09:35 入池涨幅门槛。用保留了完整候选的原 forward 后段，补做 09:35 涨幅从 2% 到不足 3% 的候选复核和买卖，把 2%、2.5%、3%、3.5%、4%、4.5%、5%、5.5%、6%、8% 都作为入池下限。14:50 至少涨 7%、当时未涨停、涨幅第一与次晨双模型保持一致。对比每档有交易的日数、换股、未结算、净收益、最大回撤和去最佳三日。此项只改变入池范围。

后段 09:35 入池下限为 3.5% 时，比 3% 多赚 967.80 元，换了 6 天目标。追加用前两段原始 3% 面板核对 3.5% 及以上的下限。因原面板只含 3% 起的股票，前两段不报告更低下限。检查差额是否受单个换股日主导。

## 复跑与核对

[三段结果与分档图](evidence/overnight-thresholds-20261216.md) · [逐帧回放](../scripts/overnight/threshold_tape.py) · [逐日训练](../scripts/overnight/threshold_model.py) · [提前卖出](../scripts/overnight/threshold_exits.py) · [汇总和明细](../scripts/overnight/threshold_study.py) · [选股日分档](../scripts/overnight/threshold_entry.py)

在项目根目录用 Python 3.12 运行。输入是[上一轮的联合面板和对应研究结果](overnight-contrast.md#复跑方法)。三个阶段各运行一遍，每次使用新的输出名。下面的示例用后段输入。逐帧回放及扩展面板读取程序目录配置的 MySQL，支持显式 `--config`，只读事务。其余计算离线运行。示例用本机独立研究目录的 NumPy 2.5.5，解释器已安装时也可直接用 `-m` 运行分析模块。

```powershell
$py = '.\.venv\Scripts\python.exe'
$panel = 'build/overnight-joint-panel-recent-checked-20261216.json'
$previous = 'build/overnight-joint-study-recent-events-20261216.json'
& $py -X utf8 -m scripts.overnight.threshold_tape $panel --output build/threshold-tape-new.json
$runner = @'
import os, runpy, sys
from pathlib import Path
os.environ['OPENBLAS_NUM_THREADS'] = '1'
sys.path.insert(0, str(Path('build/overnight-figure-libs-20261213').resolve()))
module = sys.argv.pop(1)
runpy.run_module(module, run_name='__main__')
'@
$runner | & $py -X utf8 - scripts.overnight.threshold_study $panel build/threshold-tape-new.json $previous --output build/threshold-study-new.json --csv build/threshold-study-new.csv
```

其他阶段将输入文件名里的 `recent` 改为 `winter` 或 `early`。脚本检查两份研究结果与面板的 SHA-256 关联，逐日核对原候选、开盘量价、3% 标签与已买入股票的截止退出。次晨十分钟报价的最大间隔从 09:30:00 算至 09:40:00，统计只用窗口内有有效价格和股数的快照。卖出触发另用可卖盘口，实际成交扣除费用和滑点。

### 选股日 09:35 的独立试验

```powershell
& $py -X utf8 -m scripts.overnight.joint_panel build/overnight-forward-update-20261215.json --opening-floor-bps 200 --output build/threshold-wide-new.json
$runner | & $py -X utf8 - scripts.overnight.threshold_entry build/threshold-wide-new.json $previous --output build/threshold-entry-new.json --csv build/threshold-entry-new.csv
```

原有 3% 面板输入 `threshold_entry` 时，直接把第二条命令的 `build/threshold-wide-new.json` 替换为 `$panel`，并使用对应时期的 `$previous`。仅计算已覆盖的 3% 及以上下限。2% 扩展面板专供入池分档使用。每次重新训练相同次晨卖出模型，并核对原 3% 候选、目标、委托、成交及卖出结果。扩展查询仍用同一套当日盘口检查，原报告未记录复核结果的新增候选按当时五档重做复核。

### 计算细节

- 使用[上轮 11 个量价和日 K 因子](overnight-contrast.md)，加 14:50 涨幅、09:35 涨幅、前日实体、前日上影比例和市场上涨比例。前二十日中位量与当日成交股数用于相对量，两个量比入模取以 2 为底的对数。所有买入预测使用信号时点已知信息。卖出引用[原双模型](overnight-neural.md#数据边界)。
- 每档按前面已结束的早盘单独训练 0/1 标签。历史单日内有效标的等权，日和日等权，权重和为 1。按当次训练样本均值和标准差归一化，截距不惩罚，最小化加权均方误差加斜率平方和。无有效训练数据的标签给全部候选相同分数。分数用于排序，可超出 0 至 1，未经概率校准。低开标签来自 09:25 起一分钟内的实际竞价成交价，缺失时不加该标签。风险过滤将涨幅第一的低开分数与同一窗口训练标签的日均发生率比较。所有换股或空仓均于 14:50 冻结。
- 逐帧触发按买一价格、五档有效性、停牌、涨跌停检查。只在原动态指令前抢先发出，随后独立模拟 30 秒、60 秒响应和提高滑点。分钟确认沿用[上轮回落加双确认](overnight-contrast.md)，买一每分钟检查到 09:39:30，回落判断到 09:49:30。滚动选档取此前最多 60 个评估日内各档都可结算的同一组日期，含空仓，满 20 个评估日后启用。按扣费后累计改善从高到低，正改善平分选较低档，改善非正沿用原卖法。
- 统计只在市场条件通过时做候选诊断。每档在当日同交易所同上市板块、14:50 涨幅差至多 1 个百分点的冲高与未冲高股中，依差值从小到大匹配，单档每天一只股票至多使用一次，跨档可重复。匹配只用于事后解释。区间沿用[五日块重采样](overnight-adaptive.md#输出)，剔除未知日时明确标为共同可比样本。

### 如何读取结果

- `threshold_tape` 的 `days[].observations` 按股票记录竞价、触及标签、各档首次买一及对应延迟后的五档撮合。档位单位为基点，250 代表 2.5%。`coverage` 列出重读范围和缺失情况。
- `threshold_study` 的 `buy` 为原目标、各档单独预测、十档等权、扣低开风险及过滤空仓的账户。对应键为 `leader`、各档基点、`average`、`adjusted`、`gate`。`levels` 为触及、同日配对、AUC 和账户实际兑现。`sell` 为逐帧触发 `touch`、回落确认 `confirmed` 加档位，及滚动选择 `rolling`。逐日记录含训练窗、权重、分数、买入目标和原账本，`changes` 只记录更早发出指令的卖点，其余复用原卖法。
- `stats.full` 用常规成本，`slow` 和 `slip` 分别为 60 秒和单边 5 基点。`net_fen` 和 `drawdown` 在存在未结算时留空，`realized` 为已结算金额。`known_delta` 取两种方法都已知的日期，`missing` 记录无法比较的日期。信号日分档结果按 `levels` 读取，单位相同。
- 两个 CSV 均按信号日和档位输出一行，净损益和金额为分，股数为股。跨档是同一组日期的多种假设，不能把各档损益累加。次晨分档 CSV 中，原目标和合成规则在同日各档重复，选定某档再汇总。买一达标时间可晚于原动态退出，按实际使用的较早指令看可执行时间与成交时间。
