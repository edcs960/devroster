'use strict';
// T-24 U10: shared connections used from /integrations (K23), locked reference targets (K24) and
// messenger scope with the approve-command confirmation (K25).
// Usage: node tests/connections_references_browser.cjs BASE PLAYWRIGHT_MODULE BROWSER
const assert = require('node:assert/strict');
const [base, modulePath, executable] = process.argv.slice(2);
const {chromium} = require(modulePath);
const {hold, firstOf, overflowReport, within, WAIT} = require('./browser_sync.cjs');

const modal = page => page.locator('dialog.modal[open]');
// `step` names the confirmation in a failure, with what the page said at that moment (T-106).
const answer = async (page, ok, step) => {
  try {
    await modal(page).waitFor();
    await modal(page).locator(ok ? '[data-ok]' : '[data-cancel]').click();
    await modal(page).waitFor({state: 'detached'});
  } catch (error) {
    // Bounded: a renderer that stopped must not keep the original failure from being reported.
    const said = await within(page.evaluate(() => [...document.querySelectorAll('#notice, [role=status], .toast')]
      .map(node => node.textContent.trim()).filter(Boolean).join(' | ')), '화면 문구 읽기', 5000)
      .catch(() => '(읽지 못함)');
    throw new Error(`확인 대화상자(${step}): ${error.message}\n화면 문구: ${said}`, {cause: error});
  }
};
const toast = async (page, pattern) => page.locator('.toast', {hasText: pattern}).first().waitFor();
const overflow = page => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
// Every part of a screen that fills in on its own answer, with the content the fixture gives it
// (T-106): one marker does not mean the whole screen is drawn, and "not empty" can still be a
// placeholder. Each screen's reads are independent of each other.
const textOf = (selector, source) => new RegExp(source).test(document.querySelector(selector)?.textContent || '');
const READY = {
  '/integrations': [
    () => !!document.querySelector('#shared-list .shared-row[data-id="team-github"]'),
    () => !!document.querySelector('#connections article.card, #connections .empty'),
  ],
  '/references': [
    () => document.getElementById('project').options.length >= 2,
    () => /^대상: “/.test(document.getElementById('attach-target').textContent),
    () => /^\d+개$/.test(document.getElementById('approved-count').textContent),
    () => !!document.querySelector('#approve-studio-screens input[name=approve-screen]')
      || /확정할 화면 명세가 없습니다/.test(document.getElementById('approve-studio-screens').textContent),
  ],
  '/messengers': [() => /Example/.test(document.getElementById('messenger-project').textContent)],
  '/settings': [
    () => /불러왔습니다/.test(document.getElementById('notice').textContent),
    () => /API 모델|읽지 못했습니다/.test(document.getElementById('auto-prices-status').textContent),
  ],
};
const screenReady = (page, path) => Promise.all(READY[path].map(check => page.waitForFunction(check)));

