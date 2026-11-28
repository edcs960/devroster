// Loaded into every node process the tests start (NODE_OPTIONS in conftest.py).
// The local screens only answer a browser that holds the app's session cookie; a browser
// test starts its own Chromium, so each new context gets the cookie of the test process.
const Module = require('module');
const secret = process.env.DEVROSTER_TEST_SESSION;
if (secret) {
  const cookies = ['127.0.0.1', 'localhost'].map(domain => ({
    name: 'devroster_session_test', value: secret, domain, path: '/', httpOnly: true, sameSite: 'Strict',
  }));
  const wrapped = new WeakSet();
  const withSession = browser => {
    const newContext = browser.newContext.bind(browser);
    browser.newContext = async options => {
      const context = await newContext(options);
      await context.addCookies(cookies);
      return context;
    };
    browser.newPage = async options => (await browser.newContext(options)).newPage();
    return browser;
  };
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
}
