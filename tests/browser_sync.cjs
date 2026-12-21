'use strict';
// T-124: explicit synchronisation for browser tests instead of fixed sleeps.
//
// hold(page, url, {method}): the first matching request waits until the test releases it.
//   `hit` resolves when that request arrived (proof the race the test sets up really happened)
//   and fails with a message after `timeout` if it never comes, so a changed page fails by an
//   assertion instead of hanging until the test's process timeout. `release(action)` lets the
//   held request go on (`route.continue()` by default, or e.g. a `route.fulfill(...)`); call it
//   in `finally`. `stop()` removes the route.
// firstOf({name: promise, ...}): the name of the outcome that came first. A wrong path then
//   fails by assertion (`assert.equal(await firstOf(...), 'saved')`) rather than by a timeout.
// settleViewport(page, width, height): resize, then wait until the page really is at that width
//   (innerWidth and the media queries), its fonts are loaded and two frames were drawn (T-106).
//   Under load a layout measured right after setViewportSize can still carry the previous width's
//   rules. settled(page) is the fonts-and-two-frames part, for after a click; each part fails with
//   its name after WAIT instead of hanging until the test's process limit.
// overflowReport(page): '' when nothing overflows sideways; otherwise the overflow and the three
//   widest elements reaching past the right edge (not those inside a scrolling or clipping box,
//   which cannot widen the page), so a failure names its cause.
// readBy(page, part): counts the response bodies the page read (Response.json() finished) whose URL
//   contains `part` ending there or before `?`, `&` or `#` (so `?root=/a` does not count `?root=/ab`).
//   The page acts on a body in the microtasks right after json() resolves, so once
//   the count rose the page has handled that answer. Call it before releasing a held answer, then
//   `await reads.done()` (one read more than at the call; done(n) for n more). Install it after
//   the page loaded: a navigation drops it. A body that is not JSON is not counted.
// WAIT: the wait limit for files that pass it (setDefaultTimeout, hold); hold's own default stays.
// within(promise, what, timeout = WAIT): the promise, or an error naming `what` after the timeout.

async function hold(page, url, {method = 'GET', timeout = 10000} = {}) {
  let held = false, open, resolveHit, rejectHit;
  const opened = new Promise(resolve => { open = resolve; });
  const hit = new Promise((resolve, reject) => { resolveHit = resolve; rejectHit = reject; });
  hit.catch(() => {});  // awaited by the test; a timeout nobody awaits is not an unhandled rejection
  const timer = setTimeout(() => rejectHit(new Error(`요청이 오지 않음: ${method} ${url}`)), timeout);
  timer.unref();
  const handler = async route => {
    if (held || route.request().method() !== method) return route.fallback();
    held = true;
    clearTimeout(timer);
    resolveHit(route.request());
    const action = await opened;
    await action(route).catch(() => {});  // the page may have moved on meanwhile
  };
  await page.route(url, handler);
  return {
    hit,
    release: (action = route => route.continue()) => { clearTimeout(timer); open(action); },
    stop: () => page.unroute(url, handler),
  };
}

function firstOf(outcomes) {
  const entries = Object.entries(outcomes);
  for (const [, promise] of entries) promise.catch(() => {});  // the losers may fail later
  const race = Promise.race(entries.map(([name, promise]) => promise.then(() => name)));
  race.catch(() => {});  // still rejects for the caller; only an un-awaited race (an earlier failure) stays quiet
  return race;
}

const WAIT = 30000;

async function within(promise, what, timeout = WAIT) {
  promise.catch(() => {});  // after a timeout nobody awaits it any more
  let timer;
  const late = new Promise((resolve, reject) => {
    timer = setTimeout(() => reject(new Error(`${what}: ${timeout}ms 안에 끝나지 않음`)), timeout);
  });
  try {
    return await Promise.race([promise, late]);
  } finally {
    clearTimeout(timer);
  }
}

async function settled(page) {
  await within(page.evaluate(() => document.fonts.ready.then(() => true)), '글꼴 로드 대기');
  await within(page.evaluate(() => new Promise(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(resolve));
  })), '두 프레임 대기');
}

async function settleViewport(page, width, height) {
  await page.setViewportSize({width, height});
  await page.waitForFunction(w => window.innerWidth === w
    && matchMedia(`(min-width: ${w}px) and (max-width: ${w}px)`).matches, width);
  await settled(page);
}

function overflowReport(page) {
  return page.evaluate(() => {
    const root = document.documentElement;
    const overflow = root.scrollWidth - root.clientWidth;
    if (overflow <= 0) return '';
    const name = e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '')
      + [...e.classList].slice(0, 2).map(c => '.' + c).join('');
    const clipped = e => {
      for (let up = e.parentElement; up && up !== document.body && up !== root; up = up.parentElement) {
        if (getComputedStyle(up).overflowX !== 'visible') return true;
      }
      return false;
    };
    const wide = [...document.querySelectorAll('body *')]
      .map(e => [e, e.getBoundingClientRect()])
      .filter(([e, box]) => box.right > root.clientWidth + 0.5 && !clipped(e))
      .sort((a, b) => b[1].width - a[1].width)
      .slice(0, 3)
      .map(([e, box]) => `${name(e)} ${Math.round(box.width)}px(right ${Math.round(box.right)})`);
    return `overflow ${overflow}px at innerWidth ${window.innerWidth}: ${wide.join(', ')}`;
  });
}

async function readBy(page, part) {
  const before = await page.evaluate(part => {
    if (!window.__readBy) {
      window.__readBy = {};
      const json = Response.prototype.json;
      Response.prototype.json = async function () {
        const value = await json.call(this);
        for (const key of Object.keys(window.__readBy)) {
          const at = this.url.indexOf(key), next = this.url[at + key.length];
          if (at >= 0 && (next === undefined || '?&#'.includes(next))) window.__readBy[key] += 1;
        }
        return value;
      };
    }
    window.__readBy[part] = window.__readBy[part] || 0;
    return window.__readBy[part];
  }, part);
  return {
    done: (n = 1) => page.waitForFunction(([key, target]) => window.__readBy[key] >= target, [part, before + n]),
  };
}

module.exports = {hold, firstOf, settled, settleViewport, overflowReport, readBy, within, WAIT};
