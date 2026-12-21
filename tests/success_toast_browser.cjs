'use strict';
// T-24 U11 (K27): a successful action shows a toast; the status line keeps only a next step,
// progress, a warning or a failure. One event, one announcement path (no new live region besides
// #ui-toasts); focus stays where the user acted; reduced motion turns the toast animation off;
// no horizontal overflow at 1440/1024/768/390 while a toast is shown.
// Focus also stays off <body> when the pressed control's block goes (setup classification, review
// code comment, preview connect/comment/stop), and two standing warnings on /wiki add up.
// /review (incl. a changed file and a preview service), /wiki and /changes answer from fixed API
// replies (page.route); /setup fixes only shared_ai and the unclassified environment; the rest is
// the real temporary workspace. No AI call, no outside network.
// Usage: node tests/success_toast_browser.cjs PLAYWRIGHT_MODULE BROWSER BASE
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const base = process.argv[4];

const LIVE = '[aria-live],[role=status],[role=alert],[role=log]';
// Controls disabled, hidden or redrawn during a request used to drop focus to <body>; the screens now
// give it back through DevRosterUI.holdFocus (T-24 U11). Every focus check below is strict.
const FOCUS_GAPS = new Set();

(async () => {
  const browser = await chromium.launch({executablePath: process.argv[3], headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}, reducedMotion: 'reduce', permissions: ['clipboard-read', 'clipboard-write']});
    // Every toast element the page adds, in order (a toast may close before it is read).
    await context.addInitScript(() => {
      globalThis.__toastLog = [];
      new MutationObserver(records => {
        for (const r of records) for (const n of r.addedNodes) if (n.nodeType === 1 && n.classList.contains('toast')) globalThis.__toastLog.push(n.textContent);
      }).observe(document, {childList: true, subtree: true});
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    const mark = () => page.evaluate(() => globalThis.__toastLog.length);
    const toastsSince = n => page.evaluate(n => globalThis.__toastLog.slice(n), n);
    const toast = text => page.locator('#ui-toasts .toast', {hasText: text}).first().waitFor();
    const text = sel => page.locator(sel).textContent();
    // Announcement paths: live regions outside the toast stack, and the stack itself.
    const paths = () => page.evaluate(LIVE => {
      const region = document.getElementById('ui-toasts');
      return {
        outside: [...document.querySelectorAll(LIVE)].filter(e => !e.closest('#ui-toasts')).length,
        regions: document.querySelectorAll('#ui-toasts').length,
        live: region?.getAttribute('aria-live') || null,
        roles: [...document.querySelectorAll('#ui-toasts .toast')].map(t => t.getAttribute('role')),
      };
    }, LIVE);
    // Outermost live containers that carry the sentence (where a screen reader hears it).
    const announcers = sentence => page.evaluate(([LIVE, sentence]) => [...document.querySelectorAll(LIVE)]
      .filter(e => e.textContent.includes(sentence) && !e.parentElement?.closest(LIVE))
      .map(e => e.id || e.className), [LIVE, sentence]);
    async function onePath(sentence, before) {
      assert.deepEqual(await announcers(sentence), ['ui-toasts'], `"${sentence}" is announced only by the toast stack`);
      const after = await paths();
      assert.equal(after.outside, before.outside, `no new live region besides #ui-toasts ("${sentence}")`);
      assert.equal(after.regions, 1);
      assert.equal(after.live, 'polite');
      assert.ok(after.roles.every(r => r === 'status'), 'a success toast is a polite status');
    }
    async function focusStays(name, selector) {
      // Focus is given back when the request ends, which may be just after the toast appears.
      await page.waitForFunction(selector => document.activeElement?.matches(selector), selector, {timeout: 2000}).catch(() => {});
      const where = await page.evaluate(selector => {
        const a = document.activeElement;
        return {inToast: !!a?.closest('#ui-toasts'), target: !!a?.matches(selector), body: !a || a === document.body, at: a ? a.tagName + '#' + a.id : 'none'};
      }, selector);
      assert.equal(where.inToast, false, `${name}: the toast does not take focus`);
      if (FOCUS_GAPS.has(name)) assert.ok(where.target || where.body, `${name}: focus on ${selector} (known gap: body), got ${where.at}`);
      else assert.ok(where.target, `${name}: focus stays on ${selector}, got ${where.at}`);
    }
    // Reach a control with the keyboard: from the control before it, Tab.
    async function tabTo(selector) {
      await page.focus(selector);
      await page.keyboard.press('Shift+Tab');
      await page.keyboard.press('Tab');
      assert.ok(await page.evaluate(s => document.activeElement?.matches(s), selector), `Tab reaches ${selector}`);
    }

    // Fixed replies for the screens that need a task, a change or wiki items.
    // With `reviewFiles` on, /review also has one changed file (diff, code comments) and a preview
    // service (connect, capture, screen comment, stop); off, it has no files and no preview.
    let decisions = [], complete = true, reviewFiles = false, threads = [], previewActive = false, previewShot = null;
    const digest = 'd'.repeat(64);
    const capture = {id: 'C1', current: true, path: '/', viewport: {width: 1280, height: 800}, created_at: 1, blocked_origins: [], console: [], console_total: 0,
      elements: [{index: 0, tag: 'button', testid: 'save', text: '저장', path: 'body>button', rect: {x: 10, y: 10, width: 100, height: 40}}]};
    const previewReply = () => ({services: [{id: 'web', origin: 'http://127.0.0.1:5173'}], browser_available: true, threads: [], decisions: [],
      sessions: previewActive ? [{id: 'S1', state: 'active', origin: 'http://127.0.0.1:5173', generation: 1, owned: false}] : [],
      captures: previewShot ? [previewShot] : []});
    await page.route('**/api/review/**', route => {
      const path = new URL(route.request().url()).pathname.replace('/api/review/', '');
      const body = route.request().method() === 'POST' ? route.request().postDataJSON() : {};
      if (path === 'bootstrap') return route.fulfill({json: {token: 't', task: {id: 'T', title: '알림 확인 작업'}, complete, review_digest: digest, decisions, threads,
        modules: reviewFiles ? [{id: 'app', base_commit: 'a'.repeat(40), hidden: {}, files: [{path: 'src/app.js', stage: 'unstaged', status: 'M'}]}] : [],
        stages: reviewFiles ? {unstaged: '작업본 변경'} : {}}});
      if (path === 'evidence') return route.fulfill({json: {verification: {current: true, reason: 'fixture', gates: []}, publish: [], foreign_commits: {}}});
      if (path === 'decision') { decisions = [...decisions, {decision: body.decision, actor: 'user', created_at: 1, current: true, note: body.note}]; return route.fulfill({json: {ok: true}}); }
      if (reviewFiles) {
        if (path === 'diff') return route.fulfill({json: {module: 'app', stage: 'unstaged', path: 'src/app.js', status: 'M', binary: false, truncated: false, review_digest: digest,
          hunks: [{header: '@@ -1 +1 @@', lines: [{kind: 'del', old: 1, new: null, text: 'const a = 1;'}, {kind: 'add', old: null, new: 1, text: 'const a = 2;'}]}]}});
        if (path === 'comment') {
          const anchor = {module: body.module, stage: body.stage, path: body.path, side: body.side, line: body.line};
          threads = [...threads, {id: 'TH' + (threads.length + 1), state: 'open', display_state: 'open', version: 1, body: body.body, anchor}];
          return route.fulfill({json: {ok: true}});
        }
        if (path === 'preview') return route.fulfill({json: previewReply()});
        if (path === 'preview-prepare') return route.fulfill({json: {service: {id: 'web', argv: ['npm', 'run', 'dev'], module: 'app', cwd: '.', origin: 'http://127.0.0.1:5173'}, running: true, notice: '연결만 합니다.', confirm_digest: 'c'.repeat(64)}});
        if (path === 'preview-start') { previewActive = true; return route.fulfill({json: {ok: true}}); }
        if (path === 'preview-capture') { previewShot = capture; return route.fulfill({json: {available: true, ...capture}}); }
        if (path === 'preview-detail') return route.fulfill({json: capture});
        if (path === 'preview-comment') return route.fulfill({json: {ok: true}});
        if (path === 'preview-stop') { previewActive = false; return route.fulfill({json: {ok: true}}); }
        if (path === 'designs') return route.fulfill({json: {designs: []}});
      }
      return route.fulfill({status: 404, json: {error: 'not in this fixture'}});
    });
    let renderError = '', wikiDelay = 0, itemsFail = false;
    await page.route('**/api/wiki/**', route => {
      const path = new URL(route.request().url()).pathname.replace('/api/wiki/', '');
      if (path === 'bootstrap') return route.fulfill({json: {token: 't', pages: {faq: 'FAQ'}, projects: [{id: 'EXAMPLE', name: 'Example'}], workspace_project: 'EXAMPLE'}});
      const item = id => ({item_id: id, revision: 1, state: 'candidate', page: 'faq', content: {title: id + ' 항목', check: '확인'}, sources: []});
      if (path === 'items') return itemsFail ? route.fulfill({status: 500, json: {error: '목록 오류'}}) : route.fulfill({json: {items: [item('W1'), item('W2')]}});
      if (wikiDelay) return new Promise(r => setTimeout(r, wikiDelay)).then(() => route.fulfill({json: {state: 'active', rendered: {directory: 'docs/wiki'}}}));
      return route.fulfill({json: {state: 'active', rendered: {directory: 'docs/wiki'}, ...(renderError ? {render_error: renderError} : {})}});
    });
    let changeState = 'proposed';
    const change = () => ({id: 'CH-1', project_id: 'EXAMPLE', state: changeState, actor: 'tester', version: 1, reason: '알림 확인 변경', proposal_json: '{}', source_import_id: '', target_import_id: changeState === 'applied' ? 'IMP-2' : '', design_id: 'D2', plan_id: 'P2'});
    await page.route('**/api/changes/**', async route => {
      const path = new URL(route.request().url()).pathname.replace('/api/changes/', '');
      if (path === 'bootstrap') { const response = await route.fetch(); const json = await response.json(); json.changes = [change()]; return route.fulfill({response, json}); }
      if (path === 'detail') return route.fulfill({json: {change: change(), impacts: [], delta: {}}});
      if (path === 'apply') { changeState = 'applied'; return route.fulfill({json: change()}); }
      return route.continue();
    });

    // /setup: a clean step save is a toast; the status line keeps the next step only.
    await page.goto(base + '/setup#project');
    await page.waitForFunction(() => document.getElementById('name').value);
    let before = await paths();
    await page.fill('#name', '알림 확인 프로젝트');
    await page.locator('#project-actions [data-step-save]').click();
    await toast('설정을 저장했습니다');
    const setupNotice = await text('#notice');
    assert.doesNotMatch(setupNotice, /저장했습니다/);
    assert.match(setupNotice, /환경 진단/);
    await onePath('설정을 저장했습니다', before);
    await focusStays('setup-save', '#project-actions [data-step-save], #project-actions [data-step-state]');
    // Revert: the revert button turns off once nothing is left to revert; focus goes to the step state.
    await page.fill('#name', '되돌릴 이름');
    await page.focus('#project-actions [data-step-revert]');
    await page.keyboard.press('Enter');
    await toast('저장한 값으로 되돌렸습니다');
    await focusStays('setup-revert', '#project-actions [data-step-state]');

    // /setup: a save with warnings keeps them on the status line as an error, with no success toast.
    await page.route('**/api/setup/save', async route => {
      const response = await route.fetch(); const json = await response.json();
      json.warnings = ['검증 명령 하나를 찾지 못했습니다.'];
      await route.fulfill({response, json});
    });
    let n = await mark();
    await page.fill('#name', '경고 확인 프로젝트');
    await page.locator('#project-actions [data-step-save]').click();
    await page.waitForFunction(() => /검증 명령 하나를 찾지 못했습니다/.test(document.getElementById('notice').textContent));
    assert.ok(await page.locator('#notice').evaluate(e => e.classList.contains('error')), 'a warning is shown as an error line');
    assert.deepEqual(await toastsSince(n), [], 'no success toast for a save with warnings');
    await page.unroute('**/api/setup/save');

    // /setup: a failure still stays on the status line (not a toast).
    await page.route('**/api/setup/save', route => route.fulfill({status: 409, json: {error: '다른 곳에서 설정이 바뀌었습니다.'}}));
    await page.goto('about:blank');  // a hash-only move would not reload the page
    await page.goto(base + '/setup#project');
    await page.waitForFunction(() => document.getElementById('name').value);
    n = await mark();
    await page.fill('#name', '충돌 확인');
    await page.locator('#project-actions [data-step-save]').click();
    await page.waitForFunction(() => /다른 곳에서/.test(document.getElementById('notice').textContent));
    assert.deepEqual(await toastsSince(n), []);
    // The draft is still unsaved, so the save button stays on and keeps focus (not the step state).
    await focusStays('setup-save-failed', '#project-actions [data-step-save]');
    await page.unroute('**/api/setup/save');

    // /setup without the shared UI: the success sentence and the next step stay on the status line.
    await page.goto('about:blank');  // a hash-only move would not reload the page
    await page.goto(base + '/setup#project');
    await page.waitForFunction(() => document.getElementById('name').value);
    await page.evaluate(() => { delete globalThis.DevRosterUI; });
    n = await mark();
    await page.fill('#name', '대체 경로 프로젝트');
    await page.locator('#project-actions [data-step-save]').click();
    await page.waitForFunction(() => /설정을 저장했습니다\./.test(document.getElementById('notice').textContent));
    assert.match(await text('#notice'), /설정을 저장했습니다\. 환경 진단/);
    assert.deepEqual(await toastsSince(n), []);

    // /setup: the first save that makes this project's AI tools the shared ones (fixed here with
    // shared_ai) says so in the toast only; the status line keeps the login and diagnosis steps.
    await page.route('**/api/setup/save', async route => {
      const response = await route.fetch(); const json = await response.json();
      json.shared_ai = true;
      await route.fulfill({response, json});
    });
    // Going to the same page with only a new #step does not load it again: start from a blank page.
    await page.goto('about:blank');
    await page.goto(base + '/setup#project');
    await page.waitForFunction(() => document.getElementById('name').value);
    before = await paths();
    n = await mark();
    await page.fill('#name', '공통 AI 프로젝트');
    await page.locator('#project-actions [data-step-save]').click();
    await toast('설정을 저장했습니다');
    const sharedSentence = '이 프로젝트의 AI 도구가 공통 AI 도구가 되었습니다';
    assert.ok((await toastsSince(n)).some(t => t.includes(sharedSentence)), `the toast says "${sharedSentence}"`);
    const sharedNotice = await text('#notice');
    assert.ok(!sharedNotice.includes(sharedSentence), `the status line does not repeat the success sentence: ${sharedNotice}`);
    assert.match(sharedNotice, /로그인은 AI 도구 메뉴에서/);
    assert.match(sharedNotice, /환경 진단/);
    await onePath(sharedSentence, before);
    await page.unroute('**/api/setup/save');

    // /setup: confirming the environment classification by keyboard hides its panel; focus goes to
    // the environment fields, not <body>. The panel shows only for unclassified values (fixed here).
    const setupBootstrap = url => new URL(url).pathname === '/api/setup/bootstrap';
    await page.route(setupBootstrap, async route => {
      const response = await route.fetch(); const json = await response.json();
      json.settings.environment_classified = false;
      if (!json.settings.environment.length) json.settings.environment = [{key: 'APP_PORT', value: '********'}];
      await route.fulfill({response, json});
    });
    await page.goto('about:blank');
    await page.goto(base + '/setup#environment');
    const classify = page.locator('#env-classify button', {hasText: '이 표시대로 분류 확정'});
    await classify.waitFor();
    await classify.focus();
    await page.keyboard.press('Enter');
    await toast('분류를 반영했습니다');
    assert.equal(await page.locator('#env-classify').isHidden(), true);
    await focusStays('setup-classify', '#env-rows input');
    await page.unroute(setupBootstrap);

    // /ai: saving is a toast; nothing stays on the status line.
    await page.goto(base + '/ai');
    // #save is in the page itself; the tool cards (each with a status line) come with the first answer.
    await page.locator('#tool-cards [data-login-status]').first().waitFor();
    before = await paths();
    await page.locator('#save').click();
    await toast('저장했습니다 (r');
    assert.equal((await text('#notice')).trim(), '');
    await onePath('저장했습니다 (r', before);
    await focusStays('ai-save', '#save');

    // /ai: a finished app login updates only the login status cell (no status line, no toast).
    await page.route('**/api/settings/ai/login', route => route.fulfill({json: {job_id: 'job', done: true, logged_in: true, output: 'ok'}}));
    const card = page.locator('details.card[data-provider=claude_cli]');
    await card.evaluate(e => { e.open = true; });
    n = await mark();
    // Whatever the shared status line says stays: a login success only updates its own cell.
    await page.evaluate(() => { document.getElementById('notice').textContent = '이전 안내 문구'; });
    await card.locator('.cli-login button', {hasText: 'DevRoster 전용 로그인'}).click();
    await page.waitForFunction(() => document.querySelector('.cli-login [data-login-status=claude_cli]')?.textContent === '로그인됨');
    assert.equal((await text('#notice')).trim(), '이전 안내 문구');
    assert.deepEqual(await toastsSince(n), []);
    await focusStays('ai-login', '.cli-login button:not([hidden])');
    await page.unroute('**/api/settings/ai/login');
    // A key save redraws the key rows: focus goes to the same key's new field.
    const keyField = page.locator('#key-rows input[type=password]').first();
    const keyId = await keyField.getAttribute('id');
    await keyField.fill('test-value-not-a-secret');
    await page.locator('#key-rows input[type=password]').first().locator('xpath=ancestor::div[1]').locator('button').first().focus();
    await page.keyboard.press('Enter');
    await toast('키를 저장했습니다');
    await focusStays('ai-key', '#' + keyId);

    // /source: copying the path is a toast; reached and pressed with the keyboard.
    await page.goto(base + '/source?module=source&path=src/source.txt&line=1');
    await page.locator('#viewer-badge .viewer-badge').waitFor();
    before = await paths();
    await tabTo('#copy-path');
    await page.keyboard.press('Enter');
    await toast('상대 경로를 복사했습니다');
    assert.doesNotMatch(await text('#notice'), /복사했습니다/);
    await onePath('상대 경로를 복사했습니다', before);
    await focusStays('source-copy', '#copy-path');

    // /workflows: a save that finished while the draft changed is a status-line warning, no toast.
    await page.goto(base + '/workflows');
    await page.waitForLoadState('networkidle');
    await page.locator('#clone').click();
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/api/workflows/save', async route => { await held; await route.continue(); });
    n = await mark();
    await page.locator('#save').click();
    await page.locator('#auto-layout').click();  // changes the draft while the save runs
    release();
    await page.waitForFunction(() => /저장하는 동안 바뀐 내용은 아직 저장되지 않았습니다/.test(document.getElementById('status').textContent));
    assert.ok(!(await toastsSince(n)).some(t => /Workflow를 저장했습니다/.test(t)), 'no success toast when part of the draft is unsaved');
    await page.unroute('**/api/workflows/save');
    // A clean save is a toast and leaves the status line empty.
    before = await paths();
    await page.locator('#save').click();
    await toast('Workflow를 저장했습니다');
    assert.equal((await text('#status')).trim(), '');
    await onePath('Workflow를 저장했습니다', before);
    await focusStays('workflow-save', '#save');
    // The check, by keyboard: a toast; the result list stays in #validation.
    await tabTo('#validate');
    await page.keyboard.press('Enter');
    await toast('Workflow 검사를 마쳤습니다');
    assert.equal((await text('#status')).trim(), '');
    assert.notEqual((await text('#validation')).trim(), '');
    await focusStays('workflow-validate', '#validate');
    // Auto layout: the toast says what happened, the status line keeps the next step.
    await page.locator('#auto-layout').click();
    await toast('자동 배치를 적용했습니다');
    assert.equal((await text('#status')).trim(), '저장해야 반영됩니다.');
    await focusStays('workflow-layout', '#auto-layout');

    // /review: an approval and a change request are toasts; the notice line stays empty.
    await page.goto(base + '/review?task=T');
    await page.locator('#review-layout:not([hidden])').waitFor();
    await page.waitForFunction(() => !document.querySelector('#decision-form button[type=submit]').disabled);
    before = await paths();
    await page.locator('#decision-form button[type=submit]').click();
    await toast('현재 변경 내용에 대한 승인을 기록했습니다');
    assert.equal(await page.locator('#review-notice').isHidden(), true);
    assert.equal((await text('#review-notice')).trim(), '');
    assert.equal(await page.locator('#review-error').isHidden(), true);
    await onePath('현재 변경 내용에 대한 승인을 기록했습니다', before);
    await focusStays('review-approve', '#decision-form');
    // The change request, by keyboard: arrow to the option, Tab to the button, Enter.
    await page.focus('input[name=decision][value=approved]');
    await page.keyboard.press('ArrowDown');
    assert.ok(await page.locator('input[name=decision][value=rejected]').isChecked());
    await page.keyboard.press('Tab');
    await page.keyboard.press('Tab');
    assert.ok(await page.evaluate(() => document.activeElement?.matches('#decision-form button[type=submit]')));
    await page.keyboard.press('Enter');
    await toast('수정 요청을 기록했습니다');
    assert.equal((await text('#review-notice')).trim(), '');
    await focusStays('review-reject', '#decision-form button[type=submit]');
    // A standing warning (here: only part of the change is shown) survives a success.
    complete = false;
    await page.goto(base + '/review?task=T');
    await page.locator('#review-layout:not([hidden])').waitFor();
    await page.waitForFunction(() => /일부만 표시/.test(document.getElementById('review-notice').textContent));
    await page.locator('input[name=decision][value=rejected]').check();
    await page.locator('#decision-form button[type=submit]').click();
    await toast('수정 요청을 기록했습니다');
    await page.waitForTimeout(300);
    assert.match(await text('#review-notice'), /일부만 표시/, 'the partial-view warning stays after a success');
    complete = true;

    // /review: a code comment hides its form when the file is drawn again; focus goes back to the
    // diff (not <body>). Reached and sent with the keyboard.
    reviewFiles = true;
    await page.goto(base + '/review?task=T');
    await page.locator('#review-layout:not([hidden])').waitFor();
    const diffLine = page.locator('#diff-body .diff-line').first();
    await diffLine.waitFor();
    await diffLine.focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.activeElement?.id === 'comment-body');
    await page.keyboard.type('이 값이 맞는지 확인해주세요.');
    await page.keyboard.press('Tab');
    assert.ok(await page.evaluate(() => document.activeElement?.matches('#comment-form button[type=submit]')), 'Tab reaches the comment button');
    await page.keyboard.press('Enter');
    await toast('코멘트를 남겼습니다');
    assert.equal(await page.locator('#comment-form').isHidden(), true);
    await focusStays('review-comment', '#diff-body, #diff-body *');
    // The preview panel is redrawn after each action; focus goes to what is left of it.
    await page.locator('#review-screen-tab').click();
    await page.locator('#preview-prepare:not([hidden])').waitFor();
    await page.locator('#preview-prepare button[type=submit]').click();
    await page.locator('#preview-confirm:not([hidden])').waitFor();
    // Connect: the confirm block goes; focus goes to the capture path.
    await page.focus('#preview-start button[type=submit]');
    await page.keyboard.press('Enter');
    await toast('미리보기 서비스에 연결했습니다');
    await page.locator('#preview-session:not([hidden])').waitFor();
    assert.equal(await page.locator('#preview-confirm').isHidden(), true);
    await focusStays('review-preview-connect', '#preview-path');
    // Capture (its button stays), then a screen comment: the comment form goes; focus to the path.
    await page.focus('#preview-capture button[type=submit]');
    await page.keyboard.press('Enter');
    const elementButton = page.locator('#preview-elements button').first();
    await elementButton.waitFor();
    // This fixture serves no capture picture: the picture and its boxes are hidden with a notice
    // (never an earlier picture under these boxes, T-182 D19); the element list stays usable.
    await page.waitForFunction(() => document.getElementById('preview-image').hidden && document.getElementById('preview-overlay').hidden);
    assert.match(await page.locator('#preview-status').textContent(), /캡처 이미지를 불러오지 못했습니다/);
    await elementButton.focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.activeElement?.id === 'preview-body');
    await page.keyboard.type('버튼 위치를 확인해주세요.');
    await page.keyboard.press('Tab');
    assert.ok(await page.evaluate(() => document.activeElement?.matches('#preview-comment button[type=submit]')), 'Tab reaches the screen comment button');
    await page.keyboard.press('Enter');
    await toast('화면 코멘트를 남겼습니다');
    assert.equal(await page.locator('#preview-comment').isHidden(), true);
    await focusStays('review-preview-comment', '#preview-path');
    // Stop: the session block (and the path field) goes; focus goes to the service check button.
    await page.focus('#preview-stop');
    await page.keyboard.press('Enter');
    await toast('미리보기 연결을 종료했습니다');
    await page.locator('#preview-session').waitFor({state: 'hidden'});
    await focusStays('review-preview-stop', '#preview-prepare button[type=submit]');
    reviewFiles = false; threads = []; previewActive = false; previewShot = null;

    // /wiki: a clean decision is a toast; a failed reading-copy refresh stays in #wiki-result.
    await page.goto(base + '/wiki');
    await page.locator('.wiki-card').first().waitFor();
    await page.fill('#wiki-actor', '검토자');
    before = await paths();
    await page.locator('.wiki-card', {hasText: 'W1 r1'}).locator('button', {hasText: '승인'}).click();
    await toast('W1 r1: 운영 중(으)로 바꿨습니다');
    assert.equal((await text('#wiki-result')).trim(), '');
    await onePath('W1 r1: 운영 중(으)로 바꿨습니다', before);
    await focusStays('wiki-decide', '.wiki-card[data-item-id="W1"]');
    // Focus the user moved elsewhere while the decision was in flight stays there.
    wikiDelay = 800;
    await page.locator('.wiki-card', {hasText: 'W2 r1'}).locator('button', {hasText: '반려'}).click();
    await page.focus('#wiki-actor');
    await page.waitForTimeout(1300);
    assert.ok(await page.evaluate(() => document.activeElement?.id === 'wiki-actor'), 'a field moved to meanwhile keeps focus');
    wikiDelay = 0;
    // The decision succeeded but the list did not reload: a standing warning, not "승인 실패".
    itemsFail = true;
    await page.locator('.wiki-card', {hasText: 'W2 r1'}).locator('button', {hasText: '승인'}).click();
    await page.waitForFunction(() => /목록을 새로 불러오지 못했습니다/.test(document.getElementById('wiki-result').textContent));
    assert.doesNotMatch(await text('#wiki-result'), /승인 실패/);
    itemsFail = false;
    await page.goto(base + '/wiki');
    await page.locator('.wiki-card').first().waitFor();
    await page.fill('#wiki-actor', '검토자');
    renderError = '디스크가 가득 찼습니다';
    n = await mark();
    await page.locator('.wiki-card', {hasText: 'W2 r1'}).locator('button', {hasText: '승인'}).click();
    await page.waitForFunction(() => /열람본 갱신 실패: 디스크가 가득 찼습니다/.test(document.getElementById('wiki-result').textContent));
    assert.match(await text('#wiki-result'), /^W2 r1: 운영 중\(으\)로 바꿨습니다\./);
    assert.deepEqual(await toastsSince(n), [], 'no toast when the reading copy was not refreshed');
    // Both at once: the list reload failure is added after the reading-copy warning (not over it).
    itemsFail = true;
    n = await mark();
    await page.locator('.wiki-card', {hasText: 'W1 r1'}).locator('button', {hasText: '승인'}).click();
    await page.waitForFunction(() => /목록을 새로 불러오지 못했습니다/.test(document.getElementById('wiki-result').textContent));
    const bothWarnings = await text('#wiki-result');
    assert.match(bothWarnings, /^W1 r1: 운영 중\(으\)로 바꿨습니다\..* 열람본 갱신 실패: 디스크가 가득 찼습니다 상태는 바꿨지만 목록을 새로 불러오지 못했습니다: 목록 오류$/,
      `the reading-copy warning stays and the list failure follows it: ${bothWarnings}`);
    assert.deepEqual(await toastsSince(n), []);
    itemsFail = false;
    renderError = '';

    // /changes: applying is a toast; the next step and the links stay by the result. The apply
    // button goes with the decided change, so focus lands on the detail panel (not <body>).
    const openChange = async () => {
      await page.goto(base + '/changes');
      await page.locator('.change-card').first().waitFor();
      await page.locator('.change-card button', {hasText: '상세 보기'}).click();
      await page.locator('#change-decision:not([hidden])').waitFor();
      await page.locator('#change-apply').click();
      await page.locator('dialog.modal [data-ok]').waitFor();
      assert.ok(await page.evaluate(() => document.activeElement?.matches('dialog.modal [data-ok]')), 'the dialog opens on its confirm button');
    };
    await openChange();
    before = await paths();
    await page.keyboard.press('Enter');
    await toast('변경을 적용했습니다');
    await page.waitForFunction(() => document.getElementById('changes-result').textContent.trim());
    assert.equal((await text('#changes-result')).trim(), '새 설계를 승인한 뒤 계획을 승인해야 후속 작업이 생성됩니다.');
    assert.match(await text('#changes-result-links'), /새 설계 승인/);
    assert.equal(await page.locator('#changes-error').isHidden(), true);
    await onePath('변경을 적용했습니다', before);
    await page.waitForFunction(() => document.activeElement?.id === 'changes-detail');
    await focusStays('changes-apply', '#changes-detail');
    // Without the shared UI the success sentence and the next step stay together in #changes-result.
    changeState = 'proposed';
    await openChange();
    await page.evaluate(() => { delete globalThis.DevRosterUI; });
    n = await mark();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => /변경을 적용했습니다\./.test(document.getElementById('changes-result').textContent));
    assert.equal((await text('#changes-result')).trim(), '변경을 적용했습니다. 새 설계를 승인한 뒤 계획을 승인해야 후속 작업이 생성됩니다.');
    assert.deepEqual(await toastsSince(n), []);
    changeState = 'proposed';

    // Reduced motion turns the toast animation off; without it the toast slides in.
    const animation = async target => {
      await target.goto(base + '/source?module=source&path=src/source.txt&line=1');
      await target.locator('#viewer-badge .viewer-badge').waitFor();
      await target.evaluate(() => globalThis.DevRosterUI.toast('움직임 확인'));
      return target.locator('#ui-toasts .toast').first().evaluate(e => ({name: getComputedStyle(e).animationName, seconds: parseFloat(getComputedStyle(e).animationDuration)}));
    };
    const reduced = await animation(page);
    assert.ok(reduced.seconds <= 0.001, `reduced motion: toast animation ${reduced.seconds}s`);
    await page.locator('#ui-toasts .toast .t-close').first().click();
    assert.equal(await page.locator('#ui-toasts .toast').count(), 0, 'reduced motion: a closed toast goes at once');
    const moving = await (await browser.newContext({viewport: {width: 1440, height: 1000}, reducedMotion: 'no-preference'})).newPage();
    const full = await animation(moving);
    assert.equal(full.name, 'ui-toast-in');
    assert.ok(full.seconds >= 0.1, `without reduced motion the toast animates (${full.seconds}s)`);
    await moving.context().close();

    // No horizontal overflow at four widths while a toast is shown; the toast stays on screen.
    // /source shows its own toast by copying; the other screens show their success sentence.
    const screens = {
      '/setup': '설정을 저장했습니다.', '/ai': '저장했습니다 (r2). 다음에 승인하는 작업부터 적용됩니다.',
      '/workflows': 'Workflow를 저장했습니다.', '/source?module=source&path=src/source.txt&line=1': '',
      '/review?task=T': '현재 변경 내용에 대한 승인을 기록했습니다.', '/changes': '변경 제안을 저장했습니다. 현재 작업·승인·실행에는 영향이 없습니다.',
      '/wiki': 'W1 r1: 운영 중(으)로 바꿨습니다. 열람본 docs/wiki 갱신.',
    };
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const [path, sentence] of Object.entries(screens)) {
        await page.goto(base + path);
        await page.waitForLoadState('networkidle');
        if (sentence) await page.evaluate(s => globalThis.DevRosterUI.toast(s), sentence);
        else await page.locator('#copy-path').click();
        const shown = page.locator('#ui-toasts .toast').first();
        await shown.waitFor();
        await shown.evaluate(e => Promise.all(e.getAnimations().map(a => a.finished)).then(() => new Promise(r => requestAnimationFrame(r))));
        const box = await shown.evaluate(e => { const r = e.getBoundingClientRect(); return {left: r.left, right: r.right, bottom: r.bottom, inner: e.scrollWidth - e.clientWidth, width: document.documentElement.clientWidth, height: innerHeight}; });
        const extra = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        assert.ok(extra <= 0, `no horizontal overflow at ${width}px on ${path} with a toast (${extra})`);
        assert.ok(box.left >= 0 && box.right <= box.width && box.bottom <= box.height && box.inner <= 0, `toast on screen at ${width}px on ${path}: ${JSON.stringify(box)}`);
      }
    }
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
