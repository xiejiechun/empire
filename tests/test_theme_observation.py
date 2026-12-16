from sqlalchemy import create_engine

from empire.features.observation_calendar.thematic import read_topic, reference_rows


def test_reference_uses_one_session_and_keeps_missing_quotes():
    with create_engine('sqlite://').connect() as c:
        c.connection.driver_connection.create_function('LOCATE', 2, lambda name, title: title.find(name) + 1)
        c.connection.driver_connection.create_function('SUBSTRING_INDEX', 3, lambda s, sep, n: s.split(sep)[0])
        for ddl in (
            'stock(unified_code TEXT,name TEXT)',
            'yuanhang_daily_price(unified_code TEXT,trade_date TEXT,close REAL)',
            'yuanhang_index_daily_price(index_code TEXT,trade_date TEXT,close REAL)',
            'earnings_report(unified_code TEXT,report_date TEXT,announcement_date TEXT,net_profit REAL,previous_profit REAL,eps REAL,'
            'record_key TEXT,revenue REAL,previous_revenue REAL,operating_cashflow REAL)',
            'trade_calendar(trade_date TEXT,is_trade INTEGER)',
            'yuanhang_limit_member(unified_code TEXT,trade_date TEXT,pool_type TEXT)',
            'finance_news(news_id INTEGER,title TEXT,published_at TEXT,source TEXT,content TEXT)',
        ):
            c.exec_driver_sql('CREATE TABLE '+ddl)
        c.exec_driver_sql("INSERT INTO trade_calendar VALUES ('2026-12-03',1),('2026-12-04',1)")
        c.exec_driver_sql("INSERT INTO stock VALUES ('600737.SH','中粮糖业')")
        c.exec_driver_sql("INSERT INTO finance_news VALUES "
                          "(1,'中粮糖业：产量增加','2026-12-02','sina','旧'),"
                          "(2,'中粮糖业：产销情况','2026-12-04 19:15','sina','本期'),"
                          "(3,'中粮糖业：产量预计回升','2026-12-05','sina','未来'),"
                          "(5,'中粮糖业：回购计划','2026-12-04 20:15','sina','回购'),"
                          "(4,'其他公司：中粮糖业产销','2026-12-04 22:00','sina','误匹配')")
        c.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES ('600737.SH','2026-12-03',10),"
                          "('600737.SH','2026-12-04',11),('000833.SZ','2026-12-03',20)")
        c.exec_driver_sql("INSERT INTO yuanhang_limit_member VALUES ('600737.SH','2026-12-04','limit_up_pool')")
        c.exec_driver_sql("INSERT INTO yuanhang_index_daily_price VALUES ('1B0300','2026-12-03',100),"
                          "('1B0300','2026-12-02',99),('399006','2026-12-04',120)")
        c.exec_driver_sql("INSERT INTO earnings_report(unified_code,report_date,announcement_date,net_profit,previous_profit,eps) VALUES "
                          "('600737.SH','2026-09-30','2026-12-05',999,1,9),"
                          "('600737.SH','2026-06-30','2026-08-01',20,10,1),"
                          "('000833.SZ','2026-03-31','2026-04-20',30,10,1),"
                          "('000833.SZ','2026-09-30',NULL,30,10,1)")
        result = read_topic(c, 'el-nino', 1)
        members = reference_rows()
        assert result['total'] == len({r['unified_code'] for r in members}) == 23
        originals = {r['unified_code']: r for r in members if not r['peer']}
        additions = [r for r in members if r['peer']]
        assert len(originals) == 18 and len({r['category'] for r in additions}) == 5
        assert all(originals[r['peer']]['category'] == r['category'] for r in additions)
        first, second = result['rows'][:2]
        assert first['change_pct'] == 10 and first['limit_up']
        assert second.get('price') is None and result['date'] == '2026-12-04'
        assert result['investment']['benchmark'] == [100, None]
        assert first['earnings']['net_profit'] == 20 and second['earnings'] is None
        assert first['operating_update']['excerpt'] == '本期' and second['operating_update'] is None
        assert first['capital_update']['excerpt'] == '回购' and second['capital_update'] is None
        assert all(len(row['checks']) == 2 for row in result['rows'])
def test_enso_status_uses_confirmations_and_separates_forecasts():
    from empire.features.observation_calendar.theme_history import status_evidence
    assert status_evidence('国家气候中心：本轮厄尔尼诺事件已结束', '')[0] == '已结束'
    assert status_evidence('世界气象组织：预计本轮厄尔尼诺事件已结束', '')[0] is None
    assert status_evidence('气象局尚未宣布本轮厄尔尼诺事件已结束', '')[0] is None
    assert status_evidence('通报', '预测报告指出，本轮厄尔尼诺现象是自1950年有记录以来最强的一次，预计明年减弱。')[0] == '持续中'
    assert status_evidence('去年厄尔尼诺事件已结束', '')[0] is None
    assert status_evidence('通报', '本轮厄尔尼诺现象仍在持续，预计明年结束。')[0] == '持续中'
    assert status_evidence('通报', '本轮厄尔尼诺事件尚未结束。')[0] is None


