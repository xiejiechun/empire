import { Alert } from 'antd';
import { signed } from './report';
import type { MarketData, NextSessionData, WatchCohort } from './useMarket';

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

function promotionResult(value: WatchCohort | null, target: number) {
  if (!value) return missing;
  return value.total ? `${value.promoted}/${value.total} 只晋级 ${target} 板` : '无适用样本';
}

function outcomeRows(data: MarketData, outcome: NextSessionData) {
  const height = data.ladder.height;
  const leaders = height === 0 && outcome.limit_up != null
    ? `次日收盘涨停 ${outcome.limit_up} 只，均为首板`
    : height != null ? promotionResult(outcome.leaders, height + 1) : missing;
  const inflow = data.capital.sectors.inflow;
  const sector = outcome.sector;
  let funds = inflow?.length === 0 ? '无观察对象' : missing;
  if (sector?.amount_yuan != null && sector.industry_code === inflow?.[0]?.industry_code) {
    const amount = Number(sector.amount_yuan);
    const direction = amount > 0 ? '继续净流入' : amount < 0 ? '转为净流出' : '净额为零';
    funds = `${direction} ${signed(amount / 100000000)} 亿 · 覆盖 ${sector.covered_count}/${sector.member_count} 只`;
  }
  return [leaders, promotionResult(outcome.first, 2), funds];
}

export default function NextSession({ data, loading, error }: { data?: MarketData; loading: boolean; error: string }) {
  const ready = data?.status === 'closed' && data.next_date && data.next_date > data.date;
  const outcome = ready && data.next_session?.date === data.next_date ? data.next_session : null;
  const results = outcome?.status === 'closed' && data ? outcomeRows(data, outcome) : null;
  return <div aria-busy={loading}>
    {error && <Alert type="warning" title={data ? '刷新失败，保留同日观察清单和核对结果' : '观察清单读取失败'} />}
    {ready ? <>
      {outcome?.status === 'pending' && <p className="review-muted">等待 {outcome.date} 收盘后核对</p>}
      {results && <p className="review-muted">{outcome?.date} 收盘核对</p>}
      <div className="review-judgments">
        {Object.entries({ '最高板': leaders(data), '首板接力': firstBoards(data), '行业资金': sectorFlow(data) }).map(([label, value], index) =>
          <article key={label}><span>{label}</span><div>{value}{results && <p className={results[index] === missing ? 'review-missing' : undefined}><strong>次日结果　</strong>{results[index]}</p>}</div></article>)}
      </div>
    </> : <p className="review-missing">{loading ? '正在读取所选日期…' : data?.status === 'pending' ? '等待所选日收盘' : missing}</p>}
  </div>;
}
