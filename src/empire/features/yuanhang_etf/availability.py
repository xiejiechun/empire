"""Positive prelisting evidence after a validated empty native ETF history."""
import re
from datetime import date

from empire.plugins.collectors.support import wait_for_capacity
from empire.sources import fund_announcements as notices
from empire.sources.pdf_download import PdfDownloads


def listing_date(text, code, market):
    # Preserve the boundary before the following numbered paragraph. Removing
    # whitespace first can turn "562720\n4、" into a different seven-digit code.
    codes = set(re.findall(r'(?:基\s*金|证\s*券)\s*代\s*码\s*[：:]?\s*([0-9]{6})(?![0-9])', text))
    text = re.sub(r'\s+', '', text)
    exchanges = set(re.findall(r'上市交易(?:的证券)?交易所[：:]?(上海|深圳)证券交易所', text))
    expected = {'USHJ': '上海', 'USZJ': '深圳'}.get(market)
    dates = {date(int(y),int(m),int(d)).isoformat() for y,m,d in re.findall(
        r'(?:上市交易日期|上市日期|上市时间)[：:]?([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日', text)}
    if codes != {code[:6]} or exchanges != {expected} or len(dates) != 1:
        raise ValueError(code+' ETF上市公告缺少精确代码、交易所或唯一日期证明')
    listed = dates.pop()
    if not '1990-01-01' <= listed <= '2049-12-31':
        raise ValueError(code+' ETF上市日期超出已声明范围')
    return listed


class ListingProof(PdfDownloads):
    def __init__(self, collector):
        self.http, self.ingest, self.records = collector.http, collector.ingest, collector.records
        self.stats, self.project_id = collector.stats, collector.project_id
        self.request_retries = collector.request_retries
        self.referer, self.domains = 'https://fundf10.eastmoney.com/', ('eastmoney.com','dfcfw.com')

    async def prelisting(self, code, market, through, reservation):
        seen, total, previous = set(), None, ''
        candidates = []
        for page in range(1,4):
            await wait_for_capacity(self.ingest,self.stats)
            response = await self.http.request('GET', notices.URL,
                params=dict(fundcode=code[:6],pageIndex=page,pageSize=100,type=0),
                headers={'User-Agent':'Mozilla/5.0','Referer':self.referer},
                allowed_domains=('eastmoney.com',),project_id=self.project_id,
                policy=self.http.response_policy('generic'),reservation=reservation,max_retries=self.request_retries)
            try:
                count, rows = notices.parse(response.content,code,page,0)
            finally:
                response.close()
            if total is not None and count != total:
                raise ValueError('ETF上市公告索引总数变化')
            total = count
            for row in rows:
                if (row['notice_id'] in seen or previous and previous < row['announced_date']):
                    raise ValueError('ETF上市公告索引重复或跨页重排')
                seen.add(row['notice_id'])
                previous = row['announced_date']
                # Later reminder notices often omit the exchange/date fields.
                # Only the formal listing announcement book can prove them.
                if '上市交易公告书' in row['title'] and row['announced_date'] <= through:
                    candidates.append(row)
            if candidates or len(seen) == total:
                break
        if not candidates:
            raise ValueError(code+' 日K空响应没有截止日前可靠上市公告证明')
        notice = max(candidates,key=lambda row:(row['announced_date'],row['notice_id']))
        body = await self.body(code,notice,reservation)
        listed = listing_date(body,code,market)
        if listed <= through:
            raise ValueError(code+' 已上市ETF日K空响应与当前行情矛盾，保留断点')
        return dict(code=code,listing_date=listed,through=through,notice_id=notice['notice_id'],
                    announced_date=notice['announced_date'],status='deferred_prelisting')
