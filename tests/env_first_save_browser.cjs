'use strict';
// T-212: the first save that stores environment values asks for the classification; a save after a
// conflict does not undo the classification another tab confirmed.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
const [never, saved, old] = process.argv.slice(4);
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
    const errors = [];
    const open = async base => {
      const page = await context.newPage();
      page.on('pageerror', e => errors.push(e.message));
      await page.goto(base + '/setup#environment');
      await page.waitForFunction(() => !document.querySelector('#add-env').disabled && document.querySelector('#root').value);
      await page.locator('#environment').waitFor();
      return page;
    };
    const add = async (page, key, value) => {
      await page.click('#add-env');
      const row = page.locator('#env-rows .env-row').last();
      await row.locator('[data-field=key]').fill(key);
      await row.locator('[data-field=value]').fill(value);
      return row;
    };
    const stepSave = page => page.locator('#environment [data-step-save]').click();
    const focused = page => page.evaluate(() => document.activeElement?.textContent);

    // A registered project without any stored value.
    let page = await open(saved), sent = [];
    page.on('request', r => { if (r.url().endsWith('/api/setup/save')) sent.push(r.postDataJSON().settings); });
    const box = page.locator('#env-classify');
    const first = await add(page, 'CACHE_ADDRESS', 'cache-one');
    await box.waitFor();
    await first.locator('input[type=radio][value=delete]').check();
    assert.equal(await box.isVisible(), false, 'a row that will not be saved is not asked about');
    await first.locator('input[type=radio][value=replace]').check();
    await stepSave(page);
    assert.equal(sent.length, 0, 'not saved before the choice');
    assert.equal(await focused(page), '이 표시대로 분류 확정');
    await page.keyboard.press('Enter');
    assert.equal(await box.isVisible(), false);
    await page.route('**/api/setup/save', route => route.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ error: '거부' }) }));
    await stepSave(page);
    await page.waitForFunction(() => document.querySelector('#notice').textContent.includes('거부'));
    assert.equal(await first.locator('[data-field=value]').inputValue(), 'cache-one', 'a refused save keeps what was typed');
    assert.equal(await box.isVisible(), false, 'and the confirmed choice');
    await page.unroute('**/api/setup/save');
    await Promise.all([page.waitForResponse(r => r.url().endsWith('/api/setup/save') && r.ok()), stepSave(page)]);
    assert.equal(sent.at(-1).environment_classified, true);
    assert.deepEqual(sent.at(-1).environment.map(row => [row.key, row.setting]), [['CACHE_ADDRESS', false]]);

    // The first registration saves every step at once and stops the same way, whichever step is open.
    page = await open(never); sent = [];
    page.on('request', r => { if (r.url().endsWith('/api/setup/save')) sent.push(r.postDataJSON().settings); });
    await page.route('**/api/setup/save', route => route.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ error: '거부' }) }));
    await add(page, 'CACHE_ADDRESS', 'cache-one');
    await page.evaluate(() => { location.hash = '#project'; });
    await page.evaluate(() => document.querySelector('#settings-form').requestSubmit());
    await page.waitForFunction(() => document.activeElement?.textContent === '이 표시대로 분류 확정');
    assert.equal(sent.length, 0);

    // Another tab classifies while this one edits: the stored choice wins where this tab chose nothing.
    const mine = await open(old), other = await open(old);
    const stored = ['APP_HOST', 'APP_PORT', 'BLANK_ADDRESS', 'CACHE_ADDRESS', 'CLEARED_ADDRESS', 'GONE_ADDRESS'];
    const row = (p, key) => p.locator('#env-rows .env-row').nth(stored.indexOf(key));
    assert.deepEqual(await mine.locator('#env-rows [data-field=key]').evaluateAll(l => l.map(i => i.value)), stored);
    for (const key of ['APP_HOST', 'APP_PORT']) await row(other, key).locator('[data-field=setting]').check();
    await row(other, 'BLANK_ADDRESS').locator('[data-field=value]').fill('filled-there');
    await row(other, 'GONE_ADDRESS').locator('input[type=radio][value=delete]').check();
    await add(other, 'NEW_ADDRESS', 'new-one');
    await other.locator('#env-classify button').click();
    await Promise.all([other.waitForResponse(r => r.url().endsWith('/api/setup/save') && r.ok()), stepSave(other)]);
    await row(mine, 'APP_PORT').locator('[data-field=setting]').check();
    await row(mine, 'APP_PORT').locator('[data-field=setting]').uncheck();
    await row(mine, 'CACHE_ADDRESS').locator('input[type=radio][value=replace]').check();
    await row(mine, 'CACHE_ADDRESS').locator('[data-field=value]').fill('cache-two');
    await row(mine, 'BLANK_ADDRESS').locator('input[type=radio][value=keep]').check();  // keep: whatever is stored
    await row(mine, 'GONE_ADDRESS').locator('input[type=radio][value=replace]').check();  // nothing typed
    await row(mine, 'CLEARED_ADDRESS').locator('input[type=radio][value=replace]').check();
    await row(mine, 'CLEARED_ADDRESS').locator('[data-field=value]').fill('');  // emptied on purpose
    // A row this tab added for an API key, its value not typed yet, is not one another tab deleted.
    await mine.evaluate(() => { const card = [...document.querySelectorAll('button')].find(b => b.textContent === '인증 키 입력란 추가'); card.click(); });
    const local = mine.locator('#env-rows .env-row').nth(stored.length);
    const name = await local.locator('[data-field=key]').inputValue();
    assert.ok(name && !stored.includes(name));
    await mine.locator('#env-classify button').click();  // confirmed here too, before the stored choice is known
    await Promise.all([mine.waitForResponse(r => r.url().endsWith('/api/setup/save') && r.status() === 409), stepSave(mine)]);
    await mine.waitForFunction(() => document.querySelector('#notice').textContent.includes('다른 곳에서'));
    assert.equal(await row(mine, 'APP_HOST').locator('[data-field=setting]').isChecked(), true);
    assert.equal(await row(mine, 'APP_PORT').locator('[data-field=setting]').isChecked(), false, 'chosen in this tab');
    assert.equal(await mine.locator('#env-classify').isVisible(), false);
    const names = await mine.locator('#env-rows [data-field=key]').evaluateAll(l => l.map(i => i.value));
    assert.ok(names.includes(name) && !names.includes('GONE_ADDRESS'), names.join());
    await mine.locator('#env-rows .env-row').nth(names.indexOf(name)).locator('input[type=radio][value=delete]').check();
    const [answer] = await Promise.all([mine.waitForResponse(r => r.url().endsWith('/api/setup/save') && r.ok()), stepSave(mine)]);
    assert.deepEqual((await answer.json()).settings.environment.map(r => [r.key, r.setting, !!r.value]),
      [['APP_HOST', true, true], ['APP_PORT', false, true], ['BLANK_ADDRESS', false, true], ['CACHE_ADDRESS', false, true], ['CLEARED_ADDRESS', false, false], ['NEW_ADDRESS', false, true]]);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
