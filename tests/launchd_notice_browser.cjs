'use strict';
// T-197 PR②b: launchd override notices on top of the app's screens. Part one reads the real server
// (12 notices recorded): ten shown oldest first after the skip link, names as text, the 확인함 button
// marks them seen and the next two follow, another tab drops them on its next ask; no overflow at
// 1440/1024/768/390, keyboard reach, focus. Part two answers the routes from here: new words for the
// same number are drawn, the seen request carries the shown list's epoch, a 409 keeps the notice
// with an error toast, an answer sent before 확인함 is dropped, a hidden page does not ask, and a 404
// from the read-only dashboard server stops the asking silently. The page clock is installed: the 30 s rounds run without waiting.
// Usage: node tests/launchd_notice_browser.cjs PLAYWRIGHT_MODULE BROWSER BASE DASHBOARD_BASE
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const {hold, settled, settleViewport, overflowReport, WAIT} = require('./browser_sync.cjs');
const base = process.argv[4];
const LIST = '**/api/app/launchd', SEEN = '**/api/app/launchd-seen';

async function open(context, path, errors) {
  const page = await context.newPage();
  page.setDefaultTimeout(WAIT);
  page.on('pageerror', error => errors.push(String(error)));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  await page.clock.install();
  await page.goto(base + path);
  return page;
}

const items = page => page.locator('#app-launchd-notice .app-launchd-item');
const stampOf = (epoch, notices) => epoch[0] + ':' + notices.map(n => n.seq + '=' + n.lines.join('|')).join(',');  // the server hashes the words
const answer = (epoch, notices, more = 0) => ({status: 200, contentType: 'application/json',
  body: JSON.stringify({epoch, notices, more, stamp: stampOf(epoch, notices)})});
const notice = (seq, lines, command = null) => ({seq, title: '사용자 서비스 켜기·끄기 설정이 바뀌었습니다', lines, command});

