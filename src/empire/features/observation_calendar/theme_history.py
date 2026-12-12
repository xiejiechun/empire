"""Read dated ENSO bulletins syndicated by the local news archive and aligned stock history."""
import re
from datetime import date, datetime, timedelta

from sqlalchemy import bindparam, text

from empire.core.time import CHINA

# Only accept an unqualified observation in a present-event clause. Forecasts and
# historical comparisons stay visible as quotations but cannot close the event.
ENDED = re.compile(r'^(?:(?:监测(?:结果)?显示|确认|宣布)[，：:]?)?(?:目前|当前)?(?:本轮|此次|本次)?厄尔尼诺(?:现象|事件)?(?:已经|现已|已|正式)(?:正式)?结束[。！，,；;\s]*$')
ACTIVE = re.compile(r'(?:本轮厄尔尼诺(?:现象|事件)?是自[^。；，]{1,30}以来最强的一次|'
                    r'(?:目前|当前|本轮|本次)厄尔尼诺(?:事件|现象)?(?:仍在持续|正在持续|仍在发展))')


def status_evidence(title, content):
    body = re.sub(r'^【[^】]*】', '', content)
    statements = re.split(r'[。！？；\n]', title+'。'+body)
    for original in statements:
        statement = original
        if re.search(r'辟谣|不实|并非|否认|不能确认|尚不能|无法确认|未确认|未宣布|尚未宣布|并未宣布|否定', statement):
            continue
        statement = statement.replace('预测报告指出', '报告指出')
        if re.search(r'预计|可能|预测|预期|尚未|并未|是否|如果|曾于|去年|上一轮', statement):
            # Keep a preceding independently stated observation only when the
            # forecast starts a new clause after it.
            statement = re.split(r'[，,](?:预计|预测|预期)', statement)[0]
            if re.search(r'预计|可能|预测|预期|尚未|并未|是否|如果|曾于|去年|上一轮', statement):
                continue
        clause = re.split(r'[:：]|(?:监测显示|报告指出|宣布|确认)[，：:]?', statement)[-1].strip()
        if ENDED.fullmatch(clause):
            return '已结束', original.strip()
        if ACTIVE.search(clause):
            return '持续中', original.strip()
    return None, None


def climate_bulletins(conn, today):
    # Anchor to this event's formation. The newest eligible publications are read
    # from the source/date index; fetch full text only for qualifying headlines.
    rows = conn.execute(text("""
        SELECT title,SUBSTR(content,1,1600) AS content,published_at,news_id FROM finance_news
        WHERE source='sina' AND published_at>=:start AND published_at<:until
          AND (title LIKE '%厄尔尼诺%' OR title LIKE '%ENSO%')
          AND (title LIKE '%世界气象组织%' OR title LIKE '%国家气候中心%'
               OR title LIKE '%中国气象局%' OR title LIKE '%美国气候预测中心%')
        ORDER BY published_at,news_id
    """), dict(start='2026-09-01', until=(today+timedelta(days=1)).isoformat())).mappings()
    reports = [dict(r) for r in rows]
    for r in reports:
        r['state'], r['matched'] = status_evidence(r['title'], r['content'])
    # This topic follows the 2026 episode. Preserve its first confirmed ending
    # when later bulletins discuss another event or leave the display window.
    ending = next((r for r in reports if r['state'] == '已结束'), None)
    reports.reverse()
    evidence = ending or next((r for r in reports if r['state']), None)
    state = evidence['state'] if evidence else '待确认'
    if evidence and state != '已结束':
        age = (today-date.fromisoformat(str(evidence['published_at'])[:10])).days
        if age > 45:
            state = '待更新'
    outlook = None
    for r in reports:
        body = re.sub(r'^【[^】]*】', '', r['content'])
        sentence = next((s.strip() for s in re.split(r'[。！？]', body)
                         if '厄尔尼诺' in s and ('概率' in s or '可能性' in s)
                         and re.search(r'预测|预计|展望', s)), None)
        if sentence:
            outlook = dict(text=sentence, published_at=r['published_at'], title=r['title'])
            break
    return dict(state=state, evidence=evidence, outlook=outlook, reports=reports[:12])


def equity_history(conn, rows, day, reference_day=None):
    if not day or not rows:
        return dict(days=[], baseline=None)
    days = list(reversed(conn.execute(text('SELECT trade_date FROM trade_calendar WHERE is_trade=1 '
                                           'AND trade_date<=:day ORDER BY trade_date DESC LIMIT 60'),
                                      {'day': day}).scalars().all()))
    if not days:
        return dict(days=[], baseline=None)
    baseline = None
    if reference_day:
        baseline = conn.scalar(text('SELECT MAX(trade_date) FROM trade_calendar WHERE is_trade=1 '
                                    'AND trade_date<=:anchor'), {'anchor': reference_day})
    query = text("""
        SELECT unified_code,trade_date,close FROM yuanhang_daily_price WHERE unified_code IN :codes
          AND (trade_date BETWEEN :first AND :day OR trade_date=:baseline)
    """).bindparams(bindparam('codes', expanding=True))
    quotes = {(code, d): close for code, d, close in conn.execute(query, dict(
        codes=sorted({r['unified_code'] for r in rows}), first=days[0], day=day, baseline=baseline))}
    for row in rows:
        code = row['unified_code']
        row['closes'] = [quotes.get((code, d)) for d in days]
        row['base_close'] = quotes.get((code, baseline)) if baseline and baseline <= day else None
    return dict(days=days, baseline=baseline)


def read_climate(context):
    mysql = context.get('mysql.store')

    def read():
        with mysql.read_engine.connect() as conn:
            return climate_bulletins(conn, datetime.now(CHINA).date())

    return mysql.read(read)


def quotes(conn, rows, day):
    if not rows:
        return
    codes = sorted({row['unified_code'] for row in rows})
    names_query = text('SELECT unified_code,name FROM stock WHERE unified_code IN :codes').bindparams(
        bindparam('codes', expanding=True))
    names = dict(conn.execute(names_query, {'codes': codes}).all())
    previous = conn.execute(text('SELECT MAX(trade_date) FROM trade_calendar '
                                 'WHERE is_trade=1 AND trade_date<:day'), {'day': day}).scalar()
    query = text("""
        SELECT p.unified_code,p.close AS price,
               100.0*(p.close- b.close)/NULLIF(b.close,0) AS change_pct,
               lim.unified_code IS NOT NULL AS limit_up
        FROM yuanhang_daily_price p
        LEFT JOIN yuanhang_daily_price b ON b.unified_code=p.unified_code AND b.trade_date=:previous
        LEFT JOIN yuanhang_limit_member lim ON lim.unified_code=p.unified_code AND lim.trade_date=:day
            AND lim.pool_type='limit_up_pool'
        WHERE p.trade_date=:day AND p.unified_code IN :codes
    """).bindparams(bindparam('codes', expanding=True))
    data = {r['unified_code']: r for r in conn.execute(query, dict(codes=codes, day=day,
                                                                   previous=previous)).mappings()}
    for row in rows:
        if row['unified_code'] in names:
            row['name'] = names[row['unified_code']]
        if quote := data.get(row['unified_code']):
            row.update(quote)
