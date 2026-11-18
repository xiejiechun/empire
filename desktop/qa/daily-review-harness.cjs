const { app, BrowserWindow, ipcMain } = require('electron');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
app.setPath('userData', path.resolve(__dirname, '../../build/daily-review-profiles', randomUUID()));
global.reviewReads = [];
global.reviewWrites = [];
global.marketRequests = [];
global.marketDelays = {};
global.marketFailNext = false;
global.capitalEmpty = false;
global.sectorUncovered = false;
global.etfReady = false;
global.ladderMode = 'ready';
// Isolated interface fixtures: these securities are never production observations.
function ladderFixture(ready, day) {
  const base = { groups: null, first_boards: null, unverified: null, total: null, height: null, chain: null, observed_at: null, issue: '' };
  if (!ready) return base;
  if (global.ladderMode === 'empty') return { ...base, groups: [], first_boards: [], unverified: [], total: 0, height: 0, chain: 0 };
  function stock(i, streak) { return { unified_code: `${String(i).padStart(6, '0')}.SZ`, name: `QA证券${i}`, streak, high_days: '9天5板', change_rate: '10.01', order_amount: i === 1 ? '121000000' : null, open_num: i === 1 ? 0 : null, first_limit_up_time: i === 1 ? `${day}T09:25:00` : null, last_limit_up_time: null, reason_type: '来源原因摘要', top_concept: null, limit_up_type: '来源换手板' }; }
  const unknown = global.ladderMode === 'unknown';
  return { ...base, groups: [{ height: 5, stocks: [stock(1, 5)] }, { height: 3, stocks: [stock(2, 3), stock(3, 3)] }, { height: 2, stocks: [4, 5, 6, 7].map(i => stock(i, 2)) }], first_boards: Array.from({ length: 51 }, (_, i) => stock(100 + i, 1)), unverified: unknown ? [stock(999, null)] : [], total: unknown ? 59 : 58, height: unknown ? null : 5, chain: unknown ? null : 7, observed_at: `${day}T18:00:00`, issue: unknown ? '部分证券连板起点待核实，整体高度与连板统计暂不可用' : '' };
}
global.promotionMode = 'ready';
function promotionFixture(ready, day) {
  const base = { previous_date: null, first: null, second: null, broken: null, leaders: null, previous_height: null, issue: '' };
  if (!ready) return base;
  if (global.promotionMode === 'unknown') return { ...base, issue: '前一交易日连板起点待核实' };
  const previous_date = day === '2026-07-31' ? '2026-07-30' : '2026-11-12';
  if (global.promotionMode === 'empty') return { ...base, previous_date, first: { total: 0, promoted: 0, rate: null, stocks: [] }, second: { total: 0, promoted: 0, rate: null, stocks: [] }, broken: [], leaders: [], previous_height: 0 };
  function stock(i, height, promoted) { return { unified_code: `${String(600000 + i)}.SH`, name: promoted ? `QA晋级${i}` : `QA断板${i}`, previous_height: height, current_height: promoted ? height + 1 : 0, change_rate: i === 0 ? null : i === 1 ? '0' : '-3.123456', close: i === 0 ? '5.123456789' : i === 1 ? null : '9.87' }; }
  const broken = Array.from({ length: 52 }, (_, i) => stock(i, i === 0 ? 4 : 2, false));
  return { ...base, previous_date, first: { total: 10, promoted: 5, rate: 50, stocks: [100, 101, 102, 103, 104].map(i => stock(i, 1, true)) }, second: { total: 53, promoted: 2, rate: 200 / 53, stocks: [200, 201].map(i => stock(i, 2, true)) }, broken, leaders: [broken[0]], previous_height: 4 };
}
global.judgmentMode = 'ready';
function judgmentFixture(ready, day) {
  const limits = ['资金榜样本不代表全市场。', '行业按当前成分股回看，部分覆盖不确认题材主线。', '无盘中资金证据时不推断板块间资金转移或市场周期。'];
  const base = { version: '收盘规则 v1', items: [], limits, issue: ready ? '' : '所选日尚无可用收盘判断' };
  if (!ready) return base;
  if (global.judgmentMode === 'unknown') return { ...base, items: ['结构', '接力', '资金'].map((label, i) => ({ id: String(i), label, title: '数据待核实', evidence: [], missing: ['QA必要依据未归档'], rule: '缺少必要字段不生成方向结论。' })) };
  const zero = global.judgmentMode === 'zero';
  return { ...base, items: [
    { id: 'structure', label: '结构', title: zero ? '资金榜样本：涨跌家数持平' : '资金榜样本：下跌多于上涨', evidence: [`QA归纳日 ${day}`, zero ? '来源池涨停0只、跌停0只。' : '资金榜样本5378只，不外推全市场。'], missing: [], rule: '比较同一资金榜样本上涨与下跌家数。' },
    { id: 'relay', label: '接力', title: zero ? '当日无涨停证券，高度持平' : '连板高度抬升，昨日连板多数未续板', evidence: [zero ? '最高连续板0→0板。' : '最高连续板4→5板。', zero ? '一进二0/0（无适用样本）。' : '昨日连板未续板52只。'], missing: [], rule: '未续板严格超过完整昨日连板群体一半才称多数。' },
    { id: 'capital', label: '资金', title: zero ? '模型测算资金净流量为零' : '含暗盘主力资金净流出', evidence: [zero ? '资金榜净流量+0.00亿（来源模型测算）。' : '资金榜净流量-1368.25亿（来源模型测算）。', '按当前成分股回看：QA行业覆盖98/100只（部分覆盖）。'], missing: [], rule: '按未四舍五入的含暗盘模型净流量判断正、负或零。' },
  ] };
}
const etfLedger = { code: '510500.SH', name: 'QA折算底稿', previous_shares: '100', baseline_shares: '200', current_shares: '210', net_shares: '10', unit_nav: '1.2345', nav_basis_shares: '1', amount_yuan: '12.345', adjusted: true, reason: '', basis_notice_id: 'QA', basis_url: 'https://fund.eastmoney.com/', events: [{ event_key: 'split:2026-11-13', effective_date: '2026-11-13', ratio_new: '2', ratio_old: '1', pre_shares: '100', post_shares: '200', rounding_rule: 'exact', evidence_url: 'https://fund.eastmoney.com/' }] };
const etfEstimate = { amount_yuan: '12.345', covered_count: 1, candidate_count: 1, target_count: 12, adjusted_count: 1, missing: { missing_shares: 11, missing_nav: 0, income_only: 0, unknown_currency: 0, event_review: 0 }, details: [etfLedger, ...Array.from({ length: 11 }, (_, i) => ({ code: `5100${String(i).padStart(2, '0')}.SH`, name: `QA缺项${i}`, reason: '缺少连续两日份额', amount_yuan: null, adjusted: false }))] };
ipcMain.handle('read', async (_event, operation, params) => {
  global.reviewReads.push(operation);
  if (operation === 'tasks.list') return { rows: [], total: 0, categories: [] };
  if (operation === 'review.market') {
    global.marketRequests.push(params.date);
    if (global.marketFailNext) { global.marketFailNext = false; throw Error('fixture read failure'); }
    await new Promise(resolve => setTimeout(resolve, global.marketDelays[params.date] || 0));
    const ready = ['2026-11-13', '2026-11-12', '2026-07-31'].includes(params.date);
    return { date: params.date, status: ready ? 'closed' : params.date === '2026-11-15' ? 'rest' : 'unknown',
      queried_at: '2026-11-15T18:00:00+08:00', previous_date: ready ? (params.date === '2026-07-31' ? '2026-07-30' : '2026-11-12') : null, next_date: ready ? (params.date === '2026-07-31' ? '2026-08-03' : '2026-11-16') : null,
      next_session: params.date === '2026-11-13'
        ? { date: '2026-11-16', status: global.watchClosed ? 'closed' : 'pending', limit_up: 15,
            leaders: { total: 1, promoted: 0 }, first: { total: 51, promoted: 7 },
            sector: { industry_code: '881001', member_count: 42, covered_count: 39, amount_yuan: '-150000000' } }
        : null,
      ladder: ladderFixture(ready, params.date),
      promotion: promotionFixture(ready, params.date),
      judgments: judgmentFixture(ready, params.date),
      limit_up: ready ? 58 : null, limit_down: ready ? 0 : null, first_boards: ready ? 51 : null, chain: ready ? 7 : null,
      amount_yuan: ready ? '1667073597654.70' : null, amount_change_yuan: ready ? '-278795011721.9' : null,
      price_count: ready ? 5571 : 0, previous_price_count: ready ? 5572 : 0,
      main_flow_yuan: ready ? global.capitalEmpty ? '0' : '-136825392355' : null, advance: ready ? 734 : null, decline: ready ? 4594 : null, flat: ready ? 50 : null, fund_count: ready ? 5378 : 0,
      capital: { etf: ready && global.etfReady ? { current: etfEstimate, previous: { ...etfEstimate, amount_yuan: '0', adjusted_count: 0, details: [{ ...etfLedger, baseline_shares: '100', current_shares: '100', net_shares: '0', amount_yuan: '0', adjusted: false, events: [] }] }, basis: '按当前ETF目录回看', issue: '' } : null, sectors: { inflow: ready && !global.sectorUncovered ? global.capitalEmpty ? [] : [{ industry_code: '881001', name: '完整行业流入', amount_yuan: '987654321', member_count: 42, covered_count: 42 }] : null,
        outflow: ready && !global.sectorUncovered ? global.capitalEmpty ? [] : [{ industry_code: '881002', name: '部分行业流出', amount_yuan: '-876543210', member_count: 100, covered_count: 98 }] : null,
        basis_observed_at: ready ? '2026-11-14T12:00:00+00:00' : null, industry_count: ready ? 3 : 0, complete_count: ready && !global.sectorUncovered ? 1 : 0, partial_count: ready && !global.sectorUncovered ? 1 : 0, uncovered_count: ready ? global.sectorUncovered ? 3 : 1 : 0, issue: ready && global.sectorUncovered ? '所选日资金榜未覆盖当前行业成分' : '' }, visible_flow_yuan: ready ? '0' : null, dark_flow_yuan: ready ? global.capitalEmpty ? '0' : '-136825392355' : null,
        inflow: ready ? global.capitalEmpty ? [] : [{ unified_code: '600000.SH', name: '真实查询夹具流入', amount_yuan: '123456789', change_ratio: '0.0123' }] : null,
        outflow: ready ? global.capitalEmpty ? [] : [{ unified_code: '000001.SZ', name: '真实查询夹具流出', amount_yuan: '-234567890', change_ratio: '-0.0234' }] : null },
      indices: ['上证指数', '深证成指', '科创50', '创业板指', '沪深300', '北证50'].map((name, i) => ({ name, code: null, close: ready && i < 5 ? '4000' : null, change: ready && i < 5 ? '-1.25' : null })),
      overseas: ['日经225', '韩国综合', '纳斯达克', 'SOX', '微软'].map(name => ({ name, close: null, change: null })), issues: [] };
  }
  throw Error('未知后端读取：' + operation);
});
ipcMain.handle('command', (_event, operation) => {
  global.reviewWrites.push(operation);
  throw Error('虚拟复盘不应发送后端写命令');
});
ipcMain.handle('close', () => app.quit());
app.whenReady().then(() => {
  const window = new BrowserWindow({ width: 1500, height: 1050, show: true, webPreferences: {
    preload: path.join(__dirname, 'fixture-preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false,
  } });
  window.loadFile(path.resolve(process.env.EMPIRE_REVIEW_QA_DIST || path.resolve(__dirname, '../../build/daily-review-ui'), 'index.html'));
});
