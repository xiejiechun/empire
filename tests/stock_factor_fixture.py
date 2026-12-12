def create_factor_sources(conn):
    conn.exec_driver_sql('CREATE TABLE yuanhang_capital(unified_code TEXT, capital_kind TEXT, '
                         'effective_date TEXT, shares REAL, PRIMARY KEY(unified_code, capital_kind, effective_date))')
    conn.exec_driver_sql('CREATE TABLE margin_daily(unified_code TEXT, trade_date TEXT, financing_buy REAL, '
                         'market_turnover REAL, lending_sell REAL, market_volume REAL, PRIMARY KEY(unified_code, trade_date))')
