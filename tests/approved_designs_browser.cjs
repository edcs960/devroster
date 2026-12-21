'use strict';
// T-28 1/3: approve a saved reference as the screen to build, see it frozen, check and release it.
// Every design-reference API answer is a local fixture: no connection or external service is used.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.argv[2]);
const base = process.argv[4];
const PNG = Buffer.from('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4b80000000049454e44ae426082', 'hex');
const NAME = 'a'.repeat(64) + '.png';
const HTML = 'c'.repeat(64) + '.html';
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [], posts = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error' && !m.location().url.includes('/api/test-image?n=missing')) errors.push(m.text()); });  // the 404 asked below
    let approved = [];
    const record = {
      id: 'b'.repeat(64), reference_id: 'test-reference', provider: 'figma', locator: { provider: 'figma', file_key: 'fixture', node_id: '1:2' },
      screens: [{ kind: 'studio', studio_project_id: 'S1', spec_revision: 3, screen_id: 'SCR-home' }, { kind: 'name', value: '<b>주문</b>' }],
      note: '<img src=x onerror=alert(1)>', content_digest: 'c'.repeat(64), approved_at: 1700000000,
      assets: [{ kind: 'screenshot', name: NAME, sha256: 'a'.repeat(64), media_type: 'image/png', bytes: PNG.length, source_host: 'fixture' },
        { kind: 'html', name: HTML, sha256: 'c'.repeat(64), media_type: 'text/html', bytes: 9, source_host: 'fixture' }], warnings: [],
    };
    await page.route('**/api/design-references/bootstrap', async route => {
      const response = await route.fetch(), data = await response.json();
      data.connections = [{ id: 'test-connection', name: 'Test connection', state: 'ready', project_id: 'EXAMPLE', provider: 'figma' }];
      data.references = [{ id: 'test-reference', locator: { provider: 'figma', file_key: 'fixture', node_id: '1:2' }, fetched_at: 0, source_digest: 'fixture', content: { text: 'local response fixture' } }];
      await route.fulfill({ response, json: data });
    });
    await page.route('**/api/design-references/approved', route => route.fulfill({ json: { approved, project_version: 7 } }));
    // As the server answers (design_reference_server): images inline, HTML as a named text download.
    await page.route('**/api/design-references/asset?*', route => new URL(route.request().url()).searchParams.get('name') === HTML
      ? route.fulfill({ body: '<h1>x</h1>', contentType: 'text/plain; charset=utf-8', headers: { 'Content-Disposition': 'attachment; filename="design-from-server.html.txt"' } })
      : route.fulfill({ body: PNG, contentType: 'image/png' }));
    await page.route('**/api/studio/bootstrap', async route => {
      const response = await route.fetch(), data = await response.json();
      data.projects = [{ id: 'S1', title: '주문 앱' }];
      await route.fulfill({ response, json: data });
    });
    // The planning project S1 exists only in these fixtures, so its attach target is one too (T-24 U10).
    await page.route('**/api/design-references/attach-target?*', route => route.fulfill({ json: { project_id: 'S1', title: 'S1', version: 2, references: [] } }));
    await page.route('**/api/studio/project?*', route => route.fulfill({ json: { project: { id: 'S1', version: 2 }, spec: { revision: 3, payload: { screens: [{ id: 'SCR-home', title: '홈' }, { id: 'SCR-list', title: '목록' }] } } } }));
    for (const action of ['approve', 'unapprove', 'check']) {
      await page.route('**/api/design-references/' + action, async route => {
        const body = route.request().postDataJSON();
        posts.push([action, body]);
        if (action === 'approve') { approved = [record]; return route.fulfill({ json: { approval: record, profile_version: 2 } }); }
        if (action === 'unapprove') { approved = []; return route.fulfill({ json: { profile_version: 3 } }); }
        return route.fulfill({ json: { state: 'changed', checked_at: 1 } });
      });
    }
    await page.goto(base + '/references');
    await page.waitForSelector('input[name=approve-screen]');
    assert.match(await page.locator('#approve-target').textContent(), /fixture · 프레임 1:2/);
    assert.match(await page.locator('#approved').textContent(), /확정 디자인이 없습니다/);
    // Nothing chosen: the error appears under the field, nothing is sent.
    await page.click('#approve');
    assert.match(await page.locator('#approve-error').textContent(), /연결할 화면/);
    assert.equal(posts.length, 0);
    // Keyboard: tick a screen and type a name.
    await page.locator('input[name=approve-screen][value=SCR-home]').focus();
    await page.keyboard.press('Space');
    await page.fill('#approve-names', '<b>주문</b>');
    await page.fill('#approve-note', '<img src=x onerror=alert(1)>');
    await page.click('#approve');
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    assert.match(await dialog.textContent(), /화면 2개/);
    await dialog.getByRole('button', { name: '확정' }).click();
    await page.waitForSelector('.approved-item img');
    const [, sent] = posts.find(p => p[0] === 'approve');
    assert.deepEqual(sent, { id: 'test-reference', note: '<img src=x onerror=alert(1)>', expected_version: 7,
      screens: [{ kind: 'studio', studio_project_id: 'S1', spec_revision: 3, screen_id: 'SCR-home' }, { kind: 'name', value: '<b>주문</b>' }] });
    // Untrusted text stays text.
    assert.equal(await page.locator('.approved-item b').count(), 0);
    assert.equal(await page.locator('.approved-item img').count(), 1);
    assert.match(await page.locator('.approved-item').textContent(), /SCR-home \(S1\), <b>주문<\/b>/);
    // The image comes as a blob the screen fetched (T-182 D19): no element points at /api/.
    await page.waitForFunction(() => { const img = document.querySelector('.approved-item img'); return img.complete && img.naturalWidth === 1; });
    assert.match(await page.locator('.approved-item img').getAttribute('src'), /^blob:/);
    const [saved] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: 'HTML 코드 받기(텍스트)' }).click()]);
    assert.equal(saved.suggestedFilename(), 'design-from-server.html.txt');  // the server's name, not the fallback
    assert.equal(fs.readFileSync(await saved.path(), 'utf-8'), '<h1>x</h1>');
    // DevRosterUI.blobImage: a failed latest request empties the image (no earlier picture under new
    // labels), and a slower earlier answer never replaces a later one.
    let release;
    const slow = new Promise(resolve => { release = resolve; });
    await page.route('**/api/test-image?*', async route => {
      const which = new URL(route.request().url()).searchParams.get('n');
      if (which === 'slow') await slow;
      if (which === 'missing') return route.fulfill({ status: 404, json: { error: '없음' } });
      return route.fulfill({ body: PNG, contentType: 'image/png' });
    });
    const outcome = await page.evaluate(async () => {
      const UI = globalThis.DevRosterUI, img = document.createElement('img');
      const first = await UI.blobImage(img, '/api/test-image?n=ok');
      const shown = img.src;
      const failed = await UI.blobImage(img, '/api/test-image?n=missing');
      return { first, shown: shown.startsWith('blob:'), failed, emptied: !img.hasAttribute('src') && !img.dataset.blobUrl };
    });
    assert.deepEqual(outcome, { first: true, shown: true, failed: false, emptied: true });
    const raced = await page.evaluate(async () => {
      const UI = globalThis.DevRosterUI, img = document.createElement('img');
      globalThis.__raced = { img, earlier: UI.blobImage(img, '/api/test-image?n=slow') };
      const later = await UI.blobImage(img, '/api/test-image?n=fast');
      return { later, src: img.src };
    });
    release();
    const earlier = await page.evaluate(async () => ({ result: await globalThis.__raced.earlier, src: globalThis.__raced.img.src }));
    assert.equal(raced.later, true);
    assert.deepEqual(earlier, { result: null, src: raced.src });
    await page.getByRole('button', { name: '원본 변경 확인' }).click();
    await page.waitForFunction(() => /원본이 바뀌었습니다/.test(document.querySelector('.approved-item [role=status]').textContent));
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(60);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    await page.getByRole('button', { name: '확정 해제' }).click();
    await page.getByRole('dialog').getByRole('button', { name: '확정 해제' }).click();
    await page.waitForFunction(() => /확정 디자인이 없습니다/.test(document.getElementById('approved').textContent));
    assert.deepEqual(posts.find(p => p[0] === 'unapprove')[1], { approval_id: record.id, expected_version: 7 });
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
