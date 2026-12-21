// Fixed capture worker for registered previews. Reads one JSON request on stdin,
// opens an isolated browser context limited to the registered origins, takes a
// screenshot and returns safe element metadata. It accepts no script or HTML.
'use strict';
const crypto = require('node:crypto');
const fs = require('node:fs');
const nodeModule = require('node:module');
const path = require('node:path');
const {fileURLToPath} = require('node:url');
const {checkPage, startRelay} = require('./preview_relay.cjs');  // before the load hooks below: our own file

// T-194 D3: every connection through the relay, no name resolution in the browser, WebRTC UDP only
// through the proxy (two switch names: Chrome and headless shell listen to different ones, S2).
const browserArgs = relayPort => [
  `--proxy-server=socks5://127.0.0.1:${relayPort}`,
  '--proxy-bypass-list=<-loopback>',
  '--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1',
  '--webrtc-ip-handling-policy=disable_non_proxied_udp',
  '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
  '--disable-quic',
];
const CHECK_SECONDS = 10;  // the page's own timer is 3 seconds

// Texts Chromium prints when its own sandbox cannot start (T-194 D13). Measured R2: on macOS the
// launch succeeds and the first page crashes; the reason is only in the browser's stderr, which
// Playwright passes to its debug log. Linux: zygote_host_impl_linux.cc.
const SANDBOX_MARKERS = ['sandbox initialization failed', 'Failed to initialize sandbox', 'No usable sandbox!'];
process.env.DEBUG = 'pw:browser';  // read when Playwright loads (the environment the host gives has no DEBUG)
let browserLog = '';
process.stderr.write = (chunk, encoding, done) => {  // kept for the markers only; never shown, never sent whole
  if (browserLog.length < 200000) browserLog += String(chunk);
  const callback = typeof encoding === 'function' ? encoding : done;
  if (typeof callback === 'function') process.nextTick(callback);
  return true;
};
let pageReady = false;  // after the first page opens, a sandbox that failed to start is not the cause (K-4)
const sandboxFailed = text => !pageReady && SANDBOX_MARKERS.some(mark => text.includes(mark) || browserLog.includes(mark));

function reply(value, code = 0) {
  process.stdout.write(JSON.stringify(value) + '\n');
  process.exitCode = code;
}

(async () => {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  // T-194 D18: Playwright and everything it loads come from inside the module root the host judged
  // (real paths), whether by require, import or a later dynamic import(); built-in modules aside.
  const root = fs.realpathSync(input.module_root);
  const inside = file => {
    let real;
    try { real = fs.realpathSync(file); } catch { return false; }
    return real === root || real.startsWith(root + path.sep);
  };
  const outside = () => Object.assign(new Error('module outside the judged root'), {placeRefused: true});
  if (typeof nodeModule.registerHooks !== 'function') {
    reply({error: 'node_old', code: 'node_old'}, 1);
    return;
  }
  if (!inside(require.resolve(input.module))) throw outside();
  nodeModule.registerHooks({
    resolve(specifier, context, nextResolve) {
      const found = nextResolve(specifier, context);
      if (found.url.startsWith('node:')) return found;
      if (!found.url.startsWith('file:') || !inside(fileURLToPath(found.url))) throw outside();
      return found;
    },
  });
  const {chromium} = require(input.module);
  const allowed = new Set([input.origin, ...(input.allowed_origins || [])]);
  const hostPort = origin => {
    const url = new URL(origin);
    return url.hostname + ':' + (url.port || (url.protocol === 'https:' ? '443' : '80'));
  };
  const T1 = crypto.randomBytes(8).toString('hex');  // the check name, in this process's memory only
  const T2 = crypto.randomBytes(16).toString('hex');
  let relay;
  try {
    relay = await startRelay({allowed: [...allowed].map(hostPort), refused: input.relay.refused, block: input.relay.block,
      check: {name: T1 + '.localhost', page: udpPort => checkPage(T2, udpPort)}});
  } catch (error) {
    if (error && error.relayCode) {
      reply({error: 'no free port for the relay', code: error.relayCode}, 1);
      return;
    }
    throw error;
  }
  try {
    await capture(input, chromium, allowed, relay, T1, T2);
  } finally {
    relay.close();
  }
})().catch(error => {
  const text = String(error && error.message || error);
  reply(error && error.placeRefused ? {error: 'module_place', code: 'module_place'}
    : sandboxFailed(text) ? {error: text.slice(0, 2000), code: 'sandbox_failed'} : {error: text.slice(0, 300)}, 1);
});

// Before the real address: the browser reached the check page through the relay, the page could
// run its UDP tries, and none of them reached the UDP socket (D4). Returns a failure code or ''.
async function checked(page, relay, T1, T2) {
  let body = '';
  try {
    await page.goto(`http://${T1}.localhost/`, {waitUntil: 'load', timeout: CHECK_SECONDS * 1000});
    body = await page.textContent('#k', {timeout: CHECK_SECONDS * 1000});
  } catch (error) {
    // The name resolves only through the relay; anything else (a crashed page) is not this check's.
    if (/net::ERR_|Timeout \d+ms exceeded/.test(String(error && error.message))) return 'proxy_unused';
    throw error;
  }
  if (body !== T2) return 'proxy_unused';
  let timer;
  const mark = await Promise.race([relay.done, new Promise(resolve => { timer = setTimeout(resolve, CHECK_SECONDS * 1000, null); })]);
  clearTimeout(timer);
  if (!mark || mark.k !== T2) return 'proxy_unused';
  if (mark.sc !== 'true' || mark.wt !== 'true') return 'udp_check_unavailable';
  return relay.datagrams() ? 'webrtc_unguarded' : '';
}

