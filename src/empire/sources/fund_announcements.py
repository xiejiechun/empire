"""One source contract for exact-fund announcement pages and PDF addresses."""
import json
import re
from datetime import date

URL = 'https://api.fund.eastmoney.com/f10/JJGG'
ARTICLE = re.compile(r'AN[0-9]{18}')


def notice_url(code, identity):
    if not re.fullmatch(r'[0-9]{6}\.(SH|SZ)', code):
        raise ValueError('ETF公告证券身份无效')
    if identity is None:
        return f'https://fundf10.eastmoney.com/fhsp_{code[:6]}.html'
    if not isinstance(identity, str) or not ARTICLE.fullmatch(identity):
        raise ValueError('ETF公告ID无效')
    return f'http://pdf.dfcfw.com/pdf/H2_{identity}_1.pdf'


def parse(raw, code, page, category):
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ValueError('ETF来源未返回合法JSON') from exc
    if not isinstance(data, dict):
        raise ValueError('ETF公告分页结构无效')
    total = data.get('TotalCount')
    if isinstance(total, str) and re.fullmatch('[0-9]+', total):
        total = int(total)
    if type(total) is not int or not 0 <= total <= 10000:
        raise ValueError('ETF分页上限无效')
    rows = data.get('Data')
    if (data.get('ErrCode') != 0 or data.get('PageIndex') != page
            or data.get('PageSize') != 100 or data.get('Expansion') != category):
        raise ValueError('ETF公告分页身份错误')
    if not isinstance(rows, list) or len(rows) != min(100, max(0, total-(page-1)*100)):
        raise ValueError('ETF公告分页缺行或截断')
    result, keys = [], set()
    for row in rows:
        identity, stamp = row['ID'], row['PUBLISHDATEDesc']
        if not isinstance(stamp, str) or date.fromisoformat(stamp).isoformat() != stamp:
            raise ValueError('ETF公告日期无效')
        if (row['FUNDCODE'] != code[:6] or not ARTICLE.fullmatch(identity)
                or identity in keys or not isinstance(row['TITLE'], str) or len(row['TITLE']) > 1024):
            raise ValueError('ETF公告证券、ID或正文身份错误')
        keys.add(identity)
        result.append(dict(notice_id=identity, announced_date=stamp, title=row['TITLE']))
    if any(a['announced_date'] < b['announced_date'] for a,b in zip(result,result[1:])):
        raise ValueError('ETF公告日期乱序')
    return total, result
