'use strict';
// T-24 U1·U2: menu groups, requirement tabs, and work-room deep links in the real app.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
const base = process.argv[4], SPECIAL = process.argv[5];
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text() + ' ' + (m.location().url || '')); });
    const selected = async () => (await page.textContent('#selected-id')).trim();
    // A hash-only change keeps the document, so each link is opened as a fresh page load.
    const openAgent = async url => { await page.goto('about:blank'); await page.goto(base + url); await page.waitForSelector('.task-choice'); await page.waitForTimeout(200); };
    // Menu: five scope groups; 공통 설정 has its own active item.
    await page.goto(base + '/settings'); await page.waitForSelector('#app-menu nav');
    assert.deepEqual(await page.locator('#app-menu nav h2').allTextContents(), ['홈', '기획', '개발', '이 프로젝트 설정', '모든 프로젝트 공통']);
    assert.equal(await page.getAttribute('#app-menu nav a[aria-current=page]', 'href'), '/settings');
    // Requirement tabs: both pages, current marked, menu item 요구사항 active on /changes, keyboard reachable.
    await page.goto(base + '/traceability'); await page.waitForSelector('.local-tabs');
    assert.equal(await page.getAttribute('.local-tabs a[aria-current=page]', 'href'), '/traceability');
    await page.focus('.local-tabs a[href="/traceability"]'); await page.keyboard.press('Tab');
    assert.match(await page.evaluate(() => document.activeElement.getAttribute('href')), /^\/changes(\?project_id=|$)/, 'Tab reaches the next local tab (it carries the project, T-24 K9)');
    await page.keyboard.press('Enter');
    await page.waitForURL(/\/changes(\?project_id=[^&]*)?$/); await page.waitForSelector('.local-tabs');
    assert.equal(await page.getAttribute('.local-tabs a[aria-current=page]', 'href'), '/changes');
    assert.equal(await page.getAttribute('#app-menu nav a[aria-current=page]', 'href'), '/traceability');
    // Deep links: three forms select the same task; ?task wins over ?task_id.
    for (const url of ['/agent?task=T2', '/agent?task_id=T2', '/agent#task=T2', '/agent?task=T2&task_id=T']) {
      await openAgent(url); assert.equal(await selected(), 'T2', url);
    }
    // ?task wins over ?task_id in the input that is sent, too.
    await openAgent('/agent?operation=task.explain&task=T2&task_id=T');
    assert.equal(await page.inputValue('#field-task_id'), 'T2');
    await openAgent('/agent?task=' + encodeURIComponent(SPECIAL)); assert.equal(await selected(), SPECIAL, 'special id in the query');
    await openAgent('/agent#task=' + encodeURIComponent(SPECIAL)); assert.equal(await selected(), SPECIAL, 'special id in the hash');
    // A badly escaped #task= is ignored: no notice, the default first task.
    await openAgent('/agent#task=%E0%A4%A'); assert.equal(await page.isVisible('#task-link-notice'), false); assert.equal(await selected(), 'T');
    // A missing task is reported; no other task is chosen in its place.
    await openAgent('/agent?task=NOPE');
    assert.match(await page.textContent('#task-link-notice'), /NOPE/);
    await openAgent('/agent?operation=task.explain&task=NOPE&task_id=T2');
    assert.match(await page.textContent('#task-link-notice'), /NOPE/); assert.equal(await page.inputValue('#field-task_id'), 'NOPE', 'the input names the requested task');
    assert.ok(!['T', 'T2', SPECIAL].includes(await selected()), 'no task chosen');
    // An operation link without a task keeps today's behaviour: no task is auto-selected (also for an unknown operation).
    for (const url of ['/agent?operation=design.approve&design_id=D&version=1', '/agent?operation=unknown.op']) {
      await openAgent(url); assert.ok(!['T', 'T2', SPECIAL].includes(await selected()), 'no task chosen: ' + url);
    }
    // The linked operation stays through polling when the state changes to one whose default differs
    // (ready → task.run), and so does an operation chosen by hand; a vanished task is reported.
    let fake = 'ready';
    await page.route('**/api/agent/tasks*', async route => {
      const response = await route.fetch(); const body = await response.json();
      body.tasks = (body.tasks || []).filter(task => fake !== 'gone' || task.id !== 'T2');
      for (const task of body.tasks) if (task.id === 'T2' && fake !== 'gone') task.state = fake;
      await route.fulfill({ response, json: body });
    });
    await openAgent('/agent?operation=task.review&task_id=T2');
    const label = await page.textContent('#title');
    await page.waitForTimeout(3500);
    fake = 'running'; await page.waitForTimeout(3500);
    assert.equal(await page.textContent('#title'), label, 'linked operation kept across a state change');
    assert.equal(await page.inputValue('#field-task_id'), 'T2');
    await openAgent('/agent?task=T2');
    await page.evaluate(() => { const select = document.getElementById('task-operation'); select.value = 'task.explain'; select.dispatchEvent(new Event('change')); }); const chosen = await page.textContent('#title');
    fake = 'ready'; await page.waitForTimeout(3500); fake = 'running'; await page.waitForTimeout(3500);
    assert.equal(await page.textContent('#title'), chosen, 'operation chosen by hand kept');
    // The real ⋯ menu path: 게시 opens its inputs; a typed value and the operation survive state changes.
    await openAgent('/agent?task=T2');
    await page.click('#more-actions'); await page.click('.ui-menu >> text=게시');
    await page.waitForSelector('#operation-editor:not([hidden])');
    const publish = await page.textContent('#title');
    const typed = page.locator('#fields input:not([readonly]), #fields textarea').first();
    await typed.fill('입력 유지 확인');
    fake = 'ready'; await page.waitForTimeout(3500); fake = 'running'; await page.waitForTimeout(3500);
    assert.equal(await page.textContent('#title'), publish, 'menu-chosen operation kept');
    assert.equal(await typed.inputValue(), '입력 유지 확인', 'typed input kept');
    assert.equal(await page.inputValue('#field-task_id'), 'T2');
    fake = 'gone'; await page.waitForTimeout(3500);
    assert.match(await page.textContent('#selected-title'), /다시 선택/, 'vanished task reported');
    await page.unroute('**/api/agent/tasks*');
    // Workflows reads the same encoding the home links produce (a space becomes '+').
    await page.goto(base + '/workflows?task=' + encodeURIComponent('T A').replace('%20', '+')); await page.waitForTimeout(300);
    assert.equal(await page.inputValue('#task-id'), 'T A');
    // A task chosen by hand stays chosen across polls.
    await openAgent('/agent?task=T2');
    await page.click('.task-choice[data-task-id="T"]'); await page.waitForTimeout(3500);
    assert.equal(await selected(), 'T');
    for (const [path, width] of [['/traceability', 1440], ['/changes', 1024], ['/agent?task=T2', 768], ['/changes', 390]]) {
      await page.setViewportSize({ width, height: 900 }); await page.goto(base + path); await page.waitForTimeout(300);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `${path} overflows at ${width}px (${overflow})`);
    }
    // The workflows check asks for 'T A', which has no run: its 400 is that page's own reported error.
    assert.deepEqual(errors.filter(e => !/favicon/.test(e) && !/executionstate\?task_id=T%20A/.test(e)), []);
    console.log('ok');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
