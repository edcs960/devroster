'use strict';
// T-22 2/2: a wording edit after a handoff — Studio notice and link, the prefilled wording
// requirement change with its completion checklist, and carrying the earlier delivery drafts.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2]);
const [studio, changes, deliverables, project] = process.argv.slice(4);
const WIDTHS = [1440, 1024, 768, 390];

async function noOverflow(page, label) {
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(50);
    const [scroll, client] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
    assert.ok(scroll <= client + 1, `${label}: horizontal overflow at ${width}px (${scroll} > ${client})`);
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.argv[3], headless: true });
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));

    // Studio: the handed-off notice in the preview, then the link to the development side.
    await page.goto(studio + '/studio?project_id=' + project);
    await page.waitForFunction(id => document.getElementById('projects').value === id, project);
    await page.click('[data-step=mock]');
    await page.waitForFunction(() => !document.getElementById('wording-open-mock').disabled);
    await page.focus('#wording-open-mock');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => !document.getElementById('wording-panel').hidden);
    await page.keyboard.type('한눈에');
    await page.focus('#wording-new-0');
    await page.keyboard.type('한 번에');
    await page.keyboard.press('Enter');
    await page.waitForSelector('#wording-result .wording-handed');
    assert.match(await page.locator('.wording-handed').textContent(), /이미 개발로 인계한 프로젝트/);
    await page.check('#wording-confirm');
    await page.click('#wording-apply');
    await page.waitForSelector('#wording-followup:not([hidden])');
    assert.equal(await page.locator('#wording-followup-links a').count(), 1);
    const href = await page.locator('#wording-followup-links a').getAttribute('href');
    assert.equal(href, '/changes?project_id=P1&wording=' + encodeURIComponent(project));
    await noOverflow(page, 'studio');

    // Requirement change: prefilled from the Studio edit, previewed, proposed and applied.
    await page.goto(changes + href);
    await page.waitForSelector('#form-wording-summary:not([hidden])');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'form-actor', 'focus waits on the one field left');
    assert.match(await page.inputValue('#form-reason'), /^문구 수정: ‘한눈에’→‘한 번에’/);
    assert.equal(await page.locator('#form-task-mapping .task-mapping').count(), 2);
    assert.match(await page.locator('#form-wording-summary').textContent(), /화면 문구 변경으로 재검증/);
    await page.keyboard.type('담당자');
    await page.click('#form-preview-btn');
    await page.waitForSelector('#form-preview-result:not([hidden])');
    assert.match(await page.locator('#form-delta-table').textContent(), /REQ-002변경화면 문구 변경으로 재검증/);
    await noOverflow(page, 'changes form');
    await page.click('#form-propose-btn');
    await page.waitForSelector('#changes-detail:not([hidden]) .wording-summary, #form-error:not([hidden]), #changes-error:not([hidden])');
    assert.equal(await page.locator('#form-error').isHidden(), true, await page.locator('#form-error').textContent());
    assert.equal(await page.locator('#changes-error').isHidden(), true, await page.locator('#changes-error').textContent());
    // T-24 K8: decisions are made in the detail, after a confirmation.
    assert.equal(await page.locator('.change-card').first().getByRole('button', { name: /변경 적용|거부/ }).count(), 0, 'the list only opens the detail');
    let decisions = 0; page.on('request', r => { if (r.method() === 'POST' && /\/api\/changes\/(apply|reject)$/.test(r.url())) decisions++; });
    await page.locator('.change-card').first().getByRole('button', { name: '상세 보기' }).click();
    await page.locator('#change-decision:not([hidden])').waitFor();
    const changeId = await page.locator('.change-card').first().getAttribute('data-change-id');
    // Rejection needs a reason and an author, shown under each field.
    await page.locator('#change-reject').click();
    assert.equal(await page.getAttribute('#reject-reason', 'aria-invalid'), 'true');
    assert.equal(await page.getAttribute('#reject-actor', 'aria-invalid'), 'true');
    assert.equal(await page.locator('dialog.modal').count(), 0);
    // A rejection that fails keeps its reason on screen next to the latest state.
    await page.route('**/api/changes/reject', route => route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '거부를 기록하지 못했습니다.' }) }));
    await page.fill('#reject-reason', '범위 밖'); await page.fill('#reject-actor', '검토자');
    await page.locator('#change-reject').click(); await page.locator('dialog.modal [data-ok]').click();
    await page.waitForFunction(() => /거부를 기록하지 못했습니다/.test(document.getElementById('changes-error').textContent) && !document.getElementById('changes-error').hidden);
    await page.waitForTimeout(300);
    assert.equal(await page.locator('#changes-error').isHidden(), false, 'the failure stays after the detail reloads');
    assert.equal(await page.locator('#change-decision').isHidden(), false, 'the change is still proposed');
    await page.unroute('**/api/changes/reject');
    await page.fill('#reject-reason', ''); await page.fill('#reject-actor', '');
    decisions = 0;
    // The apply dialog names the change and what applying creates; Esc sends nothing.
    await page.locator('#change-apply').click();
    await page.locator('dialog.modal').waitFor();
    const dialogText = await page.locator('dialog.modal').textContent();
    assert.ok(dialogText.includes(changeId) && /새 인계/.test(dialogText), dialogText);
    await page.keyboard.press('Escape'); await page.locator('dialog.modal').waitFor({ state: 'detached' });
    assert.equal(decisions, 0, 'a cancelled dialog sends nothing');
    // Deep links: the change opens in its project; an unknown one is reported, nothing else opens.
    await page.goto(changes + '/changes?change_id=' + encodeURIComponent(changeId));
    await page.locator('#change-decision:not([hidden])').waitFor();
    assert.equal(await page.locator('.change-card[aria-current=true]').getAttribute('data-change-id'), changeId);
    await page.goto(changes + '/changes?change_id=NO-SUCH-CHANGE');
    await page.locator('#changes-link-notice:not([hidden])').waitFor();
    assert.equal(await page.locator('#changes-detail').isHidden(), true);
    await page.goto(changes + '/changes?change_id=' + encodeURIComponent(changeId));
    await page.locator('#change-decision:not([hidden])').waitFor();
    await page.locator('#change-apply').click();
    await page.locator('dialog.modal [data-ok]').click();
    // Success is a toast (T-24 K27); the result line keeps the next step next to the links.
    await page.locator('.toast', {hasText: '변경을 적용했습니다'}).first().waitFor();
    await page.waitForFunction(() => /새 설계를 승인한 뒤/.test(document.getElementById('changes-result').textContent));
    await page.waitForSelector('#changes-detail:not([hidden]) .wording-completion');
    const checklist = await page.locator('.wording-completion').textContent();
    assert.match(checklist, /문구 수정 반영 진행/);
    assert.match(checklist, /새 설계 승인/);
    assert.match(checklist, /납품 문서 다시 확정/);
    await noOverflow(page, 'changes detail');

    // Deliverables of the new import: carry the earlier drafts with the same wording.
    await page.goto(deliverables + '/deliverables');
    await page.waitForSelector('#dlv-carry:not([hidden])');
    await page.focus('#dlv-carry-preview');
    await page.keyboard.press('Enter');
    await page.waitForSelector('.dlv-carry-list');
    assert.match(await page.locator('.dlv-carry-list').textContent(), /사용자지침서 · 이어받음 · 바뀌는 곳 1곳/);
    await noOverflow(page, 'deliverables');
    await page.click('#dlv-carry-apply');
    await page.waitForFunction(() => [...document.querySelectorAll('.dlv-draft')].some(card => /문구 수정 이어받기/.test(card.textContent)));

    assert.deepEqual(errors, []);
    console.log('ok');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
