'use strict';
// T-23: the setup screen's design direction choice, skill origins and install results.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.argv[2]);
const base = process.argv[4], shots = process.argv[5] || '';
const STYLE = 'dark-glass-clean-layout', OTHER = 'tech-green-dark-mode-modern';
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    await page.goto(base + '/setup#guidance');
    await page.waitForFunction(() => document.querySelectorAll('#skill-bundles input[data-bundle]').length > 0);
    // The direction bundle is chosen one skill at a time, never as a checkbox.
    assert.equal(await page.locator('#skill-bundles input[data-bundle="ui-style"]').count(), 0);
    assert.ok(await page.locator('#skill-bundles input[data-bundle="ui-quality"]').count() > 0);
    const select = page.locator('#skill-direction');
    assert.equal(await select.inputValue(), STYLE, 'the saved direction is shown');
    assert.equal(await select.locator('option').count(), 7);
    assert.match(await page.locator('#skill-direction-note').textContent(), /확정 디자인/);
    // Origins and notes under a bundle.
    const quality = page.locator('#skill-bundles tr', { has: page.locator('input[data-bundle="ui-quality"]') }).first();
    await quality.locator('summary').click();
    const list = await quality.locator('.skill-list').textContent();
    assert.match(list, /no-ai-design-slop · 원본 고정/);
    assert.match(list, /audit-ai-design-slop · 검토한 로컬 어댑터/);
    assert.match(list, /workflow-progress-screenshots · 검토한 로컬 어댑터 · 브라우저 도구 필요/);
    if (shots) await quality.screenshot({ path: path.join(shots, 'setup-ui-quality-row.png') });
    // Keyboard: change the direction; unsaved choices block installing.
    await select.focus();
    await select.selectOption(OTHER);
    assert.match(await page.locator('#skill-direction-note').textContent(), /하나만 선택/);
    await page.click('#skills-sync');
    await page.waitForFunction(() => /먼저 설정을 저장/.test(document.body.textContent));
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(80);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
      const box = await select.boundingBox();
      assert.ok(box && box.width > 40, `the direction select stays usable at ${width}px`);
      if (shots) { await page.evaluate(() => document.getElementById('skill-direction').scrollIntoView({ block: 'center' })); await page.screenshot({ path: path.join(shots, `setup-direction-${width}.png`) }); }
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    // Save: the chosen direction replaces the old one in the design roles; other extras stay.
    const saved = page.waitForResponse(r => r.url().endsWith('/api/setup/save'));
    await page.click('#save');
    const response = await saved;
    assert.equal(response.status(), 200, await response.text());
    const settings = (await response.json()).settings.skills;
    for (const role of ['ux-ui', 'designer', 'developer-frontend']) assert.deepEqual(settings.roles[role], [OTHER], role);
    assert.deepEqual(settings.roles.qa, ['webapp-testing']);
    assert.equal(await select.inputValue(), OTHER);
    // "None" removes it and leaves no empty role lists.
    await select.selectOption('');
    const cleared = page.waitForResponse(r => r.url().endsWith('/api/setup/save'));
    await page.click('#save');
    const after = (await (await cleared).json()).settings.skills;
    assert.deepEqual(after.roles, { qa: ['webapp-testing'] });
    // Install: results say where each skill came from (bundled skills need no network).
    await page.click('#skills-sync');
    await page.waitForFunction(() => /내장 \d+/.test(document.getElementById('skill-status').textContent));
    const status = await page.locator('#skill-status').textContent();
    assert.match(status, /no-ai-design-slop: 네트워크 필요/, 'a pinned skill without cache or network is named as such');
    if (shots) { await page.evaluate(() => document.getElementById('skill-status').scrollIntoView({ block: 'center' })); await page.screenshot({ path: path.join(shots, 'setup-sync-result.png') }); }
    // T-107: a missing pinned commit is told by the result's kind, never by the message's words: the
    // same Korean message without the kind reads as an integrity failure.
    const pinMessage = '고정한 커밋이 원본 저장소에 없습니다: 1111. 카탈로그를 다시 검토해야 합니다(설치하지 않음).';
    await page.route('**/api/setup/skills/sync', route => route.fulfill({ json: { repositories: { web: {
      path: 'project/web', installed: [], unchanged: [], removed: [], conflicts: [], kept: [], origin: {},
      failed: { 'pin-gone': pinMessage, 'no-kind': pinMessage },
      codes: { 'pin-gone': 'POLICY_VIOLATION', 'no-kind': 'POLICY_VIOLATION' }, kinds: { 'pin-gone': 'pin_missing' } } } } }));
    await page.click('#skills-sync');
    await page.waitForFunction(() => /pin-gone:/.test(document.getElementById('skill-status').textContent));
    const pinned = await page.locator('#skill-status').textContent();
    assert.match(pinned, /pin-gone: 고정 버전이 원본에 없음/, 'the pin_missing kind names the missing pinned commit');
    assert.match(pinned, /no-kind: 무결성 실패/, 'without the kind the same message is an integrity failure');
    await page.unroute('**/api/setup/skills/sync');
    // T-29: skills left out by the per-node limit are named with the current limit (12 entries).
    await page.route('**/api/setup/skills/status', route => route.fulfill({ json: { suggestions: {}, status: { repositories: {
      web: { path: 'project/web', skills: { 'modern-web-guidance': 'installed' }, limits: { 'developer-frontend': ['modern-web-guidance'] } } } } } }));
    await page.click('#skills-suggest');
    await page.waitForFunction(() => /빠지는 스킬 modern-web-guidance/.test(document.getElementById('skill-status').textContent));
    assert.match(await page.locator('#skill-status').textContent(), /developer-frontend: 역할당 한도\(12개·설명 4,000자\)로 빠지는 스킬 modern-web-guidance/);
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