def test_investment_valuation_uses_only_disclosures_before_close_and_existing_endpoints():
    from datetime import date

    from empire.features.observation_calendar.theme_investment import valuation

    reports = [dict(report_date=p, announcement_date=d, eps=e) for p, d, e in (
        ('2025-09-30', '2025-10-25', 0.5), ('2025-12-31', '2026-04-20', 1),
        ('2026-06-30', '2026-08-20', None), ('2026-09-30', '2026-10-25', 1.5))]
    quotes = [('2026-10-25', 30), ('2026-10-26', 20)]
    today = date(2026, 10, 26)
    assert valuation(quotes, reports, today) == dict(current=10, eps=2, samples=0, median=None)
    assert valuation(quotes[:1], reports, today)['current'] is None
    reports[-1]['eps'] = -2
    assert valuation(quotes, reports, today)['current'] is None


def test_local_archive_retains_confirmed_end_and_marks_old_observations():
    from datetime import date

    from empire.features.observation_calendar.theme_history import climate_bulletins
    with create_engine('sqlite://').connect() as c:
        c.exec_driver_sql('CREATE TABLE finance_news(source TEXT,title TEXT,content TEXT,published_at TEXT,news_id INTEGER)')
        c.exec_driver_sql("INSERT INTO finance_news VALUES ('sina','中国气象局：本轮厄尔尼诺仍在持续','','2026-11-02',1)")
        assert climate_bulletins(c,date(2027,1,1))['state'] == '待更新'
        c.exec_driver_sql("INSERT INTO finance_news VALUES ('sina','国家气候中心：厄尔尼诺事件已经结束','','2027-01-02',2)")
        for n in range(15):
            c.exec_driver_sql("INSERT INTO finance_news VALUES ('sina','世界气象组织：厄尔尼诺展望','','2027-03-01',?)",(n+3,))
        report = climate_bulletins(c,date(2027,4,1))
        assert report['state'] == '已结束' and report['evidence']['news_id'] == 2


def test_history_keeps_suspended_session_and_exact_reference_baseline():
    from empire.features.observation_calendar.theme_history import equity_history
    with create_engine('sqlite://').connect() as c:
        c.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT,is_trade INTEGER)')
        c.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT,trade_date TEXT,close REAL)')
        for day in ('2026-12-04','2026-12-07','2026-12-08'):
            c.exec_driver_sql('INSERT INTO trade_calendar VALUES (?,1)',(day,))
        c.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES ('A','2026-12-04',10),('A','2026-12-08',11)")
        rows=[{'unified_code':'A'}]
        h=equity_history(c,rows,'2026-12-08','2026-12-05')
        assert h['baseline']=='2026-12-04' and rows[0]['closes']==[10,None,11]
        assert rows[0]['base_close']==10

def test_oni_episode_boundaries_and_tail():
    from empire.features.observation_calendar.enso_episodes import episodes
    samples = [44]*2 + [45]*4 + [44] + [45,50,80,65,51] + [44] + [50]*6
    found = episodes([(str(i),v) for i,v in enumerate(samples)])
    assert [(e['start'],e['last'],e['open']) for e in found] == [('7','11',False),('13','18',True)]
    assert found[0]['peak']==0.8


def test_oni_reference_is_contiguous_and_includes_major_warm_episodes():
    import json
    from pathlib import Path

    from empire.features.observation_calendar import enso_episodes as enso
    raw=json.loads(Path(enso.__file__).with_name('oni_reference.json').read_text('utf-8'))
    years=raw['hundredths_by_center_year']
    assert list(map(int,years)) == list(range(1950,int(next(reversed(years)))+1))
    assert all(len(values)==12 for values in list(years.values())[:-1])
    assert 1<=len(list(years.values())[-1])<=12
    events=enso.inventory()['events']
    assert all(len(e['values'])>=5 for e in events)
    assert {'1982-05','1997-05','2014-10','2023-05'}.issubset({e['start'] for e in events})

