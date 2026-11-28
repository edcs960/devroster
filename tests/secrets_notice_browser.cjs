'use strict';
// T-25: the "cannot read a stored value" banner appears without reloading once the background check finds it.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 390, height: 900 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(process.argv[4] + '/studio');
    assert.equal(await page.locator('#app-secrets-notice').count(), 0, 'not known yet at first load');
    await page.waitForSelector('#app-secrets-notice', { timeout: 30000 });
    const text = await page.locator('#app-secrets-notice').textContent();
    assert.match(text, /OS 보안 저장소에서 읽지 못한 값/);
    assert.equal(await page.locator('#app-secrets-notice a').getAttribute('href'), '/setup');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 0, `no horizontal overflow (${overflow})`);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
