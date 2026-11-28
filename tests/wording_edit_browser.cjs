'use strict';
// T-22 1/2: wording edit — preview every change, confirm the meaning, apply as new confirmed revisions.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
const [base, project, other] = process.argv.slice(4);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + '/studio?project_id=' + project);
    await page.waitForFunction(id => document.getElementById('projects').value === id, project);
    await page.click('[data-step=spec]');
    await page.waitForFunction(() => !document.getElementById('wording-open-spec').disabled);
    assert.equal(await page.locator('#wording-panel').isHidden(), true);

    // Open with the keyboard; focus lands on the first field.
    await page.focus('#wording-open-spec');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => !document.getElementById('wording-panel').hidden);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'wording-old-0');
    await page.keyboard.type('메모');
    await page.focus('#wording-new-0');
    await page.keyboard.type('노트');
    assert.equal(await page.locator('#wording-apply').isDisabled(), true, 'nothing to apply before a preview');
    await page.keyboard.press('Enter');  // Enter in a field previews
    await page.waitForSelector('#wording-result .wording-summary');
    const result = await page.locator('#wording-result').textContent();
    assert.match(result, /바뀌는 곳 \d+곳/);
    assert.match(result, /다시 확정되는 화면/);
    assert.match(result, /찾았지만 바꾸지 않는 곳/);
    assert.match(result, /API·DB·코드 값 문서/);
    assert.equal(await page.locator('#wording-confirm').isDisabled(), false);
    assert.equal(await page.locator('#wording-apply').isDisabled(), true, 'the meaning must be confirmed first');
    await page.focus('#wording-confirm');
    await page.keyboard.press('Space');
    assert.equal(await page.locator('#wording-apply').isDisabled(), false);

    // Editing a pair drops the preview and the confirmation.
    await page.fill('#wording-new-0', '노트들');
    assert.equal(await page.locator('#wording-result').textContent(), '');
    assert.equal(await page.locator('#wording-confirm').isChecked(), false);
    assert.equal(await page.locator('#wording-apply').isDisabled(), true);

    // A preview answered after switching project is dropped.
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/api/studio/wording-preview', async route => { await held; await route.continue(); });
    await page.click('#wording-preview');
    await page.selectOption('#projects', other);
    // Typed wording pairs count as unsaved input (T-24 K13): leaving the project asks first.
    await page.locator('dialog.modal [data-ok]').click();
    await page.waitForFunction(id => document.getElementById('spec-summary').textContent.includes('버전') && document.getElementById('projects').value === id, other);
    release();
    await page.waitForTimeout(300);
    assert.equal(await page.locator('#wording-result').textContent(), '', 'a late preview of another project is not shown');
    assert.equal(await page.locator('#wording-apply').isDisabled(), true);
    await page.unroute('**/api/studio/wording-preview');
    await page.selectOption('#projects', project);
    await page.waitForFunction(id => document.getElementById('projects').value === id, project);
    await page.click('[data-step=spec]');
    if (await page.locator('#wording-panel').isHidden()) await page.click('#wording-open-spec');

    // Every width: no horizontal overflow with the preview open.
    await page.fill('#wording-old-0', '메모');
    await page.fill('#wording-new-0', '노트');
    await page.click('#wording-preview');
    await page.waitForSelector('#wording-result .wording-summary');
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });

    // Apply: new confirmed spec and mock, screens confirmed again, panel closed.
    await page.check('#wording-confirm');
    const sent = page.waitForRequest(r => r.url().endsWith('/api/studio/wording-apply'));
    await page.click('#wording-apply');
    const body = (await sent).postDataJSON();
    assert.equal(body.confirmed, true);
    assert.deepEqual(body.pairs, [{ old: '메모', new: '노트' }]);
    await page.waitForFunction(() => document.getElementById('wording-panel').hidden);
    await page.waitForFunction(() => /버전 2 · .*확정됨/.test(document.getElementById('spec-summary').textContent));
    await page.click('[data-step=handoff]');
    const status = await page.locator('#handoff-status').textContent();
    assert.match(status, /✓ 노트 목록 화면 확정/);
    assert.match(status, /✓ 노트 등록 화면 확정/);
    assert.equal(await page.locator('#download-handoff').isDisabled(), false, 'handoff needs no extra clicks');
    assert.match(await page.locator('#history').textContent(), /문구 수정/);

    // Escape closes the panel and returns focus to the button that opened it.
    await page.click('[data-step=mock]');
    await page.waitForFunction(() => !document.getElementById('wording-open-mock').disabled);
    await page.click('#wording-open-mock');
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#wording-panel').isHidden(), true);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'wording-open-mock');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
