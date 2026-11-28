'use strict';
// T-17 2/3: notes do not block screen approval; several comments close with one memo.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(process.argv[4] + '/studio?project_id=' + process.argv[5]);
    await page.waitForFunction(id => document.getElementById('projects').value === id, process.argv[5]);
    await page.click('[data-step=mock]');
    await page.waitForFunction(() => document.querySelector('[data-element-id="search"]'));
    const comment = async (element, kind, body) => {
      await page.click(`[data-element-id="${element}"]`);
      await page.check('#comment-kind-' + kind);
      await page.fill('#inspector textarea', body);
      await page.click('#element-comment-add');
      await page.waitForFunction(text => [...document.querySelectorAll('#screen-comments-list td p')].some(p => p.textContent === text), body);
    };
    await comment('search', 'note', '검색창 색은 참고만');
    assert.equal(await page.locator('#approve-screen').isDisabled(), false, 'an open note does not block approval');
    assert.match(await page.locator('#screen-comments-list').textContent(), /참고 · 열림/);
    await comment('search', 'change', '검색창을 넓혀주세요');
    await comment('list-heading', 'change', '제목을 줄여주세요');
    assert.equal(await page.locator('#approve-screen').isDisabled(), true, 'an open change request blocks approval');
    // Batch: select all, the memo is required because change requests are among them.
    await page.check('#comment-select-all');
    assert.match(await page.locator('#comment-selected-count').textContent(), /3개 선택됨/);
    await page.click('#comment-batch-resolve');
    assert.equal(await page.locator('#comment-batch-error').isVisible(), true);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'comment-batch-memo');
    await page.fill('#comment-batch-memo', '함께 반영함');
    // Changing the selection redraws the list: the memo being written stays.
    await page.locator('#screen-comments-list input[type=checkbox][data-comment]').first().uncheck();
    await page.locator('#screen-comments-list input[type=checkbox][data-comment]').first().check();
    assert.equal(await page.inputValue('#comment-batch-memo'), '함께 반영함');
    // While the request is on its way the memo and the selection cannot change; a failure unlocks them as they were.
    let release;
    let held = new Promise(resolve => { release = resolve; });
    await page.route('**/api/studio/comment-batch', async route => { await held; await route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: '다른 변경이 저장되었습니다.' }) }); });
    await page.click('#comment-batch-resolve');
    assert.equal(await page.locator('#comment-batch-memo').isDisabled(), true);
    assert.equal(await page.locator('#comment-batch-resolve').isDisabled(), true);
    await page.locator('#comment-batch-resolve').dispatchEvent('click');  // a second click changes nothing
    assert.equal(await page.locator('#comment-batch-memo').isDisabled(), true);
    release();
    await page.waitForFunction(() => !document.getElementById('comment-batch-memo').disabled);
    assert.equal(await page.inputValue('#comment-batch-memo'), '함께 반영함');
    await page.unroute('**/api/studio/comment-batch');
    // Process two of three; while the page refreshes the project list, the next draft is started and kept.
    await page.locator('#screen-comments-list input[type=checkbox][data-comment]').first().uncheck();
    let releaseList;
    const listHeld = new Promise(resolve => { releaseList = resolve; });
    // The project list refresh even fails afterwards: the processed request must not come back.
    await page.route('**/api/studio/bootstrap', async route => { await listHeld; await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '목록 오류' }) }); });
    const sent = page.waitForRequest(r => r.url().endsWith('/api/studio/comment-batch'));
    await page.click('#comment-batch-resolve');
    assert.equal((await sent).postDataJSON().resolution, '함께 반영함');
    await page.waitForFunction(() => document.getElementById('screen-comments-list').textContent.match(/· 처리 완료/g)?.length === 2);
    await page.locator('#screen-comments-list input[type=checkbox][data-comment]').first().check();
    await page.fill('#comment-batch-memo', '마지막 메모');
    releaseList();
    await page.waitForTimeout(200);
    await page.unroute('**/api/studio/bootstrap');
    assert.equal(await page.inputValue('#comment-batch-memo'), '마지막 메모');
    assert.match(await page.locator('#comment-selected-count').textContent(), /1개 선택됨/);
    await page.click('#comment-batch-resolve');
    await page.waitForFunction(() => document.getElementById('screen-comments-list').textContent.match(/· 처리 완료/g)?.length === 3);
    await page.waitForFunction(() => !document.getElementById('comment-select-all'));  // nothing left to select
    assert.equal(await page.locator('#approve-screen').isDisabled(), false);
    assert.equal((await page.locator('#screen-comments-list').textContent()).match(/· 처리 완료/g).length, 3);
    // Keyboard: a single checkbox toggles with Space and keeps focus after the list redraws.
    await comment('list-heading', 'note', '참고 둘');
    assert.equal(await page.inputValue('#comment-batch-memo'), '');  // a new draft after success
    const box = page.locator('#screen-comments-list input[type=checkbox][data-comment]');
    await box.focus();
    await page.keyboard.press('Space');
    assert.match(await page.locator('#comment-selected-count').textContent(), /1개 선택됨/);
    assert.equal(await page.evaluate(() => document.activeElement?.dataset?.comment !== undefined), true);
    await page.click('[data-step=handoff]');
    assert.match(await page.locator('#handoff-status').textContent(), /✓ 미해결 수정 요청 없음/);
    assert.match(await page.locator('#handoff-status').textContent(), /참고 의견 1개/);
    await page.click('[data-step=mock]');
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
