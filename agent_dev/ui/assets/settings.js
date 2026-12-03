(() => {
  'use strict';
  // Readable failure text: network/parse errors become a Korean hint, server messages pass through.
  const errText = error => globalThis.DevRosterUI ? globalThis.DevRosterUI.errorMessage(error) : (error?.message || String(error));
  // Shared confirmation dialog (ui-feedback.js); falls back to the browser dialog if it is missing.
  const ask = (title, body, confirm, opts = {}) => globalThis.DevRosterUI ? globalThis.DevRosterUI.confirmAction(title, body, confirm, opts) : Promise.resolve(window.confirm(title + '\n' + body));
  // Shared settings screen. Every action calls the local settings API; rules live in the services.
  const $ = id => document.getElementById(id);
  const LIMITS = ['max_attempts', 'max_runner_seconds', 'phase_timeout_seconds', 'max_reentries', 'session_timeout_seconds', 'same_failure_limit'];
  const LABELS = {
    'ai.provider': '기본 AI 도구', 'ai.model': '모델', 'ai.effort': '추론 강도',
    'limits.max_attempts': '최대 시도', 'limits.max_runner_seconds': '실행 최대 초',
    'limits.phase_timeout_seconds': '단계 제한 초', 'limits.max_reentries': '재진입 횟수',
    'limits.session_timeout_seconds': '세션 제한 초', 'limits.same_failure_limit': '같은 실패 반복 한도'
  };
  const ORIGINS = {global: '공통값', project: '프로젝트 지정', default: '기본값'};
  // workspaceRoot: the open workspace (connections, storage, worktrees). targetRoot: the project
  // a shared-settings apply acts on (K22). Generations drop late responses: targetGen changes with
  // the target, inputGen with any apply input; a preview is valid only for both as they were.
  const state = {
    token: '', shared: null, projects: [], effective: null, workspaceRoot: '', targetRoot: '',
    targetGen: 0, inputGen: 0, preview: null, applying: false, plan: null, planGen: 0, worktrees: null,
    registerBase: null,  // the shared connection a new version is being registered for
    registerSession: 0   // changes whenever the form starts over; a late answer only resets its own session
  };
  const edits = new Map();  // targetRoot -> {path: {mode, value}} not applied yet
  const make = (tag, text, cls) => { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (cls) el.className = cls; return el; };
  const notice = (text, error = false) => { $('notice').textContent = text; $('notice').classList.toggle('error', error); };
  const toast = message => globalThis.DevRosterUI.toast(message);
  const list = value => value.split(',').map(item => item.trim()).filter(Boolean);
  const show = value => value === undefined || value === null ? '—' : value === '' ? '(빈 값)' : typeof value === 'object' ? JSON.stringify(value) : String(value);

  async function api(path, payload) {
    const options = payload === undefined ? {} : {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Setup-Token': state.token},
      body: JSON.stringify(payload)
    };
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({error: '응답을 읽지 못했습니다.'}));
    if (!response.ok) {
      const error = new Error(response.status === 409 ? '다른 화면에서 바뀌었습니다. 다시 불러온 뒤 시도해주세요. (' + (data.error || '') + ')' : (data.error || '요청을 처리하지 못했습니다.'));
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function report(id, promise, success) {
    $(id).textContent = '처리 중…';
    $(id).classList.remove('error');
    return promise.then(result => { $(id).textContent = success(result); return result; })
      .catch(error => { $(id).textContent = errText(error); $(id).classList.add('error'); throw error; });
  }

  // ---- tabs (K21) ----------------------------------------------------------------------
  let syncingHash = false;
  const settingsTabs = globalThis.DevRosterUI.tabs($('settings-tabs'), tab => {
    const panel = $(tab.getAttribute('aria-controls'));
    if (!syncingHash) history.replaceState(null, '', '#' + panel.id);
  });
  let lastFocused = null;
  document.addEventListener('focusin', event => { lastFocused = event.target; });
  function openFor(hash) {
    const id = decodeURIComponent((hash || '').replace(/^#/, ''));
    const target = id && document.getElementById(id);
    if (!target) return;
    const panel = target.matches('[role=tabpanel]') ? target : target.closest('[role=tabpanel]');
    if (!panel) return;
    // Where focus was before switching: a fragment navigation or hiding the panel drops focus to
    // the body before this runs, so the last focused element is tracked. Focus that was inside a
    // panel now hidden moves to the selected tab.
    const active = document.activeElement && document.activeElement !== document.body ? document.activeElement : lastFocused;
    const focusedPanel = active?.closest?.('[role=tabpanel]');
    syncingHash = true;
    try { settingsTabs.select(panel.getAttribute('aria-labelledby')); } finally { syncingHash = false; }
    if (focusedPanel && focusedPanel !== panel) $(panel.getAttribute('aria-labelledby')).focus();
    if (target !== panel) target.scrollIntoView({block: 'start'});
  }
  window.addEventListener('hashchange', () => openFor(location.hash));
  openFor(location.hash);

  // ---- shared defaults ---------------------------------------------------------------------
  function renderLimits() {
    const box = $('global-limits');
    box.replaceChildren();
    const values = state.shared.settings.values;
    for (const key of LIMITS) {
      for (const [group, suffix] of [['limits', ''], ['limit_caps', ' 상한']]) {
        const wrap = make('div');
        const id = 'global-' + group + '-' + key;
        const label = make('label', LABELS['limits.' + key] + suffix);
        label.htmlFor = id;
        const input = make('input');
        input.id = id; input.type = 'number'; input.min = '0'; input.dataset.group = group; input.dataset.key = key;
        const current = (values[group] || {})[key];
        input.value = current === undefined ? '' : String(current);
        wrap.append(label, input);
        box.append(wrap);
      }
    }
  }

  function renderGlobal() {
    const values = state.shared.settings.values;
    const ai = values.ai || {};
    $('global-provider').value = ai.provider || '';
    $('global-model').value = ai.model || '';
    $('global-model-empty').checked = ai.model === '';
    $('global-effort').value = ai.effort || '';
    renderLimits();
    const revision = state.shared.settings.revision;
    $('global-revision').textContent = revision ? '적용 revision ' + revision : '공통 설정 없음';
  }

  function globalValues() {
    const ai = {};
    if ($('global-provider').value) ai.provider = $('global-provider').value;
    if ($('global-model').value.trim() || $('global-model-empty').checked) ai.model = $('global-model').value.trim();
    if ($('global-effort').value.trim()) ai.effort = $('global-effort').value.trim();
    const values = {};
    if (Object.keys(ai).length) values.ai = ai;
    for (const input of $('global-limits').querySelectorAll('input')) {
      if (input.value === '') continue;
      (values[input.dataset.group] ||= {})[input.dataset.key] = Number(input.value);
    }
    const templates = state.shared.settings.values.templates;
    if (templates) values.templates = templates;
    return values;
  }

  // ---- price list (K20): app-wide, moved here from the project settings ---------------------
  function renderPrices(data) {
    const day = data.fetched_at ? new Date(data.fetched_at * 1000).toLocaleDateString('ko-KR') + ' 갱신' : `앱에 포함된 ${data.bundled_on || '기본'} 목록`;
    $('auto-prices-status').textContent = `API 모델 ${data.models}개 · ${day} · 출처 ${data.source} 공개 가격 목록 (${data.currency})` + (data.last_error ? ` · 마지막 갱신 실패: ${data.last_error}` : '');
    $('auto-prices-refresh').checked = !!data.auto_refresh;
  }
  async function loadPrices() {
    try { renderPrices(await api('/api/setup/prices')); } catch (e) { $('auto-prices-status').textContent = '가격 목록 상태를 읽지 못했습니다.'; }
  }
  $('auto-prices-refresh').addEventListener('change', async event => {
    const box = event.target;
    try {
      box.disabled = true;
      renderPrices(await report('prices-status', api('/api/setup/prices', {auto_refresh: box.checked}), () => box.checked ? '가격 목록을 하루 한 번 자동으로 갱신합니다.' : '가격 목록 자동 갱신을 껐습니다.'));
    } catch (e) { box.checked = !box.checked; } finally { box.disabled = false; }
  });
  $('auto-prices-fetch').addEventListener('click', async () => {
    const button = $('auto-prices-fetch');
    try {
      button.disabled = true;
      renderPrices(await report('prices-status', api('/api/setup/prices/refresh', {}), () => '가격 목록을 갱신했습니다.'));
    } catch (e) { await loadPrices(); } finally { button.disabled = false; }
  });

  // ---- apply to a project (K22) ----------------------------------------------------------------
  const targetRow = root => state.projects.find(row => row.root === root);
  const targetName = root => { const row = targetRow(root); return (row ? row.name : root.split('/').pop()) + ' (' + root + ')'; };
  // Any registered project the server can read is a target (the server checks the same).
  const selectable = row => row.available;

  function renderProjects() {
    const select = $('apply-target');
    select.replaceChildren();
    for (const row of state.projects.filter(selectable)) {
      const option = make('option', row.name + (row.root === state.workspaceRoot ? ' · 현재 작업 공간' : '') + (row.pending_global ? ' · 반영 필요' : ''));
      option.value = row.root;
      select.append(option);
    }
    select.value = state.targetRoot;
    const pending = state.projects.filter(row => selectable(row) && row.pending_global);
    $('pending-projects').hidden = pending.length === 0;
    $('pending-projects-summary').textContent = '최신 공통 기본값을 아직 반영하지 않은 프로젝트 ' + pending.length + '개';
    const box = $('pending-projects-list');
    box.replaceChildren();
    for (const row of pending) {
      const item = make('li');
      const button = make('button', '반영 대상으로 선택', 'secondary'); button.type = 'button';
      button.addEventListener('click', () => { chooseTarget(row.root); $('effective').scrollIntoView({block: 'start'}); $('apply-target').focus(); });
      item.append(make('span', row.name + ' · ' + row.root), button);
      box.append(item);
    }
    $('maintenance-project').textContent = '대상: 현재 작업 공간 ' + state.workspaceRoot + ' (저장 위치 이전·작업 폴더 정리는 이 프로젝트에만 적용됩니다)';
  }

  function invalidatePreview(message) {
    state.preview = null;
    $('apply-preview-result').hidden = true;
    $('apply-global').disabled = true;
    if (message) { $('effective-status').textContent = message; $('effective-status').classList.remove('error'); }
  }
  function inputChanged() { state.inputGen += 1; if (state.preview) invalidatePreview('입력이 바뀌어 미리보기를 지웠습니다. 다시 미리보기해주세요.'); }

  function renderEffective() {
    const effective = state.effective;
    const pending = edits.get(state.targetRoot) || {};
    edits.set(state.targetRoot, pending);
    const body = $('effective-table').querySelector('tbody');
    body.replaceChildren();
    for (const [path, origin] of Object.entries(effective.origins)) {
      const [group, key] = path.split('.');
      const row = make('tr');
      const head = make('th', LABELS[path] || path); head.scope = 'row';
      const value = effective.values[group][key];
      const override = (effective.overrides[group] || {})[key];
      const control = make('td');
      const mode = make('select');
      mode.setAttribute('aria-label', (LABELS[path] || path) + ' 지정 방식');
      for (const [option, text] of [['inherit', '공통값 사용'], ['project', '직접 지정']]) {
        const item = make('option', text); item.value = option; mode.append(item);
      }
      const input = make('input');
      input.setAttribute('aria-label', (LABELS[path] || path) + ' 프로젝트 값');
      input.dataset.path = path;
      input.type = group === 'limits' ? 'number' : 'text';
      mode.value = override === undefined ? 'inherit' : 'project';
      input.value = override === undefined ? '' : String(override);
      // A reload (e.g. after saving shared defaults) must not discard choices not yet applied.
      const edit = pending[path];
      if (edit) { mode.value = edit.mode; input.value = edit.value; }
      input.disabled = mode.value === 'inherit';
      const remember = () => { pending[path] = {mode: mode.value, value: input.value}; inputChanged(); };
      mode.addEventListener('change', () => { input.disabled = mode.value === 'inherit'; remember(); if (!input.disabled) input.focus(); });
      input.addEventListener('input', remember);
      control.append(mode, input);
      row.append(head, make('td', value === '' ? '(CLI 기본값)' : String(value)), make('td', ORIGINS[origin] || origin, 'origin-' + origin), control);
      body.append(row);
    }
    $('pending-global').hidden = !effective.pending_global;
    const applied = effective.applied ? '반영된 공통 revision ' + effective.applied.global_revision : '공통값 반영 기록 없음';
    $('effective-revision').textContent = '프로젝트 설정 revision ' + effective.project_revision + ' · ' + applied + ' · 최신 공통 revision ' + effective.global_revision;
    $('effective-project').textContent = '반영 대상: ' + targetName(state.targetRoot);
  }

  function overrides() {
    const result = {};
    for (const input of $('effective-table').querySelectorAll('input[data-path]')) {
      if (input.disabled) continue;
      const [group, key] = input.dataset.path.split('.');
      (result[group] ||= {})[key] = group === 'limits' ? Number(input.value) : input.value.trim();
    }
    return result;
  }
  const applyPayload = () => ({
    root: state.targetRoot, global_revision: state.effective.global_revision,
    expected_revision: state.effective.project_revision, overrides: overrides(), templates: $('apply-templates').checked
  });

  // The values on screen belong to the current target only once its effective values arrived.
  const ready = () => !!state.effective && state.effectiveRoot === state.targetRoot && !state.loadingTarget;
  const syncApplyButtons = () => { $('apply-preview').disabled = !ready() || !state.effective.global_revision || state.applying; };

  // Resolves to true when the answer is for the current target, false when it was dropped.
  async function loadEffective() {
    const gen = ++state.targetGen;
    invalidatePreview();
    state.loadingTarget = true;
    syncApplyButtons();
    let data;
    try {
      data = await api('/api/settings/effective?root=' + encodeURIComponent(state.targetRoot));
    } catch (error) {
      if (gen !== state.targetGen) return false;  // a late failure for a target no longer chosen
      state.loadingTarget = false;
      throw error;
    }
    if (gen !== state.targetGen) return false;  // another target was chosen meanwhile
    state.loadingTarget = false;
    state.effective = data;
    state.effectiveRoot = state.targetRoot;  // the root these values were asked for
    renderEffective();
    syncApplyButtons();
    return true;
  }
  function chooseTarget(root) {
    if (root === state.targetRoot) return;
    state.targetRoot = root;
    $('apply-target').value = root;
    $('effective-status').textContent = '';
    report('effective-status', loadEffective(), current => current ? '반영 대상을 ' + targetName(root) + '(으)로 바꿨습니다.' : $('effective-status').textContent)
      .catch(() => {});
  }
  $('apply-target').addEventListener('change', event => chooseTarget(event.target.value));
  $('apply-templates').addEventListener('change', inputChanged);

  function renderPreview(result) {
    $('apply-preview-result').hidden = false;
    const warnings = $('apply-preview-warnings');
    warnings.replaceChildren();
    for (const text of result.warnings) warnings.append(make('li', text, 'warning'));
    if (result.workflow_regenerated) warnings.append(make('li', '역할 구성이 바뀌어 개발 흐름(Workflow)이 새 버전으로 다시 만들어집니다. /workflows에서 고른 단계 설정은 새 흐름 기준으로 다시 확인해주세요.', 'warning'));
    if (result.global_revision !== result.latest_global_revision) warnings.append(make('li', '최신 공통 revision이 아닌 값을 반영합니다.', 'warning'));
    const body = $('apply-preview-table').tBodies[0];
    body.replaceChildren();
    for (const change of result.changes) {
      const row = make('tr');
      const head = make('th', change.label); head.scope = 'row';
      row.append(head, make('td', show(change.before)), make('td', show(change.after)));
      body.append(row);
    }
    $('apply-preview-empty').hidden = result.changes.length > 0;
  }

  $('apply-preview').addEventListener('click', () => {
    if (!ready()) return;  // the table still shows another target's values
    const snapshot = {targetGen: state.targetGen, inputGen: state.inputGen, body: applyPayload()};
    const current = () => snapshot.targetGen === state.targetGen && snapshot.inputGen === state.inputGen;
    invalidatePreview();
    state.previewing = snapshot;
    $('apply-preview').disabled = true;
    api('/api/settings/apply-global/preview', snapshot.body)
      .then(result => {
        if (!current()) {
          if (snapshot.targetGen === state.targetGen) $('effective-status').textContent = '미리보기 중 입력이 바뀌어 결과를 버렸습니다. 다시 미리보기해주세요.';
          return;
        }
        $('effective-status').classList.remove('error');
        $('effective-status').textContent = result.changes.length ? '반영하면 ' + result.changes.length + '개 항목이 바뀝니다. 확인한 뒤 반영해주세요.' : '바뀌는 값이 없습니다.';
        state.preview = {...snapshot, result};
        renderPreview(result);
        $('apply-global').disabled = false;
      })
      .catch(async error => {
        if (!current()) return;  // a late failure for another target or older inputs
        const message = errText(error);
        $('effective-status').textContent = message;
        $('effective-status').classList.add('error');
        // A conflict (another screen saved the project) or a refusal that may come from newer
        // shared values (e.g. a lower cap) means the values on screen are old: read them again so
        // the next preview is built from them. Edits not applied yet are kept per target.
        if (error.status === 409 || error.status === 400) {
          try {
            if (await loadEffective()) {
              $('effective-status').textContent = message + ' 최신 값을 다시 불러왔습니다. 확인한 뒤 다시 미리보기해주세요.';
              $('effective-status').classList.add('error');
            }
          } catch (reload) { /* the first message stays */ }
        }
      })
      .finally(() => {
        if (state.previewing === snapshot) state.previewing = null;
        syncApplyButtons();
      });
  });

  $('apply-global').addEventListener('click', async () => {
    const preview = state.preview;
    if (!preview || state.applying) return;
    const stillValid = () => state.preview === preview && preview.targetGen === state.targetGen && preview.inputGen === state.inputGen;
    const count = preview.result.changes.length;
    // Reversible (a new profile version; earlier ones stay), so Ctrl/⌘+Enter may confirm (D-09).
    const ok = await ask(
      targetName(preview.body.root) + '에 반영할까요?',
      (count ? count + '개 항목이 미리보기대로 바뀝니다. ' : '바뀌는 값은 없고 공통 revision 기록만 남습니다. ') + '새 프로필 버전이 만들어지고, 이미 승인된 작업은 그대로입니다.',
      '반영', {danger: false}
    );
    if (!ok) return;
    if (!stillValid()) { $('effective-status').textContent = '확인하는 동안 대상이나 입력이 바뀌었습니다. 다시 미리보기해주세요.'; return; }
    state.applying = true;
    for (const id of ['apply-global', 'apply-preview', 'apply-target']) $(id).disabled = true;
    try {
      const result = await report('effective-status', api('/api/settings/apply-global', {...preview.body, preview_digest: preview.result.preview_digest}),
        result => targetName(preview.body.root) + '에 새 프로젝트 프로필 ' + result.profile_version + '을(를) 만들었습니다. 기존 승인 작업은 그대로입니다.');
      edits.delete(preview.body.root);  // only that project's edits are done
      void result;
      invalidatePreview();
      await load();
    } catch (error) {
      // Any refusal makes the shown preview untrustworthy. After a conflict the revisions on
      // screen are old too, so read the target again before the next preview uses them.
      invalidatePreview();
      if (error.status === 409) {
        try {
          if (await loadEffective()) $('effective-status').textContent = '미리보기 뒤에 설정이 바뀌어 최신 값을 다시 불러왔습니다. 다시 미리보기해주세요.';
        } catch (reload) {
          $('effective-status').textContent = errText(reload);
          $('effective-status').classList.add('error');
        }
      }
    } finally {
      state.applying = false;
      $('apply-target').disabled = false;
      syncApplyButtons();
      $('apply-global').disabled = !state.preview;
    }
  });

  // ---- connections -----------------------------------------------------------------------------
  function renderConnections() {
    const box = $('connection-list');
    box.replaceChildren();
    if (!state.shared.connections.length) box.append(make('li', '등록한 공통 연결이 없습니다.', 'hint'));
    for (const row of state.shared.connections) {
      const item = make('li');
      const scopes = (row.definition.scopes || []).join(', ') || '없음';
      const operations = Object.keys(row.definition.operations || {}).join(', ');
      item.append(make('strong', row.connection_id + ' · v' + row.version), make('span', ' ' + (row.enabled ? '사용 가능' : '비활성화됨'), row.enabled ? 'badge pass' : 'badge fail'), make('p', '제공자 ' + row.definition.provider + ' · 자료 범위 ' + scopes + ' · 도구 ' + operations, 'hint'));
      if (row.enabled) {
        const button = make('button', '비활성화', 'secondary'); button.type = 'button';
        button.addEventListener('click', async () => {
          if (!(await ask(row.connection_id + ' 연결을 비활성화할까요?', '모든 프로젝트에서 이 연결을 즉시 사용할 수 없게 됩니다.', '연결 비활성화'))) return;
          report('connection-status', api('/api/settings/connections/disable', {connection_id: row.connection_id, expected_revision: row.state_revision}), () => '').then(() => { toast(row.connection_id + ' 연결을 비활성화했습니다.'); return load(); }).catch(() => {});
        });
        item.append(button);
      }
      // A new version starts from the whole current definition: only the fields on the form
      // change, so transport, endpoint, command and operations are kept (T-24 U10).
      const next = make('button', '새 버전 등록', 'secondary'); next.type = 'button';
      next.addEventListener('click', () => startVersion(row));
      item.append(next);
      box.append(item);
    }
  }

  function startVersion(row) {
    state.registerSession += 1;
    state.registerBase = {connection_id: row.connection_id, version: row.version, definition: row.definition};
    $('connection-id').value = row.connection_id; $('connection-id').readOnly = true;
    $('connection-provider').value = row.definition.provider || ''; $('connection-provider').readOnly = true;
    $('connection-scopes').value = (row.definition.scopes || []).join(', ');
    $('connection-credential').value = row.definition.credential_ref || '';
    $('connection-register-note').hidden = false;
    $('connection-register-note').textContent = row.connection_id + ' v' + row.version + '의 정의를 그대로 두고 자료 범위·인증 이름만 바꾼 v' + (row.version + 1) + '을(를) 등록합니다. 이미 이 연결을 쓰는 프로젝트는 지정한 버전을 계속 씁니다.';
    $('connection-register-summary').textContent = '새 버전 등록: ' + row.connection_id;
    $('connection-submit').textContent = 'v' + (row.version + 1) + ' 등록';
    $('connection-reset').hidden = false;
    $('connection-register').open = true;
    $('connection-scopes').focus();
  }
  function resetRegister() {
    state.registerSession += 1;
    state.registerBase = null;
    $('connection-form').reset();
    $('connection-id').readOnly = false; $('connection-provider').readOnly = false;
    $('connection-register-note').hidden = true;
    $('connection-register-summary').textContent = '+ 공통 연결 등록';
    $('connection-submit').textContent = '등록';
    $('connection-reset').hidden = true;
  }

  // ---- storage location (maintenance) ----------------------------------------------------------
  function renderLocation() {
    const location = state.shared.location;
    const box = $('location-details');
    box.replaceChildren();
    const sources = {environment: 'DEVROSTER_HOME 환경변수', bootstrap: '선택한 관리 폴더', default: '기본 앱 위치'};
    const rows = [
      ['관리 폴더', location.management_root + ' (' + (sources[location.management_source] || location.management_source) + ')'],
      ['레이아웃', location.workspace.layout], ['소스 폴더', location.workspace.source_root],
      ['설정 위치', location.workspace.config_root], ['작업 DB', location.workspace.state_db],
      ['작업 공간(worktree)', location.workspace.worktree_root]
    ];
    for (const [term, value] of rows) box.append(make('dt', term), make('dd', value));
  }

  const SCOPES = {workspace: '이 프로젝트의 설정·DB', management: '관리 폴더 전체(모든 프로젝트)'};
  function renderPlan(plan) {
    state.plan = plan;
    $('move-result').hidden = false;
    const box = $('move-checks');
    box.replaceChildren();
    for (const check of plan.checks) {
      const item = make('li');
      item.append(make('span', check.status === 'pass' ? '확인' : '조치 필요', 'badge ' + check.status), make('span', ' ' + check.message));
      if (check.status !== 'pass' && check.fix) item.append(make('p', check.fix, 'hint'));
      box.append(item);
    }
    $('move-apply').disabled = !plan.ready;
    $('recover-id').value = plan.plan_id;
  }
  function invalidatePlan() {
    state.planGen += 1;
    if (!state.plan) return;
    state.plan = null;
    $('move-apply').disabled = true;
    $('move-status').textContent = '옮길 대상이나 위치가 바뀌었습니다. 다시 사전 점검해주세요.';
  }
  $('move-scope').addEventListener('change', invalidatePlan);
  $('move-destination').addEventListener('input', invalidatePlan);

  const size = bytes => bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(bytes / 1024)) + ' KB';
  const RESULTS = {removed: '정리함'};

  // Finished tasks' worktrees: the preview decides what may go; apply removes only those shown.
  function renderWorktrees(plan) {
    state.worktrees = plan;
    const rows = plan.worktrees;
    $('worktree-result').hidden = rows.length === 0;
    const body = $('worktree-table').tBodies[0];
    body.replaceChildren();
    for (const row of rows) {
      const tr = make('tr');
      const action = row.result ? (RESULTS[row.result] || '남김') : (row.action === 'remove' ? '정리 대상' : '남김');
      const tone = row.result === 'removed' || (!row.result && row.action === 'remove') ? 'pass' : 'warn';
      const badge = make('td');
      badge.append(make('span', action, 'badge ' + tone));
      tr.append(make('td', row.task_id), make('td', row.repository), badge, make('td', row.result && row.result !== 'removed' ? 'Git이 지우지 못했거나 미리보기에 없던 폴더입니다.' : row.reason), make('td', row.bytes ? size(row.bytes) : '—'));
      body.append(tr);
    }
    const pending = plan.applied ? 0 : plan.removable;
    $('worktree-summary').textContent = rows.length === 0 ? '정리할 작업 폴더가 없습니다.' : (plan.applied ? '정리를 마쳤습니다.' : '정리 대상 ' + plan.removable + '개 · ' + size(plan.bytes) + ' 확보 예정, 남김 ' + (rows.length - plan.removable) + '개');
    $('worktree-apply').disabled = pending === 0;
  }

  // ---- load --------------------------------------------------------------------------------
  async function load() {
    state.shared = await api('/api/settings/global');
    state.token = state.shared.token;
    const workspace = state.shared.location.workspace.source_root;
    if (workspace !== state.workspaceRoot) {  // storage and cleanup previews belong to the open workspace
      if (state.worktrees) renderWorktrees({worktrees: [], removable: 0, bytes: 0, applied: false});
      $('worktree-summary').textContent = '아직 확인하지 않았습니다.';
      invalidatePlan();
    }
    state.workspaceRoot = workspace;
    state.projects = (await api('/api/settings/projects')).projects;
    const previous = state.targetRoot;
    if (!previous || !state.projects.some(row => row.root === previous && selectable(row))) {
      if (previous && previous !== workspace) $('effective-status').textContent = '반영 대상이던 프로젝트를 더 이상 쓸 수 없어 현재 작업 공간으로 돌아왔습니다.';
      state.targetRoot = workspace;
    }
    renderGlobal(); renderProjects(); renderConnections(); renderLocation();
    await loadEffective();
    notice('공통 설정을 불러왔습니다.');
  }

  $('global-form').addEventListener('submit', event => {
    event.preventDefault();
    report('global-status', api('/api/settings/global', {values: globalValues(), expected_revision: state.shared.settings.revision}), result => '저장했습니다. 공통 revision ' + result.revision + '. 프로젝트에는 ‘반영’할 때만 적용됩니다.').then(load).catch(() => {});
  });
  $('connection-form').addEventListener('submit', event => {
    event.preventDefault();
    const base = state.registerBase;
    const session = state.registerSession;
    const mine = () => state.registerSession === session;
    const edited = {scopes: list($('connection-scopes').value), credential_ref: $('connection-credential').value.trim()};
    const config = base ? Object.assign({}, base.definition, edited) : {provider: $('connection-provider').value.trim(), scopes: edited.scopes};
    if (!base && edited.credential_ref) config.credential_ref = edited.credential_ref;
    const id = base ? base.connection_id : $('connection-id').value.trim();
    api('/api/settings/connections', {connection_id: id, config, expected_version: base ? base.version : 0})
      .then(row => { $('connection-status').textContent = ''; $('connection-status').classList.remove('error'); toast(row.connection_id + ' v' + row.version + '을(를) 등록했습니다.'); if (mine()) resetRegister(); return load(); })
      .catch(error => {
        $('connection-status').classList.add('error');
        if (error.status === 409 && base) {
          // The definition this form started from is no longer the latest: never resend it with
          // just a higher number (that would undo the newer version). Start again from the list.
          if (mine()) resetRegister();
          $('connection-status').textContent = '다른 곳에서 ' + base.connection_id + '의 새 버전이 등록되었습니다. 목록에서 ‘새 버전 등록’을 다시 눌러 최신 정의에서 시작해주세요.';
          load().catch(() => {});
        } else {
          $('connection-status').textContent = errText(error);
          if (error.status === 409) load().catch(() => {});
        }
      });
  });
  $('connection-reset').addEventListener('click', resetRegister);
  $('move-form').addEventListener('submit', event => {
    event.preventDefault();
    invalidatePlan();
    const gen = state.planGen;
    $('move-apply').disabled = true;
    const statusLine = $('move-status');
    statusLine.textContent = '처리 중…';
    statusLine.classList.remove('error');
    // Only the latest check may write the status or the plan; an older answer (success or
    // failure) arriving later is dropped.
    api('/api/settings/storage/plan', {source: state.workspaceRoot, destination: $('move-destination').value.trim(), scope: $('move-scope').value})
      .then(plan => {
        if (gen !== state.planGen) return;
        statusLine.textContent = plan.ready ? '점검을 통과했습니다. 내용을 확인한 뒤 실행해주세요.' : '조치가 필요한 항목이 있습니다.';
        renderPlan(plan);
      })
      .catch(error => {
        if (gen !== state.planGen) return;
        statusLine.textContent = errText(error);
        statusLine.classList.add('error');
      });
  });
  $('move-apply').addEventListener('click', async () => {
    const plan = state.plan;
    if (!plan || !plan.ready) return;
    const ok = await ask(
      (SCOPES[plan.scope] || plan.scope) + '을(를) 옮길까요?',
      '원본 ' + plan.source + ' → 새 위치 ' + plan.destination + '. 복사·검증한 뒤 위치를 전환합니다. 원본은 남지만, 전환 뒤 새 위치에 쓰기·설정·인증 변경이 생기면 되돌릴 수 없습니다. 전환 뒤에는 웹·CLI·앱을 다시 열어야 합니다.',
      '이전 실행', {danger: true}
    );
    if (!ok || state.plan !== plan) return;
    $('move-apply').disabled = true;
    try {
      await report('move-status', api('/api/settings/storage/apply', {plan_id: plan.plan_id, expected_registry_revision: plan.registry_revision}), result => '이전 ' + result.state + '. 원본은 남아 있습니다. 웹·CLI·앱을 다시 열어주세요.');
      state.plan = null;
      await load();
    } catch (error) { /* shown in move-status */ } finally {
      $('move-apply').disabled = !(state.plan && state.plan.ready);
    }
  });
  $('recover-run').addEventListener('click', async () => {
    const migration = $('recover-id').value.trim(), action = $('recover-action').value;
    const rollback = action === 'rollback';
    const ok = await ask(
      rollback ? '이전을 되돌릴까요?' : '중단된 이전을 이어서 완료할까요?',
      '이전 ID ' + migration + '. ' + (rollback ? '원래 위치로 되돌립니다. 전환 뒤 새 위치에 쓰기·설정·인증 변경이 있었다면 거부됩니다.' : '남은 복사·검증·전환을 마칩니다.'),
      rollback ? '되돌리기' : '이어서 완료', {danger: rollback}
    );
    if (!ok) return;
    const button = $('recover-run');
    button.disabled = true;
    try {
      await report('move-status', api('/api/settings/storage/recover', {migration_id: migration, action}), result => '복구 결과: ' + result.state);
      await load();
    } catch (error) { /* shown in move-status */ } finally { button.disabled = false; }
  });
  $('worktree-preview').addEventListener('click', () => {
    report('worktree-status', api('/api/settings/worktrees', {root: state.workspaceRoot}), plan => plan.worktrees.length ? '확인했습니다. 정리 대상만 지우고 나머지는 남깁니다.' : '끝난 작업의 작업 폴더가 없습니다.').then(renderWorktrees).catch(() => {});
  });
  $('worktree-apply').addEventListener('click', async () => {
    const plan = state.worktrees;
    if (!plan || !plan.removable) return;
    const chosen = plan.worktrees.filter(row => row.action === 'remove').map(row => row.worktree);
    const ok = await ask('작업 폴더 ' + chosen.length + '개를 정리할까요?', '병합된 작업의 폴더와 작업 브랜치를 지웁니다(' + size(plan.bytes) + '). 원본 저장소와 기준 브랜치는 그대로이고, 되돌릴 수 없습니다.', '정리', {danger: true});
    if (!ok) return;
    $('worktree-apply').disabled = true;
    report('worktree-status', api('/api/settings/worktrees', {root: state.workspaceRoot, apply: true, worktrees: chosen}), result => result.worktrees.filter(row => row.result === 'removed').length + '개를 정리했습니다.').then(renderWorktrees).catch(() => { $('worktree-apply').disabled = false; });
  });
  load().catch(error => notice(errText(error), true));
  loadPrices();
})();