const unguarded = relay => ({error: `a datagram reached the check port (${relay.from()})`, code: 'webrtc_unguarded'});

async function capture(input, chromium, allowed, relay, T1, T2) {
  const blocked = new Set();
  const blockedUrls = new Set();
  const errors = [];  // console errors and uncaught exceptions, filtered and capped by the host
  let dropped = 0;
  // Never cut here: the host masks registered secrets on the whole text first. A text too long
  // to send is left out entirely rather than cut (a cut could split a secret).
  const whole = text => text.length > 4000 ? '(너무 긴 메시지라 내용을 보내지 않음)' : text;
  let popups = 0;
  // T-194 D13: the browser's own sandbox stays on; a launch it refuses is told apart by known texts.
  let browser;
  try {
    browser = await chromium.launch({executablePath: input.executable, headless: true, chromiumSandbox: true,
      args: browserArgs(relay.port)});  // no Playwright proxy option: it cannot keep loopback in (D3)
  } catch (error) {
    if (error && error.placeRefused) throw error;
    const text = String(error && error.message || error);
    reply({error: text.slice(0, 2000), code: sandboxFailed(text) ? 'sandbox_failed' : 'launch_failed'}, 1);
    return;
  }
  try {
    let checkOrigin = `http://${T1}.localhost`;  // allowed during the check only
    const context = await browser.newContext({
      viewport: input.viewport,
      serviceWorkers: 'block',
      acceptDownloads: false,
      storageState: undefined,
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.protocol === 'data:' || url.protocol === 'blob:' || allowed.has(url.origin) || url.origin === checkOrigin) {
        return route.continue();
      }
      blocked.add(url.origin);
      blockedUrls.add(route.request().url());
      return route.abort();
    });
    const page = await context.newPage();
    pageReady = true;
    const failed = await checked(page, relay, T1, T2);
    if (failed) {
      reply(failed === 'webrtc_unguarded' ? unguarded(relay) : {error: failed, code: failed}, 1);
      return;
    }
    checkOrigin = '';
    blocked.clear();
    blockedUrls.clear();
    const keep = event => { if (errors.length < 500) errors.push(event); else dropped += 1; };
    page.on('console', message => {
      if (message.type() !== 'error') return;
      const where = message.location() || {};
      const text = message.text();
      // The resource errors Chrome prints for requests this worker aborted are not the app's own.
      if (blockedUrls.has(where.url) && text.startsWith('Failed to load resource')) return;
      keep({kind: 'console', text: whole(text), url: where.url || '', line: Number.isInteger(where.lineNumber) ? where.lineNumber + 1 : 0});
    });
    page.on('pageerror', error => keep({kind: 'exception', text: whole(String(error && error.message || error)), url: '', line: 0}));
    context.on('page', other => { if (other !== page) { popups += 1; other.close().catch(() => {}); } });
    page.on('download', download => download.cancel().catch(() => {}));
    await page.goto(input.url, {waitUntil: 'load', timeout: input.timeout_ms});
    if (new URL(page.url()).origin !== input.origin) {
      reply({error: 'left the registered origin', code: 'left_origin'}, 2);
      return;
    }
    // One second after load for errors from start-up requests and timers.
    await page.waitForTimeout(1000);
    const elements = await page.evaluate(limit => {
      const selector = '[data-testid],button,a[href],input,select,textarea,h1,h2,h3,[role]';
      const path = el => {
        const parts = [];
        for (let node = el; node && node.nodeType === 1 && parts.length < 8; node = node.parentElement) {
          let index = 1;
          for (let sib = node.previousElementSibling; sib; sib = sib.previousElementSibling) if (sib.tagName === node.tagName) index += 1;
          parts.unshift(node.tagName.toLowerCase() + ':nth-of-type(' + index + ')');
        }
        return parts.join(' > ');
      };
      const label = el => {
        if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) {
          return el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || '';
        }
        return (el.innerText || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
      };
      return [...document.querySelectorAll(selector)].slice(0, limit).flatMap(el => {
        const rect = el.getBoundingClientRect();
        if (!rect.width || !rect.height) return [];
        return [{
          testid: el.getAttribute('data-testid') || '',
          tag: el.tagName.toLowerCase(),
          role: el.getAttribute('role') || '',
          text: el instanceof HTMLInputElement && el.type === 'password' ? '' : label(el).slice(0, 120),
          path: path(el),
          rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
        }];
      });
    }, input.max_elements);
    await page.screenshot({path: input.screenshot, fullPage: false});
    if (new URL(page.url()).origin !== input.origin) {  // moved while the picture was taken (D5)
      fs.rmSync(input.screenshot, {force: true});
      reply({error: 'left the registered origin', code: 'left_origin'}, 2);
      return;
    }
    if (relay.datagrams()) {  // a late packet of the check page: the result is not kept (D4 step 5)
      fs.rmSync(input.screenshot, {force: true});
      reply(unguarded(relay), 1);
      return;
    }
    const refused = relay.refused();  // D7: the route's origins first, then the relay's loopback refusals
    reply({final_url: page.url(), elements, blocked: [...blocked, ...refused].slice(0, 20), relay_refused: refused, popups,
      console: errors, console_dropped: dropped});
  } finally {
    await browser.close();
  }
}
