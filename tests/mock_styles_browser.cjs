'use strict';
// T-23 2/2: preview a design direction on the mock, cancel or apply it as a new revision,
// themes at four widths, and the canvas isolated from the Studio page's styles.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.argv[2]);
const [base, project, assets] = process.argv.slice(4);
// `zip <folder>`: open the handoff ZIP's mockup/index.html (as unpacked) and check the stored theme is drawn.
async function zipPreview(browser, folder) {
  const page = await browser.newPage({ viewport: { width: 1024, height: 900 } });
  const errors = [];
  // ui-tokens.css loads the app font from the server root (/PretendardStdVariable.woff2), which a
  // file:// ZIP cannot reach; that existing fallback to system fonts is left out of this check.
  const font = url => /PretendardStdVariable\.woff2$/.test(url);
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error' && !(m.location().url && font(m.location().url))) errors.push(m.text()); });
  page.on('requestfailed', r => { if (!font(r.url())) errors.push('failed ' + r.url()); });
  await page.goto('file://' + path.join(folder, 'mockup', 'index.html'));
  await page.waitForSelector('#canvas .mock-root');
  assert.match(await page.locator('#canvas').getAttribute('class'), /style-dark-glass-clean-layout/);
  assert.equal(await page.evaluate(() => getComputedStyle(document.getElementById('canvas')).backgroundColor), 'rgb(14, 16, 19)');
  assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor) === 'rgb(14, 16, 19)', false, 'only the canvas is themed');
  assert.deepEqual(errors, []);
}
const DARK = 'dark-glass-clean-layout';
const PAPER = 'light-mode-paper-technical';
// The reduced-motion rule (ui-base.css) gives every element a .01ms transition, and a child's inherited
// value only changes when its parent's ends: wait until no transition is left before reading styles.
const settle = page => page.evaluate(async () => {
  for (let i = 0; i < 50 && document.getAnimations().length; i++) {
    await Promise.all(document.getAnimations().map(a => a.finished.catch(() => null)));
    await new Promise(r => requestAnimationFrame(r));
  }
});
// T-24 K16: the canvas itself and every element, with box, type and layout properties (not sizes,
// which follow the page's column width).
const PROPS = ['color', 'background-color', 'letter-spacing', 'word-break', 'overflow-wrap', 'font-size', 'line-height', 'border-top-color', 'border-top-left-radius', 'text-transform',
  'font-family', 'font-weight', 'font-style', 'text-align', 'text-decoration-line', 'display', 'box-sizing', 'vertical-align', 'white-space',
  'padding-top', 'padding-right', 'padding-bottom', 'padding-left', 'margin-top', 'margin-bottom', 'border-top-width', 'border-top-style', 'border-left-width',
  'min-height', 'gap', 'list-style-type', 'cursor', 'opacity', 'box-shadow', 'outline-style'];
(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    if (base === 'zip') { await zipPreview(browser, project); console.log('ok'); return; }
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    await page.goto(base + '/studio?project_id=' + project);
    await page.waitForFunction(id => document.getElementById('projects').value === id, project);
    await page.click('[data-step=mock]');
    await page.waitForSelector('#canvas .mock-root');
    const select = page.locator('#mock-style');
    assert.equal(await select.inputValue(), '', 'an unstyled mock shows 기본');
    assert.equal(await select.locator('option').count(), 7);
    assert.equal(await page.locator('#mock-style-bar').isHidden(), true);
    // Preview only redraws the canvas.
    await select.selectOption(DARK);
    assert.match(await page.locator('#canvas').getAttribute('class'), /style-dark-glass-clean-layout/);
    assert.equal(await page.locator('#mock-style-bar').isVisible(), true);
    assert.match(await page.locator('#mock-style-preview').textContent(), /저장되지 않았습니다/);
    await settle(page);
    const surface = await page.evaluate(() => getComputedStyle(document.getElementById('canvas')).backgroundColor);
    assert.equal(surface, 'rgb(14, 16, 19)', 'the dark surface is drawn');
    // Escape cancels the preview.
    await page.locator('#mock-style-apply').focus();
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#mock-style-bar').isHidden(), true);
    assert.doesNotMatch(await page.locator('#canvas').getAttribute('class'), /style-/);
    assert.equal(await select.inputValue(), '');
    // Isolation: inside the canvas the Studio page leaks nothing (compare with a bare page).
    await settle(page);
    const studio = await page.evaluate(props => [...document.querySelectorAll('#canvas, #canvas *')].map(el => props.map(p => getComputedStyle(el).getPropertyValue(p)).join('|')), PROPS);
    // Apply through the confirmation dialog.
    await select.selectOption(DARK);
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.waitForTimeout(60);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, `no horizontal overflow at ${width}px (${overflow})`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.click('#mock-style-apply');
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    assert.match(await dialog.textContent(), /새 목업 버전/);
    await dialog.getByRole('button', { name: '새 버전 만들기' }).click();
    await page.waitForFunction(() => /목업 2/.test(document.getElementById('mock-badge').textContent));
    assert.equal(await select.inputValue(), DARK);
    assert.equal(await page.locator('#mock-style-bar').isHidden(), true);
    assert.match(await page.locator('#canvas').getAttribute('class'), /style-dark-glass-clean-layout/);
    // Focus comes back once the new version is drawn; under load that can be a moment later (T-91).
    await page.waitForFunction(() => document.activeElement?.id === 'mock-style', null, {timeout: 5000}).catch(() => {});
    assert.equal(await page.evaluate(() => document.activeElement.id), 'mock-style', 'focus returns to the select');
    await settle(page);
    const studioDark = await page.evaluate(props => [...document.querySelectorAll('#canvas, #canvas *')].map(el => props.map(p => getComputedStyle(el).getPropertyValue(p)).join('|')), PROPS);
    // The same mock on a bare page (only mock.css and the renderer) computes the same styles.
    const payload = await page.evaluate(async id => (await (await fetch('/api/studio/project?id=' + encodeURIComponent(id))).json()).mock.payload, project);
    const bare = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const css = fs.readFileSync(path.join(assets, 'mock.css'), 'utf8');
    const js = fs.readFileSync(path.join(assets, 'mock_renderer.js'), 'utf8');
    await bare.setContent(`<!doctype html><html><head><style>${css}</style></head><body><div id="canvas"></div><script>${js}</script></body></html>`);
    const [plain, dark] = await bare.evaluate(([mock, props]) => {
      const take = override => {
        window.StudioMock.render(document.getElementById('canvas'), mock, mock.screens[0].id, { ...override, commenting: true });
        return [...document.querySelectorAll('#canvas, #canvas *')].map(el => props.map(p => getComputedStyle(el).getPropertyValue(p)).join('|'));
      };
      return [take({ styleOverride: null }), take({})];
    }, [payload, PROPS]);
    assert.deepEqual(studio, plain, 'the Studio page leaks no styles into the canvas');
    assert.deepEqual(studioDark, dark, 'nor into a dark theme');
    // A preview is dropped when another revision is opened; a past revision cannot be restyled.
    await select.selectOption(PAPER);
    assert.equal(await page.locator('#mock-style-bar').isVisible(), true);
    await page.locator('#revisions').selectOption('1');
    await page.waitForFunction(() => /과거 버전/.test(document.getElementById('mock-badge').textContent));
    assert.equal(await page.locator('#mock-style-bar').isHidden(), true);
    assert.equal(await select.inputValue(), '');
    assert.equal(await select.isDisabled(), true);
    assert.match(await page.locator('#mock-style-hint').textContent(), /과거 버전은 목업 스타일을 바꿀 수 없습니다/);
    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
