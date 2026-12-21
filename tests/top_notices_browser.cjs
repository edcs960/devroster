'use strict';
// T-182 ③c: the app start's upgrade notices (D45) on top of every screen, and moved screen ports
// (D47) on top of /setup. Checked at 1440/1024/768/390 (no horizontal overflow) and by keyboard:
// the upgrade notice closes with Enter on its button, focus lands on a control (not <body>), and it
// stays closed in that tab only; the skip link stays first. /setup's notice goes once saved. No AI call, no outside network.
// Usage: node tests/top_notices_browser.cjs PLAYWRIGHT_MODULE BROWSER BASE
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const {settled, settleViewport, overflowReport} = require('./browser_sync.cjs');
const base = process.argv[4];

(async () => {
  const browser = await chromium.launch({executablePath: process.argv[3], headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 900}});
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });

    await page.goto(base + '/usage');
    const upgrade = page.locator('#app-upgrade-notice');
    await upgrade.waitFor();
    assert.equal(await upgrade.getAttribute('role'), 'status');
    assert.deepEqual(await upgrade.locator('p').allTextContents(), ['업그레이드 안내 첫 줄', '이전 버전 안내 둘째 줄']);
    for (const width of [1440, 1024, 768, 390]) {
      await settleViewport(page, width, 900);
      assert.equal(await overflowReport(page), '', `/usage ${width}px`);
    }
    await settleViewport(page, 1440, 900);

    // Keyboard: on the close button, Enter closes it, focus goes to a control.
    const close = upgrade.getByRole('button', {name: '안내 닫기'});
    await close.focus();
    await page.keyboard.press('Enter');
    await upgrade.waitFor({state: 'detached'});
    assert.notEqual(await page.evaluate(() => document.activeElement?.tagName), 'BODY');
    const answered = page.waitForResponse(response => new URL(response.url()).pathname === '/api/app/status');
    await page.reload();
    await (await answered).finished();
    await settled(page);  // the screen has read the answer it waited for
    assert.equal(await page.locator('#app-upgrade-notice').count(), 0, 'closed in this tab');
    const other = await context.newPage();  // another tab of the same browser still shows it
    await other.goto(base + '/agent');
    await other.locator('#app-upgrade-notice').waitFor();
    // The skip link stays the first Tab stop, before the notice's button.
    await other.keyboard.press('Tab');
    assert.equal(await other.evaluate(() => document.activeElement?.className), 'app-skip-link');
    await other.close();

    // D47: /setup says the saved ports were moved, on top.
    await page.goto(base + '/setup');
    const ports = page.locator('#setup-ports-notice');
    await ports.waitFor();
    assert.equal(await ports.getAttribute('role'), 'status');
    assert.match(await ports.textContent(), /포트가 허용 범위\(.+\) 밖이거나/);
    for (const width of [1440, 1024, 768, 390]) {
      await settleViewport(page, width, 900);
      assert.equal(await overflowReport(page), '', `/setup ${width}px`);
    }
    // Nothing counts as an unsaved edit (leaving asks nothing); only the ports' step save is ready.
    const asked = [];
    page.on('dialog', dialog => { asked.push(dialog.type()); dialog.dismiss(); });
    const steps = await page.evaluate(() => Object.fromEntries([...document.querySelectorAll('.step-actions')].map(bar =>
      [bar.id, [bar.querySelector('[data-step-state]').textContent, bar.querySelector('[data-step-save]').disabled]])));
    assert.deepEqual(steps['development-actions'], ['옮긴 포트 · 저장 필요', false]);  // a saved project: step bars show
    for (const [id, [state, disabled]] of Object.entries(steps)) if (id !== 'development-actions') assert.deepEqual([id, state, disabled], [id, '저장됨', true]);
    await page.goto(base + '/usage');
    await page.goto(base + '/setup');
    await ports.waitFor();
    assert.deepEqual(asked, [], 'no leave warning for an untouched page');
    // Saving keeps the moved ports and the notice goes.
    await page.locator('#save').click();
    await ports.waitFor({state: 'detached'});
    await page.reload();
    await page.locator('#development').waitFor({state: 'attached'});
    const reread = await page.evaluate(() => fetch('/api/setup/bootstrap').then(r => r.json()));
    assert.equal(reread.settings.ports_notice, '');
    assert.equal(await page.locator('#setup-ports-notice').count(), 0);
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
