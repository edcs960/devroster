'use strict';
// A printed opener file opened as the first page of a browser, as a terminal click does
// (T-182 PR④c2, D53; see test_server_reopen.py). argv: file address, page address, data path,
// Playwright module, browser.
const assert = require('node:assert/strict');
const [fileAddress, pageAddress, dataPath, modulePath, executablePath] = process.argv.slice(2);
const { chromium } = require(modulePath);

(async () => {
  // A new tab whose first page is the file: created by the browser itself (Target.createTarget),
  // so no page of Playwright's comes before it (history.length 1). This checks the file, its
  // forward and the start page; how an OS or a terminal hands the file to a browser is not.
  // chromium.launch, not a persistent context: the shared browser slots are taken there.
  const browser = await chromium.launch({ executablePath, headless: true });
  try {
    const context = await browser.newContext();
    // The context's id comes from one of its pages; the tab is made by the browser target,
    // the one Chromium takes browserContextId from.
    const { targetInfo } = await (await context.newCDPSession(await context.newPage())).send('Target.getTargetInfo');
    const browserSession = await browser.newBrowserCDPSession();
    const [page] = await Promise.all([
      context.waitForEvent('page'),
      browserSession.send('Target.createTarget', { url: fileAddress, browserContextId: targetInfo.browserContextId }),
    ]);
    await page.waitForURL(pageAddress, { timeout: 30000 });
    assert.doesNotMatch(page.url(), /#k=/);
    assert.match(await page.evaluate(() => sessionStorage.getItem('devroster-tab') || ''), /^[A-Za-z0-9_-]{43}$/);
    const status = await page.evaluate(async path => {
      const tab = sessionStorage.getItem('devroster-tab');
      return (await fetch(path, { headers: { 'X-DevRoster-Tab': tab } })).status;
    }, dataPath);
    assert.equal(status, 200);
    console.log('opened');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exit(1);
});
