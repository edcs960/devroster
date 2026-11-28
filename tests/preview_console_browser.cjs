'use strict';
// T-18: console errors of a capture are shown as plain text under the capture, at four widths.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [], requests = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => requests.push(r.url()));
    page.on('dialog', d => { errors.push('dialog ' + d.message()); d.dismiss(); });
    await page.goto(process.argv[4] + '/review?task=T');
    await page.waitForFunction(() => !document.getElementById('preview-console').hidden);
    await page.click('#review-screen-tab');
    assert.match(await page.locator('#preview-console-summary').textContent(), /브라우저 콘솔 오류 4개/);
    assert.match(await page.locator('#preview-status').textContent(), /콘솔 오류 4개/);
    // Keyboard: the summary opens the list.
    await page.locator('#preview-console-summary').focus();
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('#preview-console').evaluate(e => e.open), true);
    const list = page.locator('#preview-console-list');
    assert.equal(await list.locator('img, a, script, details').count(), 0, 'page text never becomes markup');
    const text = await list.textContent();
    assert.ok(text.includes('<img src=x onerror=alert(1)>') && text.includes('</details>') && text.includes('javascript:alert(1)'));
    assert.match(text, /처리되지 않은 예외 × 2/);
    assert.ok(!requests.some(u => u.endsWith('/x')), 'no request from the text');
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(50);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
