// Run with Empire closed, against its archived ONI reference and local market data.
const { _electron } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function main() {
  const root=path.resolve(__dirname,"..");
  const env={...process.env};
  delete env.ELECTRON_RUN_AS_NODE;
  const app=await _electron.launch({
    executablePath:path.join(root,"node_modules/electron/dist/electron.exe"),
    args:[root,"--empire-config="+path.resolve(root,"../dist/EmpireDesktop/config.toml")],env,
  });
  const page=await app.firstWindow();
  page.setDefaultTimeout(45000);
  const errors=[];
  page.on("pageerror", e=>errors.push(e.message));
  try {
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1490,960));
    await page.locator(".global-navigation button").filter({hasText:"市场观察"}).click();
    await page.getByRole("navigation",{name:"市场观察功能"}).getByRole("button",{name:"厄尔尼诺",exact:true}).click();
    await page.getByRole("navigation",{name:"厄尔尼诺专题视图"}).getByRole("button",{name:"历史研究"}).click();
    const study=page.getByRole("region",{name:"厄尔尼诺后的A股表现"});
    const guide=study.getByRole("region",{name:"海温读数与股票观察期"});
    await guide.getByText("2026-03 至 2026-05",{exact:true}).waitFor();
    await guide.getByText("2026-05-29",{exact:true}).waitFor();
    assert.deepEqual(await guide.locator(".oni-grid small").allTextContents(),["2026-03","2026-04","2026-05","2026-06"]);
    const [first,second]=await Promise.all([0,1].map(i=>guide.locator(".oni-band").nth(i).boundingBox()));
    assert(first.width>0 && Math.abs(first.width-second.width)<2 && second.x>first.x && second.x<first.x+first.width);
    await study.getByText("连续 5 个读数达标",{exact:true}).click();
    await guide.getByText("2026-07 至 2026-09",{exact:true}).waitFor();
    await guide.getByText("2026-09-30",{exact:true}).waitFor();
    await guide.getByText(/共覆盖 7 个自然月/).waitFor();
    await study.getByText("与本轮同阶段",{exact:true}).click();
    await guide.getByText("2026-09 至 2026-11",{exact:true}).waitFor();
    await guide.getByText("2026-11-30",{exact:true}).waitFor();
    await guide.getByText(/共覆盖 9 个自然月/).waitFor();
    await guide.getByText(/待到期/).waitFor();
    await page.mouse.move(5,8);
    await page.screenshot({path:path.join(root,"qa-output/enso-oni-readings.png")});
    await study.getByText("查看每轮事件和个股涨跌",{exact:true}).click();
    await study.locator(".episode-matrix").getByRole("button",{name:"2018-09",exact:true}).click();
    await study.getByText("连续 5 个读数达标",{exact:true}).click();
    await guide.getByText("2018-12 至 2019-02",{exact:true}).waitFor();
    await guide.getByText("2019-02-28",{exact:true}).waitFor();
    await study.locator(".episode-examples > p").getByText(/2019-02-28 至 2019-08-30/).waitFor();
    await study.getByText("1 个月",{exact:true}).click();
    await guide.getByText("2019-03-29",{exact:true}).waitFor();
    await study.locator(".episode-examples > p").getByText(/2019-02-28 至 2019-03-29/).waitFor();
    await study.getByText("查看每轮事件和个股涨跌",{exact:true}).click();
    const analog=page.getByRole("region",{name:"历史相似事件研究"});
    await analog.locator(".analog-selector button").nth(1).click();
    const year=await analog.locator(".analog-selector button[aria-pressed=true] b").innerText();
    assert.match(await analog.locator("h2").innerText(),new RegExp(year));
    await analog.getByRole("slider").press("Home");
    assert.match(await analog.locator(".analog-read").innerText(),/\d{4}-\d{2} 至 \d{4}-\d{2}/);
    await analog.locator(".analog-more").click();
    const drawer=page.getByRole("dialog",{name:"历史事件对照"});
    await drawer.getByText("查看逐月读数",{exact:true}).click();
    await drawer.getByRole("columnheader",{name:"观察覆盖月份"}).waitFor();
    await drawer.getByRole("slider",{name:"逐月比对海温读数"}).press("Home");
    assert.match(await drawer.locator(".enso-reading").innerText(),/2026-03 至 2026-05/);
    await page.keyboard.press("Escape");
    await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1024,730));
    assert(await study.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.deepEqual(errors,[]);
    console.log("PASS rolling ONI coverage, one-month shift, first/fifth/matched anchors, pending and cross-year horizons, summary and detail selection, analog and drawer, narrow layout");
  } catch(error) {
    console.error("Visible page",await page.locator(".theme-observe").first().innerText({timeout:2000}).catch(()=>"topic not mounted"),errors);
    throw error;
  } finally {
    const exited=app.waitForEvent("close",{timeout:90000});
    await page.evaluate(()=>{void window.empire.close();}).catch(()=>{});
    await exited;
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
