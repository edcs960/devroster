'use strict';
// T-24 K5·K6: one step-approval panel for the work room and the /workflows run tab.
// It shows the Workflow version the run is pinned to and records approve/reject decisions through
// /api/workflows/approve. A decision only records: the next step runs after 이어서 실행 (D-28 B2).
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
  const short = value => (typeof value === 'string' && value ? value.slice(0, 12) : '');
  let tokenPromise = null;
  const token = () => (tokenPromise ||= fetch('/api/workflows/bootstrap', { cache: 'no-store' }).then(r => r.json()).then(d => d.token).catch(e => { tokenPromise = null; throw e; }));

  async function call(path, body) {
    const options = body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Workflow-Token': await token() }, body: JSON.stringify(body) } : { cache: 'no-store' };
    const response = await fetch('/api/workflows/' + path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.error) { const failure = new Error(data.message || data.error || '요청을 처리하지 못했습니다.'); failure.code = data.error || ''; failure.status = response.status; throw failure; }
    return data;
  }
  const readState = taskId => call('executionstate?' + new URLSearchParams({ task_id: taskId, optional: '1' }));

  /** Version text: saved Workflow id·vN·digest, a directly given graph, or a legacy flow. */
  function versionText(data) {
    const count = (data.document?.nodes || []).length;
    if (data.legacy) return `기존 단계 흐름(${count}단계)`;
    const w = data.workflow || {};
    if (w.id && w.version != null && w.digest) return `${w.id} · v${w.version} · ${short(w.digest)}`;
    const known = [w.id, w.version != null ? 'v' + w.version : '', short(w.digest)].filter(Boolean).join(' · ');
    return '저장 버전 정보 없음(직접 지정한 그래프)' + (known ? ' · ' + known : '');
  }
  const waiting = data => Object.entries(data.nodes || {}).filter(([, n]) => n.state === 'awaiting_approval');
  const rejected = data => Object.entries(data.nodes || {}).filter(([, n]) => n.state === 'rejected');

  /**
   * mount(container, {currentTask(): id|null, onResume(taskId), onChanged(taskId), onRender(data), defaultActor()})
   * returns {load(taskId), poll(), clear()}.
   */
  function mount(container, options) {
    let data = null, taskId = null, generation = 0, selection = 0, deciding = false, inputsDirty = false, outcome = null;
    // Inputs of a decision whose request failed: given back whenever the same step still waits.
    let unsent = null;
    const current = () => options.currentTask?.() ?? taskId;

    function banner(text, tone = 'warning') {
      const box = el('p', text, 'notice ' + tone); box.setAttribute('role', tone === 'error' || tone === 'warning' ? 'alert' : 'status');
      container.querySelector('.step-banner')?.replaceChildren(box);
    }
    function facts(rows) {
      const list = el('dl', undefined, 'step-facts');
      for (const [term, value] of rows) { list.append(el('dt', term), el('dd', value)); }
      return list;
    }
    function render() {
      container.replaceChildren();
      options.onRender?.(data, taskId);  // /workflows redraws (or clears) the pinned graph from the same state
      const bannerBox = el('div', undefined, 'step-banner');
      container.append(bannerBox);
      if (!data) return;
      if (data.empty) { container.append(el('p', '아직 실행 기록이 없습니다. 작업 준비(설계·계획 승인과 실행 조건 고정)가 끝나면 단계 진행과 승인이 여기에 표시됩니다.', 'hint')); return; }
      container.append(facts([
        ['작업 상태', data.state_label || data.state],
        ['그래프 버전', versionText(data)],
        ['실행 기록 digest', short(data.snapshot_digest) || '없음'],
        ['실행 회차', String(data.generation)],
      ]));
      const pending = waiting(data), declined = rejected(data);
      // A rejection blocks resuming whether or not other approvals still wait.
      if (declined.length) container.append(el('p', `반려된 단계(${declined.map(([id]) => id).join(', ')})가 있어 이어서 실행해도 진행되지 않습니다. 상태·차단 원인에서 해결 방법을 확인하세요.`, 'notice warning'));
      else if (!pending.length) container.append(el('p', '승인을 기다리는 단계가 없습니다. 단계별 진행은 아래 실행 현황에서 확인하세요.', 'hint'));
      const nodes = new Map((data.document?.nodes || []).map(n => [n.id, n]));
      for (const [nodeId, run] of pending) {
        const node = nodes.get(nodeId) || {};
        const card = el('section', undefined, 'step-card');
        card.dataset.node = nodeId;
        card.append(el('h3', '승인 대기 · ' + nodeId));
        const fixed = typeof node.actor === 'string' && node.actor;
        const actorId = 'step-actor-' + nodeId, noteId = 'step-note-' + nodeId;
        const actorLabel = el('label', '승인자'); actorLabel.htmlFor = actorId;
        const actor = el('input'); actor.id = actorId; actor.maxLength = 120; actor.value = fixed || options.defaultActor?.() || 'user'; actor.readOnly = !!fixed;
        if (fixed) actor.title = '이 단계는 지정된 승인자만 승인할 수 있습니다.';
        const noteLabel = el('label', '결정 메모 (선택)'); noteLabel.htmlFor = noteId;
        const note = el('textarea'); note.id = noteId; note.rows = 3; note.maxLength = 4000;
        note.placeholder = '앞 단계가 남긴 확정 필요 사항에 대한 결정을 적으면 이후 역할에 전달됩니다.';
        if (unsent && unsent.task_id === data.task_id && unsent.node_id === nodeId && unsent.generation === data.generation && unsent.version === run.version) {
          if (!fixed) actor.value = unsent.actor;
          note.value = unsent.note; inputsDirty = true;
        }
        for (const input of [actor, note]) input.addEventListener('input', () => { inputsDirty = true; unsent = null; });
        const buttons = el('div', undefined, 'step-actions');
        for (const [label, decision, cls] of [['승인', 'approved', 'primary'], ['반려', 'rejected', 'danger']]) {
          const b = el('button', label, cls); b.type = 'button'; b.dataset.decision = decision; b.disabled = deciding;
          b.addEventListener('click', () => decide(nodeId, run, decision, actor, note));
          buttons.append(b);
        }
        card.append(actorLabel, actor, noteLabel, note, buttons);
        container.append(card);
      }
      if (outcome === 'resume' && !pending.length && !rejected(data).length) {
        const resume = el('button', '이어서 실행', 'primary'); resume.type = 'button'; resume.dataset.action = 'resume';
        resume.addEventListener('click', () => options.onResume?.(data.task_id));
        container.append(el('p', '단계 승인을 기록했습니다. 다음 단계는 이어서 실행을 눌러야 진행됩니다.', 'notice success'), resume);
      }
    }
    function lock(on) { deciding = on; for (const b of container.querySelectorAll('[data-decision]')) b.disabled = on; }

    // fromPoll: keep the outcome, and never replace inputs the user started typing (or a decision in
    // progress) while the request was out; offer a reload instead.
    // mode: 'select' (a task was chosen: a new selection), 'poll', or 'reload' (after a decision).
    async function load(id, mode = 'select') {
      const fromPoll = mode === 'poll';
      const mine = ++generation;
      if (mode === 'select') selection++;
      taskId = id; if (!fromPoll) { inputsDirty = false; outcome = null; }
      if (!id) { data = null; container.replaceChildren(); return null; }
      try {
        const fresh = await readState(id);
        if (mine !== generation) return null;
        if (fromPoll && (deciding || inputsDirty)) { offerReload(); return null; }
        data = fresh;
      } catch (error) {
        if (mine !== generation) return null;
        if (fromPoll && (deciding || inputsDirty)) { offerReload(); return null; }
        // No snapshot yet (task not prepared): an empty state, not an error.
        if (error.code === 'APPROVAL_REQUIRED') { data = { empty: true }; render(); return data; }
        data = null; render(); banner(globalThis.DevRosterUI?.errorMessage(error) || error.message, 'error'); return null;
      }
      render();
      return data;
    }

    async function decide(nodeId, run, decision, actorInput, noteInput) {
      if (deciding || !data) return;
      const epoch = selection;
      // Still the same choice: the same task, never left and re-chosen since the decision began.
      const still = () => current() === pinned.task_id && taskId === pinned.task_id && selection === epoch;
      const pinned = { task_id: data.task_id, node_id: nodeId, generation: data.generation, version: run.version, actor: actorInput.value.trim(), note: noteInput.value.trim(), decision };
      if (!pinned.actor) { banner('승인자를 입력해주세요.'); actorInput.focus(); return; }
      lock(true);
      try {
        const body = facts([
          ['작업', pinned.task_id], ['단계', nodeId], ['그래프 버전', versionText(data)], ['실행 회차', String(pinned.generation)],
          ['승인자', pinned.actor], ['결정 메모', pinned.note ? (pinned.note.length > 200 ? pinned.note.slice(0, 200) + '…' : pinned.note) : '없음'],
        ]);
        const approve = decision === 'approved';
        const ok = await globalThis.DevRosterUI.dialog({
          title: approve ? '이 단계를 승인할까요?' : '이 단계를 반려할까요?',
          body: approve ? '승인은 기록만 합니다. 다음 단계는 이어서 실행을 눌러야 진행됩니다.' : '반려하면 작업은 막힌 채로 남고, 같은 단계를 다시 승인할 수 없습니다.',
          confirm: approve ? '승인 기록' : '반려 기록', danger: !approve, content: body,
        });
        if (!ok || !still()) return;
        // Re-read right before recording: another tab, the CLI or Slack may have decided already.
        const fresh = await readState(pinned.task_id);
        if (!still()) return;
        const node = fresh.nodes?.[nodeId];
        if (fresh.state !== 'blocked' || fresh.generation !== pinned.generation || node?.state !== 'awaiting_approval' || node.version !== pinned.version) {
          data = fresh; outcome = null; inputsDirty = false; render();
          banner('그 사이 이 단계의 상태가 바뀌어 기록하지 않았습니다. 최신 상태를 확인하세요.');
          return;
        }
        // The token may still be loading: check the selection again right before sending.
        await token();
        if (!still()) return;
        await call('approve', { task_id: pinned.task_id, node_id: nodeId, actor: pinned.actor, decision, expected_version: pinned.version, note: pinned.note });
        unsent = null;
        globalThis.DevRosterUI.toast(approve ? '단계 승인을 기록했습니다.' : '단계 반려를 기록했습니다.', { type: approve ? 'success' : 'warning' });
        if (still()) {
          // Stay locked until the latest state is drawn, so the old buttons cannot be pressed again.
          // Only a reload that is still the latest request and succeeded draws the result; a failed
          // reload keeps its error notice, a superseded one (A→B→A) leaves the newer screen alone.
          const latest = await load(pinned.task_id, 'reload');
          if (!latest || !still()) { options.onChanged?.(pinned.task_id); return; }
          outcome = approve ? 'resume' : null;
          lock(false);
          render();
          if (approve && data && waiting(data).length) banner(`남은 승인 대기 ${waiting(data).length}개가 있습니다. 모두 결정한 뒤 이어서 실행하세요.`, 'info');
          if (!approve) banner('반려를 기록했습니다. 작업은 막힌 상태로 남습니다.', 'warning');
        }
        options.onChanged?.(pinned.task_id);
      } catch (error) {
        unsent = pinned;
        if (!still()) return;
        const stale = error.status === 409 || error.code === 'STALE_VERSION';
        const latest = await load(pinned.task_id, 'reload');
        if (!latest || !still()) return;
        lock(false);
        banner(stale ? '다른 곳에서 먼저 결정했거나 실행 회차가 바뀌었습니다. 최신 상태를 확인하세요.' : (globalThis.DevRosterUI?.errorMessage(error) || error.message), stale ? 'warning' : 'error');
      } finally {
        if (deciding) lock(false);
      }
    }

    function offerReload() {
      if (container.querySelector('[data-action=reload]')) return;
      const reload = el('button', '새 상태 다시 불러오기'); reload.type = 'button'; reload.dataset.action = 'reload';
      reload.addEventListener('click', () => load(taskId));
      container.querySelector('.step-banner')?.replaceChildren(el('p', '새 상태가 있을 수 있습니다. 입력을 마친 뒤 다시 불러오세요.', 'hint'), reload);
    }
    /** Refresh from polling, unless the user is typing or deciding: then only offer a reload. */
    async function poll() {
      if (!taskId) return;
      if (deciding || inputsDirty) { offerReload(); return; }
      await load(taskId, 'poll');
    }
    return { load, poll, clear: () => load(null), get data() { return data; } };
  }
  globalThis.DevRosterStepApproval = Object.freeze({ mount, versionText });
})();
