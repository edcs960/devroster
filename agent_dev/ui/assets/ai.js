(() => {
  'use strict';
  // Readable failure text: network/parse errors become a Korean hint, server messages pass through.
  const errText = error => globalThis.DevRosterUI ? globalThis.DevRosterUI.errorMessage(error) : (error?.message || String(error));
  // Shared confirmation dialog (ui-feedback.js); falls back to the browser dialog if it is missing.
  const ask = (title, body, confirm, opts = {}) => globalThis.DevRosterUI ? globalThis.DevRosterUI.confirmAction(title, body, confirm, opts) : Promise.resolve(window.confirm(title + '\n' + body));
  // Shared AI tools screen. Rules live in the services; this page only edits and calls the API.
  const $ = id => document.getElementById(id);
  const state = {token: '', data: null, dirty: false};
  const make = (tag, text, cls) => { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (cls) el.className = cls; return el; };
  const hold = (el, prefer) => globalThis.DevRosterUI?.holdFocus ? globalThis.DevRosterUI.holdFocus(el, prefer) : () => {};
  const notice = (text, error = false) => { $('notice').textContent = text; $('notice').classList.toggle('error', error); };
  // Success is a toast (T-24 K27); the status lines keep progress and failures.
  const done = (text, line = 'notice') => { $(line).textContent = ''; $(line).classList.remove('error'); if (globalThis.DevRosterUI) globalThis.DevRosterUI.toast(text); else $(line).textContent = text; };
  const EFFORTS = provider => provider === 'gemini_cli' ? [] : provider === 'gemini_api' || provider === 'xai_api' ? ['low', 'medium', 'high'] : provider === 'exaone_api' ? ['low', 'high', 'max'] : provider === 'anthropic_api' ? ['low', 'medium', 'high', 'max'] : ['low', 'medium', 'high', 'xhigh', 'max'];
  const loginLabel = row => !row ? '로그인 상태 미확인' : row.authenticated ? '로그인됨' : '로그인 필요';
  // Gemini CLI has no login command DevRoster can run: the server judges its login kind from the
  // app's Gemini home and the saved key (T-76); the other CLIs use the stored login checks.
  const gemini = () => state.data.gemini_login || {kind: 'none', ready: false, label: '로그인 상태 미확인', message: '', notes: [], home: ''};
  const statusText = provider => provider === 'gemini_cli' ? gemini().label : loginLabel(state.data.auth[provider]);
  const CLIS = ['codex_cli', 'claude_cli', 'gemini_cli'];
  const needsLogin = provider => provider === 'gemini_cli' ? !gemini().ready || gemini().kind === 'google_personal' : !state.data.auth[provider]?.authenticated;
  const focusKey = () => { const input = $('key-GEMINI_API_KEY'); if (input) { input.scrollIntoView({block: 'center'}); input.focus(); } };
  const PRIVATE_LOGIN = 'DevRoster 전용 로그인입니다. 개인 터미널의 로그인과 별개라 터미널에서 로그인했어도 여기서 한 번 더 로그인해야 합니다.';

  async function api(path, payload) {
    const options = payload === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Setup-Token': state.token}, body: JSON.stringify(payload)};
    const response = await fetch('/api/settings/ai' + path, options);
    const data = await response.json().catch(() => ({error: '응답을 읽지 못했습니다.'}));
    if (!response.ok) throw new Error(response.status === 409 ? '다른 화면에서 AI 도구 설정이 바뀌었습니다. 새로고침한 뒤 다시 저장해주세요.' : (data.error || '요청을 처리하지 못했습니다.'));
    return data;
  }

  function field(parent, label, value, name, options) {
    const id = 'f-' + Math.random().toString(36).slice(2), wrap = make('div'), lab = make('label', label);
    lab.htmlFor = id;
    let input;
    if (options) { input = make('select'); for (const [v, text] of options) { const o = make('option', text); o.value = v; input.append(o); } }
    else { input = make('input'); input.type = typeof value === 'number' ? 'number' : 'text'; }
    input.id = id; input.value = value ?? ''; input.dataset.field = name;
    input.addEventListener('input', () => { state.dirty = true; });
    wrap.append(lab, input); parent.append(wrap);
    return input;
  }

  function loginBox(provider) {
    const box = make('div', undefined, 'cli-login'), status = make('p', loginLabel(state.data.auth[provider]), 'hint'), start = make('button', 'DevRoster 전용 로그인', needsLogin(provider) ? 'primary' : 'secondary'), cancel = make('button', '로그인 취소', 'secondary'), out = make('pre');
    status.setAttribute('role', 'status'); status.dataset.loginStatus = provider; start.type = cancel.type = 'button'; cancel.hidden = out.hidden = true; start.dataset.loginStart = provider;
    let job = '';
    const show = data => {
      out.hidden = !data.output; out.textContent = data.output || ''; cancel.hidden = data.done; start.disabled = !data.done; if (data.done && document.activeElement === document.body) start.focus({preventScroll: true});
      if (data.done) { state.data.auth[provider] = {...state.data.auth[provider], authenticated: !!data.logged_in}; renderLogins(); if (!data.logged_in) notice('로그인이 완료되지 않았습니다. 출력 내용을 확인해주세요.', true); }
    };
    const poll = async () => { try { const data = await api('/login-status', {job_id: job}); show(data); if (!data.done) setTimeout(poll, 2000); } catch (e) { notice(errText(e), true); start.disabled = false; } };
    start.addEventListener('click', async () => {
      if (state.dirty) { notice('실행파일을 바꿨다면 먼저 저장한 뒤 로그인해주세요.', true); return; }
      try { start.disabled = true; status.textContent = '로그인 진행 중: 안내에 따라 브라우저에서 로그인하세요.'; const data = await api('/login', {provider}); job = data.job_id; show(data); if (!data.done) setTimeout(poll, 1000); }
      catch (e) { notice(errText(e), true); start.disabled = false; }
    });
    cancel.addEventListener('click', async () => { try { show(await api('/login-cancel', {job_id: job})); } catch (e) { notice(errText(e), true); } });
    box.append(make('p', PRIVATE_LOGIN, 'hint'), status, start, cancel, out);
    return box;
  }

  function geminiBox() {
    const g = gemini(), box = make('div', undefined, 'cli-login'), status = make('p', g.label, 'hint');
    box.dataset.geminiLogin = ''; status.setAttribute('role', 'status'); status.dataset.loginStatus = 'gemini_cli';
    box.append(status);
    if (g.message) box.append(make('p', g.message, 'hint'));
    for (const note of g.notes || []) box.append(make('p', note, 'hint'));
    const key = make('button', 'API 키 저장', needsLogin('gemini_cli') ? 'primary' : 'secondary');
    key.type = 'button'; key.dataset.loginStart = 'gemini_cli'; key.addEventListener('click', focusKey);
    if (g.kind === 'google_personal') {
      // Blocking for this login kind: cause, then the ways out (ui.md banner rule).
      const alert = make('div', undefined, 'alert warning'), body = make('div', undefined, 'alert-body'), actions = make('div', undefined, 'alert-actions');
      body.append(make('strong', '개인 Google 로그인은 Gemini CLI에서 더 이상 쓸 수 없습니다'), make('p', 'Google AI Pro·Ultra 구독과 무료 Code Assist 요청을 2026-06-18부터 처리하지 않습니다. 유료 Gemini API 키, Vertex AI, Code Assist Standard·Enterprise는 계속 쓸 수 있습니다.'));
      const other = make('button', '다른 AI 도구 사용', 'secondary'); other.type = 'button';
      other.addEventListener('click', () => { const next = [...$('tool-cards').children].find(card => card.dataset.provider !== 'gemini_cli'); if (next) { next.open = true; next.querySelector('summary').focus(); } });
      key.textContent = 'API 키로 전환';
      actions.append(key, other); body.append(actions, howTo(g.home)); alert.append(body); box.append(alert);
    } else box.append(key);
    return box;
  }

  // The CLI still remembers "Google login" in its own settings: switching it is the user's choice
  // (billing changes), done once in the app's private Gemini home.
  function howTo(home) {
    const folder = (home || '').replace(/[\\/]\.gemini$/, ''), more = make('details'), steps = make('ol');
    more.append(make('summary', '앱 전용 Gemini 홈에서 API 키 방식으로 바꾸는 법'));
    for (const step of ['아래 명령으로 앱 전용 홈을 지정해 Gemini CLI를 실행합니다.', '/auth 를 입력하고 "Use Gemini API Key"를 고릅니다.', '이 화면의 API 키에 GEMINI_API_KEY를 저장합니다.']) steps.append(make('li', step));
    more.append(steps);
    for (const [label, command] of [['macOS·Linux', `GEMINI_CLI_HOME="${folder}" gemini`], ['Windows PowerShell', `$env:GEMINI_CLI_HOME="${folder}"; gemini`]]) {
      const row = make('div', undefined, 'path-row'), code = make('code', command), copy = make('button', label + ' 명령 복사', 'secondary');
      copy.type = 'button';
      copy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(command); done('명령을 복사했습니다.'); } catch { notice('복사 권한이 없습니다. 표시된 명령을 선택해 직접 복사하세요.', true); } });
      row.append(code, copy); more.append(row);
    }
    return more;
  }

  function renderLogins() {
    for (const el of document.querySelectorAll('[data-login-status]')) el.textContent = (el.tagName === 'SPAN' ? ' · ' : '') + statusText(el.dataset.loginStatus);
    for (const el of document.querySelectorAll('.cli-login:not([data-gemini-login]) [data-login-start]')) el.className = needsLogin(el.dataset.loginStart) ? 'primary' : 'secondary';
    const old = document.querySelector('[data-gemini-login]');
    if (old) {
      // Focus is handed back only when it was inside the redrawn box (a key save elsewhere keeps its own).
      const inside = old.contains(document.activeElement), restore = inside ? hold(document.activeElement) : () => {};
      old.replaceWith(geminiBox()); if (inside) restore(['[data-gemini-login] button']);
    }
    const waiting = state.data ? CLIS.filter(p => state.data.values.tools[p]?.enabled && needsLogin(p)) : [];
    const box = $('login-needed'); box.replaceChildren(); box.hidden = !waiting.length;
    if (!waiting.length) return;
    const body = make('div', undefined, 'alert-body'), list = make('div', undefined, 'alert-actions');
    body.append(make('strong', '로그인이 필요한 CLI'), make('p', 'CLI 로그인은 DevRoster 전용이라 개인 터미널에서 로그인했어도 여기서 따로 해야 합니다.'));
    for (const provider of waiting) {
      const go = make('button', state.data.providers[provider].label, 'secondary'); go.type = 'button'; go.setAttribute('aria-label', state.data.providers[provider].label + ' 로그인으로 이동');
      go.addEventListener('click', () => openLogin(provider)); list.append(go);
    }
    body.append(list); box.append(body);
  }

  function openLogin(provider) {
    const card = $('tool-cards').querySelector(`[data-provider="${provider}"]`); if (!card) return;
    card.open = true; const button = card.querySelector('[data-login-start]');
    if (button) { button.scrollIntoView({block: 'center'}); button.focus(); }
  }

  function toolCard(provider) {
    const info = state.data.providers[provider], row = state.data.values.tools[provider], isApi = info.kind === 'api';
    const card = make('details', undefined, 'card'); card.dataset.provider = provider; card.open = row.enabled;
    const summary = make('summary', info.label);
    if (!isApi) { const badge = make('span', ' · ' + statusText(provider), 'hint'); badge.dataset.loginStatus = provider; summary.append(badge); }
    card.append(summary);
    const use = make('label', undefined, 'check'), check = make('input'); check.type = 'checkbox'; check.checked = row.enabled; check.dataset.field = 'enabled';
    check.addEventListener('change', () => { state.dirty = true; renderOrder(); }); use.append(check, document.createTextNode(' 이 도구 사용'));
    card.append(use, make('p', isApi ? 'API 생성 · 기획·명세·목업과 텍스트 단계' : '개발 CLI · 파일 읽기·수정과 기획 생성', 'hint'));
    const grid = make('div', undefined, 'columns');
    if (isApi) {
      field(grid, 'API 주소', row.base_url, 'base_url');
      field(grid, '인증 키 이름', row.credential_ref, 'credential_ref');
      field(grid, '출력 토큰 상한', row.max_output_tokens, 'max_output_tokens');
      field(grid, '추론 옵션', row.reasoning, 'reasoning', [['native', '모델이 지원하는 추론 옵션 전달'], ['none', '추론 옵션 전달하지 않음']]);
    } else {
      field(grid, '실행파일 (이름 또는 절대 경로)', row.command, 'command');
    }
    field(grid, isApi ? '고정 모델 (자동 선택이 아니면 필수)' : '고정 모델 (비우면 CLI 기본 모델)', row.model, 'model');
    field(grid, '고정 추론 강도', row.effort || '', 'effort', [['', '도구 기본값'], ...EFFORTS(provider).map(v => [v, v])]);
    card.append(grid);
    card.append(routingBox(provider, row.routing));
    if (!isApi && ['codex_cli', 'claude_cli'].includes(provider)) card.append(loginBox(provider));
    else if (provider === 'gemini_cli') card.append(geminiBox());
    else if (!isApi) card.append(make('p', '로그인: ' + info.login, 'hint'));
    return card;
  }

  // T-24 K18: task-based model choice (simple/standard/complex), edited here for every project.
  // Same structure as domain/model_routing.py; switching to fixed keeps the tier models.
  const TIERS = [['simple', '단순 작업'], ['standard', '일반 작업'], ['complex', '복잡 작업']];
  function routingBox(provider, routing) {
    const policy = routing || {mode: 'fixed', max_effort: 'high', profiles: {}};
    const box = make('fieldset', undefined, 'routing-box'); box.dataset.routing = provider;
    box.append(make('legend', '작업별 자동 선택'));
    const grid = make('div', undefined, 'columns');
    const mode = field(grid, '모델 선택 방식', policy.mode || 'fixed', '', [['fixed', '고정 모델 사용'], ['auto', '작업 크기별 자동 선택']]); mode.dataset.route = 'mode'; delete mode.dataset.field;
    const cap = field(grid, '추론 강도 상한', policy.max_effort || 'high', '', [['low', 'low'], ['medium', 'medium'], ['high', 'high']]); cap.dataset.route = 'max_effort'; delete cap.dataset.field;
    box.append(grid);
    const tiers = make('div', undefined, 'columns routing-tiers');
    for (const [tier, label] of TIERS) {
      const row = policy.profiles?.[tier] || {model: '', supported_efforts: []};
      const model = field(tiers, label + ' 모델', row.model || '', ''); model.dataset.tier = tier; model.dataset.part = 'model'; delete model.dataset.field;
      const levels = field(tiers, label + ' 지원 추론 강도 (쉼표로 구분, 비우면 도구 기본)', (row.supported_efforts || []).join(', '), ''); levels.dataset.tier = tier; levels.dataset.part = 'supported_efforts'; delete levels.dataset.field;
    }
    box.append(tiers, make('p', '자동 선택이면 세 작업의 모델을 모두 적어야 합니다. 고정으로 바꿔도 적어 둔 모델은 남습니다. 다음에 승인하는 작업부터 적용됩니다.', 'hint'));
    const sync = () => { tiers.hidden = mode.value !== 'auto'; cap.disabled = mode.value !== 'auto'; };
    mode.addEventListener('change', () => { state.dirty = true; sync(); }); sync();
    return box;
  }
  function routingOf(card, errors) {
    const box = card.querySelector('[data-routing]'); if (!box) return undefined;
    const value = name => box.querySelector(`[data-route=${name}]`).value;
    const policy = {mode: value('mode'), max_effort: value('max_effort'), profiles: {}};
    for (const [tier, label] of TIERS) {
      const model = box.querySelector(`[data-tier=${tier}][data-part=model]`), levels = box.querySelector(`[data-tier=${tier}][data-part=supported_efforts]`);
      const efforts = levels.value.split(',').map(v => v.trim()).filter(Boolean);
      // What this tool accepts (the server checks the same; this shows it under the field first).
      // Checked against the reasoning option on screen, and only when automatic choice runs them
      // (fixed mode keeps the tier lists as they are, which the server accepts).
      const provider = card.dataset.provider, reasoning = card.querySelector('[data-field=reasoning]')?.value ?? (state.data.values.tools[provider] || {}).reasoning;
      const allowed = reasoning === 'none' ? [] : EFFORTS(provider);
      if (policy.mode !== 'auto') { /* kept as typed */ }
      else if (!allowed.length && efforts.length) errors.push([levels, `${label}: 이 도구는 추론 강도를 지정하지 않습니다. 비워 두세요.`]);
      else if (efforts.some(e => !allowed.includes(e))) errors.push([levels, `${label}: 이 도구의 추론 강도는 ${allowed.join('·')} 중에서 적어주세요.`]);
      else if (new Set(efforts).size !== efforts.length) errors.push([levels, `${label}: 같은 추론 강도를 두 번 적었습니다.`]);
      if (policy.mode === 'auto' && !model.value.trim()) errors.push([model, `${label} 모델을 적어주세요(자동 선택에는 세 작업 모두 필요).`]);
      policy.profiles[tier] = {model: model.value.trim(), supported_efforts: efforts};
    }
    return policy;
  }
  function fieldError(input, message) {
    input.setAttribute('aria-invalid', 'true');
    let box = document.getElementById(input.id + '-error');
    if (!box) { box = make('p', undefined, 'field-error'); box.id = input.id + '-error'; box.setAttribute('role', 'alert'); input.after(box); input.setAttribute('aria-describedby', box.id); }
    box.textContent = message;
    input.addEventListener('input', () => { input.removeAttribute('aria-invalid'); box.remove(); }, {once: true});
  }
  function collectTools() {
    const tools = {};
    for (const card of $('tool-cards').children) {
      const provider = card.dataset.provider, base = state.data.values.tools[provider], row = {...base};
      for (const input of card.querySelectorAll('[data-field]')) {
        const name = input.dataset.field;
        row[name] = input.type === 'checkbox' ? input.checked : name === 'max_output_tokens' ? Number(input.value) : input.value.trim();
      }
      const routing = routingOf(card, collectTools.errors);
      if (routing) row.routing = routing;
      tools[provider] = row;
    }
    return tools;
  }

  function renderOrder() {
    const enabled = new Set([...$('tool-cards').querySelectorAll('[data-field=enabled]')].filter(c => c.checked).map(c => c.closest('[data-provider]').dataset.provider));
    $('order-list').replaceChildren();
    state.order.forEach((provider, index) => {
      const li = make('li'); li.dataset.provider = provider;
      const name = make('span', `${index + 1}. ${state.data.providers[provider].label}` + (enabled.has(provider) ? '' : ' (꺼짐)'), 'role-name');
      const actions = make('span', undefined, 'role-actions');
      for (const [label, delta] of [['위로', -1], ['아래로', 1]]) {
        const b = make('button', label, 'secondary'); b.type = 'button'; b.disabled = index + delta < 0 || index + delta >= state.order.length;
        b.setAttribute('aria-label', `${state.data.providers[provider].label} ${label}`);
        b.addEventListener('click', () => { const next = [...state.order]; [next[index], next[index + delta]] = [next[index + delta], next[index]]; state.order = next; state.dirty = true; renderOrder(); $('order-list').querySelector(`[data-provider="${provider}"] button`)?.focus(); });
        actions.append(b);
      }
      li.append(name, actions); $('order-list').append(li);
    });
  }

  function renderKeys() {
    $('key-rows').replaceChildren();
    const sources = state.data.key_sources || {};
    for (const [name, set] of Object.entries(state.data.keys)) {
      const source = sources[name], kept = set || !!source;
      const where = source ? `환경변수 ${source.env}에서 읽음 · ${source.present ? '설정됨' : '지금 설정되지 않음'}` : (set ? '저장됨' : '없음');
      const row = make('div', undefined, 'path-row'), label = make('label', `${name} · ${where}`), input = make('input'), save = make('button', kept ? '교체' : '저장', 'secondary'), remove = make('button', '삭제', 'secondary');
      const id = 'key-' + name; label.htmlFor = id; input.id = id; input.type = 'password'; input.autocomplete = 'off'; input.placeholder = kept ? '새 값 또는 env:환경변수이름으로 교체' : '키 값 또는 env:환경변수이름';
      save.type = remove.type = 'button'; remove.disabled = !kept;
      save.addEventListener('click', async () => { if (!input.value) { $('key-status').textContent = '키 값을 입력해주세요.'; return; } const restore = hold(save); try { const reference = input.value.startsWith('env:'); state.data = Object.assign(state.data, await api('/key', {name, value: input.value})); input.value = ''; renderKeys(); renderLogins(); restore(['#key-' + name]); done(name + (reference ? ' 키를 환경변수 이름으로 저장했습니다. 값은 저장하지 않습니다.' : ' 키를 저장했습니다.'), 'key-status'); } catch (e) { $('key-status').textContent = errText(e); } });
      remove.addEventListener('click', async () => { if (!(await ask(name + ' 키를 삭제할까요?', '이 키를 쓰는 모든 프로젝트의 API 실행이 다음 실행부터 인증에 실패합니다. 되돌릴 수 없습니다.', '키 삭제'))) return; const restore = hold(remove); try { state.data = Object.assign(state.data, await api('/key', {name, delete: true})); renderKeys(); renderLogins(); restore(['#key-' + name]); done(name + ' 키를 삭제했습니다.', 'key-status'); } catch (e) { $('key-status').textContent = errText(e); } });
      const wrap = make('div'); wrap.append(label, row); row.append(input, save, remove);
      if (source && source.hint) wrap.append(make('p', source.hint, 'hint'));
      $('key-rows').append(wrap);
    }
  }

  function render(data) {
    state.data = data; state.dirty = false; state.order = [...data.values.order];
    $('tool-cards').replaceChildren(...data.values.order.map(toolCard));
    renderOrder(); renderKeys(); renderLogins();
    $('revision').textContent = data.revision ? `AI 도구 설정 r${data.revision}` : '아직 저장하지 않음';
    $('project-list').replaceChildren(...(data.projects.length ? data.projects.map(p => make('li', `${p.name} · ${p.root}`)) : [make('li', '아직 공통 AI 도구를 쓰는 프로젝트가 없습니다. 프로젝트 설정의 AI 도구 단계에서 전환할 수 있습니다.', 'hint')]));
  }

  async function load() {
    try { const data = await api(''); state.token = data.token; render(data); const wanted = new URLSearchParams(location.search).get('login'); if (CLIS.includes(wanted)) openLogin(wanted); notice(data.revision ? '도구를 켜고 모델·강도를 확인한 뒤 저장해주세요.' : '공통 AI 도구가 아직 없습니다. 사용할 도구를 켜고 저장하거나, 프로젝트 설정에서 기존 설정을 가져오세요.'); }
    catch (e) { notice(errText(e), true); }
  }

  $('ai-form').addEventListener('submit', async event => {
    event.preventDefault();
    try {
      collectTools.errors = [];
      const tools = collectTools();
      if (collectTools.errors.length) {
        for (const [input, message] of collectTools.errors) { const card = input.closest('details'); if (card) card.open = true; fieldError(input, message); }
        collectTools.errors[0][0].focus(); notice('입력 확인: ' + collectTools.errors[0][1], true); return;
      }
      $('save').disabled = true;
      // Inputs stay locked while saving so a reply cannot overwrite what is typed meanwhile.
      for (const el of $('ai-form').querySelectorAll('input,select,button')) el.disabled = true;
      const data = await api('', {values: {tools, order: state.order}, expected_revision: state.data.revision});
      render(data);
      done(`저장했습니다 (r${data.revision}). 다음에 승인하는 작업부터 적용됩니다` + (data.projects.length ? ` · 사용 중인 프로젝트 ${data.projects.length}개.` : '.'));
    } catch (e) { notice(errText(e), true); } finally { $('save').disabled = false; if (document.activeElement === document.body) $('save').focus({preventScroll: true}); for (const el of $('ai-form').querySelectorAll('input,select,button')) if (!el.closest('[data-routing]') || el.dataset.route !== 'max_effort' || el.closest('[data-routing]').querySelector('[data-route=mode]').value === 'auto') el.disabled = false; renderOrder(); }
  });
  $('auth-check').addEventListener('click', async () => {
    const restoreAuth = hold($('auth-check')); try { $('auth-check').disabled = true; const data = await api('/auth-check', {}); state.data.auth = data.auth; if (data.gemini_login) state.data.gemini_login = data.gemini_login; renderLogins(); done('로그인 상태를 확인했습니다.'); }
    catch (e) { notice(errText(e), true); } finally { $('auth-check').disabled = false; restoreAuth(); }
  });
  window.addEventListener('beforeunload', event => { if (state.dirty) { event.preventDefault(); event.returnValue = ''; } });
  load();
})();
