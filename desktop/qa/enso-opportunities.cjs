// Run with the regular desktop closed, using its published connection configuration.
const { _electron } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function main() {
  const root = path.resolve(__dirname, "..");
  const env = {...process.env};
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await _electron.launch({
    executablePath:path.join(root,"node_modules/electron/dist/electron.exe"),
    args:[root,"--empire-config="+path.resolve(root,"../dist/EmpireDesktop/config.toml")], env,
  });
  try {
    const page = await app.firstWindow();
    page.setDefaultTimeout(65000);
    const errors=[];
    page.on("pageerror",e=>errors.push(e.message));
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1480,960));
    await page.locator(".global-navigation button").filter({hasText:"市场观察"}).click();
    await page.getByRole("navigation",{name:"市场观察功能"}).getByRole("button",{name:"厄尔尼诺",exact:true}).click();
    const board=page.getByRole("region",{name:"厄尔尼诺投资机会"});
    const roster=board.locator(".opportunity-roster");
    const lines=board.getByRole("navigation",{name:"选择观察主线"});
    const filters=board.locator(".opportunity-filters");
    await board.getByText("五条主线 · 原图 18 只 · 补充观察 5 只").waitFor();
    await filters.getByRole("button",{name:/补充观察/}).click();
    assert.equal(await roster.getByRole("button").count(),5);
    for(const [line,name] of [["热带软商品","赛轮轮胎"],["农资","云图控股"],["种业","农发种业"],["电力","华能水电"],["辅助线","美的集团"]]) {
      await lines.getByRole("button",{name:line,exact:true}).click();
      await board.getByRole("heading",{name:new RegExp(name)}).waitFor();
      assert.equal(await roster.getByRole("button").count(),1);
      assert(await board.locator(".opportunity-peer").isVisible());
    }
    await lines.getByRole("button",{name:"电力",exact:true}).click();
    await board.getByRole("button",{name:"查看对照股"}).click();
    await board.getByRole("heading",{name:/川投能源/}).waitFor();
    const remaining=board.getByRole("region",{name:"历史剩余空间"});
    await remaining.getByText("历史剩余收益中位数").waitFor();
    if ((await board.locator(".investment-date").innerText()).includes("2026-12-04")) {
      assert.match(await remaining.innerText(),/\+9\.2%/);
      assert.match(await remaining.innerText(),/5 \/ 8/);
    }
    await remaining.getByText("逐轮收益与缺数原因",{exact:true}).click();
    assert(await remaining.locator("tbody tr").count()>0);
    await remaining.getByText("逐轮收益与缺数原因",{exact:true}).click();
    await page.screenshot({path:path.join(root,"qa-output/enso-opportunities.png")});
    await lines.getByRole("button",{name:"全部主线"}).click();
    await filters.getByRole("button",{name:/走势与盈利/}).click();
    assert(!(await roster.innerText()).includes("成本对照"));
    await filters.getByRole("button",{name:/估值与盈利/}).click();
    assert(!(await roster.innerText()).includes("成本对照"));
    await filters.getByRole("button",{name:/补充观察/}).click();
    await board.getByRole("searchbox",{name:"搜索观察股"}).fill("600025");
    await board.getByRole("heading",{name:/华能水电/}).waitFor();
    await remaining.getByText("历史剩余收益中位数").waitFor();
    if ((await board.locator(".investment-date").innerText()).includes("2026-12-04")) {
      await remaining.getByText(/有效历史少于 3 轮/).waitFor();
    }
    await board.getByRole("button",{name:/查看前复权日 K/}).click();
    const chart=page.getByRole("region",{name:"个股前复权日K"});
    await chart.getByText(/华能水电/).first().waitFor();
    await chart.getByText("全历史收盘概览").waitFor();
    await page.getByRole("navigation",{name:"厄尔尼诺专题视图"}).getByRole("button",{name:"投资机会"}).click();
    await board.getByRole("heading",{name:/华能水电/}).waitFor();
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1000,730));
    assert(await board.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.deepEqual(errors,[]);
    console.log("PASS opportunity home, all five peers, filters, source labels, median, missing samples, daily chart, narrow layout");
  } finally {
    const exiting=app.waitForEvent("close",{timeout:90000});
    const [page]=app.windows();
    if (page) await page.evaluate(()=>{void window.empire.close();}).catch(()=>{});
    await exiting;
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
