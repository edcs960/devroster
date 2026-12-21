'use strict';
// T-171: dependency-change warnings on the code review screen: plain text, reasons, lists, opening the diff, four widths.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.argv[2]);
const { settleViewport, overflowReport } = require(path.join(__dirname, 'browser_sync.cjs'));
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [], requests = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => requests.push(r.url()));
    page.on('dialog', d => { errors.push('dialog ' + d.message()); d.dismiss(); });
    await page.goto(process.argv[4] + '/review?task=T');
    const summary = page.locator('#dependency-signals-summary');
    await page.waitForFunction(() => /경고 \d+건/.test(document.getElementById('dependency-signals-summary').textContent));
    assert.match(await summary.textContent(), /경고 2건 · 참고 0건 · 선언 파일 2개 검사/);
    assert.equal(await page.locator('#dependency-signals-hint').isVisible(), true, 'the verification-command hint shows');
    const list = page.locator('#dependency-signals-list');
    const text = await list.textContent();
    assert.match(text, /경고 · npm \(package\.json\)/);
    assert.match(text, /새 의존성 2개 · 버전 변경 0개 · 제거 0개/);
    assert.match(text, /새로 생긴 선언 파일입니다/);
    assert.match(text, /새 의존성이 추가되었습니다/);
    assert.match(text, /선언 파일은 그대로인데 잠금 파일만 바뀌었습니다/);
    assert.equal(await list.locator('img, a, script').count(), 0, 'names never become markup');
    // A short list of new dependencies opens by itself.
    assert.ok((await list.locator('details[open] code').allTextContents()).some(t => t.includes('<img src=x onerror=alert(1)>')));
    assert.ok((await list.locator('details[open] code').allTextContents()).some(t => t.includes('npm:evil-pkg@1.0.0')));
    assert.ok(!requests.some(u => u.endsWith('/x')), 'no request from the text');
    // Keyboard: the "변경 보기" button opens that file's diff.
    await page.locator('#diff-title').evaluate(e => { e.textContent = ''; });
    await list.getByRole('button', { name: 'src/web/package.json 변경 보기' }).focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.getElementById('diff-title').textContent === 'src/web/package.json');
    for (const width of [1440, 1024, 768, 390]) {
      await settleViewport(page, width, 1000);
      assert.equal(await overflowReport(page), '', `no horizontal overflow at ${width}px`);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