def test_enso_equity_windows_use_exact_month_end_and_preserve_holes(monkeypatch):
    from calendar import monthrange

    from empire.features.observation_calendar import enso_episodes as enso

    months = ['2026-01','2026-02','2026-03']
    monkeypatch.setattr(enso, 'inventory', lambda: dict(through=months[-1],events=[
        dict(start=months[0],last=months[-1],months=months)]))
    with create_engine('sqlite://').connect() as c:
        c.exec_driver_sql('CREATE TABLE trade_calendar(trade_date TEXT,is_trade INTEGER)')
        c.exec_driver_sql('CREATE TABLE stock(unified_code TEXT,name TEXT)')
        c.exec_driver_sql('CREATE TABLE yuanhang_daily_price(unified_code TEXT,trade_date TEXT,close REAL)')
        for m in range(1,4):
            for d in range(1,monthrange(2026,m)[1]+1):
                if (m,d)!=(2,8):
                    c.exec_driver_sql('INSERT INTO trade_calendar VALUES (?,1)',(f'2026-{m:02d}-{d:02d}',))
        for d,v in [('01-01',10),('01-31',11),('02-28',12),('03-31',13)]:
            c.exec_driver_sql("INSERT INTO yuanhang_daily_price VALUES ('600737.SH',?,?)",('2026-'+d,v))
        event=enso.read_comparison(c)['events'][0]
        assert event['first_session']=='2026-01-01'
        assert [w['last_session'] for w in event['windows']]==['2026-01-31',None,'2026-03-31']
        assert [w['returns'].get('600737.SH') for w in event['windows']]==[10,None,30]

def test_enso_historical_following_points_begin_at_first_subthreshold_season():
    from empire.features.observation_calendar.enso_episodes import episodes
    data=[(str(i),v) for i,v in enumerate([50]*6+[44,20,-13,7]+[50]*5)]
    history,current=episodes(data)
    assert history['following']==[dict(month='6',value=.44),dict(month='7',value=.2),dict(month='8',value=-.13)]
    assert current['open'] and current['following']==[]

def test_overseas_ai_filters_by_full_archived_category_path():
    from empire.desktop_bridge.schemas import ThemeObservation

    topic = ThemeObservation(theme_id='ai-overseas')
    with create_engine('sqlite://').connect() as c:
        for ddl in (
            'theme_detail(theme_id,name,brief,source_updated_at,observed_at)',
            'theme_category(theme_id,category_id,parent_id,name,`order`)',
            'theme_stock_reason(theme_id,unified_code,reason,category_id,relation_id)',
            'theme_stock(theme_id,unified_code,name)', 'stock(unified_code,name)',
            'yuanhang_daily_price(unified_code,trade_date,close)', 'trade_calendar(trade_date,is_trade)',
            'yuanhang_limit_member(unified_code,trade_date,pool_type)',
            'finance_news(news_id,title,published_at,source)',
        ):
            c.exec_driver_sql('CREATE TABLE ' + ddl)
        c.connection.driver_connection.create_function('LOCATE', 2, lambda name, title: title.find(name) + 1)
        c.exec_driver_sql("INSERT INTO theme_detail VALUES ('9','AI硬件','','2026-12-04',NULL)")
        c.exec_driver_sql("INSERT INTO theme_category VALUES ('9','a',NULL,'CPU',1),('9','b','a','供货海外',1),"
                          "('9','c',NULL,'其他',2),('9','d','c','供货海外',1)")
        c.exec_driver_sql("INSERT INTO theme_stock_reason VALUES ('9','A','海外供货','b',1),('9','B','其他','d',2)")
        c.exec_driver_sql("INSERT INTO theme_stock VALUES ('9','A','甲'),('9','B','乙')")
        report = read_topic(c, topic.theme_id, topic.page)
        assert report['head']['name'] == '海外链' and report['total'] == 1
        assert [(r['unified_code'], r['reason']) for r in report['rows']] == [('A', '海外供货')]
        assert read_topic(c, topic.theme_id, 2)['rows'] == []
        assert read_topic(c, '9', 1)['total'] == 2
        c.exec_driver_sql("DELETE FROM theme_category WHERE category_id='b'")
        assert read_topic(c, topic.theme_id, 1) is None

def test_overseas_common_dates_keep_missing_closes_and_source_anomaly():
    from empire.features.observation_calendar.overseas import read_overseas
    from empire.features.us_ai.api import PRODUCTS
    with create_engine('sqlite://').connect() as conn:
        conn.exec_driver_sql('CREATE TABLE us_ai_daily_price(unified_code TEXT,trade_date TEXT,open REAL,high REAL,low REAL,close REAL)')
        conn.exec_driver_sql("INSERT INTO us_ai_daily_price VALUES ('UNQQNVDA','2026-12-03',10,11,9,12),"
                             "('UNQQAMD','2026-12-04',20,21,19,20)")
        result = read_overseas(conn)
        assert result['days'] == ['2026-12-03','2026-12-04']
        members = {r['symbol']: r for r in result['rows']}
        assert members.keys() == PRODUCTS.keys()
        assert members['NVDA']['closes'] == [12, None]
        assert members['NVDA']['warnings'] == ['2026-12-03']
        assert members['AMD']['closes'] == [None, 20]

