'use strict';
// T-172: the work room's ready run panel. Pick an approved plan, see what would run and what it may
// cost, confirm once, then watch the run go task by task and stop it. Every value is set with
// textContent: titles and messages come from the workspace.
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
  const POLL = 3000;
  const SETTINGS = '/setup#development';
  // Refusals a person fixes in the project settings (plan 3.12 ③).
  const FIX_IN_SETTINGS = new Set(['DAILY_CAP_NONE', 'DAILY_CAP_UNREADABLE', 'PRICE_UNKNOWN', 'BILLING_UNKNOWN', 'DRIFT_POLICY_MISMATCH']);
  const TONES = { pr_ready: 'success', blocked: 'danger', failed: 'danger', step_approval: 'warning', capacity: 'warning', running: 'running',
    stopping: 'warning', finished: 'success', stopped: 'warning', interrupted: 'danger' };
  const MEMORY = { ok: '여유 있음', low: '부족', unknown: '확인하지 못함' };
  const LIVE = new Set(['running', 'stopping']);

  const money = (amount, currency) => amount === null || amount === undefined ? '-' : `${currency === 'KRW' ? '₩' : '$'}${Number(amount).toLocaleString('ko-KR', { maximumFractionDigits: currency === 'KRW' ? 0 : 2 })}`;
  const badge = (text, state) => el('span', text, 'badge ' + (TONES[state] || ''));
  const duration = seconds => !seconds ? '' : seconds % 3600 === 0 ? `${seconds / 3600}시간` : seconds >= 60 ? `${Math.round(seconds / 60)}분` : `${seconds}초`;
  const FAILED = new Set(['failed', 'interrupted', 'cancelled']);
  const newId = () => (globalThis.crypto?.randomUUID?.() || String(Date.now()) + Math.random().toString(16).slice(2)).replace(/[^A-Za-z0-9]/g, '').slice(0, 32);

  function mount(section, { api, onTask, onExplain }) {
    const $ = id => section.querySelector('#' + id);
    const UI = globalThis.DevRosterUI;
    // pending: the console job of a start this panel sent, until its run shows or the job failed.
    let plan = '', shown = null, request = null, pending = null, timer = 0, gen = 0, opener = null, lastRun = '';

    function close() { section.hidden = true; clearTimeout(timer); gen++; if (opener?.isConnected) opener.focus(); }
    async function open(from) {
      opener = from || null; section.hidden = false; $('ready-run-heading').focus();
      const select = $('ready-run-plan'), mine = ++gen;
      select.replaceChildren(el('option', '불러오는 중…'));
      try {
        const { plans } = await api('ready-run-plans');
        if (mine !== gen) return;
        select.replaceChildren();
        for (const item of plans) {
          const option = el('option', `${item.plan_id} · 대상 ${item.targets}개` + (item.state_label ? ` · ${item.state_label}` : ''));
          option.value = item.plan_id; select.append(option);
        }
        $('ready-run-empty').hidden = plans.length > 0;
        $('ready-run-check').disabled = !plans.length;
        select.disabled = !plans.length;
        const live = plans.find(item => item.state);
        if (live) select.value = live.plan_id;
        if (plans.length) choose(select.value);
      } catch (e) { select.replaceChildren(); $('ready-run-empty').hidden = false; showError(e); }
    }

    function showError(e) { UI.toast(UI.errorMessage(e), { type: 'error', title: '차례 실행' }); }

    function choose(value) {
      plan = value; shown = null; request = null; pending = null; lastRun = '';
      $('ready-run-preview').hidden = true; $('ready-run-preview').replaceChildren();
      $('ready-run-progress').hidden = true; $('ready-run-progress').replaceChildren();  // never another plan's buttons
      poll(++gen);
    }

    async function check() {
      const mine = gen;
      try {
        const value = await UI.busy($('ready-run-check'), () => api('ready-run-preview', { plan_id: plan }));
        if (mine !== gen || !value) return;
        if (shown?.digest !== value.digest) request = null;
        shown = value; renderPreview(value);
      } catch (e) { showError(e); }
    }

    function line(list, label, value) { list.append(el('dt', label), el('dd', value)); }

    function renderPreview(value) {
      const box = $('ready-run-preview');
      box.replaceChildren(); box.hidden = false;
      if (value.refusal) box.append(refusal(value.refusal));
      if (value.unsettled_drift?.length) box.append(unsettled(value.unsettled_drift));
      const facts = el('dl', undefined, 'ready-run-facts');
      const daily = value.daily || {};
      line(facts, '대상', `${value.targets.length}개` + (value.passed_count ? ` (이미 끝난 작업 ${value.passed_count}개 제외)` : ''));
      line(facts, '하루 상한', daily.state === 'set' ? `${money(daily.cap, daily.currency)} 중 오늘 ${money(daily.spent, daily.currency)} 사용` : '없음');
      line(facts, '이번 실행 한도', value.run_limit ? `남은 ${money(value.run_limit.amount, value.run_limit.currency)}까지 (자정을 넘어도)` : '종량제 대상 없음');
      const drift = value.drift || [];
      if (drift.length) {
        const metered = drift.filter(item => item.candidates?.some(c => c.billing === 'metered')).length;
        line(facts, '드리프트 검사', `${drift.length}개 작업` + (metered ? `, 그중 종량제 ${metered}개` : ''));
      }
      const memory = value.memory || {};
      line(facts, '메모리', (MEMORY[memory.state] || memory.state || '-') + (memory.free_percent !== undefined ? ` (여유 ${memory.free_percent}%)` : ''));
      box.append(facts);
      if (value.targets.length) box.append(targetTable(value.targets));
      if (value.excluded?.length) {
        const more = el('details', undefined, 'ready-run-excluded'), list = el('ul');
        more.append(el('summary', `제외된 작업 ${value.excluded.length}개`));
        for (const item of value.excluded) list.append(el('li', `${item.task_id} — ${item.label || item.code}` + (item.pending?.length ? ` (${item.pending.join(', ')})` : '')));
        more.append(list); box.append(more);
      }
      if (value.notices?.length) {
        const notes = el('ul', undefined, 'ready-run-notices');
        for (const text of value.notices) notes.append(el('li', text));
        box.append(notes);
      }
      const start = el('button', '차례 실행 시작', 'primary');
      start.type = 'button'; start.id = 'ready-run-start';
      start.disabled = !!value.refusal || !value.targets.length || LIVE.has(value.running?.state);
      start.addEventListener('click', () => confirmStart(start));
      const actions = el('div', undefined, 'ready-run-actions');
      actions.append(start); box.append(actions);
    }

    function refusal(found) {
      const alert = el('div', undefined, 'alert warning'), body = el('div', undefined, 'alert-body');
      alert.setAttribute('role', 'alert');
      body.append(el('strong', '차례 실행을 시작할 수 없습니다'), el('p', found.message));
      if (FIX_IN_SETTINGS.has(found.code)) {
        const actions = el('div', undefined, 'alert-actions'), link = el('a', '프로젝트 설정 열기', 'link');
        link.href = SETTINGS; actions.append(link); body.append(actions);
      }
      alert.append(body);
      return alert;
    }

    // D52: a drift check whose usage was never recorded stops every ready run until the person
    // says they checked its cost (the CLI's run-ready-drift-checked).
    function unsettled(items) {
      const box = el('div', undefined, 'ready-run-unsettled');
      box.append(el('h3', '비용 기록이 빠진 드리프트 검사'),
        el('p', 'AI 도구의 사용량 화면에서 이 검사의 비용을 확인한 뒤 "비용 확인함"을 누르세요. 기록하면 이 검사는 차례 실행을 막지 않습니다.', 'hint'));
      const list = el('ul');
      for (const item of items) {
        const row = el('li'), button = el('button', '비용 확인함', 'secondary sm');
        button.type = 'button';
        button.setAttribute('aria-label', `${item.task_id}의 드리프트 검사 ${item.check_id} 비용 확인함`);
        button.addEventListener('click', () => acknowledge(item, button));
        row.append(el('span', `${item.task_id} · ${item.check_id}`), button);
        list.append(row);
      }
      box.append(list);
      return box;
    }

    async function acknowledge(item, button) {
      const ok = await UI.dialog({
        title: '드리프트 검사 비용을 확인했다고 기록할까요?',
        body: `${item.task_id}의 검사 ${item.check_id}는 사용량이 기록되지 않아 하루 상한에 들어가지 않았습니다. 기록해도 하루 상한 합계는 바뀌지 않습니다.`,
        confirm: '확인했다고 기록', tone: 'warning',
      });
      if (!ok) return;
      try {
        await UI.busy(button, () => api('ready-run-drift-checked', { check_id: item.check_id }));
        UI.toast('드리프트 검사 비용을 확인했다고 기록했습니다.');
        await check();
      } catch (e) { showError(e); }
    }

    function targetTable(targets) {
      const wrap = el('div', undefined, 'table-wrap'), table = el('table'), head = el('tr');
      wrap.tabIndex = 0; wrap.setAttribute('role', 'region'); wrap.setAttribute('aria-label', '실행할 작업');
      for (const name of ['작업', '제목', '종량제', '예산', '실행 한도', '단계 승인']) head.append(el('th', name));
      const body = el('tbody');
      for (const item of targets) {
        const row = el('tr'), budget = item.budget;
        row.append(el('td', item.task_id), el('td', item.title), el('td', item.metered ? '예' : '아니오'),
          el('td', budget ? money(budget.amount, budget.currency) + (budget.pause ? '' : ' · 넘으면 차례 실행 멈춤') : '-'),
          el('td', limitText(item.limits, item.longest_call_seconds)), el('td', item.approval_nodes ? `${item.approval_nodes}개` : '-'));
        body.append(row);
      }
      const thead = el('thead'); thead.append(head);
      table.append(thead, body); wrap.append(table);
      return wrap;
    }

    // longest: the server's figure for the longest one call ('지금 멈춤' and the 12-hour limit wait for it).
    function limitText(limits, longest) {
      const parts = [];
      if (limits?.max_attempts) parts.push(`시도 ${limits.max_attempts}회`);
      if (limits?.max_reentries !== undefined && limits?.max_reentries !== null) parts.push(`재진입 ${limits.max_reentries}회`);
      if (limits?.max_runner_seconds) parts.push(`AI 시간 ${duration(limits.max_runner_seconds)}`);
      if (longest) parts.push(`한 번 호출 최대 ${duration(longest)}`);
      return parts.join(' · ') || '-';
    }

    async function confirmStart(button) {
      const value = shown;
      if (!value) return;
      const daily = value.daily || {}, content = el('ul', undefined, 'ready-run-confirm');
      for (const text of [
        `대상 ${value.targets.length}개를 계획 순서대로 실행하고 검증까지 합니다.`,
        daily.state === 'set' ? `하루 상한 ${money(daily.cap, daily.currency)}` : '하루 상한 없음',
        value.run_limit ? `이번 실행은 남은 ${money(value.run_limit.amount, value.run_limit.currency)}까지 씁니다(자정을 넘어도).` : '종량제 AI를 쓰는 대상이 없습니다.',
        '게시·완료는 하지 않습니다.',
        '계획 승인과 별도 확인입니다.',
        ...(() => { const most = Math.max(0, ...value.targets.map(item => Number(item.longest_call_seconds) || 0)); return most ? [`'지금 멈춤'을 눌러도 진행 중인 호출 하나는 끝까지 가며, 한 번 호출은 최대 ${duration(most)}까지 걸릴 수 있습니다.`] : []; })(),
        ...(value.notices || []),
      ]) content.append(el('li', text));
      const ok = await UI.dialog({ title: `준비된 작업 ${value.targets.length}개를 차례로 실행할까요?`, content, confirm: '차례 실행 시작', wide: true });
      if (!ok || shown !== value) return;
      request ||= newId();
      try {
        const job = await UI.busy(button, () => api('ready-run-start', { plan_id: value.plan_id, digest: value.digest, limit: value.run_limit ? value.run_limit.amount : '-', request_id: request }));
        if (!job) return;
        pending = job.id;
        UI.toast('차례 실행을 요청했습니다. 시작되면 이 패널에 진행이 보입니다.', { type: 'info' });
        $('ready-run-preview').hidden = true;
        poll(++gen);
      } catch (e) { showError(e); }
    }

    async function poll(mine) {
      clearTimeout(timer);
      if (mine !== gen || section.hidden || !plan) return;
      try {
        const value = await api('ready-run?plan=' + encodeURIComponent(plan));
        if (mine !== gen) return;
        if (pending && value.run?.run_id === pending) pending = null;
        if (pending) await follow(mine);
        if (mine !== gen) return;
        renderRun(value.plan_id, value.run);
      } catch (e) {
        // Keep what is shown (the stop buttons too) and say the reading failed; the next answer redraws.
        if (mine === gen) {
          const box = $('ready-run-progress');
          let note = box.querySelector('.ready-run-poll-error');
          if (!note) { note = el('p', undefined, 'hint ready-run-poll-error'); note.setAttribute('role', 'status'); box.prepend(note); }
          note.textContent = '진행을 다시 읽지 못했습니다: ' + UI.errorMessage(e);
          box.hidden = false; lastRun = '';
        }
      }
      if (mine === gen && !section.hidden) timer = setTimeout(() => poll(mine), POLL);
    }

    // The console job of the start: a refusal after it was queued (a changed digest, another run)
    // shows here with what to do, and the next start is a new request.
    async function follow(mine) {
      const job = (await api('history?limit=20')).jobs?.find(item => item.id === pending);
      if (mine !== gen || !job || !FAILED.has(job.state)) return;
      pending = null; request = null; shown = null; lastRun = '';
      const alert = el('div', undefined, 'alert danger'), body = el('div', undefined, 'alert-body');
      alert.setAttribute('role', 'alert');
      body.append(el('strong', '차례 실행을 시작하지 못했습니다'), el('p', job.error || '실행 이력에서 원인을 확인하세요.'),
        el('p', "'대상 확인'을 다시 눌러 지금 상태로 확인한 뒤 시작하세요."));
      alert.append(body);
      $('ready-run-preview').replaceChildren(alert); $('ready-run-preview').hidden = false;
    }

    function renderRun(runPlan, run) {
      const box = $('ready-run-progress');
      const key = JSON.stringify(run);
      if (key === lastRun) return;  // nothing new: keep focus and scrolling where they are
      lastRun = key;
      box.hidden = !run;
      if (!run) { box.replaceChildren(); return; }
      const focused = box.contains(document.activeElement) ? document.activeElement.dataset.key : '';
      const scroll = box.querySelector('.table-wrap')?.scrollLeft || 0;
      const head = el('div', undefined, 'ready-run-status');
      head.append(badge(run.state_label, run.state), el('strong', `${run.done}/${run.total}`));
      if (run.current) {
        const current = el('button', `지금: ${run.current}`, 'ghost sm');
        current.type = 'button'; current.dataset.key = 'current'; current.addEventListener('click', () => onTask(run.current));
        head.append(current);
      }
      const spend = run.spend || {};
      if (run.used !== null && run.used !== undefined) head.append(el('span', `이번 실행 사용 ${money(run.used, spend.currency)}` + (spend.run_limit ? ` / ${money(spend.run_limit.amount, spend.run_limit.currency)}` : ''), 'hint'));
      const parts = [head];
      if (run.stop_label) parts.push(el('p', `멈춘 이유: ${run.stop_label}`, 'ready-run-stop-reason'));
      if (LIVE.has(run.state)) parts.push(stopButtons(runPlan, run));
      if (run.resume_command) {
        const resume = el('p', 'CLI로 시작한 실행이 중단되었습니다. 같은 확인으로 이어서 하려면: ', 'hint');
        resume.append(el('code', run.resume_command)); parts.push(resume);
      }
      parts.push(resultTable(run.rows));
      box.replaceChildren(...parts);
      const wrap = box.querySelector('.table-wrap');
      if (wrap) wrap.scrollLeft = scroll;
      if (focused) box.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus();
    }

    // The plan is the one this run was shown for, never the select's later value.
    function stopButtons(runPlan, run) {
      const actions = el('div', undefined, 'ready-run-actions');
      const next = el('button', '다음 작업부터 멈춤', 'secondary'), now = el('button', '지금 멈춤', 'danger');
      next.type = now.type = 'button'; next.id = 'ready-run-stop'; now.id = 'ready-run-stop-now';
      next.dataset.key = 'stop'; now.dataset.key = 'stop-now';
      next.disabled = run.state === 'stopping';
      now.disabled = !!run.stop_now;
      next.addEventListener('click', async () => {
        try {
          const done = await UI.busy(next, () => api('ready-run-stop', { plan_id: runPlan, now: false }));
          if (done) UI.toast('지금 작업이 검증까지 끝나면 멈춥니다. 기다리는 중이면 곧 멈춥니다.');
          poll(++gen);
        } catch (e) { showError(e); }
      });
      now.addEventListener('click', async () => {
        const ok = await UI.confirmAction('다음 AI 호출 전에 멈출까요?', '진행 중인 호출 하나는 끝까지 갑니다. 멈춘 작업은 차단됨으로 남고, 나중에 이어서 실행할 수 있습니다.', '지금 멈춤');
        if (!ok) return;
        try {
          await UI.busy(now, () => api('ready-run-stop', { plan_id: runPlan, now: true }));
          UI.toast('다음 AI 호출 전에 멈춥니다. 진행 중인 호출은 끝까지 갑니다.');
          poll(++gen);
        } catch (e) { showError(e); }
      });
      actions.append(next, now, el('p', '호출까지 바로 끊으려면 실행 이력에서 취소하세요(작업은 이어서 실행으로 복구).', 'hint'));
      return actions;
    }

    function resultTable(rows) {
      const wrap = el('div', undefined, 'table-wrap'), table = el('table'), head = el('tr'), body = el('tbody');
      wrap.tabIndex = 0; wrap.setAttribute('role', 'region'); wrap.setAttribute('aria-label', '차례 실행 결과'); wrap.dataset.key = 'results';
      for (const name of ['작업', '제목', '결과', '사유', '']) head.append(el('th', name));
      for (const row of rows) {
        const tr = el('tr'), id = el('td'), link = el('button', row.task_id, 'ghost sm'), result = el('td'), more = el('td');
        link.type = 'button'; link.dataset.key = 'task:' + row.task_id; link.addEventListener('click', () => onTask(row.task_id)); id.append(link);
        result.append(badge(row.label + (row.drift ? '(드리프트 확인 필요)' : ''), row.state));
        if (row.state === 'blocked') {
          const why = el('button', '차단 원인 보기', 'ghost sm');
          why.type = 'button'; why.dataset.key = 'why:' + row.task_id; why.addEventListener('click', () => onExplain(row.task_id)); more.append(why);
        }
        tr.append(id, el('td', row.title), result, el('td', row.reason || '-'), more);
        body.append(tr);
      }
      const thead = el('thead'); thead.append(head);
      table.append(thead, body); wrap.append(table);
      return wrap;
    }

    $('ready-run-plan').addEventListener('change', event => choose(event.target.value));
    $('ready-run-check').addEventListener('click', check);
    $('ready-run-close').addEventListener('click', close);
    section.addEventListener('keydown', event => { if (event.key === 'Escape' && !document.querySelector('dialog[open]')) close(); });
    return { open, close };
  }

  globalThis.DevRosterReadyRun = Object.freeze({ mount });
})();
