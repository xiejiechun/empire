"""Read thematic research from archived lists, relations and same-session market data."""
from sqlalchemy import text

from .theme_history import equity_history, quotes
from .theme_investment import investment_evidence
from .theme_reference import EL_NINO, INVESTMENT_CHECKS, LINES, WATCH_PEERS


def read_directory(conn):
    day = conn.execute(text('SELECT MAX(business_date) FROM theme_daily')).scalar()
    rows = conn.execute(text('SELECT theme_id,parent_id,name FROM theme_daily WHERE business_date=:day '
                             'ORDER BY display_order,theme_id'), {'day': day}).mappings()
    return {'date': day, 'rows': [dict(r) for r in rows]}


def reference_rows():
    checks = {code: (confirm, revoke) for codes, confirm, revoke in INVESTMENT_CHECKS for code in codes}
    rows = []
    for name, logic, members in LINES:
        originals = {code for code, _ in members}
        rows.extend(dict(category=name, logic=logic, unified_code=code, reason=reason,
                         role='原图标的', peer=None, checks=checks[code]) for code, reason in members)
        for code, (peer, role, reason, confirm, revoke) in WATCH_PEERS.items():
            if peer in originals:
                rows.append(dict(category=name, logic=logic, unified_code=code, reason=reason,
                                 role=role, peer=peer, checks=(confirm, revoke)))
    return rows


def read_topic(conn, theme_id, page):
    day = conn.execute(text('SELECT MAX(trade_date) FROM yuanhang_daily_price')).scalar()
    if theme_id == EL_NINO['theme_id']:
        head, rows = dict(EL_NINO), reference_rows()
        total = len(rows)
        rows = rows[(page-1)*50:page*50]
    else:
        category = None
        source_id = theme_id
        if theme_id == 'ai-overseas':
            scope = conn.execute(text("""
                SELECT d.theme_id,c.category_id FROM theme_detail d
                JOIN theme_category c ON c.theme_id=d.theme_id
                JOIN theme_category p ON p.theme_id=c.theme_id AND p.category_id=c.parent_id
                WHERE d.name='AI硬件' AND p.name='CPU' AND c.name='供货海外'
            """)).one_or_none()
            if scope is None:
                return None
            source_id, category = scope
        head = conn.execute(text('SELECT name,brief,source_updated_at AS source_date,observed_at '
                                 'FROM theme_detail WHERE theme_id=:id'), {'id': source_id}).mappings().first()
        if head is None:
            return None
        head = dict(head, source='开盘啦', theme_id=theme_id)
        scope_filter = ' AND r.category_id=:category' if category is not None else ''
        params = {'id': source_id}
        if category is not None:
            params['category'] = category
            head.update(name='海外链', brief='AI 算力海外供应链观察，成员取自开盘啦「AI硬件 → CPU → 供货海外」分类。')
        total = conn.execute(text('SELECT COUNT(*) FROM theme_stock_reason r WHERE r.theme_id=:id' +
                                  scope_filter), params).scalar_one()
        records = conn.execute(text(f"""
            SELECT r.unified_code,s.name,r.reason,c.name AS category,p.name AS parent,r.category_id
            FROM theme_stock_reason r JOIN theme_stock s USING(theme_id, unified_code)
            LEFT JOIN theme_category c ON c.theme_id=r.theme_id AND c.category_id=r.category_id
            LEFT JOIN theme_category p ON p.theme_id=c.theme_id AND p.category_id=c.parent_id
            WHERE r.theme_id=:id{scope_filter} ORDER BY c.`order`,r.category_id,r.unified_code,r.relation_id
            LIMIT 50 OFFSET :offset
        """), dict(params, offset=(page-1)*50)).mappings()
        rows = [dict(r) for r in records]
    quotes(conn, rows, day)
    history = equity_history(conn, rows, day, EL_NINO["source_date"] if theme_id == EL_NINO["theme_id"] else None)
    news = conn.execute(text("""
        SELECT title,published_at FROM (
            SELECT news_id,title,published_at FROM finance_news WHERE source='sina'
            ORDER BY published_at DESC,news_id DESC LIMIT 1000
        ) recent WHERE LOCATE(:name,title)>0 ORDER BY published_at DESC,news_id DESC LIMIT 4
    """), {'name': head['name']}).mappings()
    report = dict(head=head, date=day, history=history, news=[dict(r) for r in news], rows=rows, total=total)
    if theme_id == EL_NINO['theme_id']:
        report['investment'] = investment_evidence(conn, rows, day, history['days'])
    return report


async def thematic_read(context, theme_id=None, page=1):
    mysql = context.get('mysql.store')

    def read():
        with mysql.read_engine.connect() as conn:
            if theme_id == 'ai-mapping':
                from .overseas_opportunities import read_board
                return read_board(conn)
            if theme_id == 'us-ai-core':
                from .overseas import read_overseas
                return read_overseas(conn)
            return read_directory(conn) if theme_id is None else read_topic(conn, theme_id, page)

    return await mysql.read(read)
