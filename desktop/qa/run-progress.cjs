const {_electron}=require('C:/Users/52948/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const path=require('node:path'),assert=require('node:assert/strict');
async function verify(mode) {
  const root = path.resolve(__dirname, '..');
  const env = {...process.env, EMPIRE_QA_PROGRESS: mode};
  delete env.ELECTRON_RUN_AS_NODE;
  const app = await _electron.launch({
    executablePath: path.join(root, 'node_modules/electron/dist/electron.exe'),
    args: [path.join(__dirname, 'harness.cjs')], env,
  });
  try {
    const p = await app.firstWindow();
    const replay = mode === 'replay';
    const percent = p.locator('.run-percent strong');
    await percent.waitFor();
    assert.equal(await percent.innerText(), replay ? '59.15%' : '29%');
    assert.deepEqual(await p.locator('.compact-task-progress').allTextContents(),
      [replay ? '扫描 59.15%' : '29%', '54%']);
    assert.deepEqual(await p.locator('.task-route-badge').allTextContents(), ['代', '直']);
    assert.deepEqual(await p.locator('.task-route-badge').evaluateAll(nodes => nodes.map(n => n.title)),
      ['代理采集中', '本机直连采集中']);
    assert.equal(await p.locator('.round-picker').count(), 0);
    if (replay) {
      const overview = await p.locator('.run-overview').innerText();
      for (const text of ['无缺口 315 天', '缺口 195169 个证券日', '240 / 613 只',
        '归档覆盖 87.84%', '近 10 秒入队 121 条']) assert.ok(overview.includes(text), text);
      assert.equal(await p.getByRole('progressbar', {name:'交易日扫描进度'}).count(), 1);
    }
    for (const width of [1024, 1280, 1920]) {
      await app.evaluate(({BrowserWindow}, w) => BrowserWindow.getAllWindows()[0].setSize(w, 900), width);
      const prefix = replay ? 'replay' : 'fixture';
      await p.screenshot({path: path.join(root, `qa-output/run-journal-${prefix}-${width}.png`), animations:'disabled'});
      assert.equal(await p.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    }
    console.log('PASS task progress, routes and layouts', mode);
  } finally {
    await app.close();
  }
}

verify('1').then(() => verify('replay')).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
