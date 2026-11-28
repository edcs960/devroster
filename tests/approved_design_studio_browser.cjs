'use strict';
// T-28 3/4: a Studio screen with an approved design shows a badge and the design; past versions
// show none. The design list and the image are local fixtures (no external service).
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
const [base, project] = process.argv.slice(4);
const PNG = Buffer.from('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4b80000000049454e44ae426082', 'hex');
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    // The deliberate fixture failure below logs a failed request; anything else is an error.
    page.on('console', m => { if (m.type() === 'error' && !/\/api\/studio\/designs/.test(m.location().url || '')) errors.push(m.text()); });
    let asked = 0;
    await page.route('**/api/studio/designs?*', async route => {
      asked++;
      // 1st: a failure (retried later); 2nd: an answer for another spec revision (dropped).
      if (asked === 1) return route.fulfill({ status: 500, json: { error: 'fixture failure' } });
      const revision = Number(new URL(route.request().url()).searchParams.get('spec_revision'));
      await route.fulfill({ json: { spec_revision: asked === 2 ? revision + 1 : revision, basis: { project_id: 'P', profile_version: 4 }, conflicts: [], ambiguous: [], broken: ['f'.repeat(64)], designs: [
        { approval_id: 'a'.repeat(64), content_digest: 'c'.repeat(64), provider: 'figma', screens: ['SCR-form'], revision_changed: true,
          note: '<img src=x onerror=alert(1)>', warnings: [], locator: {}, assets: [{ name: 'b'.repeat(64) + '.png', media_type: 'image/png', kind: 'screenshot' }] }] } });
    });
    await page.route('**/api/studio/design-asset?*', route => route.fulfill({ body: PNG, contentType: 'image/png' }));
    await page.goto(base + '/studio?project_id=' + project);
    await page.waitForFunction(id => document.getElementById('projects').value === id, project);
    await page.click('[data-step=mock]');
    await page.waitForFunction(() => document.querySelectorAll('#screens button').length > 0);
    assert.equal(await page.locator('#screens .design-badge').count(), 0);  // failed: nothing shown
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await page.waitForFunction(() => true);
    await page.waitForTimeout(200);
    assert.equal(await page.locator('#screens .design-badge').count(), 0);  // other revision: dropped
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await page.waitForSelector('#screens .design-badge');
    const badges = await page.locator('#screens button').evaluateAll(list => list.map(b => [b.textContent, b.getAttribute('aria-label')]));
    const marked = badges.filter(([text]) => /디자인/.test(text));
    assert.equal(marked.length, 1);
    assert.match(marked[0][1], /확정 디자인 있음/);
    // The panel follows the selected screen.
    // A broken approval is reported on every screen, with what to do.
    assert.match(await page.locator('#screen-design').textContent(), /다시 확정해주세요/);
    await page.locator('#screens button', { hasText: '디자인' }).click();
    await page.waitForSelector('#screen-design img');
    const panel = await page.locator('#screen-design').textContent();
    assert.match(panel, /기준: P 프로젝트 설정 \(프로필 4\)/);
    assert.match(panel, /이전 명세 버전에서 연결한 디자인/);
    assert.match(panel, /확인할 수 없는 확정 디자인이 1개/);
    await page.waitForFunction(() => { const img = document.querySelector('#screen-design img'); return img && img.complete && img.naturalWidth === 1; });
    assert.equal(await page.locator('#screen-design [onerror], #screen-design script').count(), 0);  // the note stays text
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(60);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    // A past mock version shows no badge and no panel.
    const token = await page.evaluate(async () => (await (await fetch('/api/studio/bootstrap')).json()).token);
    const detail = await page.evaluate(async id => (await (await fetch('/api/studio/project?id=' + encodeURIComponent(id))).json()), project);
    const styled = await page.evaluate(async ([id, version, token]) => (await fetch('/api/studio/mock-style', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Studio-Token': token }, body: JSON.stringify({ id, version, revision: 1, style: 'dark-glass-clean-layout' }) })).status, [project, detail.project.version, token]);
    assert.equal(styled, 200);
    await page.reload();
    await page.waitForFunction(id => document.getElementById('projects').value === id, project);
    await page.click('[data-step=mock]');
    await page.waitForSelector('#screens .design-badge');
    await page.locator('#revisions').selectOption('1');
    await page.waitForFunction(() => /과거 버전/.test(document.getElementById('mock-badge').textContent));
    assert.equal(await page.locator('#screens .design-badge').count(), 0);
    assert.equal(await page.locator('#screen-design').isHidden(), true);
    assert.ok(asked >= 1);
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
