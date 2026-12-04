'use strict';
// T-47: a launched preview service ends after 30 idle minutes; the screen finds out from the next
// action (409), says why and offers "다시 켜기", which goes through the same check as a first start.
const assert = require('node:assert/strict');
const readline = require('node:readline');
const { chromium } = require(process.argv[2]);
const lines = readline.createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const nextLine = async () => (await lines.next()).value;
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => { errors.push('dialog ' + d.message()); d.dismiss(); });
    await page.goto(process.argv[4] + '/review?task=T');
    await page.waitForFunction(() => !document.getElementById('preview-session').hidden);
    await page.click('#review-screen-tab');
    assert.match(await page.locator('#preview-session-text').textContent(), /30분 동안 하지 않으면 자동 종료/);
    assert.equal(await page.locator('#preview-restart').isHidden(), true);
    console.log('ready');
    await nextLine();  // the test took the service for an idle end, not finished yet
    await page.click('#preview-capture button[type=submit]');
    await page.waitForFunction(() => /종료하는 중/.test(document.getElementById('preview-status').textContent));
    assert.equal(await page.locator('#preview-restart').isHidden(), true, 'no restart while it is still ending');
    console.log('ending');
    await nextLine();  // the end finished: the screen reads it again on its own
    await page.waitForFunction(() => !document.getElementById('preview-restart').hidden);
    assert.equal(await page.locator('#preview-session').isHidden(), true);
    assert.match(await page.locator('#preview-status').textContent(), /30분 동안 쓰지 않아/);
    await page.locator('#preview-restart').focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => !document.getElementById('preview-confirm').hidden);
    assert.match(await page.locator('#preview-command').textContent(), /실행 명령/);
    assert.equal(await page.locator('#preview-start input[value=launch]').isChecked(), true, 'the ended service is offered to start again');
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
