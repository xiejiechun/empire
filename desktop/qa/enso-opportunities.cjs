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
    const company=board.locator(".investment-stock");
    const lines=board.getByRole("navigation",{name:"选择观察主线"});
    const filters=board.locator(".opportunity-filters");
    await board.getByText("五条主线 · 原图 18 只 · 补充观察 5 只").waitFor();
    await board.getByText(/三种情景按近五年/).waitFor();
    const position=board.getByRole("region",{name:"当前位置与价格判断"});
    await position.waitFor();
    for (const label of ["基准情景","乐观情景","悲观情景"]) {
      await roster.getByRole("columnheader",{name:new RegExp(label)}).waitFor();
    }
    if (process.env.EMPIRE_QA_ENSO_LIVE==="1") {
      const live=board.locator('.quote-strip[data-active="true"]');
      await live.waitFor();
      const sample=await live.innerText();
      await page.waitForFunction(prev=>{
        const strip=document.querySelector('.quote-strip[data-active="true"]');
        return strip && strip.innerText!==prev;
      },sample);
      console.log(sample,await live.innerText());
      for (const cell of await roster.locator(".quote-cell").all()) {
        assert.match(await cell.innerText(),/\d+\.\d{2}\s*[+-]?\d+\.\d{2}%/);
      }
      await board.getByText("盘中报价",{exact:true}).waitFor();
    }
    await page.screenshot({path:path.join(root,"qa-output/enso-shortlist.png")});
    console.log(await page.evaluate(()=>navigator.userAgent));
    if ((await board.locator(".investment-date").innerText()).includes("2026-12-11")) {
      assert.equal(await roster.getByRole("button").count(),3);
      const salt=roster.getByRole("row").filter({hasText:"盐湖股份"});
      for (const s of ["优先研究","+12.3%","17.89 元","21.92 元","34.95 元"]) assert((await salt.innerText()).includes(s));
      assert.equal(await roster.locator(".scenario-band").count(),9);
      if (await board.locator('.quote-strip[data-active="false"]').count()) {
        assert.match(await roster.innerText(),/华能水电[\s\S]*美的集团[\s\S]*盐湖股份/);
        assert.match(await board.locator("h2").innerText(),/收盘参考/);
        assert.match(await salt.innerText(),/等待回落/);
      }
      await salt.getByRole("button").click();
      await company.getByRole("heading",{name:/盐湖股份/}).waitFor();
      assert.match(await position.innerText(),/1\.93%/);
      assert.match(await position.innerText(),/19\.90 元/);
      if (await salt.getByText("历史分歧").count()) await board.getByText(/两组历史方向相反/).waitFor();
      if (await salt.getByText("收盘价").count()) {
        assert.match(await salt.locator(".position-cell").innerText(),/12\.2%/);
        assert.match(await board.locator(".comparable-episodes").innerText(),/3 轮[\s\S]*2 轮上涨.*\+2\.20%.*-30\.31%/);
      }
      await board.locator(".investment-disclosure summary").filter({hasText:"盐湖股份：拟回购"}).waitFor();
      const input=position.getByRole("textbox",{name:/换个价格试算/});
      await input.fill("0");
      assert.equal(await input.getAttribute("aria-invalid"),"true");
      await input.fill("24.27");
      const result=position.getByRole("status");
      assert.match(await result.innerText(),/等待回落.*-9\.7%.*-26\.3%.*\+8\.3%/);
      await input.hover();
      await page.mouse.wheel(0,80);
      assert.equal(await input.inputValue(),"24.27");
      await input.fill("19.80");
      assert.match(await result.innerText(),/重点关注/);
      assert.equal(await roster.getByRole("button",{pressed:true,name:/盐湖股份/}).count(),1);
      await position.getByRole("button",{name:"清除"}).click();
      await company.evaluate(el=>el.scrollIntoView({block:"start",behavior:"instant"}));
      await page.screenshot({path:path.join(root,"qa-output/enso-position.png")});
      await roster.getByRole("button",{name:/美的集团/}).press("Enter");
      await company.getByRole("heading",{name:/美的集团/}).waitFor();
      await board.getByText(/有效历史少于 3 轮/).waitFor();
    }
    await filters.getByRole("button",{name:/补充观察/}).click();
    assert.equal(await roster.getByRole("button").count(),5);
    for(const [line,name] of [["热带软商品","赛轮轮胎"],["农资","云图控股"],["种业","农发种业"],["电力","华能水电"],["辅助线","美的集团"]]) {
      await lines.getByRole("button",{name:line,exact:true}).click();
      await company.getByRole("heading",{name:new RegExp(name)}).waitFor();
      assert.equal(await roster.getByRole("button").count(),1);
      assert(await board.locator(".opportunity-peer").isVisible());
    }
    await lines.getByRole("button",{name:"电力",exact:true}).click();
    await board.getByRole("button",{name:"查看对照股"}).click();
    await company.getByRole("heading",{name:/川投能源/}).waitFor();
    const remaining=board.getByRole("region",{name:"历史剩余空间"});
    await remaining.getByText("历史剩余收益中位数").waitFor();
    if ((await board.locator(".investment-date").innerText()).includes("2026-12-04")) {
      assert.match(await remaining.innerText(),/\+9\.2%/);
      assert.match(await remaining.innerText(),/5 \/ 8/);
    }
    await remaining.getByText("逐轮收益与缺数原因",{exact:true}).click();
    assert(await remaining.locator("tbody tr").count()>0);
    assert.equal(await remaining.getByRole("columnheader",{name:/前段收益|剩余收益/}).count(),2);
    await remaining.getByText("逐轮收益与缺数原因",{exact:true}).click();
    await page.screenshot({path:path.join(root,"qa-output/enso-opportunities.png")});
    await lines.getByRole("button",{name:"全部主线"}).click();
    await filters.getByRole("button",{name:/走势与盈利/}).click();
    assert(!(await roster.innerText()).includes("成本对照"));
    await filters.getByRole("button",{name:/估值与盈利/}).click();
    assert(!(await roster.innerText()).includes("成本对照"));
    await filters.getByRole("button",{name:/补充观察/}).click();
    await board.getByRole("searchbox",{name:"搜索观察股"}).fill("600025");
    await company.getByRole("heading",{name:/华能水电/}).waitFor();
    await remaining.getByText("历史剩余收益中位数").waitFor();
    if ((await board.locator(".investment-date").innerText()).includes("2026-12-04")) {
      await remaining.getByText(/有效历史少于 3 轮/).waitFor();
    }
    await board.getByRole("button",{name:/查看前复权日 K/}).click();
    const chart=page.getByRole("region",{name:"个股前复权日K"});
    await chart.getByText(/华能水电/).first().waitFor();
    await chart.getByText("全历史收盘概览").waitFor();
    await page.getByRole("navigation",{name:"厄尔尼诺专题视图"}).getByRole("button",{name:"投资机会"}).click();
    await company.getByRole("heading",{name:/华能水电/}).waitFor();
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1000,730));
    await board.getByText(/三种情景按近五年/).waitFor();
    await board.evaluate(el=>el.scrollIntoView({block:"start",behavior:"instant"}));
    await page.screenshot({path:path.join(root,"qa-output/enso-shortlist-narrow.png")});
    await filters.getByRole("button",{name:/补充观察/}).press("Tab");
    assert(await roster.evaluate(el=>el.matches(":focus-visible")));
    await roster.hover();
    await page.mouse.wheel(0,100);
    assert.equal(await roster.getByRole("button",{pressed:true}).count(),1);
    await roster.press("ArrowRight");
    assert(await board.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await position.scrollIntoViewIfNeeded();
    await position.evaluate(el=>el.scrollIntoView({block:"start",behavior:"instant"}));
    await position.getByRole("textbox").focus();
    assert(await position.getByRole("textbox").evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return rect.top>=0 && rect.bottom<=innerHeight && el.matches(":focus-visible");
    }));
    assert(await position.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await page.screenshot({path:path.join(root,"qa-output/enso-position-narrow.png")});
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
