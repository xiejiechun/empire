"""Price observations after signal formation, shared by screening and factor studies."""


from .factor_formula import valid_price


def observation_window(window, *, security='f.unified_code', exit_date=':exit_day'):
    """Return the number of forward sessions, price expression and optional exit join."""
    if window == 'open_to_open':
        return (2, f"CASE WHEN {valid_price('f')} AND f.volume_shares>0 AND {valid_price('x')} AND x.volume_shares>0 "
                'THEN 100.0*(x.open-f.open)/f.open END',
                f' LEFT JOIN yuanhang_daily_price x ON x.unified_code={security} AND x.trade_date={exit_date}')
    if window == 'intraday':
        return 1, f"CASE WHEN {valid_price('f')} AND f.volume_shares>0 THEN 100.0*(f.close-f.open)/f.open END", ''
    raise ValueError('未知收益观察区间')
