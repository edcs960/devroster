'use strict';
// T-91: the preload's browser slots limit concurrent launches and free a slot on close or exit.
// Usage: node tests/browser_slots_check.cjs FAKE_MODULE_DIR   (preload via NODE_OPTIONS)
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require(path.join(process.argv[2], 'fake-playwright.cjs'));
(async () => {
  let running = 0, peak = 0;
  const one = async () => {
    const browser = await chromium.launch();
    running += 1; peak = Math.max(peak, running);
    await new Promise(resolve => setTimeout(resolve, 150));
    running -= 1;
    await browser.close();
  };
  await Promise.all([one(), one(), one(), one(), one()]);
  assert.equal(peak, 2, 'at most two browsers at once with two slots');
  // A launch that fails gives its slot back.
  chromium.failNext = true;
  await assert.rejects(chromium.launch());
  const a = await chromium.launch(), b = await chromium.launch();
  // Both slots taken: a third launch waits, then fails explicitly instead of exceeding the limit.
  const started = Date.now();
  await assert.rejects(chromium.launch(), /슬롯/);
  assert.ok(Date.now() - started >= 900, 'it waited for a slot first');
  await a.close();
  const c = await chromium.launch();
  await b.close(); await c.close();
  console.log('ok');
})().catch(error => { console.error(error); process.exit(1); });
