// Loaded into every node process the tests start (NODE_OPTIONS in conftest.py).
// The local screens only answer a browser that holds the app's session cookie; a browser
// test starts its own Chromium, so each new context gets the cookie of the test process.
const Module = require('module');
const secret = process.env.DEVROSTER_TEST_SESSION;
// Without the session setting a browser gets no cookie and no tab key; it still waits for a slot.
let withSession = browser => browser;
if (secret) {
  const cookies = ['127.0.0.1', 'localhost'].map(domain => ({
    name: 'devroster_session_test', value: secret, domain, path: '/', httpOnly: true, sameSite: 'Strict',
  }));
  // T-182 D25: a page the app opens holds its tab key in sessionStorage ('devroster-tab') and
  // session.js sends it. A test page gets the same key the app would give for its port:
  // HMAC-SHA256(root, "devroster-tab:<port>") as base64url, root from conftest (session.tab_for).
  // Only pages the test opens with goto get it; a tab the page opens itself copies it the way a
  // browser does. Requests a test sends with page.request get the key as a header.
  const crypto = require('crypto');
  const root = process.env.DEVROSTER_TEST_TAB_ROOT ? Buffer.from(process.env.DEVROSTER_TEST_TAB_ROOT, 'base64url') : null;
  const tabFor = address => {
    let url;
    try { url = new URL(address); } catch { return null; }
    if (!root || url.protocol !== 'http:' || !['127.0.0.1', 'localhost'].includes(url.hostname) || !url.port) return null;
    return {origin: url.origin, key: crypto.createHmac('sha256', root).update(`devroster-tab:${url.port}`).digest('base64url')};
  };
  const withTab = page => {
    const goto = page.goto.bind(page);
    const given = new Set();
    page.goto = async (address, ...rest) => {
      const tab = tabFor(address);
      if (tab && !given.has(tab.origin)) {
        given.add(tab.origin);
        await page.addInitScript(({origin, key}) => {
          if (location.origin !== origin) return;
          try { if (!sessionStorage.getItem('devroster-tab')) sessionStorage.setItem('devroster-tab', key); } catch { /* storage refused */ }
        }, tab);
      }
      return goto(address, ...rest);
    };
    const request = page.request;
    for (const method of ['get', 'post', 'put', 'patch', 'delete', 'head', 'fetch']) {
      const send = request[method].bind(request);
      request[method] = (address, options = {}) => {
        const tab = tabFor(typeof address === 'string' ? address : address?.url?.());
        if (!tab) return send(address, options);
        return send(address, {...options, headers: {'X-DevRoster-Tab': tab.key, ...(options.headers || {})}});
      };
    }
    return page;
  };
  withSession = browser => {
    const newContext = browser.newContext.bind(browser);
    browser.newContext = async options => {
      const context = await newContext(options);
      await context.addCookies(cookies);
      const newPage = context.newPage.bind(context);
      context.newPage = async (...args) => withTab(await newPage(...args));
      return context;
    };
    browser.newPage = async options => (await browser.newContext(options)).newPage();
    return browser;
  };
}
// Under pytest-xdist several workers start Chromium at once and browser checks that read the
// screen right after an action get flaky under that load. conftest.py gives the workers of one
// run a block of loopback ports and a slot count. A slot is held by listening on one of those
// ports (exclusive): the OS frees it when the browser closes or the process dies, so there is
// no stale slot to reclaim and no race between owners (T-91). Without the setting nothing waits.
const net = require('net');
const slotPort = Number(process.env.DEVROSTER_TEST_BROWSER_SLOT_PORT || 0), slotCount = Number(process.env.DEVROSTER_TEST_BROWSER_SLOTS || 0);
const take = port => new Promise(resolve => {
  const server = net.createServer();
  server.once('error', () => resolve(null));
  server.listen({port, host: '127.0.0.1', exclusive: true}, () => { server.unref(); resolve(server); });
});
const acquire = async () => {
  if (!slotPort || !slotCount) return () => {};
  // Waiting too long is an explicit failure, never a launch past the limit (T-91).
  const waitSeconds = Number(process.env.DEVROSTER_TEST_BROWSER_SLOT_WAIT || 240);
  const deadline = Date.now() + waitSeconds * 1000;
  for (;;) {
    for (let i = 0; i < slotCount; i++) {
      const server = await take(slotPort + i);
      if (server) { let held = true; return () => { if (held) { held = false; server.close(); } }; }
    }
    if (Date.now() > deadline) throw new Error(`브라우저 실행 슬롯을 ${waitSeconds}초 안에 얻지 못했습니다(동시 ${slotCount}개 제한). 다른 브라우저 테스트가 끝나지 않았는지 확인하세요.`);
    await new Promise(resolve => setTimeout(resolve, 100));
  }
};
const wrapped = new WeakSet();
const load = Module._load;
Module._load = function (...args) {
  const exported = load.apply(this, args);
  try {
    const type = exported && typeof exported === 'object' && exported.chromium;
    if (type && typeof type.launch === 'function' && !wrapped.has(type)) {
      wrapped.add(type);
      const launch = type.launch.bind(type);
      type.launch = async options => {
        const release = await acquire();
        let browser;
        try { browser = await launch(options); } catch (error) { release(); throw error; }
        const close = browser.close.bind(browser);
        browser.close = async (...args) => { try { return await close(...args); } finally { release(); } };
        return withSession(browser);
      };
    }
  } catch (error) { /* not a browser module */ }
  return exported;
};
