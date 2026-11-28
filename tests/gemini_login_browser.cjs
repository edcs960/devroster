'use strict';
// T-76 / T-48 on /ai in a real browser: the Gemini card shows the login kind the server judged
// (a personal Google login gets a banner with ways out), saving the key redraws it, "check login"
// keeps it, CLIs that still need the app login are listed and their login button is the main one,
// ?login=<provider> opens that card and focuses its button, and nothing overflows at four widths.
// The page's own API answers are taken from the real server and adjusted (page.route); no AI call.
// Usage: node tests/gemini_login_browser.cjs PLAYWRIGHT_MODULE BROWSER BASE
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const base = process.argv[4];

const personal = {kind: 'google_personal', ready: true, label: '개인 Google 로그인 · 2026-06-18부터 중단', message: 'Gemini CLI가 개인 Google 로그인(Google AI Pro·Ultra·무료) 요청을 2026-06-18부터 처리하지 않습니다.', selected: 'oauth-personal', home: '/app/cli/gemini/.gemini', notes: ['CLI 설정이 Google 로그인이라 GEMINI_API_KEY를 쓰지 않습니다.']};
const apiKey = {kind: 'api_key', ready: true, label: 'API 키(GEMINI_API_KEY)', message: 'Gemini API 키로 실행합니다.', selected: 'gemini-api-key', home: '/app/cli/gemini/.gemini', notes: []};

(async () => {
  const browser = await chromium.launch({executablePath: process.argv[3], headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}, reducedMotion: 'reduce'});
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/api/settings/ai', async route => {
      if (route.request().method() !== 'GET') return route.continue();
      const response = await route.fetch(), data = await response.json();
      for (const tool of Object.values(data.values.tools)) tool.enabled = true;
      data.auth = {claude_cli: {authenticated: true, checked_at: 1}};  // Codex not logged in, never checked
      data.gemini_login = personal;
      await route.fulfill({response, json: data});
    });

    await page.goto(base + '/ai');
    const gemini = page.locator('details.card[data-provider=gemini_cli]');
    await gemini.locator('[data-gemini-login]').waitFor();
    assert.equal((await gemini.locator('[data-gemini-login] [data-login-status=gemini_cli]').textContent()).trim(), personal.label);
    assert.match(await gemini.locator(':scope > summary').textContent(), /개인 Google 로그인/);
    assert.equal(await gemini.locator('.alert.warning').count(), 1);
    assert.match(await gemini.textContent(), /GEMINI_API_KEY를 쓰지 않습니다/);
    // How to switch inside the app's own Gemini home: both commands, the home without .gemini.
    await gemini.locator('details summary', {hasText: 'API 키 방식으로 바꾸는 법'}).click();
    assert.match(await gemini.locator('code').first().textContent(), /^GEMINI_CLI_HOME="\/app\/cli\/gemini" gemini$/);
    assert.equal(await gemini.locator('code').count(), 2);
    // "Switch to an API key" goes to the key field.
    await gemini.locator('button', {hasText: 'API 키로 전환'}).click();
    assert.equal(await page.evaluate(() => document.activeElement.id), 'key-GEMINI_API_KEY');

    // Logins still needed: Codex (not logged in) and Gemini (personal login); Claude is fine.
    const needed = page.locator('#login-needed');
    assert.equal(await needed.isHidden(), false);
    assert.deepEqual(await needed.locator('button').allTextContents(), ['Codex CLI', 'Gemini CLI']);
    const codex = page.locator('details.card[data-provider=codex_cli]');
    assert.match(await codex.locator('.cli-login').textContent(), /개인 터미널의 로그인과 별개/);
    assert.equal(await codex.locator('[data-login-start=codex_cli]').getAttribute('class'), 'primary');
    assert.equal(await page.locator('[data-login-start=claude_cli]').getAttribute('class'), 'secondary');
    await codex.evaluate(e => { e.open = false; });
    await needed.locator('button', {hasText: 'Codex CLI'}).click();
    assert.equal(await codex.evaluate(e => e.open), true);
    assert.equal(await page.evaluate(() => document.activeElement.dataset.loginStart), 'codex_cli');

    // Saving the key: the answer carries the new judgment; the card, badge and list follow.
    await page.route('**/api/settings/ai/key', route => route.fulfill({json: {keys: {GEMINI_API_KEY: true}, key_sources: {}, auth: {claude_cli: {authenticated: true}, gemini_cli: {authenticated: true}}, gemini_login: apiKey}}));
    await page.locator('#key-GEMINI_API_KEY').fill('fixture-key-value');
    await page.locator('#key-GEMINI_API_KEY ~ button', {hasText: '저장'}).first().click();
    await page.waitForFunction(() => document.querySelector('[data-gemini-login] [data-login-status=gemini_cli]')?.textContent === 'API 키(GEMINI_API_KEY)');
    assert.equal(await gemini.locator('.alert.warning').count(), 0);
    assert.match(await gemini.locator(':scope > summary').textContent(), /API 키\(GEMINI_API_KEY\)/);
    assert.deepEqual(await needed.locator('button').allTextContents(), ['Codex CLI']);

    // "Check login" keeps Gemini's kind label (it used to overwrite it with logged in / not).
    await page.route('**/api/settings/ai/auth-check', route => route.fulfill({json: {auth: {claude_cli: {authenticated: true}, gemini_cli: {authenticated: true}}, gemini_login: apiKey}}));
    await page.locator('#auth-check').click();
    await page.waitForFunction(() => !document.getElementById('auth-check').disabled);
    assert.equal((await gemini.locator('[data-gemini-login] [data-login-status=gemini_cli]').textContent()).trim(), apiKey.label);
    assert.match(await gemini.locator(':scope > summary').textContent(), /API 키\(GEMINI_API_KEY\)/);

    // ?login=codex_cli opens that card and focuses its login button.
    await page.unroute('**/api/settings/ai/key');
    await page.goto(base + '/ai?login=codex_cli');
    await page.waitForFunction(() => document.activeElement?.dataset?.loginStart === 'codex_cli');
    assert.equal(await page.locator('details.card[data-provider=codex_cli]').evaluate(e => e.open), true);

    // No horizontal overflow with the banner shown.
    await page.goto(base + '/ai');
    await page.locator('[data-gemini-login] .alert').waitFor();
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({width, height: 900});
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `width ${width}: overflow ${overflow}px`);
    }
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
