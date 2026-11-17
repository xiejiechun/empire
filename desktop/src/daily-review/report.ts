export type ReviewPlan = { id: string; title: string; target: string; confirm: string; weaken: string };
export type ReviewReport = {
  id: string; dataKind: 'demo'; reviewDate: string; reviewDay: string;
  nextDate: string; nextDay: string; title: string;
  promotion: { secondYesterday: number; secondPromoted: string[]; firstYesterday: number; firstPromoted: string[]; failed: { name: string; topic: string; change: number }[]; formerHigh: { name: string; previousHeight: number; change: number } };
  judgments: { label: string; title: string; evidence: string }[];
  plans: ReviewPlan[];
};

// Virtual content for the three unfinished branches only; never a fallback for real facts.
export const demoReport: ReviewReport = {
  id: 'demo-2026-07-31', dataKind: 'demo', reviewDate: '2026-07-31', reviewDay: '周五',
  nextDate: '2026-08-03', nextDay: '周一', title: '普涨后的核心：AI能否形成持续主线',
  promotion: {
    secondYesterday: 11, secondPromoted: ['高争民爆'], firstYesterday: 44,
    firstPromoted: ['普联软件', '泛微网络', '税友股份', '香江控股', '神雾节能', '中国宝安'],
    failed: [
      { name: '返利科技', topic: 'AI应用', change: 5.59 }, { name: '金龙羽', topic: '固态电池', change: 4.53 },
      { name: '均瑶健康', topic: '食品', change: 1.47 }, { name: '海兴电力', topic: '智能电网', change: 0 },
      { name: '柳钢股份', topic: '钢铁', change: -1.67 },
    ],
    formerHigh: { name: '明新旭腾', previousHeight: 4, change: 5.34 },
  },
  judgments: [
    { label: '主线', title: 'AI应用有梯队纵深', evidence: '传智5板领涨；普联、泛微、税友2板承接；20cm首板提供弹性。' },
    { label: '切换', title: '半导体资金强，个股分歧', evidence: '兆易创新、德明利开板；观察硬件向软件的切换能否持续。' },
    { label: '风险', title: '梯队齐全不等于接力转强', evidence: '9板为独立重组逻辑，AI由5板传智带队；昨日2板晋级率仍低。' },
  ],
  plans: [
    { id: 'ai', title: 'AI应用分化', target: '传智教育5→6板；普联 / 泛微 / 税友2→3板', confirm: '高位继续走强，中位出现晋级，首板有次日溢价', weaken: '中位集中断板，首板缺少承接' },
    { id: 'chip', title: '半导体修复', target: '兆易创新、德明利开板后能否修复', confirm: '回流与个股修复同步，观察太极实业承接', weaken: '高开低走，板块再度分化' },
    { id: 'rotation', title: '科技轮动', target: '元件、通信设备的首板能否延续', confirm: '资金扩散同时出现个股晋级', weaken: '流入放缓，首板普遍低开' },
    { id: 'overseas', title: '外围验证', target: '交易前补看微软、纳指、SOX的7月31日收盘', confirm: '隔夜表现支持科技情绪', weaken: '隔夜回落削弱修复预期' },
  ],
};

export const number = (value: number) => value.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
export const signed = (value: number) => `${value > 0 ? '+' : value < 0 ? '−' : ''}${number(Math.abs(value))}`;
export const percent = (count: number, total: number) => total > 0 ? `${(count / total * 100).toFixed(1)}%` : '—';
