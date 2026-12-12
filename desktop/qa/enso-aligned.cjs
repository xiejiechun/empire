// Run against the local published configuration with Empire closed and Playwright on NODE_PATH.
const { _electron } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function main() {
  const root = path.resolve(__dirname, "..");
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await _electron.launch({
    executablePath: path.join(root, "node_modules/electron/dist/electron.exe"),
    args: [root, "--empire-config=" + path.resolve(root, "../dist/EmpireDesktop/config.toml")],
    env,
  });
  const page = await app.firstWindow();
  page.setDefaultTimeout(30000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1490, 960));
    await page.locator(".global-navigation button").filter({hasText:"市场观察"}).click();
    await page.getByRole("navigation", { name:"市场观察功能" }).getByRole("button", { name:"厄尔尼诺", exact:true }).click();
    await page.getByRole("navigation", {name:"厄尔尼诺专题视图"}).getByRole("button", {name:"个股日 K"}).click();
    const chart = page.getByRole("region", { name:"个股前复权日K" });
    const button = name => chart.getByRole("button", { name, exact:true });
    const mode = name => chart.getByText(name, { exact:true });
    const sliders = ["主图","对照图"].map(name => chart.getByRole("slider", {name:name+"日K游标", exact:true}));
    const readings = ["主图","对照图"].map(name => chart.getByLabel(name+"逐日报价", {exact:true}));
    await button("对照另一轮").click();
    await mode("按交易日对齐").click();
    const data = await page.evaluate(() => window.empire.read("observation.stockCycles", {code:"600737.SH"}, crypto.randomUUID()));
    const cycles = data.cycles.filter(c=>c.entry>=data.bars[0][0] && c.entry<=data.anchor).slice(-2).reverse();
    const starts = cycles.map(c=>data.bars.findIndex(bar=>bar[0]===c.entry));
    assert(starts.length===2 && starts.every(i=>i>=0));
    const summary = chart.locator(".stage-summary");
    async function check(offset) {
      await summary.getByText("T+"+offset,{exact:true}).waitFor();
      const gains = [];
      for (const [i, start] of starts.entries()) {
        const bar = data.bars[start+offset];
        await readings[i].getByText(bar[0], {exact:true}).waitFor();
        assert.equal(await sliders[i].getAttribute("aria-valuenow"),String(start+offset+1));
        gains.push((bar[4]/data.bars[start][4]-1)*100);
        assert.equal((await readings[i].locator("strong").allTextContents()).join(),
          bar.slice(1).map(n=>n.toFixed(2)).join());
      }
      const delta=gains[0]-gains[1];
      assert.equal(await summary.locator("b").innerText(),(delta>0?"+":"")+delta.toFixed(2)+" 个百分点");
      return gains;
    }
    const gains = await check(60);
    const ticks = chart.locator(".paired-candles .cycle-plot");
    const left = await ticks.nth(0).locator(".candle-grid + text").allTextContents();
    assert(left.length>=3 && left.includes("0.0%"));
    assert.deepEqual(left,await ticks.nth(1).locator(".candle-grid + text").allTextContents());
    assert(left.every(t=>t.endsWith("%")));
    await sliders[1].press("Home");
    await check(0);
    await sliders[1].press("ArrowRight");
    await check(1);
    await sliders[0].hover({position:{x:170,y:75}});
    const pointerOffset = Number((await summary.locator("strong").innerText()).slice(2));
    assert(pointerOffset>1 && pointerOffset<60);
    await check(pointerOffset);
    await mode("T+20").first().click();
    await check(20);
    await mode("T+120").first().click();
    await check(Math.min(120,...starts.map(i=>data.bars.length-1-i)));
    await mode("T+60").first().click();
    await check(60);
    assert.equal(await chart.locator(".overview-comparison").count(),1);
    await page.mouse.move(5,8);
    await page.screenshot({path:path.join(root,"qa-output/enso-aligned.png")});
    await mode("各轮全程").click();
    const handle=chart.getByRole("slider",{name:"主图起始交易日"});
    const original=await chart.locator(".overview-ranges span").first().innerText();
    await handle.press("ArrowRight");
    assert.notEqual(await chart.locator(".overview-ranges span").first().innerText(),original);
    await button("复位主图").click();
    assert.equal(await chart.locator(".overview-ranges span").first().innerText(),original);

    await page.locator(".map-list button").filter({hasText:"长江电力"}).click();
    await button("定位 2006-09 暖事件").click();
    await button("对照另一轮").click();
    await mode("按交易日对齐").click();
    await chart.getByText("起点缺价",{exact:true}).waitFor();
    assert.equal(await chart.locator(".candle-zero").count(),0);
    assert.equal(await summary.locator("b").innerText(),"端点缺价");
    await page.locator(".map-list button").filter({hasText:"万向德农"}).click();
    await button("定位 2002-06 暖事件").click();
    await button("对照另一轮").click();
    await chart.getByText(/起点早于该股行情记录/).waitFor();
    assert(await chart.getByRole("radio",{name:"按交易日对齐"}).isDisabled());
    await page.locator(".map-list button").filter({hasText:"中粮糖业"}).click();
    await button("对照另一轮").click();
    await mode("按交易日对齐").click();
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1024,735));
    await check(60);
    assert(await page.locator(".theme-observe").first().evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    const [a,b]=await Promise.all([sliders[0].boundingBox(),sliders[1].boundingBox()]);
    assert(b.y>=a.y+a.height);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({stock:data.code,anchor:data.anchor,cycles:cycles.map(c=>c.entry),
      sessions:60,dates:starts.map(i=>data.bars[i+60][0]),returns:gains,spread:gains[0]-gains[1],verified:true}));
  } finally {
    const exited=app.waitForEvent("close",{timeout:90000});
    await page.evaluate(()=>{void window.empire.close();}).catch(()=>{});
    await exited;
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