(async () => {
  const browser = await chromium.launch({executablePath: process.argv[3], headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 900}});
    const errors = [];

    // --- part one: the real server --------------------------------------------------------------
    const page = await open(context, '/usage', errors);
    const box = page.locator('#app-launchd-notice');
    await box.waitFor();
    assert.equal(await box.getAttribute('role'), 'region');
    assert.equal(await items(page).count(), 10);
    assert.match(await box.locator('.app-launchd-summary').textContent(), /12건/);
    assert.match(await box.textContent(), /확인하지 않은 알림 2건이 더 있습니다/);
    assert.equal(await box.locator('code').count(), 9);  // the unconfirmed change: no command
    assert.match(await items(page).first().textContent(), /'com\.example\.odd'/);
    assert.equal(await page.evaluate(() => document.querySelector('body > .app-skip-link')?.nextElementSibling?.id), 'app-launchd-notice');
    for (const width of [1440, 1024, 768, 390]) {
      await settleViewport(page, width, 900);
      assert.equal(await overflowReport(page), '', `/usage ${width}px`);
    }
    await settleViewport(page, 1440, 900);
    // Keyboard: the skip link first, then the list (scrollable), then 확인함.
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement?.className), 'app-skip-link');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement?.className), 'app-launchd-list');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement?.textContent), '확인함');
    const marked = page.waitForResponse(response => new URL(response.url()).pathname === '/api/app/launchd-seen');
    await page.keyboard.press('Enter');
    assert.equal((await marked).status(), 200);
    await page.waitForFunction(() => document.querySelectorAll('#app-launchd-notice .app-launchd-item').length === 2);
    assert.equal(await page.evaluate(() => document.activeElement?.tagName), 'MAIN');
    assert.doesNotMatch(await box.textContent(), /더 있습니다/);

    const other = await open(context, '/agent', errors);  // another tab sees the same two
    await other.waitForFunction(() => document.querySelectorAll('#app-launchd-notice .app-launchd-item').length === 2);
    await box.getByRole('button', {name: '확인함'}).click();
    await box.waitFor({state: 'detached'});
    await other.clock.runFor(30000);  // its next round
    await other.locator('#app-launchd-notice').waitFor({state: 'detached'});
    await other.close();
    await page.close();

    console.log('step: part two');
    // --- part two: answers from here ------------------------------------------------------------
    let list = answer('a'.repeat(16), [notice(5, ['첫 문구 <img src=x>'], 'launchctl enable gui/501/com.example.five')]);
    let seenStatus = 200;
    const posted = [];
    await context.route(LIST, route => route.fulfill(list));
    await context.route(SEEN, route => {
      posted.push(JSON.parse(route.request().postData() || '{}'));
      route.fulfill({status: seenStatus, contentType: 'application/json',
        body: JSON.stringify(seenStatus === 200 ? {seen: true} : {error: '알림 목록이 바뀌었습니다. 새 목록을 확인한 뒤 다시 눌러 주세요.'})});
    });
    const stub = await open(context, '/usage', errors);
    const stubBox = stub.locator('#app-launchd-notice');
    await stubBox.locator('code').waitFor();
    assert.equal(await stubBox.locator('img').count(), 0, 'words are text only');
    assert.match(await stubBox.textContent(), /첫 문구 <img src=x>/);
    // The same number with new words (the record merged a later look): drawn again, command gone.
    list = answer('b'.repeat(16), [notice(5, ['바뀐 문구'])]);
    await stub.clock.runFor(30000);
    await stub.waitForFunction(() => /바뀐 문구/.test(document.querySelector('#app-launchd-notice')?.textContent || ''));
    assert.equal(await stubBox.locator('code').count(), 0);
    console.log('step: 409');
    // A 409: an error toast, the notice stays, the button is back and focused.
    seenStatus = 409;
    await stubBox.getByRole('button', {name: '확인함'}).focus();
    await stub.keyboard.press('Enter');
    await stub.locator('.toast.error').waitFor();
    // the shown list's epoch and the stamp of the words drawn (the server refuses others with 409)
    assert.deepEqual(posted.at(-1), {epoch: 'b'.repeat(16), through: 5, stamp: stampOf('b'.repeat(16), [notice(5, ['바뀐 문구'])])});
    await stub.waitForFunction(() => {
      const button = document.querySelector('#app-launchd-notice button');
      return button && !button.disabled && document.activeElement === button;
    });
    console.log('step: late answer');
    // An answer sent before 확인함 and arriving after it is dropped.
    seenStatus = 200;
    const late = await hold(stub, LIST);
    await stub.clock.runFor(30000);
    await late.hit;
    list = answer('b'.repeat(16), []);  // what the server says once these are marked seen
    await stubBox.getByRole('button', {name: '확인함'}).click();
    await stubBox.waitFor({state: 'detached'});
    late.release(route => route.fulfill(answer('b'.repeat(16), [notice(5, ['바뀐 문구'])])));
    await stub.clock.runFor(30000);
    await settled(stub);
    assert.equal(await stubBox.count(), 0, 'the late answer is not drawn');
    late.stop();
    console.log('step: saving');
    // While 확인함 is being saved no round asks (it could read the list before the save).
    list = answer('d'.repeat(16), [notice(7, ['저장 중'])]);
    await stub.clock.runFor(30000);
    await stubBox.waitFor();
    const saving = await hold(stub, SEEN, {method: 'POST'});
    let during = 0;
    const counter = request => { if (new URL(request.url()).pathname === '/api/app/launchd') during += 1; };
    stub.on('request', counter);
    await stubBox.getByRole('button', {name: '확인함'}).click();
    await saving.hit;
    // within the answer's 20 s: neither the 30 s round nor showing the page again asks
    await stub.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await stub.clock.runFor(19000);
    await settled(stub);
    assert.equal(during, 0, 'no ask while 확인함 is saved');
    list = answer('d'.repeat(16), []);
    saving.release(route => route.fulfill({status: 200, contentType: 'application/json', body: '{"seen":true}'}));
    await stubBox.waitFor({state: 'detached'});
    await settled(stub);
    assert.equal(await stubBox.count(), 0);
    stub.off('request', counter);
    saving.stop();
    console.log('step: transient');
    // A failed or cut answer skips one round only (the 404 of a server without the route stops asking).
    list = {status: 500, contentType: 'application/json', body: '{"error":"x"}'};
    await stub.clock.runFor(30000);
    await settled(stub);
    list = {status: 200, contentType: 'application/json', body: '{"epoch":'};
    await stub.clock.runFor(30000);
    await settled(stub);
    assert.equal(await stubBox.count(), 0);
    list = answer('e'.repeat(16), [notice(8, ['다시 물음'])]);
    await stub.clock.runFor(30000);
    await stubBox.waitFor();
    console.log('step: focus');
    // Cleared from another tab: the next round removes the box; focus that was not in it stays put.
    await stub.evaluate(() => document.activeElement?.blur());
    list = answer('e'.repeat(16), []);
    await stub.clock.runFor(30000);
    await stubBox.waitFor({state: 'detached'});
    assert.equal(await stub.evaluate(() => document.activeElement === document.body), true, 'focus not moved');
    console.log('step: hung');
    // An answer that never ends is given up after 20 s: the next round asks again.
    list = answer('f'.repeat(16), [notice(11, ['끝나지 않은 응답 뒤'])]);
    const hung = await hold(stub, LIST);
    await stub.clock.runFor(30000);
    await hung.hit;
    await stub.clock.runFor(30000);
    await stubBox.waitFor();
    hung.release(route => route.abort());
    hung.stop();
    // 확인함 with no answer: the button comes back and the list is read again (it may have been saved).
    const stuck = await hold(stub, SEEN, {method: 'POST'});
    let reread = 0;
    const rereads = request => { if (new URL(request.url()).pathname === '/api/app/launchd') reread += 1; };
    await stubBox.getByRole('button', {name: '확인함'}).click();
    await stuck.hit;
    stub.on('request', rereads);
    await stub.clock.runFor(21000);
    await settled(stub);
    assert.equal(reread, 1, 'read again after no answer');
    assert.equal(await stubBox.getByRole('button', {name: '확인함'}).isEnabled(), true);
    stub.off('request', rereads);
    stuck.release(route => route.abort());
    stuck.stop();
    console.log('step: counts only');
    // The same ten with one more waiting: the list stays (the reader's scroll), only the counts change.
    const ten = Array.from({length: 10}, (_, index) => notice(20 + index, ['줄 하나', '줄 둘', '줄 셋']));
    list = answer('g'.repeat(16), ten);
    await stub.clock.runFor(30000);
    await stubBox.locator('.app-launchd-item').nth(9).waitFor();
    const scrolled = await stub.evaluate(() => { const items = document.querySelector('.app-launchd-list'); items.dataset.kept = 'yes'; items.scrollTop = 40; return items.scrollTop; });
    assert.ok(scrolled > 0, 'the list scrolls');
    list = answer('g'.repeat(16), ten, 1);
    await stub.clock.runFor(30000);
    await stubBox.locator('.app-launchd-more').waitFor();
    assert.deepEqual(await stub.evaluate(() => { const items = document.querySelector('.app-launchd-list'); return [items.dataset.kept, items.scrollTop]; }), ['yes', scrolled]);
    assert.match(await stubBox.locator('.app-launchd-summary').textContent(), /11건/);
    list = answer('g'.repeat(16), []);
    await stub.clock.runFor(30000);
    await stubBox.waitFor({state: 'detached'});
    console.log('step: hidden');
    // A hidden page does not ask; it asks when it shows again.
    list = answer('c'.repeat(16), [notice(9, ['다시 보일 때'])]);
    await stub.evaluate(() => Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true}));
    let asked = 0;
    stub.on('request', request => { if (new URL(request.url()).pathname === '/api/app/launchd') asked += 1; });
    await stub.clock.runFor(60000);
    await settled(stub);
    assert.equal(asked, 0);
    await stub.evaluate(() => { Object.defineProperty(document, 'visibilityState', {value: 'visible', configurable: true}); document.dispatchEvent(new Event('visibilitychange')); });
    await stubBox.waitFor();
    assert.equal(asked, 1);
    await stub.close();

    console.log('step: dashboard');
    // The read-only dashboard server has no route: no notice, no error, no more asking (also on showing again).
    await context.unroute(LIST);
    await context.unroute(SEEN);
    const gone = await context.newPage();
    gone.setDefaultTimeout(WAIT);
    gone.on('pageerror', error => errors.push(String(error)));
    await gone.clock.install();
    let goneAsked = 0;
    gone.on('request', request => { if (new URL(request.url()).pathname === '/api/app/launchd') goneAsked += 1; });
    const first = gone.waitForResponse(response => new URL(response.url()).pathname === '/api/app/launchd');
    await gone.goto(process.argv[5] + '/');
    console.log('step: dashboard opened');
    assert.equal((await first).status(), 404);
    console.log('step: dashboard 404');
    await settled(gone);
    await gone.clock.runFor(120000);
    await gone.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await settled(gone);
    assert.equal(goneAsked, 1);
    assert.equal(await gone.locator('#app-launchd-notice').count(), 0);
    await gone.close();

    assert.deepEqual(errors.filter(text => !/404|409|500/.test(text)), []);  // the statuses answered on purpose
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
