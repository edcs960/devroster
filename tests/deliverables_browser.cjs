'use strict';
// /deliverables in Chromium: hostile text stays text, edit → save → confirm, preview → start,
// the download link, no horizontal overflow at four widths, keyboard reach, reduced motion.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.argv[2]);

(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  const base = process.argv[4];
  const shots = process.argv[5] || '';
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, reducedMotion: 'reduce' });
    const page = await context.newPage();
    const errors = [];
    const outside = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (!r.url().startsWith(base)) outside.push(r.url()); });
    // 앱 종료 (T-182 D19): only a server that said it stops gets the closing screen.
    let quitAnswer = { status: 403, json: { error: 'DevRoster 앱에서 화면을 다시 열어주세요.', code: 'session_required' } };
    await page.route('**/api/app/status', async route => { const response = await route.fetch(); const data = response.ok() ? await response.json() : {}; await route.fulfill({ json: { workspace_trusted: true, ...data, can_quit: true } }); });  // a full (keyed) status: the button shows only then
    await page.route('**/api/app/quit', route => route.fulfill(quitAnswer));
    await page.goto(base + '/deliverables');
    await page.waitForSelector('#dlv-main:not([hidden])');
    const cards = page.locator('.dlv-draft');
    assert.equal(await cards.count(), 4);
    const migration = cards.filter({ hasText: '데이터전환및초기데이터설계서' });
    assert.match(await migration.locator('.badge').textContent(), /초안 r1/);
    assert.match(await page.locator('#dlv-import option').first().textContent(), /<\/textarea><img/, 'the title is shown as text');

    // A reply that arrives after the handoff view was reloaded is dropped (never opens an editor
    // that would save to another handoff).
    let release, seen;
    const gate = new Promise(r => { release = r; }), started = new Promise(r => { seen = r; });
    const delay = async route => { const response = await route.fetch(); seen(); await gate; await route.fulfill({ response }); };
    await page.route('**/api/deliverables/draft?*', delay);
    await migration.getByRole('button', { name: '보기·편집' }).click();
    await started;
    await page.locator('#dlv-refresh').click();
    await page.waitForSelector('#dlv-loading', { state: 'hidden' });
    release();
    await page.waitForTimeout(200);
    assert.equal(await page.locator('#dlv-editor').isHidden(), true, 'a late reply is dropped');
    await page.unroute('**/api/deliverables/draft?*', delay);

    // Editor: the hostile answer is a form value, never markup.
    await migration.getByRole('button', { name: '보기·편집' }).click();
    await page.waitForSelector('#dlv-editor:not([hidden])');
    assert.match(await page.locator('#dlv-content').inputValue(), /<\/textarea><img src=x/);
    assert.equal(await page.locator('#dlv-confirm').isDisabled(), false);
    await page.locator('#dlv-content').fill('## 개요\n사람이 고친 내용');
    assert.equal(await page.locator('#dlv-confirm').isDisabled(), true, 'unsaved edits cannot be confirmed');
    await page.locator('#dlv-save').click();
    await page.waitForFunction(() => document.getElementById('dlv-editor-meta').textContent.startsWith('r2'));
    await page.locator('#dlv-confirm').click();
    await page.locator('dialog [data-ok]').click();
    await page.waitForFunction(() => [...document.querySelectorAll('.dlv-draft .badge')].some(b => b.textContent === '확정 r2'));

    // Preview, then start: the fake generator answers and the card shows the new draft.
    const guide = cards.filter({ hasText: '사용자지침서' });
    await guide.getByRole('button', { name: '생성 준비' }).click();
    await page.waitForSelector('#dlv-preview:not([hidden])');
    assert.match(await page.locator('#dlv-preview-input').textContent(), /"deliverable": "사용자지침서"/);
    await page.locator('#dlv-start').click();
    await page.locator('dialog [data-ok]').click();
    await page.waitForFunction(() => [...document.querySelectorAll('.dlv-draft')].some(c => c.textContent.includes('사용자지침서') && c.querySelector('.badge').textContent === '초안 r1'), null, { timeout: 15000 });

    // Download follows the picks: the link stays "#" and a click fetches the ZIP (T-182 D19), saved
    // under the server's name as a real ZIP.
    assert.equal(await page.locator('#dlv-download').getAttribute('href'), '#');
    let asked = page.waitForRequest(r => r.url().startsWith(base + '/api/deliverables/package.zip?'));
    let [download] = await Promise.all([page.waitForEvent('download'), page.locator('#dlv-download').click()]);
    const picked = decodeURIComponent((await asked).url());
    assert.match(picked, /import_id=/);
    assert.match(picked, /draft:데이터전환및초기데이터설계서/);
    assert.match(picked, /report/);
    assert.match(download.suggestedFilename(), /^deliverables-\d{8}-\d{4}\.zip$/);
    assert.equal(fs.readFileSync(await download.path()).subarray(0, 4).toString('latin1'), 'PK\x03\x04');
    await page.locator('#dlv-pick-none').click();
    assert.equal(await page.locator('#dlv-download').getAttribute('aria-disabled'), 'true');
    await page.locator('#dlv-pick-all').click();
    assert.equal(await page.locator('#dlv-download').getAttribute('aria-disabled'), null);
    asked = page.waitForRequest(r => r.url().startsWith(base + '/api/deliverables/package.zip?'));
    [download] = await Promise.all([page.waitForEvent('download'), page.locator('#dlv-download').click()]);
    await asked;
    assert.match(download.suggestedFilename(), /^deliverables-\d{8}-\d{4}\.zip$/);

    // Keyboard: the import select and the download link are reachable with Tab.
    await page.locator('#dlv-import').focus();
    let reached = false;
    for (let i = 0; i < 80 && !reached; i += 1) {
      await page.keyboard.press('Tab');
      reached = await page.evaluate(() => document.activeElement?.id === 'dlv-download');
    }
    assert.ok(reached, 'the download link is reachable by keyboard');

    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(50);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
      if (shots) await page.screenshot({ path: path.join(shots, `deliverables-${width}.png`), fullPage: true });
    }

    assert.equal(await page.locator('main img').count(), 0, 'no injected element');
    await page.waitForSelector('#app-quit', { state: 'attached' });
    await page.evaluate(() => document.getElementById('app-quit').click());
    await page.locator('dialog [data-ok]').click();
    await page.waitForSelector('.toast.error >> text=다시 연 화면에서 종료하세요');
    assert.equal(await page.locator('.app-quit-done').count(), 0, 'a refused quit keeps the screen');
    assert.equal(await page.locator('#dlv-main').count(), 1);
    quitAnswer = { status: 200, json: { stopping: true } };
    await page.evaluate(() => document.getElementById('app-quit').click());
    await page.locator('dialog [data-ok]').click();
    await page.waitForSelector('.app-quit-done >> text=DevRoster를 종료했습니다');

    assert.equal(await page.evaluate(() => window.__xss), undefined, 'no injected script ran');
    assert.deepEqual(outside, [], 'nothing is requested from elsewhere');
    assert.deepEqual(errors, []);
    console.log('deliverables browser checks passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
