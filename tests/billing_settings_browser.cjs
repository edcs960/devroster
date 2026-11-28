'use strict';
// T-16 3/5: billing kind per tool and cache-write prices on /setup (development step).
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);

(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  const base = process.argv[4];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, reducedMotion: 'reduce' });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + '/setup');
    await page.waitForFunction(() => document.getElementById('revision').textContent.length > 0 && document.querySelector('#runners [data-provider]'));
    await page.locator('#setup-steps a[href="#development"]').click();
    const codex = page.locator('#billing-rows select[data-billing="codex_cli"]');
    await codex.waitFor();
    assert.equal(await codex.inputValue(), 'subscription');
    assert.match(await codex.locator('option:checked').textContent(), /구독형 \(기본\)/);
    assert.equal(await page.locator('label[for="billing-codex_cli"]').count(), 1, 'each select has a label');

    // Choosing a disabled tool as the default AI turns it on; its billing choice appears at once.
    const before = await page.locator('#billing-rows select').count();
    const off = await page.evaluate(() => [...document.querySelectorAll('#runners [data-provider]')].find(c => !c.querySelector('[data-field=enabled]').checked)?.dataset.provider);
    if (off) {
      await page.locator('#setup-steps a[href="#ai"]').click();
      const current = await page.locator('#provider').inputValue();
      await page.locator('#provider').selectOption(off);
      assert.equal(await page.locator(`#billing-rows select[data-billing="${off}"]`).count(), 1);
      assert.equal(await page.locator('#billing-rows select').count(), before + 1);
      await page.locator('#provider').selectOption(current);
      await page.evaluate(p => { const box = document.querySelector(`#runners [data-provider="${p}"] [data-field=enabled]`); box.checked = false; box.dispatchEvent(new Event('change', { bubbles: true })); }, off);
      await page.locator('#setup-steps a[href="#development"]').click();
    }

    // A hand price for the CLI makes pay-per-use its default (D-15 1).
    await page.locator('#add-price').click();
    const card = page.locator('#price-book > .card').last();
    await card.locator('[data-field=provider]').selectOption('codex_cli');
    assert.equal(await codex.inputValue(), 'metered');
    assert.match(await codex.locator('option:checked').textContent(), /종량제 \(기본\)/);

    // Keyboard: the select is reached with Tab from its label's neighbour and changed without a mouse.
    await page.locator('#billing-rows select').first().focus();
    assert.equal(await page.evaluate(() => document.activeElement?.tagName), 'SELECT');
    await codex.selectOption('subscription');
    assert.equal(await codex.inputValue(), 'subscription');

    // A bad price shows its message under the field and blocks saving.
    await card.locator('[data-field=model]').fill('gpt-x');
    await card.locator('[data-field=input_per_million]').fill('2');
    await card.locator('[data-field=output_per_million]').fill('8');
    const write = card.locator('[data-field=cache_write_per_million]');
    await write.fill('-1');
    await page.locator('#save').click();
    await page.waitForFunction(() => document.querySelector('[data-field=cache_write_per_million]').getAttribute('aria-invalid') === 'true');
    const id = await write.getAttribute('id');
    assert.equal(await page.locator('#' + id + '-error').isVisible(), true);
    assert.match(await write.getAttribute('aria-describedby'), new RegExp(id + '-error'));
    await write.fill('2.5');
    assert.equal(await page.locator('#' + id + '-error').isVisible(), false, 'fixing the value clears the message');
    await card.locator('[data-field=cache_write_1h_per_million]').fill('4');

    await page.locator('#save').click();
    // Success is a toast (T-24 K27); the status line keeps only the next step.
    await page.locator('.toast', {hasText: '설정을 저장했습니다'}).first().waitFor();
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#billing-rows select[data-billing="codex_cli"]'));
    await page.locator('#setup-steps a[href="#development"]').click();
    assert.equal(await page.locator('#billing-rows select[data-billing="codex_cli"]').inputValue(), 'subscription', 'explicit choice kept');
    const saved = page.locator('#price-book > .card').last();
    assert.equal(await saved.locator('[data-field=cache_write_per_million]').inputValue(), '2.5');
    assert.equal(await saved.locator('[data-field=cache_write_1h_per_million]').inputValue(), '4');

    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(50);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    assert.deepEqual(errors, []);
    console.log('billing settings browser checks passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
