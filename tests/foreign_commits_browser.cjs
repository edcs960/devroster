'use strict';
// T-20: commits DevRoster did not make are listed as plain text under 검증 근거, at four widths.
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
    await page.waitForFunction(() => !document.getElementById('foreign-commits').hidden);
    const box = page.locator('#foreign-commits');
    assert.match(await box.textContent(), /DevRoster가 만들지 않은 커밋 2개/);
    assert.equal(await box.locator('img, a, script').count(), 0, 'commit subjects never become markup');
    assert.ok((await box.textContent()).includes('<img src=x onerror=alert(1)>'));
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
