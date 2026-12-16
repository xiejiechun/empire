const { app, BrowserWindow, ipcMain } = require("electron");
const path = require("node:path");
let policy = {
  enabled: true,
  mode: "interval",
  interval_seconds: 3600,
  daily_time: "18:30",
  request_retries: 2,
  use_proxy: true,
  proxy_fallback: true,
};
let active = process.env.EMPIRE_QA_PROGRESS ? {run_id:'fixture-current',started_at:1793232000} : null;
const replay = process.env.EMPIRE_QA_PROGRESS === "replay" ? {
  completed_units: 315, scanned_days: 853, scan_day: 854, total_units: 1442, source_gap_units: 195169,
  scan_processed: 240, scan_total: 613, coverage_day: "2023-06-08", coverage_time: "09:43:00",
  archived_count: 4436, expected_count: 5050, queued_last_10s: 121, queued_records: 234,
  current_unit: "2023-06-08 · 688379.SH",
} : null;
const row = {
  id: "ths-income",
  name: "利润表",
  source: "ths",
  source_name: "同花顺",
  category: "财务",
  state: "complete",
  enabled: true,
};
ipcMain.handle("read", (_e, op, p) => {
  if (op === "collection.rules.read" && process.env.EMPIRE_QA_RULES)
    return JSON.parse(require("node:fs").readFileSync(process.env.EMPIRE_QA_RULES, "utf8"));
  if (op === "tasks.list")
    return {
      rows: process.env.EMPIRE_QA_PROGRESS ? [
        {...row,state:'running',routes:['proxy'],progress:replay || {completed_units:29,total_units:100}},
        {...row,id:'ths-holders',name:'前十大股东',state:'running',routes:['direct'],progress:{completed_units:54,total_units:100}},
      ] : [{ ...row, enabled: policy.enabled }],
      total: 1,
      offset: 0,
      categories: ["财务"],
    };
  if (op === "task.read")
    return {
      ...row,
      id: p.ident,
      policy,
      active,
      archive_metrics: process.env.EMPIRE_QA_LONG_RUN ? {
        since:1793232000,checked:12,equal:0,stale:0,missing:12,changed:0,
        sql_successes:12,sql_attempts:12,written:12,sql_batch_sizes:{12:1},batch_end_reasons:{available:1},
      } : null,
      last_status: active ? "running" : "complete",
      unit_name: "只证券",
      progress: replay || { completed_units: process.env.EMPIRE_QA_PROGRESS ? 29 : 2, total_units: process.env.EMPIRE_QA_PROGRESS ? 100 : 10 },
      latest_run: process.env.EMPIRE_QA_LONG_RUN ? {
        run_id: "scroll-fixture", status: "complete", started_at: 1793232000,
        ...Object.fromEntries(Array.from({length: 60}, (_, i) => [`diagnostic_${i}`, `运行信息 ${i}`])),
        final_detail: "运行详情底部标记",
      } : null,
    };
  if (op === "records.list") return { rows: [], total: 0 };
  if (op === "run.events") return { rows: [], total: 0, unlinked_count: 0 };
  if (op === "health.read") return { plugins: [] };
  return {};
});
ipcMain.handle("command", async (_e, op, p) => {
  await new Promise((r) => setTimeout(r, 600));
  if (op === "collection.policy.save") policy = p.policy;
  if (op === "collection.pause") {
    policy = { ...policy, enabled: false };
    active = null;
  }
  if (op === "collection.run")
    active = { run_id: "actual-fixture", started_at: 1 };
  return { message: "已保存" };
});
ipcMain.handle("close", () => app.quit());
app.whenReady().then(() => {
  const w = new BrowserWindow({
    width: 1600,
    height: 1000,
    show: true,
    webPreferences: {
      backgroundThrottling: false,
      preload: path.join(__dirname, "fixture-preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  w.loadFile(path.join(__dirname, "../dist/index.html"));
});
