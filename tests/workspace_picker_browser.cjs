'use strict';
// Another project opens in a new tab through that server's one-time start address (T-182 D6·D34·D36 ⑥).
// The tab that asked keeps its page and its unsaved input; the new tab has no opener, no earlier
// page, and its own tab key.
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const [base, projectParent, modulePath, executable, out] = process.argv.slice(2);
const { chromium } = require(modulePath);

const openProject = async page => {
  const [tab] = await Promise.all([page.context().waitForEvent('page'), page.locator('#workspace-open').click()]);
  tab.setDefaultTimeout(10000);
  tab.setDefaultNavigationTimeout(10000);
  return tab;
};

const freshTab = async (tab, origin, pathname) => {
  await tab.waitForURL(url => url.origin === origin && url.pathname === pathname);
  const facts = await tab.evaluate(() => ({
    history: history.length,
    opener: window.opener === null,
    key: sessionStorage.getItem('devroster-tab') || '',
    kept: localStorage.getItem('devroster-tab'),
    address: location.href,
  }));
  assert.equal(facts.history, 1);
  assert.equal(facts.opener, true);
  assert.match(facts.key, /^[A-Za-z0-9_-]{43}$/);
  assert.equal(facts.kept, null);
  assert.doesNotMatch(facts.address, /#k=|key=/);
};

(async () => {
  const browser = await chromium.launch({ executablePath: executable, headless: true });
  fs.mkdirSync(out, { recursive: true });
  const checks = [];
  try {
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      page.setDefaultTimeout(10000);
      page.setDefaultNavigationTimeout(10000);
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      let dialogs = 0;
      page.on('dialog', dialog => { if (dialog.type() !== 'beforeunload') dialogs += 1; dialog.dismiss(); });
      await page.goto(base + '/setup');
      await page.locator('#workspace-select option').first().waitFor({ state: 'attached' });
      const a = await page.locator('#root').inputValue();
      const b = path.join(projectParent, 'beta-' + width);
      await page.locator('#workspace-new').click();
      await page.locator('#workspace-name').fill('Beta ' + width);
      await page.locator('#workspace-path').fill(b);
      await page.locator('#workspace-dialog-submit').click();
      await page.locator('#workspace-dialog').waitFor({ state: 'hidden' });
      assert.equal(await page.locator('#root').inputValue(), b);
      await page.locator('#setup-steps a[href="#ai"]').click();
      /* the auth option is hidden once shared AI tools exist (after the first width saves) */
      if (await page.locator('#check-auth').isVisible()) await page.locator('#check-auth').uncheck();
      await page.locator('#save').click();
      await page.waitForFunction(b => Array.from(document.querySelectorAll('#workspace-select option')).some(o => o.value === b), b);

      // Unsaved input stays in the asking tab: no discard dialog, no reload, the page stays.
      await page.locator('#setup-steps a[href="#project"]').click();
      await page.locator('#name').fill('unsaved ' + width);
      const beta = await openProject(page);
      await beta.locator('#operation-editor').waitFor();
      const betaOrigin = new URL(beta.url()).origin;
      assert.notEqual(betaOrigin, base);
      await freshTab(beta, betaOrigin, '/agent');
      assert.equal(new URL(page.url()).origin, base);
      assert.equal(await page.locator('#name').inputValue(), 'unsaved ' + width);
      await page.locator('#ui-toasts .toast').filter({ hasText: '새 탭에서 프로젝트를 열도록 요청했습니다' }).first().waitFor();
      assert.equal(await page.locator('dialog[open]').count(), 0);

      if (width === 1280) {
        // Failures leave this tab as it was: a blocked popup asks nothing of the server; an API error
        // or an address of this tab's own server closes the empty tab; a start page that cannot use
        // its key stays in its own tab. The unsaved input stays every time.
        const failed = async (text, prepare) => {
          await prepare();
          const tabs = context => context.pages().length;
          const count = tabs(page.context());
          await page.locator('#workspace-open').click();
          await page.locator('#notice').filter({ hasText: text }).waitFor();
          await page.waitForFunction(() => !document.querySelector('#workspace-open').disabled);
          // The empty tab of a failed try is closed (a frame of this page is the clock, not a fixed wait).
          for (let tick = 0; tabs(page.context()) !== count && tick < 300; tick += 1) {
            await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())));
          }
          assert.equal(tabs(page.context()), count);
          assert.equal(await page.locator('#name').inputValue(), 'unsaved ' + width);
          assert.equal(new URL(page.url()).origin, base);
        };
        await failed('새 탭을 막았습니다', () => page.evaluate(() => { window.realOpen = window.open; window.open = () => null; }));
        await page.evaluate(() => { window.open = window.realOpen; });
        await failed('일시 오류', () => page.route('**/api/setup/project-open', route => route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '일시 오류' }) }), { times: 1 }));
        await failed('이미 열린 프로젝트', () => page.route('**/api/setup/project-open', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ root: b, url: base + '/launch?n=0&next=%2Fagent#k=' + 'a'.repeat(43) }) }), { times: 1 }));
        await page.context().route('**/launch/redeem', route => route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: '거부됨', code: 'launch_refused' }) }), { times: 1 });
        const refused = await openProject(page);
        await refused.waitForFunction(() => document.querySelector('#launch-message')?.textContent.includes('거부됨'));
        assert.equal(await page.locator('#name').inputValue(), 'unsaved ' + width);
        await refused.close();
        // The leave warning of the unsaved input is still on (the dialog handler dismisses it).
        const warned = page.waitForEvent('dialog');
        await page.close({ runBeforeUnload: true });
        assert.equal((await warned).type(), 'beforeunload');
        assert.equal(page.isClosed(), false);
      }

      // In the new tab: the same-tab project switch still asks before it drops input.
      await beta.goto(betaOrigin + '/setup');
      await beta.locator('#workspace-select option').first().waitFor({ state: 'attached' });
      assert.equal(await beta.locator('#root').inputValue(), b);
      assert.match(await beta.locator('#workspace-active').textContent(), new RegExp('beta-' + width));
      await beta.locator('#name').fill('unsaved');
      await beta.locator('#workspace-select').selectOption(a);
      await beta.locator('dialog[open] [data-cancel]').click();
      assert.equal(await beta.locator('#workspace-select').inputValue(), b);
      assert.equal(await beta.locator('#name').inputValue(), 'unsaved');
      await beta.locator('#workspace-select').selectOption(a);
      await beta.locator('dialog[open] [data-ok]').click();
      await beta.waitForFunction(a => document.querySelector('#root').value === a, a);

      // Back to the first project: a new tab on the first server, with a new key of that server.
      const alpha = await openProject(beta);
      await freshTab(alpha, base, '/setup');
      await alpha.waitForFunction(a => document.querySelector('#root').value === a, a);
      assert.equal(new URL(beta.url()).origin, betaOrigin);

      // The same project again reuses its server.
      await alpha.locator('#workspace-select').selectOption(b);
      await alpha.waitForFunction(b => document.querySelector('#root').value === b, b);
      const again = await openProject(alpha);
      await freshTab(again, betaOrigin, '/agent');
      await again.goto(betaOrigin + '/setup');
      await again.locator('#workspace-select option').first().waitFor({ state: 'attached' });
      assert.equal(await again.locator('#name').inputValue(), 'Beta ' + width);

      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      assert.equal(dialogs, 0);
      assert.deepEqual(errors, []);
      await page.screenshot({ path: path.join(out, 'workspace-' + width + '.png'), fullPage: false, scale: 'css' });
      checks.push({ width, created: true, newTab: true, keptInput: true, switchedBack: true, reused: true, overflow: false, pageErrors: errors });
      for (const tab of [again, alpha, beta, page]) await tab.close();
    }
  } finally {
    await browser.close();
    fs.writeFileSync(path.join(out, 'browser.json'), JSON.stringify(checks, null, 2));
  }
  console.log(JSON.stringify(checks));
})().catch(e => { console.error(e); process.exitCode = 1; });
