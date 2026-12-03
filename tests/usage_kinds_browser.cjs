'use strict';
// T-16 4/5: /usage shows pay-per-use, subscription (converted) and previous-rule costs apart.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(process.argv[4] + '/usage');
    await page.waitForFunction(() => document.querySelectorAll('#usage-tiles .usage-tile').length > 3);
    const tiles = await page.locator('#usage-tiles .usage-tile').allTextContents();
    assert.ok(tiles.some(t => t.startsWith('종량제 예상 비용') && t.includes('예산 알림')), tiles.join(' | '));
    assert.ok(tiles.some(t => t.startsWith('구독형 환산') && t.includes('실제 청구 아님')), tiles.join(' | '));
    assert.ok(!tiles.some(t => t.startsWith('예상 비용')), 'the single mixed total is not shown as spend');
    // T-32: the cache hit rate counts only the call that reported its cached input (25%).
    assert.ok(tiles.some(t => t.startsWith('캐시 적중률') && t.includes('25%') && t.includes('호출 1회 기준')), tiles.join(' | '));
    // Tables lead with pay-per-use and name the subscription conversion underneath.
    const cells = await page.locator('td.num small').allTextContents();
    assert.ok(cells.some(t => t.includes('구독형 환산') && t.includes('실제 청구 아님')), cells.join(' | '));
    assert.ok(cells.some(t => t === '캐시 적중 25%'), cells.join(' | '));
    // Calls without a detailed record are named, not shown as exact.
    const hint = await page.locator('#cost-hint').textContent();
    assert.match(hint, /추정이 들어간 계산: .*캐시 생성 구분 없음/);
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(50);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
