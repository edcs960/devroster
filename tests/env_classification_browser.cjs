'use strict';
// T-27 1/2: environment rows carry a "plain setting" checkbox; an unclassified project is asked once.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    // T-27 2/2: other pages say that unclassified values are sent unmasked, with a link to setup.
    await page.goto(process.argv[4] + '/');
    const notice = page.locator('#app-classify-notice');
    await notice.waitFor();
    assert.equal(await notice.getAttribute('role'), 'status');
    assert.equal(await notice.locator('a').getAttribute('href'), '/setup');
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(50);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `banner: no horizontal overflow at ${width}px (${overflow})`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto(process.argv[4] + '/setup#environment');
    await page.waitForFunction(() => document.querySelectorAll('#env-rows .env-row').length === 2);
    const box = page.locator('#env-classify');
    assert.equal(await box.isVisible(), true, 'unclassified project is asked to classify');
    // T-212: the box says what happens before the choice is confirmed, not that everything is masked.
    assert.match(await box.textContent(), /보낼 때 가려지지 않을 수 있습니다/);
    assert.doesNotMatch(await box.textContent(), /모든 값을 가립니다/);
    await page.waitForTimeout(300);
    assert.equal(await page.locator('#app-classify-notice').count(), 0, 'no banner on the setup screen itself');
    const rows = page.locator('#env-rows .env-row');
    const flag = i => rows.nth(i).locator('[data-field=setting]');
    const keys = await rows.locator('[data-field=key]').evaluateAll(list => list.map(input => input.value));
    const port = keys.indexOf('APP_PORT'), secret = keys.indexOf('DB_PASSWORD');
    assert.equal(await flag(port).isChecked(), false, 'saved rows are not reclassified silently');
    assert.match(await rows.nth(port).textContent(), /일반 설정일 수 있습니다/, 'APP_PORT shows the proposal as a hint');
    assert.equal(await flag(secret).isChecked(), false, 'DB_PASSWORD stays a secret');
    // A new row named like a setting is proposed; a URL name is not.
    await page.click('#add-env');
    const added = rows.nth(2);
    await added.locator('[data-field=key]').fill('LOG_LEVEL');
    assert.equal(await added.locator('[data-field=setting]').isChecked(), true);
    await added.locator('[data-field=key]').fill('REDIS_URL');
    assert.equal(await added.locator('[data-field=setting]').isChecked(), false);
    assert.match(await added.textContent(), /보낼 때는 가려지지 않을 수 있습니다/, 'before the choice is confirmed');
    assert.match(await rows.nth(secret).textContent(), /비밀값: 로그·AI 전송에서 가립니다/, 'a secret-looking name is masked already');
    // Keyboard: the confirm button is reachable and hides the notice.
    await box.locator('button').focus();
    await page.keyboard.press('Enter');
    assert.equal(await box.isVisible(), false);
    assert.match(await added.textContent(), /비밀값: 로그·AI 전송에서 가립니다/);
    assert.equal(await added.locator('[data-field=key]').inputValue(), 'REDIS_URL', 'confirming keeps what was typed');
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
