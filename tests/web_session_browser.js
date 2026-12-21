// Real browser check of the session flow: private file -> /launch -> start script -> page (see test_web_session.py).
const [base, fileUrl, otherBase, modulePath, executablePath, startPage, otherLaunch] = process.argv.slice(2);
const { chromium } = require(modulePath);
const assert = require('assert');
// What the OS does when it opens an address: a new top-level tab with no earlier page and no
// opener. Playwright's newPage leaves an about:blank entry behind (history.length 2), so the tab is
// opened by a neutral page instead, cut from it ('noopener').
const osTab = async (context, address, from = 'about:blank') => {
  const start = await context.newPage();
  await start.goto(from);
  const [tab] = await Promise.all([context.waitForEvent('page'), start.evaluate(target => { window.open(target, '_blank', 'noopener'); }, address)]);
  await start.close();
  return tab;
};

(async () => {
  const browser = await chromium.launch({ executablePath, headless: true });
  try {
    const port = new URL(base).port;
    const context = await browser.newContext();
    const page = await context.newPage();

    // A typed address or a bookmark: no session yet.
    let response = await page.goto(base + '/setup');
    assert.strictEqual(response.status(), 403);
    assert.ok((await page.textContent('h1')).includes('다시 열어주세요'));

    // T-182 D34: the start address pasted into a tab that already showed a page is refused there,
    // and its key stays for a fresh tab.
    await page.goto(fileUrl);
    await page.waitForFunction(() => document.querySelector('#launch-message')?.textContent.includes('새 탭에서 열지 않아'));
    assert.ok(!page.url().includes('#k='), 'the key stays in the address bar');
    assert.strictEqual((await context.cookies(base)).filter(item => item.name.startsWith('devroster_session_')).length, 0);

    // What the app does: the OS opens the private file in a new tab, which forwards to /launch,
    // whose start script uses the key and moves on to the page.
    const fresh = await osTab(context, fileUrl, startPage);
    await fresh.waitForURL(base + '/setup', { timeout: 15000 });
    assert.ok(await fresh.title());
    const facts = await fresh.evaluate(async () => ({
      status: (await fetch('/api/setup/bootstrap')).status,
      tab: sessionStorage.getItem('devroster-tab') || '',
      kept: localStorage.getItem('devroster-tab'),
      name: window.name,
      history: history.length,
    }));
    assert.strictEqual(facts.status, 200);
    assert.match(facts.tab, /^[A-Za-z0-9_-]{43}$/);
    assert.strictEqual(facts.kept, null);
    assert.strictEqual(facts.name, '');
    assert.strictEqual(facts.history, 1);  // the forward and the start page replaced each other

    const cookie = (await context.cookies(base)).find(item => item.name === 'devroster_session_' + port);
    assert.ok(cookie, 'session cookie missing');
    assert.strictEqual(cookie.httpOnly, true);
    assert.strictEqual(cookie.sameSite, 'Strict');
    assert.ok(!(await fresh.evaluate(() => document.cookie)).includes('devroster_session'));

    // The address bar no longer holds the key (that it works once only: test_web_session.py).
    assert.ok(!fresh.url().includes('#k=') && !fresh.url().includes('key='));

    // T-182 D22: a tab the start page did not open (a bookmark, a typed address, "open in new tab")
    // shows the page, says why it cannot work, and gets no data.
    response = await page.goto(base + '/setup');
    assert.strictEqual(response.status(), 200);
    await page.waitForSelector('#app-tab-notice');
    assert.ok((await page.textContent('#app-tab-notice')).includes('DevRoster 앱에서 다시 열어 주세요'));
    assert.ok((await page.textContent('#app-tab-notice')).includes('앱을 띄운 터미널에 Enter 안내가 있으면'));
    assert.ok((await page.textContent('#app-tab-notice')).includes('devroster app --no-browser'));
    assert.strictEqual(await page.evaluate(async () => (await fetch('/api/setup/bootstrap')).status), 403);
    assert.strictEqual(await fresh.$('#app-tab-notice'), null);  // the tab the app opened has no such notice

    // A server the same app opened for another project shows its pages to this browser, but its data
    // only to a tab of its own (its port's key).
    response = await page.goto(otherBase + '/setup');
    assert.strictEqual(response.status(), 200);
    const otherRefused = await page.evaluate(async () => { const answer = await fetch('/api/setup/bootstrap'); return [answer.status, (await answer.json()).code]; });
    assert.deepStrictEqual(otherRefused, [403, 'session_required']);  // its own page, but no key of its own
    assert.strictEqual(await fresh.evaluate(async other => (await fetch(other + '/api/setup/bootstrap', { credentials: 'include' }).catch(() => null))?.status ?? 0, otherBase), 0);
    // A tab that server's own start address opened (as setup's project-open does) reads it.
    const otherTab = await osTab(context, otherLaunch, startPage);
    await otherTab.waitForURL(otherBase + '/setup', { timeout: 15000 });
    assert.strictEqual(await otherTab.evaluate(async () => (await fetch('/api/setup/bootstrap')).status), 200);
    assert.strictEqual(await otherTab.$('#app-tab-notice'), null);
    assert.strictEqual(await fresh.evaluate(async () => (await fetch('/api/setup/bootstrap')).status), 200);  // each tab its own port

    // localhost is another site for the browser: the cookie is not sent there.
    response = await page.goto(`http://localhost:${port}/setup`);
    assert.strictEqual(response.status(), 403);

    // Another browser profile has nothing.
    const stranger = await (await browser.newContext()).newPage();
    response = await stranger.goto(base + '/api/setup/bootstrap');
    assert.strictEqual(response.status(), 403);
    // The server removed the private file when the key was used: nothing left to open or read.
    await assert.rejects(stranger.goto(fileUrl), /ERR_FILE_NOT_FOUND/);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
