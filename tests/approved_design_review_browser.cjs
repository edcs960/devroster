'use strict';
// T-28 4/4: the review screen shows a task's approved design beside its current capture, records
// which design a decision was compared with, warns about a broken design and stays hidden for a
// task without designs. The task, its design and capture are local fixtures.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
const [base, task] = process.argv.slice(4);
const PNG = Buffer.from('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4b80000000049454e44ae426082', 'hex');
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    // The shared app header asks /api/app/status and /api/app/launchd, which this review-only test server
    // does not serve (the app's servers answer them; the read-only dashboard answers the second with 404).
    const origin = new URL(base).origin;
    const unserved = (url, text) => { try { const at = new URL(url); return at.origin === origin && ['/api/app/status', '/api/app/launchd'].includes(at.pathname) && /status of 40[04] /.test(text); } catch { return false; } };
    page.on('console', m => { if (m.type() === 'error' && !unserved(m.location().url || '', m.text())) errors.push(m.text() + ' ' + (m.location().url || '')); });
    // The fixture design's stored bytes are not a drawable PNG; serve a drawable one.
    await page.route('**/api/review/design-image?*', route => route.fulfill({ body: PNG, contentType: 'image/png' }));

    // 1. The real task: its design beside its current capture, side by side from 1024px.
    await page.goto(base + '/review?task=' + task);
    await page.click('#review-screen-tab');
    await page.waitForSelector('#preview-design:not([hidden])');
    assert.equal(await page.locator('#preview-design-select option').count(), 1);
    await page.waitForFunction(() => ['preview-design-image', 'preview-compare-shot'].every(id => { const img = document.getElementById(id); return !img.hidden && img.complete && img.naturalWidth === 1; }));
    assert.match(await page.locator('#preview-compare-shot').getAttribute('alt'), /구현 캡처 \(800×600\)/);
    assert.match(await page.locator('#preview-design-image').getAttribute('alt'), /확정 디자인/);
    assert.ok(await page.locator('#preview-compare-empty').isHidden());
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(60);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
      const columns = await page.evaluate(() => getComputedStyle(document.querySelector('.preview-compare')).gridTemplateColumns.split(' ').length);
      assert.equal(columns, width >= 1024 ? 2 : 1, `compare columns at ${width}px`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    // The width button fills the capture width (clamped) and explains 2x exports.
    await page.click('#preview-design-width');
    assert.equal(await page.locator('#preview-width').inputValue(), '320');
    assert.match(await page.locator('#preview-status').textContent(), /절반 폭/);
    // A screen decision records the compared design; reached and sent by keyboard.
    assert.ok(await page.locator('#preview-decision-design').isChecked());
    await page.focus('#preview-note');
    await page.keyboard.type('디자인과 같음');
    await page.focus('#preview-decision button[type=submit]');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => /비교한 확정 디자인 [0-9a-f]{12}/.test(document.getElementById('preview-decisions').textContent));

    // 2. A broken design: the warning says what to do, the image and width button go.
    await page.route('**/api/review/designs?*', route => route.fulfill({ json: { designs: [
      { id: 'a'.repeat(64), provider: 'figma', content_digest: 'c'.repeat(64), screens: ['<img src=x onerror=alert(1)> 홈'], images: ['b'.repeat(64) + '.png', 'd'.repeat(64) + '.png'], status: 'ok' },
      { id: 'e'.repeat(64), provider: 'stitch', content_digest: 'f'.repeat(64), screens: ['목록'], images: ['9'.repeat(64) + '.png'], status: 'broken' },
    ] } }));
    await page.reload();
    await page.click('#review-screen-tab');
    await page.waitForSelector('#preview-design:not([hidden])');
    assert.equal(await page.locator('#preview-design-select option').count(), 3);
    assert.equal(await page.locator('#preview-design [onerror], #preview-design script').count(), 0);  // names stay text
    await page.focus('#preview-design-select');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'preview-design-select');
    await page.selectOption('#preview-design-select', 'e'.repeat(64) + ':');
    await page.waitForSelector('#preview-design-warning:not([hidden])');
    assert.match(await page.locator('#preview-design-warning').textContent(), /다시 확정한 뒤 새 작업을 승인/);
    assert.ok(await page.locator('#preview-design-image').isHidden());
    assert.ok(await page.locator('#preview-design-width').isDisabled());
    assert.ok(await page.locator('#preview-decision-design-label').isHidden());
    await page.locator('.preview-checklist summary').click();
    assert.match(await page.locator('.preview-checklist').textContent(), /의도한 차이/);
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(60);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow with the warning at ${width}px (${overflow})`);
    }

    // 3. A task without approved designs: the section stays hidden, as before.
    await page.unroute('**/api/review/designs?*');
    await page.route('**/api/review/designs?*', route => route.fulfill({ json: { designs: [] } }));
    await page.reload();
    await page.click('#review-screen-tab');
    await page.waitForSelector('#preview-section:not([hidden])');
    await page.waitForTimeout(200);
    assert.ok(await page.locator('#preview-design').isHidden());
    assert.ok(await page.locator('#preview-decision-design-label').isHidden());
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