def test_overseas_links_require_specific_symbol_and_current_source_text():
    from empire.features.observation_calendar.overseas_mapping import (
        PATHS,
        current_evidence,
        map_paths,
        pair_is_current,
    )
    from empire.features.us_ai.api import PRODUCTS
    assert {s for p in PATHS for s in p["symbols"]} == PRODUCTS.keys()
    for path in PATHS:
        assert {s for link in path["links"] for s in link["symbols"]} == set(path["symbols"])
    links = [link for p in PATHS for link in p["links"]]
    with create_engine('sqlite://').connect() as c:
        for ddl in ('theme_detail(theme_id INT,name TEXT,source_updated_at TEXT)',
                    'theme_stock(theme_id INT,unified_code TEXT,name TEXT)',
                    'theme_stock_reason(theme_id INT,unified_code TEXT,relation_id INT,category_id INT,reason TEXT,updated_at TEXT)',
                    'theme_category(theme_id INT,category_id INT,parent_id INT,name TEXT)'):
            c.exec_driver_sql('CREATE TABLE '+ddl)
        c.exec_driver_sql("INSERT INTO theme_detail VALUES (1,'AI硬件','2026-12-02')")
        c.exec_driver_sql("INSERT INTO theme_stock VALUES (1,'603228.SH','景旺电子')")
        c.exec_driver_sql("INSERT INTO theme_category VALUES (1,1,NULL,'PCB相关'),(1,2,1,'PCB产品')")
        c.exec_driver_sql("INSERT INTO theme_stock_reason VALUES (1,'603228.SH',1,2,"
                          "'公司是全球主要的服务器 PCB 制造商之一，是英伟达的合格供应商，并且已经实现对英伟达的批量供货',NULL)")
        assert pair_is_current(c,'NVDA','603228.SH') and not pair_is_current(c,'TSM','603228.SH')
        paths = map_paths(current_evidence(c,links))
        pcb = next(p for p in paths if p['name']=='算力板与封装基板')
        assert list(pcb['members']['NVDA']) == ['603228.SH'] and not pcb['members']['TSM']
        assert not pair_is_current(c,'GOOGL','603228.SH')  # A different topic must support this edge.
        c.exec_driver_sql("UPDATE theme_stock_reason SET reason='该公司目前没有对英伟达批量供货'")
        assert not pair_is_current(c,'NVDA','603228.SH')
        assert all(not rows for p in map_paths(current_evidence(c,links)) for rows in p['members'].values())


def test_overseas_next_open_uses_strict_calendar_and_preserves_holiday_sessions():
    from datetime import date, timedelta

    from empire.features.observation_calendar.overseas_pair import aligned_windows, market_series
    days = [date(2026, 12, 4)+timedelta(days=i) for i in range(8)]
    us = market_series([days[i] for i in (0, 3, 4, 5, 6, 7)], {
        days[i]: [10, 12, 9, 11] for i in (0, 3, 4, 5, 6, 7)})
    calendar = dict(zip(days, [1, 0, 0, 1, 0, 0, 1, 1], strict=True))
    cn = market_series([d for d in days if calendar[d]], {days[0]: [9, 11, 9, 10],
                                                           days[3]: [11, 13, 10, 12]})
    out = aligned_windows(us, cn, calendar, days[-1])
    follow = out['following']
    assert [x['us']['day'] for x in follow if x['us']] == list(us)[:-1]
    assert [x['us']['day'] for x in out['pending']] == [days[-1]]
    assert not out['pending'][0]['paired'] and out['pending'][0]['cn'] is None
    assert [x['cn']['day'] for x in follow if x['cn']] == list(cn)
    friday = next(x for x in follow if x['us'] and x['us']['day']==days[0])
    assert friday['cn']['day']==days[3] and friday['paired']
    assert round(friday['cn']['gap'])==10
    holiday = [x for x in follow if x['target']==days[6]]
    assert len(holiday)==3 and not any(x['paired'] for x in holiday)
    assert follow[-1]['us']['day'] == days[-2] and follow[-1]['cn']['day'] == days[-1]
    assert out['same'][0]['us']['day']==out['same'][0]['cn']['day']
    del calendar[days[1]]
    unknown = aligned_windows(us,cn,calendar,days[-1])['following']
    assert next(x for x in unknown if x['us'] and x['us']['day']==days[0])['cn'] is None


def test_overseas_pair_invalid_and_missing_quotes_break_return_baseline():
    from empire.features.observation_calendar.overseas_pair import market_series
    result = market_series(range(5), {0:[10,12,9,11], 1:[10,11,9,12], 2:[10,12,9,11], 4:[10,12,9,11]})
    assert not result[1]['valid'] and result[1]['ohlc']==[10,11,9,12]
    assert result[2]['change'] is None and result[4]['gap'] is None
