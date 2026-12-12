const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { _electron } = require("playwright");

async function run() {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "empire-screen-"));
  const env = {...process.env, EMPIRE_FACTOR_QA_PROFILE: profile};
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await _electron.launch({executablePath: require("electron"), args: [path.join(__dirname, "factor-drafts-harness.cjs")], env});
  try {
    await app.evaluate(() => {
      globalThis.screenReads = [];
      globalThis.volumeFixture = params => {
        globalThis.volumeParams = params;
        if (params.detail) {
          const d = params.detail, forward = params.mode === "forward_v1";
          const day = {date:"2026-11-20",following:"2026-11-23",exit_day:forward ? "2026-11-24" : "2026-11-23",
            status:"ok", selected:[26,1],observed:[26,0],average:[2,null],spread:null,volume_missing:0};
          const m = {code:d.page === 2 ? "000028.SZ" : "000002.SZ", name:d.group === "below" ? "缺报价示例" : "可核对示例",
            momentum:0,ratio:d.group === "below" ? 1.2 : 1.5,entry:10, exit:d.group === "below" ? null : 10.2,
            entry_volume:11,exit_volume:11,gain:d.group === "below" ? null : 2,net:d.group === "below" ? null : 1.796};
          return {day, members:[m], page:d.page,page_size:25,latest:"2026-11-24",example:d.signal === null};
        }
        if (params.mode === "forward_v1" && !globalThis.firstWatchRead) {
          globalThis.firstWatchRead = true;
          throw new Error("Capability is not running: market.review.query");
        }
        if (params.mode === "forward_v1") return {first: "2026-12-03", last: "2026-12-30", first_exit: "2026-12-07",
          calendar_complete: true, latest: "2026-12-01", paired: 0, leading: 0, average: [null,null],
          net_average: [null,null], spread: null, days: []};
        const day = {date:"2026-11-20",following:"2026-11-23",status:"ok",average:[2,-1],spread:3,
          selected:[2,3],observed:[1,3],volume_missing:1};
        return {days:[day],paired:1,leading:1,average:day.average,spread:day.spread};
      };
      globalThis.screenFixture = p => {
        if (p.ranking_id && globalThis.changedRanking) return {ranking_changed: true};
        const factors = [
          ["momentum", "N 日价格动量", "%", 20], ["volume_ratio", "相对成交量", "倍", 5], ["amount", "成交额", "万元", 5],
          ["clv","收盘位置值","",5], ["ma_deviation","距前 N 日收盘均线","%",20],
        ].map(([key, name, unit, period]) => ({key, name, unit, period, column: "f_" + key, valid: 2}));
        const empty = p.date === "2026-11-22";
        const rules = p.rules || [];
        const passing = {unified_code: "000001.SZ", name: "样本一", close: 12, f_momentum: 0, f_volume_ratio: 1.5};
        const missing = {unified_code: "000002.SZ", name: "样本二", close: 11, f_momentum: null, f_volume_ratio: 2};
        const rows = [passing, missing].map(r => ({...r, checks: rules.map(rule => {
          const value = r["f_" + rule.key];
          return value != null && (rule.low == null || value >= rule.low) && (rule.high == null || value <= rule.high);
        })}));
        const selected = empty ? [] : rows.filter(r => !r.checks.length || (p.match === "any" ? r.checks.some(Boolean) : r.checks.every(Boolean)));
        return {date: p.date || "2026-11-23", ranking_id: "a".repeat(64), sample: empty ? 0 : 2,
          total: globalThis.largeRanking ? 51 : selected.length, rows: selected, factors,
          coverage: {previous:"2026-11-20",reference:3,retained:empty ? 0 : 2,extra:0,percent:empty ? 0 : 200/3,invalid:1},
          thresholds: rules.map((r,i) => ({...r, hits: empty ? 0 : rows.filter(row => row.checks[i]).length})),
          outcome: p.outcome ? {date: "2026-11-24", average: 2, baseline: 1, positive: 100, valid: selected.length, baseline_valid: 2} : null};
      };
    });
    const p = await app.firstWindow();
    const errors = [];
    p.on("pageerror", e => errors.push(String(e)));
    const b = name => name.length === 2
      ? p.getByRole("button", {name: new RegExp("^" + name[0] + "\\s*" + name[1] + "$")})
      : p.getByRole("button", {name, exact: true});
    const field = name => p.getByLabel(name, {exact:true});
    const heading = () => p.locator(".screen-result-head h3").innerText();
    const lastRead = () => app.evaluate(() => globalThis.screenReads.at(-1));
    await p.locator(".global-navigation button").filter({hasText:"选股"}).click();
    await b("查看个股走势").waitFor();
    const initial = await lastRead();
    assert.equal(initial.requested_only, true);
    const coverage = p.locator(".screen-results [role=status]").filter({hasText:"只缺报价"});
    await coverage.waitFor();
    assert.match(await coverage.innerText(), /66.67%/);
    assert.match(await coverage.innerText(), /开高低收异常/);
    assert.deepEqual(initial.rules.map(r => [r.key, r.low, r.high]), [["momentum",0,null],["volume_ratio",1.5,null]]);
    assert.equal(initial.sort, "volume_ratio"); assert.equal(initial.descending, true); assert.equal(initial.match, "all");
    assert.match(await heading(), /走强且放量.*1 只/);
    await b("均线偏低且成交活跃").click();
    await p.getByRole("heading",{name:/均线偏低且成交活跃.*入选/}).waitFor();
    const combined = await lastRead();
    assert.equal(combined.sort, "ma_deviation"); assert.equal(combined.descending, false);
    assert.deepEqual(combined.rules, [{key:"ma_deviation",mode:"percentile",low:null,high:20},{key:"amount",low:10000,high:null}]);
    await b("移除 成交额 至少 1 亿元").click();
    await p.getByRole("heading",{name:/自选条件.*入选/}).waitFor();
    assert.deepEqual((await lastRead()).rules,[combined.rules[0]]);
    await b("添加条件").click(); await field("搜索筛选条件").fill("成交额");
    await b("成交额 至少 1 亿元").click(); await p.getByRole("heading",{name:/自选条件.*入选/}).waitFor();
    assert.deepEqual((await lastRead()).rules, combined.rules);
    await field("组合条件关系").click();
    await p.locator(".ant-select-item-option:visible").filter({hasText:"满足任一"}).click();
    await p.getByRole("heading",{name:/自选条件.*入选/}).waitFor();
    assert.equal((await lastRead()).match,"any");
    await b("添加条件").click(); await field("搜索筛选条件").fill("量比");
    await b("相对成交量 前 20%").waitFor();
    await p.getByRole("dialog").getByText("10%",{exact:true}).click();
    await b("相对成交量 前 10%").click(); await p.getByRole("heading",{name:/自选条件.*入选/}).waitFor();
    assert.deepEqual((await lastRead()).rules.at(-1),{key:"volume_ratio",mode:"percentile",low:90,high:null});
    await b("添加条件").click(); await b("相对成交量 前 10%").waitFor();
    assert.ok(await b("相对成交量 前 10%").isDisabled());
    await p.keyboard.press("Escape");
    await b("走强且放量").click(); await b("多日对照放量效果").waitFor();
    await b("多日对照放量效果").click();
    await p.getByLabel("多日对照结果").waitFor();
    assert.deepEqual(await app.evaluate(() => globalThis.volumeParams), {date:"2026-11-23",market:"all",
      environment:"all",count:20,momentum_min:0,volume_cut:1.5});
    await p.getByText("逐日核对两组表现",{exact:true}).click();
    assert.match(await p.locator(".volume-day-scroll tbody").innerText(), /1 \/ 2/);
    await b("2026-11-20 查看股票").click();
    await p.getByRole("rowheader",{name:/可核对示例/}).waitFor();
    assert.equal((await app.evaluate(() => globalThis.volumeParams)).detail.signal,"2026-11-20");
    await p.getByRole("columnheader",{name:"结束收盘价"}).waitFor();
    await p.keyboard.press("Escape");
    await p.getByText("近 60 个信号日",{exact:true}).click();
    await p.getByLabel("多日对照结果").waitFor();
    assert.equal((await app.evaluate(() => globalThis.volumeParams)).count, 60);
    await b("开始 20 日观察").click();
    await p.getByText("已到 0 / 20 个信号日").waitFor();
    const savedDate = new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai"}).format(new Date());
    assert.equal((await app.evaluate(() => globalThis.volumeParams)).date, savedDate);
    assert.equal((await app.evaluate(() => globalThis.volumeParams)).mode, "forward_v1");
    const observations = () => p.evaluate(() => JSON.parse(localStorage.getItem("empire.selection.library.v1")).observations);
    const snapshot = await observations();
    await b("查看历史示例").click();
    const members = p.getByLabel("逐股核对",{exact:true});
    await members.getByRole("columnheader",{name:"结束开盘价"}).waitFor();
    assert.match(await members.innerText(), /成本试算后/);
    await members.getByRole("button",{name:"下一页"}).click(); await members.getByText("000028.SZ",{exact:true}).waitFor();
    const paged = (await app.evaluate(() => globalThis.volumeParams)).detail;
    assert.equal(paged.example_end,"2026-11-24"); assert.equal(paged.page,2); assert.equal(paged.signal,null);
    await members.getByText("低于 1.5 倍",{exact:true}).click(); await members.getByText("缺有效结束价").waitFor();
    assert.equal((await app.evaluate(() => globalThis.volumeParams)).detail.page,1);
    await p.keyboard.press("Escape");
    await p.getByText("已到 0 / 20 个信号日").waitFor();
    assert.deepEqual(await observations(),snapshot);
    await p.keyboard.press("Escape");
    await b("多日对照放量效果").click(); await b("开始 20 日观察").click();
    await p.getByText("已到 0 / 20 个信号日").waitFor();
    assert.deepEqual(await observations(), snapshot);
    await p.keyboard.press("Escape");
    assert.match(await p.locator(".check-rule").first().innerText(), /20 日价格动量/);
    await b("调整条件与日期").click(); await field("下限1").fill("5"); await b("取消").click();
    assert.deepEqual(await lastRead(), initial);
    await b("调整条件与日期").click(); await field("下限1").fill("");
    await b("运行选股").click(); await p.getByText("每条条件至少填写一个边界").waitFor();
    await field("下限1").fill("0"); await field("条件关系").click();
    await p.locator(".ant-select-item-option:visible").filter({hasText: "至少满足一条"}).click();
    await b("运行选股").click(); await p.getByRole("button", {name: /样本二/}).click();
    assert.match(await heading(), /自选条件.*2 只/);
    assert.equal(await b("多日对照放量效果").count(), 0);
    assert.match(await p.locator(".check-rule").first().innerText(), /缺值\s*未满足/);
    await b("查看个股走势").click(); await field("图表因子").waitFor();
    await b("核对后续表现").click(); await p.locator(".screen-outcome .fact-stats").waitFor();
    assert.equal((await lastRead()).date, "2026-11-23"); assert.equal((await lastRead()).outcome, true);
    assert.equal((await lastRead()).ranking_id, "a".repeat(64));
    await b("收起后续表现").click();
    await app.evaluate(() => { globalThis.changedRanking = true; globalThis.largeRanking = true; });
    await b("核对后续表现").click();
    await b("刷新并回到首页").press("Enter");
    await p.locator(".candidate-panel .ant-pagination-next button").click();
    await b("刷新并回到首页").waitFor();
    assert.equal((await lastRead()).page, 2);
    assert.equal((await lastRead()).ranking_id, "a".repeat(64));
    await app.evaluate(() => { globalThis.changedRanking = false; globalThis.largeRanking = false; });
    await b("刷新并回到首页").click();
    await p.locator(".screen-stock").first().waitFor();
    assert.equal((await lastRead()).page, 1);
    assert.equal((await lastRead()).ranking_id, undefined);
    await b("保存方案").click(); await field("方案名称").fill("@example"); await b("保存").click();
    await b("观察记录（1）").click(); await p.getByText("已到 0 / 20 个信号日").waitFor();
    assert.deepEqual(await observations(), snapshot);
    await p.keyboard.press("Escape");
    await b("全部股票").click(); await p.getByText("所选范围内有当日归档行情即可入选。").waitFor();
    await b("我的方案（1）").click(); await b("使用").click(); await p.locator(".check-rule").first().waitFor();
    assert.match(await heading(), /@example.*2 只/);
    await b("调整条件与日期").click(); await field("信号日期").fill("2026-11-22"); await b("运行选股").click();
    await p.getByText("该日没有所选市场的归档日线，可换一个交易日或市场。").waitFor();
    await p.setViewportSize({width: 770, height: 720});
    assert.ok(await p.locator(".stock-screen").evaluate(e => e.scrollWidth <= e.clientWidth + 1));
    await b("我的方案（1）").click(); await b("删除").click(); await p.locator(".ant-popconfirm").getByRole("button",{name:/删\s*除/}).click();
    await p.getByText(/运行满意的条件后/).waitFor();
    await p.keyboard.press("Escape");
    await p.evaluate(() => {
      const factor = {key: "u_test_saved", name: "历史量价", unit: "倍", period: 5, formula: "V / VMA(N)"};
      localStorage.setItem("empire.selection.library.v1", JSON.stringify({
        factors: [{...factor, period: 20}], studies: [{id:"saved-study",note:"研究时使用五日均量",
          report: {factor, date_end:"2026-11-20", count:20, return_window:"open_to_open"}}],
        plans: [{name:"量价研究", plan: {sort:factor.key, descending:true, researchId:"saved-study", match:"all",
          rules:[{key:factor.key,mode:"percentile",low:80,high:null}]}}],
      }));
    });
    await p.locator(".global-navigation button").filter({hasText:"采集管理"}).click();
    await p.locator(".global-navigation button").filter({hasText:"选股"}).click();
    await b("我的方案（1）").click(); await b("使用").click();
    await b("返回研究记录").waitFor();
    await p.getByText(/没有股票满足本次条件/).waitFor();
    assert.equal((await lastRead()).custom[0].period, 5);
    assert.equal((await lastRead()).research_group, true);
    assert.equal((await lastRead()).return_window, "open_to_open");
    await b("调整条件与日期").click(); await field("信号日期").fill("2026-11-23"); await b("运行选股").click();
    await p.getByText(/没有股票满足本次条件/).waitFor();
    assert.equal((await lastRead()).research_group, true);
    await b("调整条件与日期").click(); await field("下限1").fill("85"); await b("运行选股").click();
    await p.getByText(/没有股票满足本次条件/).waitFor();
    assert.equal((await lastRead()).research_group, false);
    assert.equal((await lastRead()).custom[0].period, 20);
    assert.deepEqual(errors, []);
    console.log("PASS preset, inclusive bounds, draft cancellation, invalid bounds, OR with missing value, chart, pinned outcome, saved plan, empty day and frozen research scope.");
  } finally {
    await app.close();
    if (path.dirname(profile) === path.resolve(os.tmpdir()) && path.basename(profile).startsWith("empire-screen-"))
      fs.rmSync(profile, {recursive:true, force:true, maxRetries:3});
  }
}
run().catch(e => {console.error(e); process.exitCode = 1;});
