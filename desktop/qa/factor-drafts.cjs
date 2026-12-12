const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { _electron } = require("playwright");

async function run() {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "empire-factor-drafts-"));
  const env = { ...process.env, EMPIRE_FACTOR_QA_PROFILE: profile };
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await _electron.launch({ executablePath: require("electron"), args: [path.join(__dirname, "factor-drafts-harness.cjs")], env });
  try {
    const p = await app.firstWindow();
    const errors = [];
    p.on("pageerror", e => errors.push(String(e)));
    const button = name => p.getByRole("button", { name, exact: true });
    const field = name => p.getByLabel(name, { exact: true });
    const select = async (name, option) => {
      await field(name).click();
      await p.locator(".ant-select-item-option:visible").filter({ hasText: option }).click();
    };
    const library = () => p.evaluate(() => JSON.parse(localStorage.getItem("empire.selection.library.v1")));
    await p.locator(".global-navigation button").filter({ hasText: "选股" }).click();
    await p.locator(".context-sidebar button").filter({ hasText: "因子管理" }).click();
    await p.evaluate(() => localStorage.setItem("empire.selection.library.v1", JSON.stringify({
      factors: [{ key: "u_legacy", name: "草稿隔离测试", formula: "C - C", period: 5, unit: "" }], plans: []
    })));
    await p.locator(".context-sidebar button").filter({hasText:"条件选股"}).click();
    await p.locator(".context-sidebar button").filter({hasText:"因子管理"}).click();
    const card = name => p.locator(".fg-pick").filter({hasText:name});
    const chooseFactor = async name => {
      await button("返回全部问题").click();
      await card(name).click();
      await p.locator(".fw-tabs button").filter({hasText:"验证历史表现"}).click();
    };
    const settings = () => p.getByText("调整日期、股票范围或填写想法", {exact:true}).click();
    assert.equal(await p.getByRole("button", {name:/让 AI|复制需求/}).count(), 0);
    await card("相对成交量").click();
    for (const [label, code, count] of [["前 10%", "000001.SZ", 2], ["后 10%", "000009.SZ", 1], ["中间 80%", "000004.SZ", 5]]) {
      await button(label).click();
      await button("查看 " + code).waitFor();
      await p.getByRole("heading", {name: "符合条件：" + count + " 只"}).waitFor();
    }
    await button("返回全部问题").click();
    await card("草稿隔离测试").click();
    await p.getByText("查看算法（只读）").click();
    assert.equal(await p.locator(".fg-heading code").innerText(), "C - C");
    assert.ok((await p.locator(".fg-lesson").innerText()).includes("收盘价 - 收盘价"));
    assert.equal(await p.locator(".fg-heading input,.fg-heading textarea,.fg-heading [contenteditable=true]").count(), 0);
    assert.equal(await p.getByRole("button", {name:/让 AI|复制需求|编辑公式|新建因子|复制编辑|删除因子/}).count(),0);
    await p.locator(".fw-tabs button").filter({hasText:"验证历史表现"}).click();
    await settings();
    await field("研究假设").fill("回到该因子应保留假设。");
    await app.evaluate(() => { globalThis.delayResearch = true; });
    await button("查看历史结果").click();
    await button("取消研究").waitFor();
    await chooseFactor("相对成交量");
    await settings();
    await field("研究假设").fill("另一因子的假设");
    await app.evaluate(() => { globalThis.delayResearch = false; globalThis.releaseResearch(); });
    await chooseFactor("草稿隔离测试");
    await settings();
    assert.equal(await field("研究假设").inputValue(), "回到该因子应保留假设。");
    assert.equal(await p.getByRole("heading", { name: "分组结果" }).count(), 0);
    await button("查看历史结果").click();
    await field("研究结论").fill("全样本结论");
    await select("研究判断", "采用高值组");
    await select("研究环境", "不足半数站上均线");
    assert.equal(await field("研究结论").inputValue(), "");
    await field("研究结论").fill("弱环境观察");
    await button("返回全部问题").click();
    await p.locator(".fg-market").click();
    await chooseFactor("草稿隔离测试");
    await settings();
    assert.equal(await field("研究结论").inputValue(), "弱环境观察");
    await select("研究环境", "所有交易日");
    assert.equal(await field("研究结论").inputValue(), "全样本结论");
    assert.ok(!(await library()).studies?.length);
    await p.evaluate(() => {
      const original = Storage.prototype.setItem;
      Storage.prototype.setItem = function () {
        Storage.prototype.setItem = original;
        throw new Error("模拟本机存储写入失败");
      };
    });
    await button("保存研究记录").click();
    await p.getByText(/模拟本机存储写入失败/).waitFor();
    assert.equal(await field("研究结论").inputValue(), "全样本结论");
    await button("保存研究记录").click();
    await p.locator(".fw-record-body").waitFor();
    await p.getByText("查看记录当时的算法",{exact:true}).click();
    assert.ok((await p.locator(".fw-record-body .fg-lesson").innerText()).includes("收盘价 - 收盘价"));
    const [record] = (await library()).studies;
    assert.deepEqual([record.note, record.environment, record.direction], ["全样本结论", "all", "high"]);
    await p.locator(".fw-tabs button").filter({hasText:"验证历史表现"}).click();
    assert.equal(await field("研究结论").inputValue(), "");
    await select("研究环境", "不足半数站上均线");
    assert.equal(await field("研究结论").inputValue(), "弱环境观察");
    await button("调整研究设置").click();
    assert.equal(await field("研究假设").inputValue(), record.hypothesis);
    assert.equal(await field("研究结论").count(), 0);
    assert.equal((await library()).factors[0].formula, "C - C");
    await chooseFactor("相对成交量");
    await settings();
    assert.equal(await field("研究假设").inputValue(),"另一因子的假设");
    await p.locator(".context-sidebar button").filter({ hasText: "条件选股" }).click();
    await p.locator(".context-sidebar button").filter({ hasText: "因子管理" }).click();
    await card("相对成交量").click();
    await p.locator(".fw-tabs button").filter({hasText:"验证历史表现"}).click();
    assert.equal(await field("研究假设").inputValue(), "");
    assert.equal((await library()).studies.length, 1);
    assert.deepEqual(errors, []);
    console.log("PASS question catalogue, read-only algorithms, linked ranking ranges, legacy factor, draft isolation, late read and failed save.");
  } finally {
    await app.close();
    if (path.dirname(profile) === path.resolve(os.tmpdir()) && path.basename(profile).startsWith("empire-factor-drafts-"))
      fs.rmSync(profile, { recursive: true, force: true, maxRetries: 3 });
  }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
