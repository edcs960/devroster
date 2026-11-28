'use strict';
// T-19: test-weakening warnings on the code review screen: plain text, file badge, opening the diff, four widths.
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
    await page.waitForFunction(() => /경고 \d+건/.test(document.getElementById('test-signals-summary').textContent));
    assert.match(await page.locator('#test-signals-summary').textContent(), /경고 1건 · 참고 0건 · 바뀐 테스트 파일 1개 검사/);
    const list = page.locator('#test-signals-list');
    assert.match(await list.textContent(), /경고 · 건너뛰기 추가/);
    assert.equal(await list.locator('img, a, script').count(), 0, 'changed lines never become markup');
    await list.locator('details summary').first().click();
    assert.ok((await list.locator('code').first().textContent()).includes('<img src=x onerror=alert(1)>'));
    assert.ok(!requests.some(u => u.endsWith('/x')), 'no request from the text');
    // The file list carries a text badge, not color only.
    assert.match(await page.locator('#file-list').textContent(), /테스트 경고 1/);
    // Keyboard: the "변경 보기" button opens that file's diff.
    await page.locator('#diff-title').evaluate(e => { e.textContent = ''; });
    await list.getByRole('button', { name: 'src/tests/test_pay.py 변경 보기' }).focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.getElementById('diff-title').textContent === 'src/tests/test_pay.py');
    // T-24 K11: the viewer says what it shows: a change diff, its target, comparison range and digest.
    const badge = page.locator('#diff-badge .viewer-badge');
    await badge.waitFor();
    assert.equal(await badge.getAttribute('data-kind'), 'diff');
    const badgeText = await badge.textContent();
    assert.ok(badgeText.includes('변경 diff') && badgeText.includes('src/tests/test_pay.py') && /HEAD|스테이징|작업본|새 파일/.test(badgeText) && /검토 digest [0-9a-f]{12}/.test(badgeText), badgeText);
    assert.equal(await badge.locator('img, a, script').count(), 0);
    // T-24 K12: the review tabs keep one Tab stop and their DOM ids.
    assert.deepEqual(await page.locator('#review-tabs [role=tab]').evaluateAll(t => t.map(x => [x.id, x.tabIndex])), [['review-code-tab', 0], ['review-screen-tab', -1]]);
    assert.equal(await page.evaluate(() => document.body.dataset.reviewView), 'code');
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
