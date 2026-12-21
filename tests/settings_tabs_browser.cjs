'use strict';
// T-24 U9: shared settings tabs (K21), the price list moved to /settings (K20) and applying shared
// values to an explicit project with preview and confirmation (K22).
// Usage: node tests/settings_tabs_browser.cjs BASE WORKSPACE_ROOT OTHER_ROOT MOVE_PARENT PLAYWRIGHT_MODULE BROWSER
const assert = require('node:assert/strict');
const path = require('node:path');
const [base, workspaceRoot, otherRoot, moveParent, modulePath, executable] = process.argv.slice(2);
const {chromium} = require(modulePath);
const {settled, settleViewport, overflowReport, readBy, WAIT} = require('./browser_sync.cjs');

const status = async (page, id, pattern) => {
  await page.waitForFunction(([id, source]) => new RegExp(source).test(document.getElementById(id).textContent), [id, pattern.source]);
  return page.locator('#' + id).textContent();
};
const selected = page => page.evaluate(() => document.querySelector('#settings-tabs [aria-selected=true]').id);

(async () => {
  const browser = await chromium.launch({executablePath: executable, headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}, reducedMotion: 'reduce'});
    const page = await context.newPage();
    page.setDefaultTimeout(WAIT);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    // The conflict (409) and the stale storage check (400) are provoked on purpose; the browser logs them.
    page.on('console', m => { if (m.type() === 'error' && !/status of (409|400)/.test(m.text())) errors.push(m.text()); });
    // The price list is never fetched from the network here.
    let prices = {models: 12, fetched_at: null, bundled_on: '2026-11-01', source: 'LiteLLM', currency: 'USD', auto_refresh: false};
    const priceWrites = [];
    await context.route('**/api/setup/prices**', route => {
      const request = route.request();
      if (request.method() === 'POST') {
        const body = request.postDataJSON();
        priceWrites.push({url: request.url(), body});
        if (request.url().endsWith('/refresh')) prices = {...prices, fetched_at: 1795000000};
        else prices = {...prices, auto_refresh: body.auto_refresh};
      }
      return route.fulfill({json: prices});
    });

    // K21: a section hash opens the panel that holds it.
    await page.goto(base + '/settings#worktrees');
    await status(page, 'notice', /불러왔습니다/);
    assert.equal(await selected(page), 'maintenance-tab');
    assert.equal(await page.locator('#common').isHidden(), true);
    assert.equal(await page.locator('#worktrees').isVisible(), true);
    assert.match(await page.locator('#maintenance-project').textContent(), new RegExp(path.basename(workspaceRoot)));
    // Keyboard: arrows move between tabs; the hash follows the tab without adding history.
    const historyLength = await page.evaluate(() => history.length);
    await page.locator('#maintenance-tab').focus();
    await page.keyboard.press('ArrowLeft');
    assert.equal(await selected(page), 'common-tab');
    assert.equal(await page.evaluate(() => location.hash), '#common');
    assert.equal(await page.evaluate(() => history.length), historyLength);
    await page.keyboard.press('End');
    assert.equal(await selected(page), 'maintenance-tab');
    // hashchange: an in-page link to a section opens its panel.
    await page.evaluate(() => { location.hash = '#prices'; });
    await page.waitForFunction(() => document.getElementById('common-tab').getAttribute('aria-selected') === 'true');
    assert.equal(await page.locator('#prices').isVisible(), true);
    // Focus inside a panel that gets hidden moves to the newly selected tab.
    await page.locator('#global-model').focus();
    await page.evaluate(() => { location.hash = '#worktrees'; });
    await page.waitForFunction(() => document.getElementById('maintenance-tab').getAttribute('aria-selected') === 'true');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'maintenance-tab');
    await page.evaluate(() => { location.hash = '#prices'; });
    await page.waitForFunction(() => document.getElementById('common-tab').getAttribute('aria-selected') === 'true');
    const roles = await page.evaluate(() => ({
      list: document.getElementById('settings-tabs').getAttribute('role'),
      panels: [...document.querySelectorAll('[role=tabpanel]')].map(p => [p.id, p.getAttribute('aria-labelledby')]),
    }));
    assert.deepEqual(roles, {list: 'tablist', panels: [['common', 'common-tab'], ['maintenance', 'maintenance-tab']]});

    // K20: the app-wide price switch lives here; /setup only shows the state.
    await status(page, 'auto-prices-status', /API 모델 12개/);
    await page.locator('#auto-prices-refresh').check();
    await status(page, 'prices-status', /하루 한 번/);
    await page.locator('#auto-prices-fetch').click();
    await status(page, 'prices-status', /갱신했습니다/);
    assert.deepEqual(priceWrites.map(w => [w.url.endsWith('/refresh'), w.body]), [[false, {auto_refresh: true}], [true, {}]]);
    const setup = await context.newPage();
    await setup.goto(base + '/setup#development');
    await setup.waitForFunction(() => /자동 갱신 켜짐/.test(document.getElementById('setup-prices-status').textContent));
    assert.equal(await setup.locator('#auto-prices-refresh').count(), 0);
    assert.equal(await setup.locator('#auto-prices-fetch').count(), 0);
    assert.equal(await setup.locator('a[href="/settings#prices"]').count(), 1);
    await setup.close();

    // K22: the pending summary names both projects; the target is explicit.
    await page.locator('#common-tab').click();
    // The registry is shared within a test session; look for these two projects, not a count.
    const pendingHas = root => page.evaluate(root => document.getElementById('pending-projects-list').textContent.includes(root), root);
    await page.waitForFunction(roots => roots.every(root => document.getElementById('pending-projects-list').textContent.includes(root)), [workspaceRoot, otherRoot]);
    const options = await page.locator('#apply-target option').evaluateAll(list => list.map(o => o.value));
    assert.ok(options.includes(workspaceRoot) && options.includes(otherRoot), JSON.stringify(options));
    assert.equal(await page.locator('#apply-target').inputValue(), workspaceRoot);
    assert.equal(await page.locator('#apply-global').isDisabled(), true);

    // Late responses: switch A -> B -> A while B's effective values are slow; A must stay shown.
    let releaseSlow;
    const slow = new Promise(resolve => { releaseSlow = resolve; });
    // B's late answer carries a revision A never has, so B's values drawn under A's name show up.
    await page.route('**/api/settings/effective?root=' + encodeURIComponent(otherRoot), async route => {
      await slow;
      const response = await route.fetch();
      await route.fulfill({response, json: {...(await response.json()), project_revision: 987654}});
    });
    await page.locator('#apply-target').selectOption(otherRoot);
    // A's own answer comes first and is drawn; only then is B's late one let go. (A's name alone is
    // still on screen from before, so it does not prove A's second answer arrived.)
    const backToA = await readBy(page, '/api/settings/effective?root=' + encodeURIComponent(workspaceRoot));
    await page.locator('#apply-target').selectOption(workspaceRoot);
    await backToA.done();
    await page.waitForFunction(root => document.getElementById('effective-project').textContent.includes(root), workspaceRoot);
    // Known, not guessed: the page has read B's late answer (and dropped it) before A is checked.
    const lateRead = await readBy(page, '/api/settings/effective?root=' + encodeURIComponent(otherRoot));
    releaseSlow();
    await lateRead.done();
    assert.match(await page.locator('#effective-project').textContent(), new RegExp(workspaceRoot.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
    assert.doesNotMatch(await page.locator('#effective-revision').textContent(), /987654/);
    await page.unroute('**/api/settings/effective?root=' + encodeURIComponent(otherRoot));

    // Edits stay with their target: an edit on A survives a visit to B.
    const row = () => page.locator('#effective-table tbody tr', {has: page.locator('th', {hasText: '최대 시도'})});
    await row().locator('select').selectOption('project');
    await row().locator('input').fill('4');
    await page.locator('#apply-target').selectOption(otherRoot);
    await page.waitForFunction(root => document.getElementById('effective-project').textContent.includes(root), otherRoot);
    assert.equal(await row().locator('select').inputValue(), 'inherit');
    await page.locator('#apply-target').selectOption(workspaceRoot);
    await page.waitForFunction(root => document.getElementById('effective-project').textContent.includes(root), workspaceRoot);
    assert.equal(await row().locator('input').inputValue(), '4');

    // Preview -> an input change invalidates it -> preview again.
    await page.locator('#apply-preview').click();
    await status(page, 'effective-status', /항목이 바뀝니다/);
    assert.equal(await page.locator('#apply-global').isDisabled(), false);
    assert.match(await page.locator('#apply-preview-table').textContent(), /4/);
    await row().locator('input').fill('5');
    assert.equal(await page.locator('#apply-global').isDisabled(), true);
    assert.equal(await page.locator('#apply-preview-result').isHidden(), true);
    // A preview whose answer comes back after the input changed is thrown away.
    let releasePreview;
    const held = new Promise(resolve => { releasePreview = resolve; });
    await page.route('**/api/settings/apply-global/preview', async route => { await held; await route.continue(); });
    await page.locator('#apply-preview').click();
    await row().locator('input').fill('6');
    releasePreview();
    await status(page, 'effective-status', /결과를 버렸습니다/);
    assert.equal(await page.locator('#apply-global').isDisabled(), true);
    // A preview for A answered after switching to B must not arm anything for B.
    let releaseCross;
    const cross = new Promise(resolve => { releaseCross = resolve; });
    await page.unroute('**/api/settings/apply-global/preview');
    await page.route('**/api/settings/apply-global/preview', async route => { await cross; await route.continue(); });
    await page.locator('#apply-preview').click();
    await page.locator('#apply-target').selectOption(otherRoot);
    await page.waitForFunction(root => document.getElementById('effective-project').textContent.includes(root), otherRoot);
    const crossRead = await readBy(page, '/api/settings/apply-global/preview');
    releaseCross();
    await crossRead.done();
    assert.equal(await page.locator('#apply-global').isDisabled(), true);
    assert.equal(await page.locator('#apply-preview-result').isHidden(), true);
    await page.locator('#apply-target').selectOption(workspaceRoot);
    await page.waitForFunction(root => document.getElementById('effective-project').textContent.includes(root), workspaceRoot);
    await page.unroute('**/api/settings/apply-global/preview');

    // A refused preview (here a 409 from another screen's save) reads the target again in place.
    let effectiveReads = 0;
    page.on('request', request => { if (request.url().includes('/api/settings/effective?root=')) effectiveReads += 1; });
    await page.route('**/api/settings/apply-global/preview', route => route.fulfill({status: 409, json: {error: '다른 화면에서 설정이 바뀌었습니다.'}}), {times: 1});
    const readsBefore = effectiveReads;
    await page.locator('#apply-preview').click();
    await status(page, 'effective-status', /최신 값을 다시 불러왔습니다/);
    assert.ok(effectiveReads > readsBefore, 'the target values were read again');
    assert.equal(await row().locator('input').inputValue(), '6');  // unapplied edits stay

    // Cancelling the confirmation sends nothing.
    const applies = [];
    page.on('request', request => { if (request.url().endsWith('/api/settings/apply-global')) applies.push(request.postDataJSON()); });
    await page.locator('#apply-preview').click();
    await status(page, 'effective-status', /항목이 바뀝니다/);
    await page.locator('#apply-global').click();
    const dialog = page.locator('dialog[open]');
    assert.match(await dialog.textContent(), new RegExp(path.basename(workspaceRoot)));
    await page.keyboard.press('Escape');
    await dialog.waitFor({state: 'detached'}).catch(() => dialog.waitFor({state: 'hidden'}));
    assert.equal(applies.length, 0);

    // A shared change after the preview makes the apply a visible conflict, then preview again.
    const other = await context.newPage();
    await other.goto(base + '/settings');
    await status(other, 'notice', /불러왔습니다/);
    await other.locator('#global-effort').fill('high');
    await other.locator('#global-save').click();
    await status(other, 'global-status', /저장했습니다/);
    await other.close();
    await page.locator('#apply-global').click();
    await page.locator('dialog[open] [data-ok]').click();
    await status(page, 'effective-status', /최신 값을 다시 불러왔습니다/);
    assert.equal(await page.locator('#apply-global').isDisabled(), true);
    assert.equal(applies.length, 1);
    assert.ok(applies[0].preview_digest, 'the apply carries the preview it was confirmed for');
    // Without reloading the page, the next preview uses the fresh revisions and succeeds.
    await page.locator('#apply-preview').click();
    await status(page, 'effective-status', /항목이 바뀝니다|바뀌는 값이 없습니다/);
    assert.equal(await page.locator('#apply-global').isDisabled(), false);
    await page.locator('#apply-target').selectOption(otherRoot);
    await page.waitForFunction(root => document.getElementById('effective-project').textContent.includes(root), otherRoot);
    await page.locator('#apply-preview').click();
    await status(page, 'effective-status', /항목이 바뀝니다|바뀌는 값이 없습니다/);
    await page.locator('#apply-global').click();
    assert.match(await page.locator('dialog[open]').textContent(), new RegExp(path.basename(otherRoot)));
    await page.keyboard.press('Control+Enter');  // reversible apply: the shortcut confirms (D-09)
    await status(page, 'effective-status', /새 프로젝트 프로필/);
    await page.waitForFunction(root => !document.getElementById('pending-projects-list').textContent.includes(root), otherRoot);
    assert.equal(await pendingHas(workspaceRoot), true);

    // Storage: the confirmation is required, and changing the destination drops the checked plan.
    await page.locator('#maintenance-tab').click();
    const moves = [];
    page.on('request', request => { if (request.url().endsWith('/api/settings/storage/apply')) moves.push(1); });
    // An older check that fails late must not overwrite the newer check's result.
    let releaseOld;
    const old = new Promise(resolve => { releaseOld = resolve; });
    let planCalls = 0;
    await page.route('**/api/settings/storage/plan', async route => {
      planCalls += 1;
      if (planCalls === 1) { await old; return route.fulfill({status: 400, json: {error: '옛 점검 실패'}}); }
      return route.continue();
    });
    await page.locator('#move-destination').fill(path.join(moveParent, 'first'));
    await page.locator('#move-plan').click();
    await page.locator('#move-destination').fill(path.join(moveParent, 'moved'));
    await page.locator('#move-plan').click();
    await status(page, 'move-status', /통과했습니다/);
    const oldRead = await readBy(page, '/api/settings/storage/plan');
    releaseOld();
    await oldRead.done();
    assert.match(await page.locator('#move-status').textContent(), /통과했습니다/);
    assert.equal(await page.locator('#move-apply').isDisabled(), false);
    await page.unroute('**/api/settings/storage/plan');
    await page.locator('#move-apply').click();
    assert.match(await page.locator('dialog[open]').textContent(), /moved/);
    await page.locator('dialog[open] [data-cancel]').click();
    assert.equal(moves.length, 0);
    await page.locator('#move-destination').fill(path.join(moveParent, 'elsewhere'));
    assert.equal(await page.locator('#move-apply').isDisabled(), true);
    // Recovery also waits for its confirmation; cancelling sends nothing.
    const recoveries = [];
    page.on('request', request => { if (request.url().endsWith('/api/settings/storage/recover')) recoveries.push(1); });
    await page.locator('#move-recover summary').click();
    await page.locator('#recover-id').fill('0'.repeat(32));
    await page.locator('#recover-action').selectOption('rollback');
    await page.locator('#recover-run').click();
    assert.match(await page.locator('dialog[open]').textContent(), /되돌리/);
    await page.locator('dialog[open] [data-cancel]').click();
    assert.equal(recoveries.length, 0);
    assert.match(await page.locator('#move-status').textContent(), /다시 사전 점검/);

    for (const width of [1440, 1024, 768, 390]) {
      await settleViewport(page, width, 900);
      for (const tab of ['common-tab', 'maintenance-tab']) {
        await page.locator('#' + tab).click();
        await page.waitForFunction(id => document.getElementById(id).getAttribute('aria-selected') === 'true', tab);
        await settled(page);
        const report = await overflowReport(page);
        assert.equal(report, '', `horizontal overflow at ${width}px on ${tab}: ${report}`);
      }
    }
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
