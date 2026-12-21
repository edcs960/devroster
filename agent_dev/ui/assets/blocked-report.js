'use strict';
// T-170: the stop report of a blocked task as a table, one row per try of the stopped finding.
// The rows come from task explain / the execution view (`blocked_report`), built by rules only.
// Every value is set with textContent: file names and the AI's report are untrusted text.
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
  const CAUSES = { repeat_stop: '같은 실패가 반복되어 멈췄습니다', reentry_spent: '되돌아가 고치는 횟수(재진입 한도)를 모두 써서 멈췄습니다' };
  const VERDICTS = { retry: '다시 시도', note: '다른 방법 메모와 함께 다시 시도', stop: '멈춤' };
  const OUTCOMES = { reentered: '되돌아감', budget_exhausted: '한도 소진', stopped: '멈춤' };

  function list(items, more, atLeast) {
    const ul = el('ul', undefined, 'blocked-report-files');
    for (const item of items) ul.append(el('li', item));
    if (more > 0) ul.append(el('li', atLeast ? `외 최소 ${more}개` : `외 ${more}개`, 'hint'));
    return ul;
  }

  function attemptCell(row, index) {
    const cell = el('td');
    cell.append(el('strong', `${index}번째`));
    const round = row.generation ? `재진입 ${row.generation}회 뒤` : '처음 실행';
    const where = row.attempt_id ? `${round} · 시도 #${row.attempt_no ?? '?'}` : `${round} · 이 단계의 시도 기록을 확인할 수 없음`;
    cell.append(el('div', where, 'hint'));
    if (row.earlier_attempts_in_generation > 0) cell.append(el('div', `같은 차례에 앞서 중단된 시도 ${row.earlier_attempts_in_generation}회`, 'hint'));
    return cell;
  }

  function checkCell(row) {
    const cell = el('td');
    if (row.failed_checks?.length) cell.append(el('div', row.failed_checks.join(', ')));
    else if (row.issue_type) cell.append(el('div', `AI 검토 지적: ${row.issue_type}`));
    else cell.append(el('div', '—'));
    if (row.same_failure === true) cell.append(el('div', '직전과 같은 실패', 'hint'));
    else if (row.same_failure === false && row.verdict) cell.append(el('div', '직전과 같은 실패로 확인되지 않음', 'hint'));
    if (row.source_changed === false) cell.append(el('div', '작업 폴더가 바뀌지 않음', 'hint'));
    return cell;
  }

  function resultCell(row) {
    const cell = el('td');
    const said = [VERDICTS[row.verdict], OUTCOMES[row.outcome]].filter(Boolean).join(' → ');
    cell.append(el('div', said || '—'));
    if (row.streak) cell.append(el('div', `연속 ${row.streak}회`, 'hint'));
    if (row.repeat_note) cell.append(el('div', '다른 방법 메모를 받은 시도', 'hint'));
    if (row.other_reentries?.length) cell.append(el('div', `그 사이 다른 지적의 재진입 ${row.other_reentries.length}건`, 'hint'));
    return cell;
  }

  function filesCell(row) {
    const cell = el('td');
    if (row.files_known) {
      if (row.files.length) cell.append(list(row.files, row.count - row.files.length, !row.count_exact));
      cell.append(el('div', row.count_exact ? `바뀐 파일 ${row.count}개` : `바뀐 파일 ${row.count}개 이상`, 'hint'));
    } else if (row.applied_files?.length) {
      cell.append(el('div', '수정안으로 적용한 파일', 'hint'), list(row.applied_files, (row.applied_count || 0) - row.applied_files.length));
    } else {
      cell.append(el('div', '기록 없음', 'hint'));
    }
    if (row.files_scope === 'before_hooks') cell.append(el('div', '훅이 바꾼 파일은 포함 안 됨', 'hint'));
    else if (row.files_scope === 'unknown') cell.append(el('div', '훅 실행 여부는 알 수 없음', 'hint'));
    if (row.declared_files?.length) cell.append(el('div', 'AI가 바꿨다고 한 파일', 'hint'), list(row.declared_files, (row.declared_count || 0) - row.declared_files.length));
    if (row.declared_hidden) cell.append(el('div', `표시하지 않은 경로 ${row.declared_hidden}개`, 'hint'));
    return cell;
  }

  /** The AI's own report of the note retry, on a full-width row under its try. */
  function reportRow(row, columns) {
    const tr = el('tr', undefined, 'blocked-report-ai-row');
    const cell = el('td');
    cell.colSpan = columns;
    const box = el('div', undefined, 'blocked-report-ai');
    box.append(el('div', 'AI 보고(검증 안 됨)', 'hint'), el('div', row.ai_report));
    cell.append(box);
    tr.append(cell);
    return tr;
  }

  /** The report as one section, or null when there is none (not stopped by a finding). */
  function render(report) {
    if (!report || !Array.isArray(report.rows) || !report.rows.length) return null;
    const section = el('section', undefined, 'blocked-report');
    section.setAttribute('aria-label', '시도별 기록');
    section.append(el('h3', '시도별 기록'));
    const facts = [CAUSES[report.cause] || report.reason, report.target && `대상 단계 ${report.target}`, report.check_node && `확인한 단계 ${report.check_node}`];
    section.append(el('p', facts.filter(Boolean).join(' · '), 'hint'));
    if (report.rows_total > report.rows.length) section.append(el('p', `전체 ${report.rows_total}회 중 최근 ${report.rows.length}회만 보여 줍니다.`, 'hint'));
    const wrap = el('div', undefined, 'table-wrap');
    wrap.tabIndex = 0;  // a narrow screen scrolls the table here: reachable by keyboard
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', '시도별 기록 표');
    const table = el('table');
    const head = el('tr');
    const titles = ['시도', '실패한 검사', '결과', '바뀐 파일'];
    for (const title of titles) { const th = el('th', title); th.scope = 'col'; head.append(th); }
    const thead = el('thead'); thead.append(head);
    const tbody = el('tbody');
    const first = (report.rows_total || report.rows.length) - report.rows.length + 1;
    report.rows.forEach((row, i) => {
      const tr = el('tr');
      tr.append(attemptCell(row, first + i), checkCell(row), resultCell(row), filesCell(row));
      tbody.append(tr);
      if (row.ai_report) tbody.append(reportRow(row, titles.length));
    });
    table.append(thead, tbody);
    wrap.append(table);
    section.append(wrap);
    section.append(el('p', '바뀐 파일은 역할의 변경 검사가 본 것입니다. AI 보고는 AI가 적은 글이라 그대로 믿지 말고 확인하세요.', 'hint'));
    return section;
  }

  // T-176: a person's note for the stop. The token is the /workflows one (step-approval.js).
  const NOTE_MAX = 2000;
  let tokenPromise = null;
  const token = () => (tokenPromise ||= fetch('/api/workflows/bootstrap', { cache: 'no-store' }).then(r => r.json()).then(d => d.token).catch(e => { tokenPromise = null; throw e; }));
  let boxes = 0;
  // A note refused because the block changed (409) waits here for the reloaded box of its task.
  const drafts = new Map();
  const chars = value => Array.from(value).length;  // as the server counts: code points

  async function post(body) {
    let response;
    try {
      response = await fetch('/api/workflows/resume-note', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Workflow-Token': await token() }, body: JSON.stringify(body) });
    } catch { tokenPromise = null; throw new Error('앱 서버에 연결하지 못했습니다. 앱이 실행 중인지 확인한 뒤 다시 시도하세요.'); }
    const data = await response.json().catch(() => ({}));
    if (response.status === 403) tokenPromise = null;  // a restarted app gives a new token: the next try fetches it
    if (!response.ok || data.error) { const failure = new Error(data.message || '메모를 준비하지 못했습니다. 잠시 뒤 다시 시도하세요.'); failure.status = response.status; throw failure; }
    return data;
  }

  /** What the confirmation says before the note is sent: the steps that run again and the limits kept. */
  function confirmText(report, remaining) {
    const others = Math.max((report.note_phases || []).length - 1, 0);
    const left = Number.isFinite(remaining) ? `남은 ${Math.max(remaining, 0)}회` : '남은 횟수';
    return `${report.note_target} 단계와 그 뒤 단계 ${others}개를 다시 실행합니다. 단계마다 AI 호출이 생길 수 있습니다. `
      + '사람 메모로 하는 재시도라 지적 재시도 횟수(재진입 한도)에는 세지 않습니다. '
      + `실행 횟수(${left})·실행 시간·예산·하루 상한은 그대로 적용됩니다. `
      + '메모는 제출하면 고칠 수 없고, 제출 뒤에는 어느 이어서 실행으로도 메모와 함께 실행됩니다.';
  }

  /** The note box for a stop that takes a note (``report.note_target``), or null.
   *  ``onPrepared(taskId)`` runs after the note is kept; ``onStale()`` after the stop changed. */
  function note(report, { taskId, remainingAttempts, onPrepared, onStale } = {}) {
    if (!report || !report.note_target) return null;
    const UI = globalThis.DevRosterUI, n = ++boxes, id = `resume-note-${n}`;
    const section = el('section', undefined, 'blocked-report blocked-report-note');
    section.setAttribute('aria-label', '사람 메모로 한 번 더 시도');
    section.append(el('h3', '사람 메모로 한 번 더 시도'));
    const label = el('label', '이어서 실행할 때 AI에 줄 메모');
    label.htmlFor = id;
    const text = el('textarea');
    text.id = id; text.maxLength = NOTE_MAX; text.rows = 4;
    const help = el('p', `이 메모는 ${report.note_target} 단계의 다음 한 번 시도에만 전달됩니다. 권한·범위·검증은 바뀌지 않습니다. 작업 폴더 파일은 저장소 기준 경로(src/a.py)로 쓰세요. 메모는 제출하면 고칠 수 없습니다.`, 'hint');
    help.id = id + '-help';
    const count = el('p', `0/${NOTE_MAX}`, 'hint');
    count.id = id + '-count';
    text.setAttribute('aria-describedby', `${help.id} ${count.id}`);
    const button = el('button', '메모 준비 후 이어서 실행');
    button.type = 'button';
    const why = el('p', '메모를 입력하면 준비할 수 있습니다.', 'hint');
    const alert = el('p', undefined, 'error-text');
    alert.setAttribute('role', 'alert');
    alert.hidden = true;
    let requestId = '', sending = false;
    const sync = () => {
      const empty = !text.value.trim();
      count.textContent = `${chars(text.value)}/${NOTE_MAX}`;
      button.disabled = empty || sending;
      why.hidden = !empty;
    };
    text.addEventListener('input', () => { requestId = ''; alert.hidden = true; sync(); });
    button.addEventListener('click', async () => {
      if (sending || !text.value.trim()) return;
      const preview = el('div');
      preview.append(el('p', '메모 미리보기(앞 200자)', 'hint'), el('p', Array.from(text.value).slice(0, 200).join(''), 'blocked-report-note-text'));
      if (report.note_beyond_limit) preview.prepend(el('p', '재진입 한도를 이미 다 썼습니다.', 'preview-warning'));
      const ok = UI ? await UI.dialog({ title: '메모를 준비하고 이어서 실행할까요?', body: confirmText(report, remainingAttempts), content: preview, confirm: '메모 준비', wide: true }) : false;
      if (!ok) return;
      sending = true; sync(); alert.hidden = true;
      requestId ||= crypto.randomUUID();  // the same text sent again is the same request (no second note)
      try {
        await post({ task_id: taskId, note: text.value, block_version: report.block_version, task_version: report.task_version, request_id: requestId });
        UI?.toast('메모를 준비했습니다.', { type: 'success' });
        onPrepared?.(taskId);
      } catch (e) {
        if (e.status === 409) {
          drafts.set(taskId, text.value);
          UI?.toast('막힘 상태가 바뀌어 메모를 적용하지 않았습니다. 쓰던 메모는 차단 원인을 다시 열면 그대로 있습니다.', { type: 'info' });
          onStale?.();
        } else { alert.textContent = e.message; alert.hidden = false; text.focus(); }
      } finally { sending = false; sync(); }
    });
    if (drafts.has(taskId)) { text.value = drafts.get(taskId); drafts.delete(taskId); }
    sync();
    section.append(label, text, count, help, button, why, alert);
    return section;
  }

  const NOTE_STATES = {
    prepared: t => `사람 메모가 준비되어 있습니다. 이어서 실행하면 ${t} 단계부터 메모와 함께 다시 실행합니다(AI 호출이 생깁니다).`,
    delivered: t => `사람 메모가 ${t} 단계의 AI에 전달되었습니다.`,
    used: () => '사람 메모로 한 번 더 시도했습니다. 다시 막혔다면 새 메모를 붙일 수 있습니다.',
    not_delivered: () => '사람 메모가 AI에 전달되지 않았습니다(대상 단계를 건너뛰었거나 그 전에 다시 막힘). 필요하면 새 메모를 붙이세요.',
  };

  /** Where the latest person's note is, with its masked text (read only), or null. */
  function noteStatus(state) {
    if (!state || !NOTE_STATES[state.status]) return null;
    const section = el('section', undefined, 'blocked-report blocked-report-note-status');
    section.setAttribute('aria-label', '사람 메모 상태');
    section.append(el('h3', '사람 메모'), el('p', NOTE_STATES[state.status](state.target || '')));
    if (state.note_text) section.append(el('p', '메모 내용(읽기 전용)', 'hint'), el('p', state.note_text, 'blocked-report-note-text'));
    return section;
  }

  globalThis.DevRosterBlockedReport = { render, note, noteStatus };
})();
