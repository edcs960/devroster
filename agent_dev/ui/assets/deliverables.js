(() => {
  'use strict';
  // Every value from the server goes in through textContent or a form value, never as markup.
  const $ = id => document.getElementById(id);
  const make = (tag, text, className) => { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (className) el.className = className; return el; };
  const ui = () => globalThis.DevRosterUI;
  const errText = error => ui() ? ui().errorMessage(error) : (error?.message || String(error));
  const when = value => typeof value === 'number' ? new Date(value * 1000).toLocaleString('ko-KR', { dateStyle: 'medium', timeStyle: 'short' }) : '-';
  const sources = { ai: 'AI 생성', user: '직접 수정' };
  // A draft carried with a wording change (T-22 2/2) is stored as a user revision marked 'wording'.
  const sourceLabel = row => row.provider === 'wording' ? '문구 수정 이어받기' : (sources[row.source] || row.source);
  const jobStates = { queued: '생성 대기', running: '생성 중', done: '생성 완료', failed: '생성 실패' };
  let token = '', importId = '', packageUrl = '', drafts = [], previewing = null, editing = null, pollTimer = 0, generation = 0, carry = null;

  async function api(path, payload) {
    const response = await fetch(path, payload ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Local-Token': token }, body: JSON.stringify(payload) } : undefined);
    let value = {};
    try { value = await response.json(); } catch { value = {}; }
    if (!response.ok) { const error = new Error(value.error || '요청을 처리하지 못했습니다.'); error.status = response.status; throw error; }
    return value;
  }

  function showError(error) {
    const box = $('dlv-error');
    box.replaceChildren(make('span', errText(error)));
    if (error?.status === 409) {
      const again = make('button', '다시 불러오기', 'ghost sm');
      again.type = 'button';
      again.addEventListener('click', () => load(importId));
      box.append(' ', again);
    }
    box.hidden = false;
  }

  function facts(dl, pairs) {
    dl.replaceChildren();
    for (const [term, value] of pairs) dl.append(make('dt', term), make('dd', value === null || value === undefined || value === '' ? '-' : String(value)));
  }

  const live = row => row.job && (row.job.state === 'queued' || row.job.state === 'running');

  function stateLabel(row) {
    if (!row.current) return ['없음', ''];
    return row.current.state === 'confirmed' ? ['확정 r' + row.current.revision, 'success'] : ['초안 r' + row.current.revision, 'warning'];
  }

  function renderDrafts() {
    const box = $('dlv-drafts');
    box.replaceChildren();
    for (const row of drafts) {
      const card = make('article', undefined, 'dlv-draft');
      const head = make('div', undefined, 'dlv-draft-head');
      const [label, tone] = stateLabel(row);
      const badge = make('span', label, 'badge' + (tone ? ' ' + tone : ''));
      head.append(make('h3', row.name), badge);
      card.append(head);
      if (row.current) card.append(make('p', sourceLabel(row.current) + (row.current.model ? ' · ' + row.current.model : '') + ' · ' + when(row.current.created), 'dlv-meta'));
      else card.append(make('p', '아직 초안이 없습니다.', 'dlv-meta'));
      if (row.input_changed) card.append(make('p', '초안을 만든 뒤 명세나 개발 기록이 바뀌었습니다. 다시 생성하거나 내용을 확인하세요.', 'dlv-notice'));
      if (row.input_problem) card.append(make('p', row.input_problem, 'dlv-notice'));
      if (row.job && row.job.state !== 'done') {
        const job = make('p', (jobStates[row.job.state] || row.job.state) + (row.job.message ? ' · ' + row.job.message : ''), 'dlv-job' + (row.job.state === 'failed' ? ' failed' : ''));
        card.append(job);
      }
      const actions = make('div', undefined, 'dlv-actions');
      if (live(row)) {
        const cancel = make('button', '생성 중단', 'danger-outline sm');
        cancel.type = 'button';
        cancel.addEventListener('click', () => cancelJob(cancel, row));
        actions.append(cancel);
      } else {
        const prepare = make('button', row.current ? '다시 생성 준비' : '생성 준비', 'sm');
        prepare.type = 'button';
        prepare.disabled = Boolean(row.input_problem);
        prepare.addEventListener('click', () => openPreview(prepare, row.name));
        actions.append(prepare);
      }
      const open = make('button', '보기·편집', 'ghost sm');
      open.type = 'button';
      open.disabled = !row.current;
      open.addEventListener('click', () => openEditor(row.name));
      actions.append(open);
      card.append(actions);
      box.append(card);
    }
    renderDraftPicks();
    schedulePoll();
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (!drafts.some(live) || document.hidden) return;
    pollTimer = setTimeout(async () => {
      const active = generation;
      try {
        const data = await api('/api/deliverables/status?import_id=' + encodeURIComponent(importId));
        if (active !== generation) return;
        const before = new Map(drafts.map(row => [row.name, row.job?.state]));
        drafts = data.drafts;
        for (const row of drafts) if (live({ job: { state: before.get(row.name) } }) && row.job?.state === 'done') ui()?.toast(row.name + ' 초안을 만들었습니다. 검토한 뒤 확정해주세요.');
        renderDrafts();
      } catch (error) { showError(error); }
    }, 3000);
  }

  // Every panel is pinned to the handoff it was opened for; a reply that arrives after the user
  // switched handoffs (generation changed) is dropped, so it can never be saved to another one.
  async function openPreview(button, name) {
    const target = importId, active = generation;
    const run = async () => {
      try {
        const data = await api('/api/deliverables/preview', { import_id: target, name });
        if (active !== generation || target !== importId) return;
        previewing = { importId: target, name, key: data.preview_key, provider: data.provider, model: data.model };
        $('dlv-preview-title').textContent = name + ' · 생성 전 확인';
        facts($('dlv-preview-facts'), [
          ['AI 도구', data.provider], ['모델', data.model], ['추론 강도', data.effort],
          ['기준 명세', 'r' + data.spec_revision], ['보낼 글자 수', data.input_characters.toLocaleString('ko-KR') + '자'],
          ['예상 시간', data.estimate_seconds ? '약 ' + data.estimate_seconds + '초(최근 생성 기준)' : '기록 없음'],
        ]);
        $('dlv-preview-input').textContent = JSON.stringify(data.input, null, 2);
        $('dlv-preview').hidden = false;
        $('dlv-preview').focus();
      } catch (error) { showError(error); }
    };
    if (ui()) await ui().busy(button, run); else await run();
  }

  async function startJob() {
    if (!previewing) return;
    const { importId: target, name, key, provider, model } = previewing;
    if (target !== importId) return;
    const ok = ui() ? await ui().confirmAction('AI로 초안을 만들까요?', name + ' 초안을 ' + provider + ' · ' + model + '로 만듭니다. 실제 AI 호출이라 비용이 듭니다. 미리 본 내용과 달라졌으면 시작하지 않습니다.', '생성 시작', { danger: false }) : true;
    if (!ok) return;
    try {
      if (previewing?.key !== key || target !== importId) return;
      await api('/api/deliverables/start', { import_id: target, name, preview_key: key });
      $('dlv-preview').hidden = true;
      previewing = null;
      ui()?.toast(name + ' 초안 생성을 시작했습니다.', { type: 'info' });
      await refreshStatus();
    } catch (error) { showError(error); }
  }

  async function cancelJob(button, row) {
    const target = importId;
    const ok = ui() ? await ui().confirmAction('생성을 중단할까요?', row.name + ' 초안 생성을 멈춥니다. 이미 쓴 AI 사용량은 그대로 기록됩니다.', '생성 중단') : true;
    if (!ok) return;
    try {
      await api('/api/deliverables/cancel', { import_id: target, job_id: row.job.id });
      ui()?.toast('생성을 중단했습니다.', { type: 'info' });
      await refreshStatus();
    } catch (error) { showError(error); }
  }

  async function refreshStatus() {
    const target = importId, active = generation;
    const data = await api('/api/deliverables/status?import_id=' + encodeURIComponent(target));
    if (active !== generation || target !== importId) return;
    drafts = data.drafts;
    renderDrafts();
  }

  function editorDirty() {
    if (!editing?.current) return false;
    return $('dlv-content').value !== editing.current.content || checksValue().join('\n') !== editing.current.checks.join('\n');
  }

  function checksValue() { return $('dlv-checks').value.split('\n').map(line => line.trim()).filter(Boolean); }

  function updateEditorButtons() {
    const current = editing?.current;
    const dirty = editorDirty();
    $('dlv-save').disabled = !current || (!dirty && !editing.masked);
    $('dlv-confirm').disabled = !current || dirty || editing.masked || current.state === 'confirmed';
  }

  async function openEditor(name) {
    const target = importId, active = generation;
    try {
      const data = await api('/api/deliverables/draft?import_id=' + encodeURIComponent(target) + '&name=' + encodeURIComponent(name));
      if (active !== generation || target !== importId) return;
      editing = Object.assign(data, { importId: target });
      const current = data.current;
      $('dlv-editor-title').textContent = name;
      $('dlv-editor-meta').textContent = current ? 'r' + current.revision + ' · ' + (current.state === 'confirmed' ? '확정(' + (current.confirmed_by || '-') + ', ' + when(current.confirmed_at) + ')' : '초안') + ' · ' + sourceLabel(current) + ' · 기준 명세 r' + current.spec_revision : '';
      $('dlv-content').value = current ? current.content : '';
      $('dlv-checks').value = current ? current.checks.join('\n') : '';
      const notice = $('dlv-editor-notice');
      notice.hidden = !data.masked;
      notice.textContent = data.masked ? '이 버전에는 지금 등록된 비밀값이 들어 있어 가려서 보여줍니다. 가린 내용으로 새 버전을 저장한 뒤 확정할 수 있습니다.' : '';
      $('dlv-editor-field-error').hidden = true;
      const history = $('dlv-history');
      history.replaceChildren();
      for (const item of data.revisions) {
        const tr = make('tr');
        tr.append(make('td', 'r' + item.revision), make('td', sourceLabel(item) + (item.model ? ' · ' + item.model : '')), make('td', item.state === 'confirmed' ? '확정' : '초안'), make('td', when(item.created)));
        history.append(tr);
      }
      $('dlv-editor').hidden = false;
      updateEditorButtons();
      $('dlv-editor').focus();
    } catch (error) { showError(error); }
  }

  async function saveDraft() {
    const pinned = editing, current = pinned?.current;
    if (!current) return;
    const field = $('dlv-editor-field-error');
    field.hidden = true;
    if (!$('dlv-content').value.trim()) { field.textContent = '문서 내용을 입력해주세요.'; field.hidden = false; $('dlv-content').focus(); return; }
    const run = async () => {
      try {
        if (pinned.importId !== importId || editing !== pinned) return;
        const result = await api('/api/deliverables/save', { import_id: pinned.importId, name: pinned.name, expected_revision: current.revision, content: $('dlv-content').value, checks: checksValue() });
        ui()?.toast('r' + result.revision + '로 저장했습니다.');
        if (editing !== pinned || pinned.importId !== importId) return;  // Switched while saving.
        await refreshStatus();
        if (editing !== pinned || pinned.importId !== importId) return;
        await openEditor(pinned.name);
      } catch (error) {
        if (error.status === 400) { field.textContent = errText(error); field.hidden = false; } else showError(error);
      }
    };
    if (ui()) await ui().busy($('dlv-save'), run); else await run();
  }

  async function confirmDraft() {
    const pinned = editing, current = pinned?.current;
    if (!current || editorDirty()) return;
    const ok = ui() ? await ui().confirmAction('이 버전을 확정할까요?', pinned.name + ' r' + current.revision + '을(를) 확정합니다. 진행 중인 생성은 멈춥니다. 나중에 고치면 새 초안 버전이 생깁니다.', '확정', { danger: false }) : true;
    if (!ok) return;
    try {
      if (pinned.importId !== importId || editing !== pinned) return;
      await api('/api/deliverables/confirm', { import_id: pinned.importId, name: pinned.name, revision: current.revision, digest: current.digest });
      ui()?.toast(pinned.name + ' r' + current.revision + '을(를) 확정했습니다.');
      if (editing !== pinned || pinned.importId !== importId) return;  // Switched while confirming.
      await refreshStatus();
      if (editing !== pinned || pinned.importId !== importId) return;
      await openEditor(pinned.name);
    } catch (error) { showError(error); }
  }

  function pick(container, value, label, checked, disabled, note, written = true) {
    const wrap = make('label');
    const input = make('input');
    input.type = 'checkbox';
    input.value = value;
    input.checked = checked;
    input.disabled = disabled;
    input.dataset.pick = '1';
    if (written) input.dataset.written = '1';
    wrap.append(input, ' ' + label);
    if (note) wrap.append(' ', make('small', note));
    container.append(wrap);
  }

  function renderDraftPicks() {
    const box = $('dlv-pick-drafts');
    const chosen = new Set([...box.querySelectorAll('input:checked')].map(input => input.value));
    const first = !box.childElementCount;
    box.replaceChildren();
    for (const row of drafts) {
      const value = 'draft:' + row.name;
      const note = row.current ? (row.current.state === 'confirmed' ? '확정 r' + row.current.revision : '초안 r' + row.current.revision + ' · 초안으로 표시됨') : '초안 없음';
      pick(box, value, row.name, Boolean(row.current) && (first || chosen.has(value)), !row.current, note);
    }
    updateDownload();
  }

  function renderPackage(info) {
    const problem = $('dlv-spec-problem');
    problem.hidden = !info.spec_problem;
    problem.textContent = info.spec_problem || '';
    const specs = $('dlv-pick-specs');
    specs.replaceChildren();
    const notes = { skipped: '작성하지 않음', failed: '생성 실패', empty: '내용 없음' };
    for (const doc of info.documents) pick(specs, 'spec:' + doc.name, doc.name, doc.state === 'written', false, notes[doc.state] || doc.characters.toLocaleString('ko-KR') + '자', doc.state === 'written');
    const report = info.report;
    facts($('dlv-report'), [
      ['기록 기준 시각', when(report.generated_at)], ['요구사항', report.requirements + '개'], ['수용 기준', report.criteria + '개'],
      ['실행으로 입증된 수용 기준', report.proven + '개'], ['작업', report.tasks + '개'],
    ]);
    const levels = $('dlv-levels');
    levels.replaceChildren();
    if (!report.level_rows.length) { const tr = make('tr'), td = make('td', '검증 실행 기록이 없습니다.'); td.colSpan = 7; tr.append(td); levels.append(tr); }
    for (const row of report.level_rows) { const tr = make('tr'); for (const cell of row) tr.append(make('td', cell)); levels.append(tr); }
    updateDownload();
  }

  function chosenItems() { return [...document.querySelectorAll('input[data-pick]:checked, #dlv-pick-report:checked')].map(input => input.value); }

  function updateDownload() {
    const items = chosenItems();
    const link = $('dlv-download');
    const html = $('dlv-html').checked;
    // D19: the link stays a focusable "#"; a click fetches the ZIP (an element never asks /api/).
    packageUrl = items.length && importId ? '/api/deliverables/package.zip?' + new URLSearchParams({ import_id: importId, items: items.join(','), html: html ? '1' : '0' }) : '';
    if (packageUrl) link.removeAttribute('aria-disabled');
    else link.setAttribute('aria-disabled', 'true');
    const drafted = items.filter(item => item.startsWith('draft:') && drafts.find(row => 'draft:' + row.name === item)?.current?.state !== 'confirmed').length;
    $('dlv-download-count').textContent = items.length + '개 문서' + (html ? ' · Markdown과 HTML' : ' · Markdown') + (drafted ? ' · 확정 전 초안 ' + drafted + '개' : '');
  }

  function renderImports(list, selected) {
    const select = $('dlv-import');
    select.replaceChildren();
    for (const item of list) {
      const option = make('option', item.studio_title + ' · ' + item.project_name + ' · ' + when(item.created_at));
      option.value = item.id;
      select.append(option);
    }
    select.value = selected;
  }

  async function load(selected) {
    const active = ++generation;
    $('dlv-loading').hidden = false;
    $('dlv-error').hidden = true;
    try {
      const data = await api('/api/deliverables/bootstrap' + (selected ? '?import_id=' + encodeURIComponent(selected) : ''));
      if (active !== generation) return;
      token = data.token;
      if (!data.imports.length) { $('dlv-empty').hidden = false; $('dlv-main').hidden = true; return; }
      importId = data.selected;
      try { history.replaceState(null, '', '/deliverables?import_id=' + encodeURIComponent(importId)); } catch { /* optional */ }
      renderImports(data.imports, importId);
      drafts = data.drafts;
      $('dlv-pick-drafts').replaceChildren();
      $('dlv-preview').hidden = true;
      $('dlv-editor').hidden = true;
      previewing = null;
      editing = null;
      carry = null;
      $('dlv-carry').hidden = !data.wording_carry;
      $('dlv-carry-items').replaceChildren();
      $('dlv-carry-apply').disabled = true;
      renderDrafts();
      renderPackage(data.package);
      $('dlv-main').hidden = false;
    } catch (error) {
      if (active === generation) showError(error);
    } finally {
      if (active === generation) $('dlv-loading').hidden = true;
    }
  }

  const carryStates = { carry: '이어받음', exists: '이미 있음', busy: '생성 중', none: '이전 문서 없음', refused: '이어받지 않음', waiting: '작업이 끝난 뒤' };
  async function previewCarry() {
    const active = generation;
    $('dlv-carry-apply').disabled = true;
    carry = null;
    try {
      const data = await api('/api/deliverables/carry-preview', { import_id: importId });
      if (active !== generation) return;
      carry = data;
      const list = make('ul', undefined, 'dlv-carry-list');
      for (const item of data.items) {
        const li = make('li');
        li.append(make('strong', item.name), make('span', ' · ' + carryStates[item.state] + (item.state === 'carry' ? ' · 바뀌는 곳 ' + item.count + '곳' : '')));
        if (item.note) li.append(make('p', item.note, 'dlv-meta'));
        for (const spot of item.samples.slice(0, 3)) li.append(make('p', '…' + spot.before + '… → …' + spot.after + '…', 'dlv-meta'));
        list.append(li);
      }
      $('dlv-carry-items').replaceChildren(list);
      $('dlv-carry-apply').disabled = !data.items.some(item => item.state === 'carry');
    } catch (error) {
      if (active === generation) showError(error);
    }
  }
  async function applyCarry() {
    if (!carry) return;
    const active = generation;
    $('dlv-carry-apply').disabled = true;
    try {
      const data = await api('/api/deliverables/carry-apply', { import_id: importId, digest: carry.digest });
      if (active !== generation) return;
      ui()?.toast(data.carried.length + '개 문서를 초안으로 이어받았습니다. 검토한 뒤 확정해주세요.');
      await load(importId);
    } catch (error) {
      if (active === generation) { showError(error); carry = null; }
    }
  }

  $('dlv-import').addEventListener('change', () => load($('dlv-import').value));
  $('dlv-carry-preview').addEventListener('click', previewCarry);
  $('dlv-carry-apply').addEventListener('click', applyCarry);
  $('dlv-refresh').addEventListener('click', () => load(importId));
  $('dlv-start').addEventListener('click', startJob);
  $('dlv-preview-close').addEventListener('click', () => { $('dlv-preview').hidden = true; previewing = null; });
  $('dlv-editor-close').addEventListener('click', async () => {
    if (editorDirty() && ui() && !await ui().confirmAction('저장하지 않은 변경이 있습니다', '닫으면 고친 내용이 사라집니다.', '닫기')) return;
    $('dlv-editor').hidden = true;
    editing = null;
  });
  $('dlv-content').addEventListener('input', updateEditorButtons);
  $('dlv-checks').addEventListener('input', updateEditorButtons);
  $('dlv-save').addEventListener('click', saveDraft);
  $('dlv-confirm').addEventListener('click', confirmDraft);
  document.querySelector('main').addEventListener('change', event => { if (event.target.matches('input[type=checkbox]')) updateDownload(); });
  $('dlv-pick-all').addEventListener('click', () => { for (const input of $('dlv-pick-specs').querySelectorAll('input')) input.checked = input.dataset.written === '1'; updateDownload(); });
  $('dlv-pick-none').addEventListener('click', () => { for (const input of document.querySelectorAll('input[data-pick], #dlv-pick-report')) input.checked = false; updateDownload(); });
  $('dlv-download').addEventListener('click', async event => {
    event.preventDefault();
    const link = $('dlv-download');
    if (!packageUrl || link.getAttribute('aria-disabled') === 'true' || link.getAttribute('aria-busy') === 'true') return;
    const now = new Date(), two = n => String(n).padStart(2, '0');
    const fallback = `deliverables-${now.getFullYear()}${two(now.getMonth() + 1)}${two(now.getDate())}-${two(now.getHours())}${two(now.getMinutes())}.zip`;
    link.setAttribute('aria-busy', 'true');
    try { await ui().download(packageUrl, fallback); } catch (error) { showError(error); } finally { link.removeAttribute('aria-busy'); }
  });
  document.addEventListener('visibilitychange', schedulePoll);
  load(new URLSearchParams(location.search).get('import_id') || '');
})();
