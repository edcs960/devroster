'use strict';
// T-26 2/3: /usage names failed AI calls and the calls beside the main ones.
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
    const hint = page.locator('#cost-hint');
    assert.equal(await hint.isVisible(), true);
    const text = await hint.textContent();
    assert.match(text, /실패한 AI 호출 1회도 보고된 사용량만큼 합계에 넣었습니다/);
    assert.match(text, /본 작업 외 호출: 교차 검토 1회, 형식 수리 1회/);
    const tiles = await page.locator('#usage-tiles .usage-tile').allTextContents();
    assert.ok(tiles.some(t => t.startsWith('AI 호출') && t.includes('3')), tiles.join(' | '));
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
