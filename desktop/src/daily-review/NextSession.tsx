import { Alert } from 'antd';
import type { MarketData } from './useMarket';

const missing = '缺少数据来源';

function leaders({ ladder }: MarketData) {
  const height = ladder.height;
  if (height == null) return missing;
  if (height === 0) return '本日无涨停，观察次日是否出现首板。';
  const stocks = height === 1 ? ladder.first_boards : ladder.groups?.find(group => group.height === height)?.stocks;
  if (!stocks?.length) return missing;
  const names = stocks.slice(0, 4).map(stock => stock.name || stock.unified_code).join('、');
  const targets = stocks.length > 4 ? names + '等' + stocks.length + '只' : names;
  return targets + '本日' + height + '板，观察次日能否收盘晋级' + (height + 1) + '板。';
}

function firstBoards({ ladder }: MarketData) {
  if (ladder.unverified?.length || !ladder.first_boards) return missing;
  const count = ladder.first_boards.length;
  return count ? '跟踪本日' + count + '只首板，次日收盘核对其中有多少只晋级二板。' : '本日无首板，次日无一进二观察样本。';
}

function sectorFlow({ capital }: MarketData) {
  const rows = capital.sectors.inflow;
  if (!rows) return missing;
  if (!rows.length) return '本日已覆盖行业中无净流入板块。';
  const sector = rows[0];
  return sector.name + '在已覆盖行业中净流入居首，观察次日是否继续净流入。按当前成分股回看，覆盖' + sector.covered_count + '/' + sector.member_count + '只。';
}

export default function NextSession({ data, loading, error }: { data?: MarketData; loading: boolean; error: string }) {
  const ready = data?.status === 'closed' && data.next_date && data.next_date > data.date;
  return <div aria-busy={loading}>
    {error && <Alert type="warning" title={data ? '刷新失败，保留同日观察清单' : '观察清单读取失败'} />}
    {ready ? <div className="review-judgments">
      {Object.entries({ '最高板': leaders(data), '首板接力': firstBoards(data), '行业资金': sectorFlow(data) }).map(([label, value]) =>
        <article key={label}><span>{label}</span><div>{value}</div></article>)}
    </div> : <p className="review-missing">{loading ? '正在读取所选日期…' : data?.status === 'pending' ? '等待所选日收盘' : missing}</p>}
  </div>;
}
