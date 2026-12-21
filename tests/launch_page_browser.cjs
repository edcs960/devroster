'use strict';
// The start page in a real browser (T-182 D20·D34·D36·D37·D39·D51; see test_launch_page.py).
// argv: base, other origin, nine start addresses (named below), Playwright module, browser.
const assert = require('node:assert/strict');
const [base, otherBase, ...rest] = process.argv.slice(2);
const [opened, failing, controlled, framed, pasted, worker, poisoned, second, newTab, modulePath, executablePath] = rest;
const { chromium } = require(modulePath);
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

const LEFTOVER = '이전 데이터가 남아 있어';
const NOT_FRESH = '새 탭에서 열지 않아';
const PASTED = '아직 쓰지 않았습니다';
const said = (page, text) => page.waitForFunction(text => document.querySelector('#launch-message')?.textContent.includes(text), text);
const noKey = page => assert.doesNotMatch(page.url(), /#k=|key=/);
const tabKey = page => page.evaluate(() => sessionStorage.getItem('devroster-tab') || '');
const arrived = async page => {
  await page.waitForURL(base + '/setup');
  noKey(page);
  assert.match(await tabKey(page), /^[A-Za-z0-9_-]{43}$/);
  assert.equal(await page.evaluate(async () => (await fetch('/api/setup/bootstrap')).status), 200);
};
// A page of another local origin with no CSP or COOP of its own, answered by the test browser.
const neutralPage = async context => {
  await context.route(otherBase + '/neutral', route => route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>neutral</title>' }));
  const page = await context.newPage();
  await page.goto(otherBase + '/neutral');
  return page;
};

(async () => {
  // Chrome's local network access check would stop the neutral page's requests before they reach
  // the server; what is checked here is the server's own answers (Sec-Fetch-Dest, frame-ancestors, COOP).
  const browser = await chromium.launch({ executablePath, headless: true, args: ['--disable-features=LocalNetworkAccessChecks'] });
  try {
    // D34·D51: a page of this origin that opens the start address keeps no handle to it: the start
    // page cuts every opener, so the tab is a fresh one and works.
    const context = await browser.newContext();
    const old = await context.newPage();
    await old.goto(base + '/setup');  // no session yet: the guide page, same origin
    const [first] = await Promise.all([context.waitForEvent('page'), old.evaluate(address => { window.held = window.open(address); }, opened)]);
    await arrived(first);
    await old.waitForFunction(() => window.held.closed);

    // D51 (adversarial review): an empty tab this origin opened and kept a handle to, into which the
    // user pastes the start address. The handle is cut before the key is read.
    const [blank] = await Promise.all([context.waitForEvent('page'), old.evaluate(() => { window.blank = window.open('', '_blank'); window.blank.opener = null; })]);
    await blank.goto(pasted);
    await old.waitForFunction(() => window.blank.closed);
    await arrived(blank);

    // A second start of the app: the tab opened before keeps its own tab key and keeps working.
    const before = await tabKey(first);
    await arrived(await osTab(context, second));
    assert.equal(await tabKey(first), before);
    assert.equal(await first.evaluate(async () => (await fetch('/api/setup/bootstrap')).status), 200);

    // D52: a start address pasted into a tab whose one earlier page is another origin's (a browser's
    // new-tab page, or a page holding a frame of this origin): refused with its own advice, the key
    // unused, so the same address still opens from the terminal (an OS tab). (Playwright's newPage
    // adds an about:blank entry, so the tab starts as an OS tab on a page the test browser answers.)
    await context.route(otherBase + '/neutral*', route => route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>neutral</title>' }));
    const fromNewTab = await osTab(context, otherBase + '/neutral');
    await fromNewTab.goto(newTab);
    await said(fromNewTab, PASTED);
    assert.equal(await tabKey(fromNewTab), '');
    await fromNewTab.close();
    await arrived(await osTab(context, newTab));
    // A page of this origin behind such a page (it sent the tab elsewhere, the user pasted the
    // address there): refused, so it cannot come back from the back/forward cache to this tab's key.
    const behind = await osTab(context, base + '/setup');
    await behind.goto(otherBase + '/neutral-2');
    await behind.goto(opened);  // used already: refused before any POST either way
    await said(behind, NOT_FRESH);
    await behind.close();

    // D39 ④: when the service worker list cannot be read, nothing is used.
    const stranger = await browser.newContext();
    await stranger.addInitScript(() => {
      ServiceWorkerContainer.prototype.getRegistrations = () => Promise.reject(new Error('blocked'));
    });
    const refused = await osTab(stranger, failing);
    await said(refused, LEFTOVER);
    noKey(refused);
    await stranger.close();
    await arrived(await osTab(await browser.newContext(), failing));

    // D39 ③: a service worker that still controls the page after one reload: nothing is used.
    const held = await browser.newContext();
    await held.addInitScript(() => {
      Object.defineProperty(ServiceWorkerContainer.prototype, 'controller', { get: () => ({}) });
    });
    const stuck = await osTab(held, controlled);
    await said(stuck, LEFTOVER);
    assert.equal(new URL(stuck.url()).searchParams.get('r'), '1');  // reloaded once
    noKey(stuck);
    await held.close();

    // D39 ②③: a real service worker this origin registered earlier is removed; the page it
    // controlled reloads once, uncontrolled, and then works.
    const registered = await browser.newContext();
    const owner = await registered.newPage();
    await owner.goto(base + '/setup');
    await owner.evaluate(async () => {
      await navigator.serviceWorker.register('/session.js');  // any script of this origin will do
      await navigator.serviceWorker.ready;
    });
    const seen = [];
    registered.on('request', request => seen.push(request.url()));
    const cleaned = await osTab(registered, worker);
    await arrived(cleaned);
    assert.ok(seen.some(url => url.includes('/launch?') && new URL(url).searchParams.get('r') === '1'), 'no reload');
    assert.equal(await owner.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).length), 0);
    await registered.close();

    // D37 ①: another copy of the start script (an old cache, a proxy) never runs: the integrity
    // check stops it, the page's own text stays and the key is not used.
    const cached = await browser.newContext();
    await cached.route(/\/launch-[0-9a-f]{16}\.js$/, route => route.fulfill({ contentType: 'text/javascript', body: 'document.title = "replaced";' }));
    const blocked = await osTab(cached, poisoned);
    await blocked.waitForLoadState('load');
    assert.notEqual(await blocked.title(), 'replaced');
    assert.match(await blocked.textContent('#launch-message'), /DevRoster를 열지 못했습니다/);
    await cached.close();

    // D20 ①: inside a frame of another origin the start page never runs.
    const framingContext = await browser.newContext();
    const framing = await neutralPage(framingContext);
    const frameAnswer = framing.waitForResponse(response => response.url().startsWith(base + '/launch?'));
    await framing.evaluate(address => {
      const frame = document.createElement('iframe');
      frame.src = address;
      document.body.append(frame);
    }, framed);
    assert.equal((await frameAnswer).status(), 403);

    // D20 ②: a page of another origin (no COOP of its own) that opens a screen loses its handle.
    const [screen] = await Promise.all([framingContext.waitForEvent('page'), framing.evaluate(address => { window.opened = window.open(address); }, base + '/setup')]);
    await screen.waitForLoadState('load');
    await framing.waitForFunction(() => window.opened.closed);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
