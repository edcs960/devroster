'use strict';
// T-182 ③b: the screen tab's key in a real browser. session.js sends sessionStorage
// 'devroster-tab' as X-DevRoster-Tab on same-origin requests only (fetch with a URL or a Request,
// the caller's own headers kept, a Request from another window told apart, fetch(url, null) as
// before); it drops a key left in localStorage. A tab the page opens with
// window.open copies the key (same origin, not noopener); a noopener tab does not. A session.js
// whose bytes differ from the pinned integrity never runs. The key the test preload gives equals
// session.tab_for(port) from Python. No AI call, no outside network (the other origin is routed).
// Usage: node tests/tab_frame_browser.cjs PLAYWRIGHT_MODULE BROWSER BASE KEY
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const base = process.argv[4], key = process.argv[5];
const other = base.replace('127.0.0.1', 'localhost');  // same port, another origin

(async () => {
  const browser = await chromium.launch({executablePath: process.argv[3], headless: true});
  try {
    const context = await browser.newContext();
    const sent = [];
    context.on('request', request => sent.push({url: request.url(), tab: request.headers()['x-devroster-tab'], kept: request.headers()['x-kept']}));
    const page = await context.newPage();
    const ready = async target => target.waitForFunction(() => document.readyState === 'complete');
    const tabOf = (target, url) => sent.filter(r => r.url === url).map(r => r.tab);

    await page.goto(base + '/usage');
    await ready(page);
    assert.equal(await page.evaluate(() => sessionStorage.getItem('devroster-tab')), key, 'preload key = session.tab_for(port)');
    assert.match(await page.getAttribute('script[src="/session.js"]', 'integrity'), /^sha256-[A-Za-z0-9+/]+=*$/);

    await page.evaluate(async () => {
      await fetch('/api/app/status?a');
      await fetch(new Request('/api/app/status?b', {headers: {'X-Kept': '1'}}));
      await fetch(location.origin + '/api/app/status?c', {headers: {'X-Kept': '1'}});
    });
    assert.deepEqual(tabOf(page, base + '/api/app/status?a'), [key]);
    assert.deepEqual(tabOf(page, base + '/api/app/status?b'), [key]);
    assert.deepEqual(tabOf(page, base + '/api/app/status?c'), [key]);
    assert.deepEqual(sent.filter(r => /status\?[bc]$/.test(r.url)).map(r => r.kept), ['1', '1'], "the caller's own headers stay");

    // The page's CSP already stops other origins (connect-src 'self'); with it bypassed, session.js
    // still keeps the key to its own origin.
    const open = await browser.newContext({bypassCSP: true});
    open.on('request', request => sent.push({url: request.url(), tab: request.headers()['x-devroster-tab'], kept: request.headers()['x-kept']}));
    const elsewhere = [];
    await open.route(other + '/**', route => { elsewhere.push(route.request().headers()['x-devroster-tab']); return route.fulfill({status: 200, headers: {'Access-Control-Allow-Origin': '*'}, body: 'ok'}); });
    const loose = await open.newPage();
    await loose.goto(base + '/usage');
    await ready(loose);
    assert.equal(await loose.evaluate(() => sessionStorage.getItem('devroster-tab')), key);
    assert.equal(await loose.evaluate(async other => (await fetch(other + '/elsewhere')).text(), other), 'ok');
    // A Request made in another window (it fails `instanceof Request`) is still told apart, and
    // fetch(url, null) works as without session.js.
    await loose.evaluate(async other => {
      const frame = document.createElement('iframe');
      document.body.append(frame);
      const Foreign = frame.contentWindow.Request;
      await fetch(new Foreign(other + '/elsewhere'));
      await fetch(new Foreign(location.origin + '/api/app/status?realm', {headers: {'X-Kept': '1'}}));
      await fetch('/api/app/status?null', null);
      frame.remove();
    }, other);
    assert.deepEqual(elsewhere, [undefined, undefined], 'another origin never gets the key');
    assert.deepEqual(sent.filter(r => r.url === base + '/api/app/status?realm').map(r => [r.tab, r.kept]), [[key, '1']]);
    assert.deepEqual(tabOf(loose, base + '/api/app/status?null'), [key]);
    await open.close();

    // A key in localStorage (shared by every tab of the origin) is removed on load.
    await page.evaluate(() => localStorage.setItem('devroster-tab', 'shared'));
    await page.reload();
    await ready(page);
    assert.equal(await page.evaluate(() => localStorage.getItem('devroster-tab')), null);

    // window.open copies sessionStorage to the new tab; noopener does not.
    const [copied] = await Promise.all([context.waitForEvent('page'), page.evaluate(() => { window.open('/usage'); })]);
    await ready(copied);
    assert.equal(await copied.evaluate(() => sessionStorage.getItem('devroster-tab')), key);
    await copied.evaluate(() => fetch('/api/app/status?copied'));
    assert.deepEqual(tabOf(copied, base + '/api/app/status?copied'), [key]);
    const [alone] = await Promise.all([context.waitForEvent('page'), page.evaluate(() => { window.open('/usage', '_blank', 'noopener'); })]);
    await ready(alone);
    assert.equal(await alone.evaluate(() => sessionStorage.getItem('devroster-tab')), null);
    await alone.evaluate(() => fetch('/api/app/status?alone'));
    assert.deepEqual(tabOf(alone, base + '/api/app/status?alone'), [undefined]);

    // A changed session.js does not match the pinned integrity and never runs.
    const changed = await context.newPage();
    await changed.route(base + '/session.js', async route => {
      const original = await route.fetch();
      route.fulfill({response: original, body: (await original.text()) + '\n// changed'});
    });
    const blocked = new Promise(resolve => changed.on('console', message => { if (/integrity/i.test(message.text())) resolve(); }));
    await changed.goto(base + '/usage');
    await ready(changed);
    await blocked;
    await changed.evaluate(() => fetch('/api/app/status?changed'));
    assert.deepEqual(tabOf(changed, base + '/api/app/status?changed'), [undefined]);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
