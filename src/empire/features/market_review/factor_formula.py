"""Compile the bounded formula language used by all local factor queries."""
import ast
import math
from dataclasses import dataclass

FIELDS = {'O': 'open', 'H': 'high', 'L': 'low', 'C': 'close', 'V': 'volume_shares', 'A': 'amount_yuan'}
WINDOWS = {'VMA': 'volume_shares', 'AMA': 'amount_yuan', 'HMAX': 'high', 'CREF': 'close',
           'CMA': 'mean_close', 'RANGEMA': 'range_pct'}
CAPITAL = {'FLOAT_SHARES': 'circulating', 'TOTAL_SHARES': 'total'}
PREVIOUS_MARGIN = {'PREV_FIN_BUY': 'financing_buy', 'PREV_AMOUNT': 'market_turnover',
                   'PREV_LEND_SELL': 'lending_sell', 'PREV_VOLUME': 'market_volume'}
OPERATORS = {ast.Add: '+', ast.Sub: '-', ast.Mult: '*'}


@dataclass(frozen=True)
class CompiledFormula:
    sql: str
    windows: set[tuple[str, int]]
    parameterized: bool
    previous_margin: bool
    capital: bool

    @property
    def lookback(self):
        return max((n for _, n in self.windows), default=int(self.previous_margin))


def valid_price(alias):
    return (f'({alias}.low > 0 AND {alias}.open BETWEEN {alias}.low AND {alias}.high '
            f'AND {alias}.close BETWEEN {alias}.low AND {alias}.high)')


def aggregate(field, value):
    return ('MAX' if field == 'high' else 'AVG') + '(' + value + ')'


def window_input(field):
    if field in ('volume_shares', 'amount_yuan'):
        return 'p.' + field
    value = {'mean_close': 'p.close', 'close': 'p.close', 'high': 'p.high',
             'range_pct': '100.0 * (p.high - p.low) / p.open'}[field]
    return f"(CASE WHEN {valid_price('p')} THEN {value} END)"


def margin_join(code, previous_day):
    return f' LEFT JOIN margin_daily m ON m.unified_code={code} AND m.trade_date={previous_day}'


def compile_formula(source, period):
    try:
        root = ast.parse(source.strip(), mode='eval')
    except (SyntaxError, ValueError):
        raise ValueError('公式语法错误，请检查括号和运算符') from None
    nodes = list(ast.walk(root))
    if len(nodes) > 64:
        raise ValueError('公式过长，请减少运算项')
    windows = set()

    def translate(node):
        if isinstance(node, ast.Name):
            if node.id in FIELDS:
                return 'q.' + FIELDS[node.id]
            if node.id in CAPITAL:
                kind = CAPITAL[node.id]
                return ("(SELECT cap.shares FROM yuanhang_capital cap WHERE cap.unified_code=q.unified_code "
                        f"AND cap.capital_kind='{kind}' AND cap.effective_date<=q.trade_date "
                        "ORDER BY cap.effective_date DESC LIMIT 1)")
            if node.id in PREVIOUS_MARGIN:
                return 'm.' + PREVIOUS_MARGIN[node.id]
            if node.id == 'N':
                return str(period)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and abs(node.value) <= 1e9:
            if math.isfinite(node.value):
                return str(float(node.value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            sign = '-' if isinstance(node.op, ast.USub) else ''
            return f'({sign}{translate(node.operand)})'
        if isinstance(node, ast.BinOp):
            left, right = translate(node.left), translate(node.right)
            if isinstance(node.op, ast.Div):
                return f'(1.0 * {left} / NULLIF({right},0))'
            if type(node.op) in OPERATORS:
                return f'({left} {OPERATORS[type(node.op)]} {right})'
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in WINDOWS
                and not node.keywords and len(node.args) == 1 and isinstance(node.args[0], ast.Name)
                and node.args[0].id == 'N'):
            field = WINDOWS[node.func.id]
            windows.add((field, period))
            return f'hist.{field}_{period}'
        raise ValueError('公式仅支持已登记的行情、股本、前一交易日两融字段、数字、N、四则运算和已登记的窗口函数')

    names = {n.id for n in nodes if isinstance(n, ast.Name)}
    sql = translate(root.body)
    if names & {'O', 'H', 'L', 'C'}:
        sql = f"CASE WHEN {valid_price('q')} THEN {sql} END"
    return CompiledFormula(sql, windows, 'N' in names, bool(names & PREVIOUS_MARGIN.keys()),
                           bool(names & CAPITAL.keys()))
