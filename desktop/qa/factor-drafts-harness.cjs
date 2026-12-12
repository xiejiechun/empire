const { app, BrowserWindow, ipcMain } = require("electron");
const path = require("node:path");

app.setPath("userData", process.env.EMPIRE_FACTOR_QA_PROFILE);
const factors = [
  { key: "volume_ratio", name: "相对成交量", category: "量价", unit: "倍", formula: "V / VMA(N)", period: 5 },
  { key: "amount", name: "成交额", category: "基础行情", unit: "元", formula: "A", period: 1 },
];
const dates = ["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"];
const groups = Array.from({ length: 5 }, (_, i) => ({ selected: 10, observed: 8, days: 2, average: i - 2 }));
const segment = { start: dates[0], end: dates[2], days: 3, grouped_days: 2, valid: 50, sample: 55, groups };
const periods = { train: segment, holdout: { ...segment, start: dates[4], end: dates[5] } };
let finish;
globalThis.releaseResearch = () => finish();
ipcMain.handle("read", async (_event, op, params) => {
  if (op === "stocks.factors") return globalThis.screenFixture ? globalThis.screenFixture({}).factors : factors;
  if (op === "stocks.compare_volume" && globalThis.volumeFixture) return globalThis.volumeFixture(params);
  if (op === "stocks.screen") {
    if (globalThis.screenFixture && !params.show_histogram) {
      globalThis.screenReads.push(params);
      return globalThis.screenFixture(params);
    }
    const rule = params.rules?.[0];
    const all = Array.from({length: 8}, (_, i) => ({
      unified_code: "00000" + (i + 1) + ".SZ", f_volume_ratio: 9 - i,
    }));
    let rows = [];
    if (params.show_histogram && rule?.key === "volume_ratio") {
      if (rule.low === 90 && rule.high === null && params.descending) rows = all.slice(0, 2);
      if (rule.low === 10 && rule.high === 90 && params.descending) rows = all.slice(3);
      if (rule.low === null && rule.high === 10 && !params.descending) rows = [{ unified_code:"000009.SZ", f_volume_ratio:0 }];
    }
    return { date: params.date || dates.at(-1), rows, total: rows.length, sample: 9,
      factors: [...factors, ...(params.custom ?? [])].map(f => ({ ...f, valid: 8, column: "f_" + f.key })) };
  }
  if (op === "stocks.chart") return {
    rows: dates.filter(day => day <= params.date).map((day, i) => ({ day, close: i === 4 ? null : 10 + i, value: i === 4 ? null : 0 })),
  };
  if (op === "stocks.research") {
    if (globalThis.delayResearch) await new Promise(resolve => { finish = resolve; });
    return { ...periods, regimes: { broad: periods, narrow: periods }, method: 3, count: params.count,
      market: params.market, date_end: params.date_end, return_window: params.return_window,
      factor: [...factors, ...params.custom].find(f => f.key === params.key) };
  }
  return { rows: [], total: 0, categories: [] };
});
ipcMain.handle("close", () => app.quit());
app.whenReady().then(() => {
  const win = new BrowserWindow({ width: 1440, height: 940, webPreferences: {
    preload: path.join(__dirname, "fixture-preload.cjs"), contextIsolation: true, sandbox: true, nodeIntegration: false,
  } });
  win.loadFile(process.env.EMPIRE_FACTOR_QA_UI || path.join(__dirname, "../dist/index.html"));
});