(async () => {
  const browser = await chromium.launch({executablePath: executable, headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}, reducedMotion: 'reduce'});
    const page = await context.newPage();
    page.setDefaultTimeout(WAIT);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    // Conflicts (409) and one failed list read (500) are provoked on purpose; the browser logs them.
    page.on('console', m => { if (m.type() === 'error' && !/status of (409|500)/.test(m.text())) errors.push(m.text()); });
    const writes = [];
    page.on('request', request => { if (request.method() === 'POST') writes.push(new URL(request.url()).pathname); });
    const posted = path => writes.filter(p => p === path).length;

    // ---- K23: /integrations "공통 연결 사용" ---------------------------------------------------
    await page.goto(base + '/integrations#shared');
    const row = page.locator('#shared-list .shared-row', {hasText: 'team-github'});
    await row.waitFor();
    assert.match(await row.textContent(), /v2/);
    await row.getByRole('button', {name: '이 프로젝트에서 사용'}).click();
    await page.locator('#bind-dialog[open]').waitFor();
    assert.equal(await page.locator('#bind-version option').count(), 2);
    assert.equal(await page.locator('#bind-version').inputValue(), '2');
    assert.equal(await page.locator('#bind-scopes input[type=checkbox]').count(), 3);
    // Another version shows that version's allowed scopes.
    await page.locator('#bind-version').selectOption('1');
    assert.equal(await page.locator('#bind-scopes input[type=checkbox]').count(), 2);
    // Credential: the project's secret names only (a plain setting is not offered).
    const credentials = await page.locator('#bind-credential option').evaluateAll(options => options.map(o => o.value));
    assert.deepEqual(credentials, ['', 'PROJECT_TOKEN']);
    // At least one scope.
    for (const box of await page.locator('#bind-scopes input').all()) await box.uncheck();
    await page.locator('#bind-submit').click();
    assert.match(await page.locator('#bind-error').textContent(), /자료 범위/);
    assert.equal(await modal(page).count(), 0);
    await page.locator('#bind-scopes input').first().check();
    // Cancelling the confirmation sends nothing.
    await page.locator('#bind-submit').click();
    await answer(page, false, '공통 연결 지정 취소');
    assert.equal(posted('/api/integrations/shared-bind'), 0);
    await page.locator('#bind-submit').click();
    await answer(page, true, '공통 연결 지정');
    await toast(page, '연결을 지정했습니다');
    assert.equal(await page.locator('#bind-dialog').evaluate(d => d.open), false);
    // The toast shows before both lists reload; focus moves into the card only after they do.
    await page.waitForFunction(() => document.querySelector('#connections .card[data-id="team-github"]')?.contains(document.activeElement));
    const card = page.locator('#connections .card[data-id="team-github"]');
    assert.match(await card.textContent(), /공통 연결 team-github v1/);

    // A change made elsewhere after the dialog opened: 409 keeps the draft and asks again.
    await row.getByRole('button', {name: '이 프로젝트에서 사용'}).click();
    await page.locator('#bind-dialog[open]').waitFor();
    assert.equal(await page.locator('#bind-overwrite').isVisible(), true);
    const token = await page.evaluate(async () => (await (await fetch('/api/integrations/bootstrap')).json()).token);
    const shared = await page.evaluate(async () => (await (await fetch('/api/integrations/shared')).json()));
    const operation = shared.connections[0].versions[1].operations[0];
    const other = await page.evaluate(async ([token, operation, expected]) => (await fetch('/api/integrations/shared-bind', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Local-Token': token}, body: JSON.stringify({local_id: 'team-github', connection_id: 'team-github', version: 2, scopes: ['repo-C'], operations: [operation], expected_version: expected})})).status, [token, operation, shared.local['team-github'].version]);
    assert.equal(other, 200);
    await page.locator('#bind-version').selectOption('2');
    await page.locator('#bind-submit').click();
    await answer(page, true, '다른 버전으로 지정');
    await page.waitForFunction(() => /다른 곳에서/.test(document.getElementById('bind-error').textContent));
    assert.equal(await page.locator('#bind-dialog').evaluate(d => d.open), true);
    assert.equal(await page.locator('#bind-version').inputValue(), '2');
    assert.match(await page.locator('#bind-overwrite').textContent(), /v2/);
    // The conflict redrew the list; closing still returns focus to that connection's button.
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.activeElement?.closest('.shared-row')?.dataset.id === 'team-github');
    await row.getByRole('button', {name: '이 프로젝트에서 사용'}).click();
    await page.locator('#bind-dialog[open]').waitFor();
    await page.locator('#bind-version').selectOption('2');
    await page.locator('#bind-submit').click();
    await answer(page, true, '버전 다시 지정');
    await toast(page, '연결을 지정했습니다');
    await page.setViewportSize({width: 390, height: 900});
    await row.getByRole('button', {name: '이 프로젝트에서 사용'}).click();
    await page.locator('#bind-dialog[open]').waitFor();
    assert.ok(await overflow(page) <= 0, 'bind dialog fits 390px');
    await page.keyboard.press('Escape');
    await page.setViewportSize({width: 1440, height: 1000});

    // ---- K23: /settings keeps definitions, versions and disabling only -----------------------
    await page.goto(base + '/settings#connection-bind');
    await page.locator('#connection-list li').first().waitFor();
    assert.equal(await page.locator('#bind-form').count(), 0);
    assert.equal(await page.locator('#connection-bind').isVisible(), true);
    assert.equal(await page.locator('#connection-bind a').getAttribute('href'), '/integrations#shared');
    const item = page.locator('#connection-list li', {hasText: 'team-github'});
    const latestDefinition = () => page.evaluate(async () => (await (await fetch('/api/settings/global')).json()).connections.find(r => r.connection_id === 'team-github').definition);
    const v2 = await latestDefinition();
    assert.ok(Object.keys(v2.bound_arguments || {}).length, 'the fixture definition differs from the provider defaults');
    await item.getByRole('button', {name: '새 버전 등록'}).click();
    assert.equal(await page.locator('#connection-id').inputValue(), 'team-github');
    assert.equal(await page.locator('#connection-id').evaluate(input => input.readOnly), true);
    await page.locator('#connection-scopes').fill('repo-A, repo-B, repo-C, repo-D');
    await page.locator('#connection-submit').click();
    await toast(page, 'team-github v3을(를) 등록했습니다');
    await page.locator('#connection-list li', {hasText: 'team-github · v3'}).waitFor();
    // The new version from the screen keeps every field the form does not show.
    const v3 = await latestDefinition();
    assert.deepEqual(v3.scopes, ['repo-A', 'repo-B', 'repo-C', 'repo-D']);
    for (const key of Object.keys(v2)) if (key !== 'scopes') assert.deepEqual(v3[key], v2[key], key);
    assert.equal(await page.locator('#connection-id').evaluate(input => input.readOnly), false);
    await item.getByRole('button', {name: '새 버전 등록'}).click();
    const setupToken = await page.evaluate(async () => (await (await fetch('/api/settings/global')).json()).token);
    const newer = await page.evaluate(async token => {
      const data = await (await fetch('/api/settings/global')).json();
      const row = data.connections.find(r => r.connection_id === 'team-github');
      return (await fetch('/api/settings/connections', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Setup-Token': token}, body: JSON.stringify({connection_id: 'team-github', config: row.definition, expected_version: row.version})})).status;
    }, setupToken);
    assert.equal(newer, 200);
    await page.locator('#connection-submit').click();
    await page.waitForFunction(() => /다른 곳에서 team-github의 새 버전/.test(document.getElementById('connection-status').textContent));
    // The screen reloads the list after the message: start the next form from the newest row (v4),
    // not from the row still shown while that reload runs (it would be refused with 409 again).
    await page.locator('#connection-list li', {hasText: 'team-github · v4'}).waitFor();
    assert.equal(await page.locator('#connection-id').evaluate(input => input.readOnly), false);
    assert.equal(await page.locator('#connection-submit').textContent(), '등록');
    // A late answer to an earlier registration leaves a form started after it alone.
    // The registration is held until the new form is edited, then the list reload that follows
    // the answer (v5) says the answer has been handled.
    let releasePost, heldPost = false;
    const postGate = new Promise(resolve => { releasePost = resolve; });
    await page.route('**/api/settings/connections', async route => {
      if (route.request().method() === 'POST' && !heldPost) { heldPost = true; await postGate; }
      await route.continue();
    });
    await item.getByRole('button', {name: '새 버전 등록'}).click();
    const registered = page.waitForResponse(r => r.url().endsWith('/api/settings/connections') && r.request().method() === 'POST');
    await page.locator('#connection-submit').click();
    await item.getByRole('button', {name: '새 버전 등록'}).click();
    await page.locator('#connection-scopes').fill('repo-A, repo-E');
    releasePost();
    assert.equal((await registered).status(), 200);
    await page.locator('#connection-list li', {hasText: 'team-github · v5'}).waitFor();
    assert.equal(await page.locator('#connection-scopes').inputValue(), 'repo-A, repo-E');
    assert.equal(await page.locator('#connection-id').evaluate(input => input.readOnly), true);
    await page.unroute('**/api/settings/connections');
    await page.locator('#connection-reset').click();

    // ---- K24: /references targets are separate, locked and confirmed --------------------------
    const studio = await page.evaluate(async () => (await (await fetch('/api/studio/bootstrap')).json()));
    const create = title => page.evaluate(async ([token, title]) => (await (await fetch('/api/studio/create', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Studio-Token': token}, body: JSON.stringify({title, brief: 'brief'})})).json()).project, [studio.token, title]);
    const planA = await create('Plan A');
    const planB = await create('Plan B');
    // A slow answer for the first choice must not overwrite the second.
    let releaseA;
    const gateA = new Promise(resolve => { releaseA = resolve; });
    await page.route('**/api/design-references/attach-target?project_id=' + planA.id, async route => { await gateA; await route.continue(); });
    await page.goto(base + '/references');
    await page.locator('#attach-card').waitFor();
    assert.equal(await page.locator('#profile-card #apply-profile').count(), 1);
    assert.equal(await page.locator('#attach-card #attach').count(), 1);
    await page.waitForFunction(() => document.getElementById('project').options.length >= 2);
    await page.locator('#project').selectOption(planA.id);
    await page.locator('#project').selectOption(planB.id);
    await page.waitForFunction(() => /Plan B/.test(document.getElementById('attach-target').textContent));
    // Release Plan A's answer only now, and know when the page has read it: the page drops it in
    // microtasks right after its body is parsed, before the next poll below.
    await page.evaluate(id => {
      const json = Response.prototype.json;
      Response.prototype.json = async function () { const value = await json.call(this); if (this.url.includes('project_id=' + id)) window.staleRead = true; return value; };
    }, planA.id);
    releaseA();
    await page.waitForFunction(() => window.staleRead === true);
    assert.match(await page.locator('#attach-target').textContent(), /Plan B/);
    await page.unroute('**/api/design-references/attach-target?project_id=' + planA.id);
    assert.match(await page.locator('#profile-target').textContent(), /참고 자료 0개/);
    await page.locator('input[name=reference]').first().check();
    await page.locator('#attach').click();
    await answer(page, false, '기획 연결 취소');
    assert.equal(posted('/api/design-references/attach'), 0);
    // Plan B changes after the page read it: the attach is refused and the target re-read.
    const before = await page.locator('#attach-target').textContent();
    const refToken = await page.evaluate(async () => (await (await fetch('/api/design-references/bootstrap')).json()).token);
    const refId = await page.locator('input[name=reference]').first().getAttribute('value');
    const bumped = await page.evaluate(async ([token, id, version, ref]) => (await fetch('/api/design-references/attach', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Local-Token': token}, body: JSON.stringify({project_id: id, version, ids: [ref]})})).status, [refToken, planB.id, planB.version, refId]);
    assert.equal(bumped, 200);
    await page.locator('#attach').click();
    await answer(page, true, '기획 버전이 바뀐 뒤 연결');
    await page.waitForFunction(() => /그사이 바뀌었습니다/.test(document.getElementById('notice').textContent));
    // The line reads '기획 버전을 다시 읽는 중…' first; wait for the re-read target itself.
    await page.waitForFunction(text => { const now = document.getElementById('attach-target').textContent; return now !== text && /연결된 참고 자료 1개/.test(now); }, before);
    // While the new version is being read (held below), changing the selection must not re-enable the old one.
    const reread = await hold(page, '**/api/design-references/attach-target?*', {timeout: WAIT});
    try {
      await page.locator('#attach').click();
      await answer(page, true, '대상 다시 읽는 중 연결');
      await toast(page, '참고 자료를 연결했습니다');
      await reread.hit;
      await page.locator('input[name=reference]').first().uncheck();
      await page.locator('input[name=reference]').first().check();
      assert.equal(await page.locator('#attach').isDisabled(), true);
    } finally { reread.release(); }
    await page.waitForFunction(() => /연결된 참고 자료 1개/.test(document.getElementById('attach-target').textContent) && !document.getElementById('attach').disabled);
    await reread.stop();
    // Switching away and back while an attach runs reads the old version again before the write
    // lands (held below); the attach still re-reads the shown project afterwards and only then unlocks.
    const oldVersion = (await page.locator('#attach-target').textContent()).match(/기획 v(\d+) /)[1];
    const write = await hold(page, '**/api/design-references/attach', {method: 'POST', timeout: WAIT});
    const written = page.waitForResponse(r => r.url().endsWith('/api/design-references/attach') && r.request().method() === 'POST');
    written.catch(() => {});  // awaited below unless an assertion fails first
    try {
      await page.locator('#attach').click();
      await answer(page, true, '연결 쓰기 보류 중');
      await write.hit;
      await page.locator('#project').selectOption(planA.id);
      await page.locator('#project').selectOption(planB.id);
      await page.waitForFunction(old => { const now = document.getElementById('attach-target').textContent; return /Plan B/.test(now) && now.includes('기획 v' + old + ' '); }, oldVersion);
    } finally { write.release(); }
    await written;
    await page.waitForFunction(() => !document.getElementById('attach').disabled);
    const shownB = await page.evaluate(async id => (await (await fetch('/api/design-references/attach-target?project_id=' + id)).json()).version, planB.id);
    assert.match(await page.locator('#attach-target').textContent(), new RegExp('기획 v' + shownB + ' '));
    await write.stop();
    // apply-profile moves the project version that approve sends: approving waits for the
    // approved list to be read again, and stays off if that read fails.
    assert.equal(await page.locator('#approve').isEnabled(), true);
    const relist = await hold(page, '**/api/design-references/approved', {timeout: WAIT});
    try {
      await page.locator('#apply-profile').click();
      await answer(page, true, '개발 흐름 참고 설정(목록 보류)');
      await toast(page, '기본 참고 자료를 설정했습니다');
      await relist.hit;
      assert.equal(await page.locator('#approve').isDisabled(), true);
    } finally { relist.release(); }
    await page.waitForFunction(() => /참고 자료 1개/.test(document.getElementById('profile-target').textContent) && !document.getElementById('approve').disabled);
    await relist.stop();
    await page.route('**/api/design-references/approved', route => route.fulfill({status: 500, json: {error: '목록을 읽지 못했습니다.'}}));
    await page.locator('#apply-profile').click();
    await answer(page, true, '개발 흐름 참고 설정(목록 500)');
    await toast(page, '기본 참고 자료를 설정했습니다');
    await page.waitForFunction(() => !document.getElementById('apply-profile').disabled);
    assert.equal(await page.locator('#approve').isDisabled(), true);
    assert.match(await page.locator('#notice').textContent(), /목록을 읽지 못했습니다/);
    await page.unroute('**/api/design-references/approved');
    // Approving locks the button from the request on: changing the selection meanwhile cannot send a second one.
    await page.reload();
    await page.waitForFunction(() => !document.getElementById('approve').disabled);
    const approvesBefore = posted('/api/design-references/approve');
    const approving = await hold(page, '**/api/design-references/approve', {method: 'POST', timeout: WAIT});
    try {
      await page.locator('#approve-names').fill('로그인');
      await page.locator('#approve').click();
      await answer(page, true, '확정 디자인 지정');
      await approving.hit;
      await page.locator('input[name=reference]').first().uncheck();
      await page.locator('input[name=reference]').first().check();
      assert.equal(await page.locator('#approve').isDisabled(), true);
      await page.locator('#approve').click({force: true}).catch(() => {});
      assert.equal(await modal(page).count(), 0, 'no second confirmation while the first approve runs');
    } finally { approving.release(route => route.fulfill({json: {approval: {}, profile_version: 1}})); }
    await toast(page, '확정 디자인으로 지정했습니다');
    await page.waitForFunction(() => !document.getElementById('approve').disabled);
    assert.equal(posted('/api/design-references/approve') - approvesBefore, 1);
    await approving.stop();
    // A reload started before a write answers late, with the version from before the write: it
    // must not bring that version back. The old answer is fetched first and held until after.
    // The held answer is fetched before the write; `ready` fails with a message (not a hang) if the
    // reload never asks or the fetch fails, and the gate is opened in `finally` whatever happens.
    let boots = 0, heldReady, heldFailed, release;
    const ready = new Promise((resolve, reject) => { heldReady = resolve; heldFailed = reject; });
    ready.catch(() => {});
    const readyTimer = setTimeout(() => heldFailed(new Error('요청이 오지 않음: GET /api/design-references/bootstrap')), 10000);
    readyTimer.unref();
    const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/api/design-references/bootstrap', async route => {
      boots += 1;
      if (boots !== 1) return route.continue();
      let json;
      try { json = await (await route.fetch()).json(); } catch (error) { heldFailed(error); throw error; }
      clearTimeout(readyTimer);
      heldReady();
      await gate;
      return route.fulfill({json}).catch(() => {});
    });
    let latest;
    try {
      await page.locator('#refresh').click();
      await ready;
      await page.locator('#apply-profile').click();
      await answer(page, true, '새로 고침 뒤 개발 흐름 참고 설정');
      await toast(page, '기본 참고 자료를 설정했습니다');
      await page.waitForFunction(() => !document.getElementById('apply-profile').disabled);
      latest = await page.evaluate(async () => (await (await fetch('/api/design-references/bootstrap')).json()).profile.project_version);
      // The held load replaces the connection list and judges the profile in the same step, so a
      // marker option that disappears says the stale answer has been handled.
      await page.evaluate(() => { const marker = document.createElement('option'); marker.dataset.held = '1'; document.getElementById('connection').append(marker); });
    } finally { clearTimeout(readyTimer); release(); }
    await page.waitForFunction(() => !document.querySelector('#connection option[data-held]'));
    assert.match(await page.locator('#profile-target').textContent(), new RegExp('프로젝트 버전 ' + latest + '$'));
    await page.unroute('**/api/design-references/bootstrap');

    // ---- K25: /messengers scope and the approve-command confirmation --------------------------
    await page.goto(base + '/messengers');
    await page.waitForFunction(() => /Example/.test(document.getElementById('messenger-project').textContent));
    assert.match(await page.locator('#slack-token-title').textContent(), /이 컴퓨터 공통/);
    assert.match(await page.locator('#slack-settings-title').textContent(), /이 프로젝트/);
    assert.match(await page.locator('#listener-title').textContent(), /이 프로젝트/);
    assert.match(await page.locator('label', {has: page.locator('#enabled')}).textContent(), /리스너 시작 허용/);
    await page.locator('[data-command="approve"]').check();
    await page.locator('#settings-save').click();
    await modal(page).waitFor();
    assert.equal(await modal(page).locator('[data-ok].danger').count(), 1);
    // A dangerous confirmation does not accept Ctrl+Enter.
    await page.keyboard.press('Control+Enter');
    assert.equal(await modal(page).count(), 1);
    await answer(page, false, '메신저 승인 명령 취소');
    assert.equal(posted('/api/messengers/save'), 0);
    await page.locator('#settings-save').click();
    await answer(page, true, '메신저 승인 명령 켜기');
    await toast(page, '설정을 저장했습니다');
    assert.equal(posted('/api/messengers/save'), 1);
    // Already on: saving again asks nothing.
    const savedAgain = page.waitForResponse(r => r.url().endsWith('/api/messengers/save') && r.request().method() === 'POST');
    const outcome = firstOf({saved: savedAgain, asked: modal(page).waitFor()});
    await page.locator('#settings-save').click();
    assert.equal(await outcome, 'saved');
    assert.equal(await modal(page).count(), 0);
    assert.equal(posted('/api/messengers/save'), 2);

    // ---- widths ---------------------------------------------------------------------------------
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const path of ['/integrations', '/references', '/messengers', '/settings']) {
        await page.goto(base + path);
        await screenReady(page, path);
        const report = await overflowReport(page);
        assert.equal(report, '', `horizontal overflow at ${width}px on ${path}: ${report}`);
      }
    }
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
