/* Code review: every response is bound to the task generation that requested it. */
(() => {
  'use strict';
// Readable failure text: network/parse errors become a Korean hint, server messages pass through.
  const errText = error => globalThis.DevRosterUI ? globalThis.DevRosterUI.errorMessage(error) : (error?.message || String(error));
  const $ = id => document.getElementById(id);
  const stale = Symbol('superseded');
  let reviewTabs = null;  // set before load(); see the end of this file
  const statusLabels = {A: '추가', M: '수정', D: '삭제', R: '이름 변경', C: '복사', T: '형식 변경'};
  const stateLabels = {open: '처리 필요', resolved: '처리됨', stale: '코드 변경됨'};
  let token = '', task = '', generation = 0, data = null, selected = null, anchor = null, signalCounts = new Map();
  const node = (tag, value, className) => {
    const el = document.createElement(tag);
    if (value !== undefined) el.textContent = value;
    if (className) el.className = className;
    return el;
  };
  async function request(path, payload, g = generation) {
    const options = payload === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-Local-Token': token},
      body: JSON.stringify(Object.assign({task}, payload)),
    };
    const response = await fetch('/api/review/' + path, options);
    const body = await response.json();
    if (g !== generation) throw stale;
    if (!response.ok) {
      const error = new Error(body.error || response.statusText);
      error.status = response.status;
      throw error;
    }
    return body;
  }
  function notice(text) { $('review-notice').textContent = text; $('review-notice').hidden = !text; }
  // Success is a toast (T-24 K27). #review-notice keeps its standing warnings (partial view, changed
  // digest): a success never clears them.
  function done(text) { if (globalThis.DevRosterUI) return globalThis.DevRosterUI.toast(text); const kept = $('review-notice').textContent; notice(kept ? kept + ' · ' + text : text); }
  function failure(error, form) {
    if (error === stale) return;
    const text = (error.status === 409 ? '내용이 바뀌었습니다. 새로고침 후 다시 확인해주세요. ' : '') + errText(error);
    $('review-error').textContent = text;
    $('review-error').hidden = false;
    if (form) {
      // Show the reason next to the form the user just submitted, not only at the page top.
      let box = form.querySelector('.form-error');
      if (!box) { box = document.createElement('p'); box.className = 'form-error'; box.setAttribute('role', 'alert'); box.tabIndex = -1; form.append(box); }
      box.textContent = text; box.hidden = false; box.focus();
    }
  }
  function cleared(form) { const box = form && form.querySelector('.form-error'); if (box) box.hidden = true; }
  function renderFiles() {
    const list = $('file-list');
    list.replaceChildren();
    let count = 0;
    for (const module of data.modules) {
      const hidden = module.hidden || {};
      const hiddenText = [hidden.out_of_scope && `허용 범위 밖 ${hidden.out_of_scope}개`, hidden.private && `비공개·링크 ${hidden.private}개`, hidden.unsupported && `표시할 수 없는 이름 ${hidden.unsupported}개`].filter(Boolean).join(' · ');
      $('files-hidden').textContent = hiddenText ? '표시하지 않음: ' + hiddenText : '';
      for (const [stage, label] of Object.entries(data.stages)) {
        const files = module.files.filter(file => file.stage === stage);
        if (!files.length) continue;
        const group = node('div', undefined, 'file-group');
        group.append(node('h3', `${module.id} · ${label} ${files.length}개`));
        for (const file of files) {
          count += 1;
          const button = node('button', undefined, 'file-button');
          button.type = 'button';
          const current = selected && selected.module === module.id && selected.stage === stage && selected.path === file.path;
          button.setAttribute('aria-current', String(Boolean(current)));
          const name = node('span', file.old_path ? `${file.old_path} → ${file.path}` : file.path, 'file-name');
          const warned = signalCounts.get(module.id + '\n' + file.path);
          if (warned) name.append(node('span', `테스트 경고 ${warned}`, 'file-signal'));
          button.append(node('span', file.status, 'file-status'), name);
          button.title = statusLabels[file.status] || file.status;
          button.addEventListener('click', () => openFile(module.id, stage, file.path));
          group.append(button);
        }
        list.append(group);
      }
    }
    $('files-summary').textContent = count ? `${count}개 파일${data.complete ? '' : ' · 일부만 표시(검토 한도 초과)'}` : '등록된 허용 경로 안에 변경된 파일이 없습니다.';
  }
  function threadsFor(file) {
    return data.threads.filter(t => t.anchor.module === file.module && t.anchor.stage === file.stage && t.anchor.path === file.path);
  }
  let openSeq = 0;  // the latest file opened wins; an earlier file's late answer is dropped
  async function openFile(module, stage, path) {
    const g = generation, seq = ++openSeq;
    selected = {module, stage, path};
    anchor = null;
    $('comment-form').hidden = true;
    renderFiles();
    $('diff-title').textContent = path;
    $('diff-badge').replaceChildren();
    $('diff-meta').textContent = '불러오는 중…';
    $('diff-body').replaceChildren();
    try {
      const params = new URLSearchParams({task, module, stage, path});
      const diff = await request('diff?' + params, undefined, g);
      if (seq !== openSeq) return;
      if (diff.review_digest !== data.review_digest) notice('목록을 불러온 뒤 변경 내용이 바뀌었습니다. 새로고침해주세요.');
      // T-24 K11: which comparison this diff is (per stage) and whether it is newer than the list.
      const base = (data.modules.find(m => m.id === module)?.base_commit || '').slice(0, 12);
      const range = {committed: `기준 ${base || '?'} → HEAD`, staged: 'HEAD → 스테이징', unstaged: '스테이징 → 작업본', untracked: '새 파일(추적 전)'}[stage] || stage;
      $('diff-badge').replaceChildren(globalThis.DevRosterUI.viewerBadge({kind: 'diff', target: module + ' · ' + path, revision: range, digest: diff.review_digest, digestLabel: '검토 digest', stale: diff.review_digest !== data.review_digest ? '목록을 불러온 뒤 변경 내용이 바뀜' : false}));
      $('diff-meta').textContent = [data.stages[stage], statusLabels[diff.status] || diff.status, diff.binary ? '바이너리 파일 · 내용 생략' : '', diff.truncated ? '크기 한도로 일부만 표시' : ''].filter(Boolean).join(' · ');
      const lines = new Set(threadsFor(diff).map(t => t.anchor.side + ':' + t.anchor.line));
      if (!diff.hunks.length) $('diff-body').append(node('p', diff.binary ? '바이너리 변경은 내용을 표시하지 않습니다.' : '표시할 줄 변경이 없습니다.', 'review-meta'));
      for (const hunk of diff.hunks) {
        const block = node('div', undefined, 'diff-hunk');
        block.append(node('div', hunk.header, 'diff-hunk-header'));
        for (const line of hunk.lines) {
          const side = line.kind === 'del' ? 'old' : 'new';
          const number = side === 'old' ? line.old : line.new;
          const row = node('button', undefined, 'diff-line ' + line.kind + (lines.has(side + ':' + number) ? ' has-thread' : ''));
          row.type = 'button';
          row.setAttribute('aria-label', `${side === 'old' ? '이전' : '현재'} ${number}번 줄에 코멘트: ${line.text}`);
          row.append(node('span', line.old ?? '', 'num'), node('span', line.new ?? '', 'num'), node('span', {add: '+', del: '-', ctx: ' '}[line.kind]), node('span', line.text));
          row.addEventListener('click', () => startComment(diff, side, number));
          block.append(row);
        }
        $('diff-body').append(block);
      }
    } catch (error) {
      if (seq !== openSeq) return;
      $('diff-meta').textContent = '';
      failure(error);
    }
  }
  function startComment(diff, side, line) {
    anchor = {module: diff.module, stage: diff.stage, path: diff.path, side, line};
    $('comment-anchor').textContent = `${diff.path} · ${side === 'old' ? '이전' : '현재'} ${line}번 줄`;
    $('comment-form').hidden = false;
    $('comment-body').focus();
  }
  function renderThreads() {
    const open = data.threads.filter(t => t.state === 'open').length;
    $('thread-count').textContent = `처리 필요 ${open}개 / 전체 ${data.threads.length}개`;
    threadList($('threads'), data.threads, '아직 코멘트가 없습니다. 변경 줄을 눌러 남길 수 있습니다.', thread => {
      const where = node('button', `${thread.anchor.path}:${thread.anchor.line}`, 'text-link');
      where.type = 'button';
      where.addEventListener('click', () => openFile(thread.anchor.module, thread.anchor.stage, thread.anchor.path));
      return where;
    });
  }
  function threadList(box, threads, empty, locate) {
    box.replaceChildren();
    if (!threads.length) box.append(node('p', empty, 'review-meta'));
    for (const thread of threads) {
      const item = node('article', undefined, 'thread');
      item.dataset.state = thread.display_state;
      const where = locate(thread);
      item.append(node('span', stateLabels[thread.display_state] || thread.display_state, 'badge ' + (thread.display_state === 'resolved' ? 'pass' : 'warn')), ' ', where, node('p', thread.body, 'thread-body'));
      if (thread.resolution) item.append(node('p', '처리: ' + thread.resolution, 'review-meta'));
      if (thread.display_state === 'stale') item.append(node('p', thread.anchor.capture_id ? '코멘트 이후 화면이나 소스가 바뀌었습니다. 다시 캡처해 확인하세요.' : '코멘트 이후 이 파일이 바뀌었습니다. 이전 위치 기준으로 확인하세요.', 'review-meta'));
      const form = node('form', undefined, 'form-actions');
      const input = node('input');
      input.placeholder = thread.state === 'open' ? '처리 내용' : '다시 열 이유 (선택)';
      input.setAttribute('aria-label', '코멘트 처리 내용');
      input.maxLength = 4000;
      const submit = node('button', thread.state === 'open' ? '처리 완료' : '다시 열기', 'secondary');
      submit.type = 'submit';
      form.append(input, submit);
      form.addEventListener('submit', async event => {
        event.preventDefault();
        try {
          await request('comment-state', {thread_id: thread.id, state: thread.state === 'open' ? 'resolved' : 'open', resolution: input.value, expected_version: thread.version});
          await load(true);
        } catch (error) { failure(error); }
      });
      item.append(form);
      box.append(item);
    }
  }
  function renderDecisions() {
    const box = $('decisions');
    box.replaceChildren();
    for (const decision of data.decisions) {
      const item = node('p', undefined, 'review-meta');
      item.append(node('span', decision.decision === 'approved' ? '승인' : '수정 요청', 'badge ' + (decision.decision === 'approved' ? 'pass' : 'fail')), ` ${decision.actor} · ${new Date(decision.created_at * 1000).toLocaleString('ko-KR')} · ${decision.current ? '현재 변경 기준' : '이전 변경 기준 (현재 결정 아님)'}`);
      if (decision.note) item.append(node('span', ' · ' + decision.note));
      box.append(item);
    }
  }
  let approvalReason='검증 근거를 확인해주세요.';
  function syncDecision(reason=approvalReason){
    approvalReason=reason;
    const approved=document.querySelector('input[name=decision][value=approved]');
    approved.disabled=!!reason;
    $('decision-reason').textContent=reason;
    const submit=$('decision-form').querySelector('button[type=submit]');
    submit.disabled=approved.checked&&!!reason;
    if(submit.disabled&&document.activeElement===submit){$('decision-form').tabIndex=-1;$('decision-form').focus({preventScroll:true});}
  }
  $('decision-form').addEventListener('change',()=>syncDecision());
  async function loadEvidence(g) {
    const box = $('verification');
    box.replaceChildren(node('p', '검증 근거를 확인하는 중…', 'review-meta'));
    try {
      const evidence = await request('evidence?' + new URLSearchParams({task}), undefined, g);
      const proof = evidence.verification;
      syncDecision(!data.complete?'변경 내용이 검토 한도를 넘어 승인할 수 없습니다.':data.threads.some(t=>t.state==='open')?'처리하지 않은 코멘트가 있습니다.':!proof.current?'현재 변경에 대한 검증 통과 기록이 필요합니다: '+proof.reason:'');
      const card = node('div', undefined, 'proof' + (proof.current ? ' current' : ''));
      card.append(node('strong', proof.current ? '현재 변경에 대한 검증 통과' : '현재 검증 근거 없음'), node('p', proof.reason, 'review-meta'));
      for (const gate of proof.gates || []) card.append(node('p', `${gate.gate}: ${gate.passed ? '통과' : '실패'}${gate.required ? ' · 필수' : ''}`, 'review-meta'));
      box.replaceChildren(card);
      // Commits on the task branch that DevRoster's publish did not make (D-19: warning only).
      const foreign = $('foreign-commits'), modules = Object.entries(evidence.foreign_commits || {});
      foreign.replaceChildren(); foreign.hidden = !modules.length;
      for (const [module, info] of modules) {
        if (info.error) { foreign.append(node('p', `${module}: ${info.error}`, 'review-meta')); continue; }
        foreign.append(node('strong', `${module}: 작업 브랜치에 DevRoster가 만들지 않은 커밋 ${info.count}개${info.truncated ? ' 이상' : ''}`));
        foreign.append(node('p', '검증 명령·훅·수동 커밋이나 기본 브랜치 반영으로 생긴 커밋입니다. 게시하면 함께 올라갑니다. 막지는 않습니다.', 'review-meta'));
        const list = node('ul');
        for (const c of info.commits) list.append(node('li', `${c.sha} ${c.subject}`));
        foreign.append(list);
      }
      const publish = $('publish');
      publish.replaceChildren();
      for (const row of evidence.publish) publish.append(node('p', `${row.repository} · PR ${row.pr_number || '없음'} · CI ${row.ci_state} · 병합 ${row.merge_state}. ${row.note}`, 'review-meta'));
    } catch (error) {
      if (error !== stale) {syncDecision('검증 근거를 불러오지 못했습니다. 새로고침해주세요.');box.replaceChildren(node('p', '검증 근거를 불러오지 못했습니다: ' + errText(error), 'review-meta'));}
    }
  }
  // Test-weakening signals (domain/weakening_signals.py): warnings only, never a gate.
  const STAGE_ORDER = ['untracked', 'unstaged', 'staged', 'committed'];
  const SIGNAL_HINTS = {
    assertions_reduced: 'assert를 helper로 묶었거나 여러 테스트를 하나로 합쳤다면 리팩터링일 수 있습니다.',
    tests_removed: '이름만 바꿨다면 무시해도 됩니다.',
    assertions_moved: '같은 assert가 다른 파일에 새로 생겼습니다. 옮긴 것이 맞는지 확인하세요.',
    test_file_moved: '이 파일의 assert 대부분이 다른 파일에 새로 생겼습니다.',
    test_config_changed: '테스트를 고르거나 빼는 설정일 수 있습니다. 내용은 판단하지 않습니다.',
    code_wrapped_in_comment: '주석 안에 든 테스트는 실행되지 않습니다. 새 설명 주석만 고쳤다면 무시해도 됩니다.',
    incomplete: '검토 한도 때문에 일부 테스트 파일을 읽지 않았습니다.',
  };
  function latestStage(module, path) {
    const files = (data.modules.find(m => m.id === module)?.files || []).filter(f => f.path === path);
    return STAGE_ORDER.find(stage => files.some(f => f.stage === stage));
  }
  function signalDetail(item) {
    const parts = [];
    if (item.removed !== undefined && item.added !== undefined) parts.push(`삭제 ${item.removed}개 · 추가 ${item.added}개`);
    else if (item.removed !== undefined) parts.push(`assert ${item.removed}개`);
    if (item.moved) parts.push(`다른 파일에서 찾은 assert ${item.moved}개`);
    if (item.count) parts.push(`${item.count}곳`);
    if (item.unchecked) parts.push(`읽지 않은 테스트 파일 ${item.unchecked}개`);
    if (item.names?.length) parts.push('없어진 테스트: ' + item.names.join(', '));
    if (item.added_names?.length) parts.push('이 파일에 새로 생긴 테스트: ' + item.added_names.join(', '));
    if (item.moved_to?.length) parts.push('옮긴 곳: ' + item.moved_to.join(', '));
    return parts.join(' · ');
  }
  function renderSignals(result) {
    const list = $('test-signals-list');
    list.replaceChildren();
    signalCounts = new Map();
    for (const item of result.items) {
      if (item.level === 'warning' && item.path) signalCounts.set(item.module + '\n' + item.path, (signalCounts.get(item.module + '\n' + item.path) || 0) + 1);
      const li = node('li', undefined, 'test-signal'); li.dataset.level = item.level;
      li.append(node('strong', `${item.level === 'warning' ? '경고' : '참고'} · ${item.label}`));
      if (item.path) li.append(node('p', `${item.module} · ${item.old_path && item.old_path !== item.path ? item.old_path + ' → ' : ''}${item.path}`, 'review-meta'));
      const detail = signalDetail(item);
      if (detail) li.append(node('p', detail));
      if (SIGNAL_HINTS[item.kind]) li.append(node('p', SIGNAL_HINTS[item.kind], 'review-meta'));
      if (item.examples.length) {
        const more = node('details'), lines = node('ol');
        more.append(node('summary', `바뀐 줄 ${item.examples.length}개 보기`));
        for (const example of item.examples) {
          const row = node('li');
          row.append(node('span', `${example.side === 'old' ? '이전' : '현재'} ${example.line}: `, 'review-meta'), node('code', example.text));
          lines.append(row);
        }
        more.append(lines); li.append(more);
      }
      const stage = item.path && latestStage(item.module, item.path);
      if (stage) {
        const open = node('button', '변경 보기', 'secondary test-signal-open'); open.type = 'button';
        open.setAttribute('aria-label', `${item.path} 변경 보기`);
        open.addEventListener('click', () => openFile(item.module, stage, item.path));
        li.append(open);
      }
      list.append(li);
    }
    const tail = [!result.complete && '일부만 검사', result.truncated && '신호가 많아 일부만 표시'].filter(Boolean).join(' · ');
    $('test-signals-summary').textContent = (!result.items.length
      ? (result.checked ? `테스트 약화 신호 없음 (바뀐 테스트 파일 ${result.checked}개 검사)` : '바뀐 테스트 파일이 없습니다.')
      : `경고 ${result.warnings}건 · 참고 ${result.notices}건 · 바뀐 테스트 파일 ${result.checked}개 검사`) + (tail ? ' · ' + tail : '');
    renderFiles();
  }
  async function loadSignals(g) {
    $('test-signals-summary').textContent = '테스트 변경을 확인하는 중…';
    $('test-signals-list').replaceChildren();
    try {
      renderSignals(await request('test-signals?' + new URLSearchParams({task}), undefined, g));
    } catch (error) {
      if (error !== stale) $('test-signals-summary').textContent = '테스트 약화 경고를 불러오지 못했습니다: ' + errText(error);
    }
  }
  // Dependency changes (domain/dependency_changes.py, T-171): warnings only, never a gate.
  const DEP_REASONS = {
    link: '선언 파일이 링크입니다. 설치 도구는 링크를 따라가지만 이 검사는 읽지 않았습니다.',
    private: '비밀 이름(secrets, credentials, .env*, .npmrc 등)이 든 경로라 읽지 않았습니다. 설치 도구는 이 파일을 읽으니 직접 확인하세요.',
    excluded: '빌드 결과·설치 폴더(node_modules, build, dist 등) 안의 선언 파일이 바뀌었습니다. 읽지 않았으니 의도한 변경인지 확인하세요.',
    unreadable: '너무 크거나 UTF-8이 아니거나 형식이 깨져 읽지 못했습니다. 파일을 직접 확인하세요.',
    lock_only: '선언 파일은 그대로인데 잠금 파일만 바뀌었습니다. 내려받는 주소나 해시가 바뀌었는지 확인하세요.',
    tool_config: '설치·빌드 도구 설정이 바뀌었습니다(내용은 읽지 않음). 내려받는 주소나 실행 스크립트를 확인하세요.',
    new_file: '새로 생긴 선언 파일입니다.',
    added: '새 의존성이 추가되었습니다.',
    source: '버전의 출처가 바뀌었습니다(레지스트리 ↔ git·URL·경로·별칭, 또는 다른 저장소·주소).',
    install_hook: '설치할 때 실행되는 스크립트(preinstall·postinstall 등)가 바뀌었습니다.',
  };
  const DEP_NOTES = {
    lock: '함께 바뀐 선언 파일에 맞춰 잠금 파일도 바뀌었습니다.',
    python_setup: 'Python 설치 스크립트가 바뀌었습니다(내용은 읽지 않음). 의존성 목록(install_requires 등)이 바뀌었는지 확인하세요.',
  };
  function depList(summary, entries, line, open) {
    const more = node('details'), list = node('ol');
    more.open = open;
    more.append(node('summary', summary));
    for (const entry of entries) { const row = node('li'); row.append(node('code', line(entry))); list.append(row); }
    more.append(list);
    return more;
  }
  function renderDeps(result) {
    const list = $('dependency-signals-list');
    list.replaceChildren();
    for (const item of result.items) {
      const li = node('li', undefined, 'test-signal dependency-signal'); li.dataset.level = item.level;
      li.append(node('strong', `${item.level === 'warning' ? '경고' : '참고'} · ${item.label}`));
      li.append(node('p', `${item.module} · ${item.old_path && item.old_path !== item.path ? item.old_path + ' → ' : ''}${item.path}`, 'review-meta'));
      const c = item.counts;
      if (c.added || c.changed || c.removed) li.append(node('p', `새 의존성 ${c.added}개 · 버전 변경 ${c.changed}개 · 제거 ${c.removed}개`));
      for (const reason of item.reasons) if (DEP_REASONS[reason]) li.append(node('p', DEP_REASONS[reason], 'review-meta'));
      if (!item.reasons.length && DEP_NOTES[item.kind]) li.append(node('p', DEP_NOTES[item.kind], 'review-meta'));
      if (item.kind === 'gradle') li.append(node('p', item.script_only ? 'Gradle 스크립트가 바뀌었지만 의존성 변화는 찾지 못했습니다. Gradle은 근사로 읽으니 의존성 선언을 바꾸지 않았는지 직접 확인하세요.' : 'Gradle은 근사로 읽으므로 이 목록 밖의 선언 변경(변수·문자열 보간 등)이 있을 수 있습니다. 변경 보기로 직접 확인하세요.', 'review-meta'));
      const cut = (shown, total) => shown < total ? ` (앞 ${shown}개만 표시)` : '';
      if (item.added.length) li.append(depList(`새 의존성 ${c.added}개${cut(item.added.length, c.added)}`, item.added, e => `${e.name} ${e.spec}`.trim(), item.added.length <= 10));
      if (item.changed.length) li.append(depList(`버전 변경 ${c.changed}개${cut(item.changed.length, c.changed)}`, item.changed, e => `${e.name}: ${e.old || '(없음)'} → ${e.new || '(없음)'}${e.source_changed ? ' · 출처 바뀜' : ''}`, item.changed.some(e => e.source_changed)));
      if (item.removed.length) li.append(depList(`제거 ${c.removed}개${cut(item.removed.length, c.removed)}`, item.removed, e => `${e.name} ${e.spec}`.trim(), false));
      const stage = latestStage(item.module, item.path);
      if (stage) {
        const open = node('button', '변경 보기', 'secondary test-signal-open'); open.type = 'button';
        open.setAttribute('aria-label', `${item.path} 변경 보기`);
        open.addEventListener('click', () => openFile(item.module, stage, item.path));
        li.append(open);
      }
      list.append(li);
    }
    $('dependency-signals-hint').hidden = !result.items.length;
    const unread = result.unchecked ? ` · 읽지 않은 파일 ${result.unchecked}개 이상` : '';
    $('dependency-signals-summary').textContent = (!result.items.length
      ? (!result.complete ? '일부만 검사해 의존성 변경이 없다고 볼 수 없습니다' + unread : result.checked ? `의존성 변경 없음 (선언 파일 ${result.checked}개 검사)` : '바뀐 의존성 선언 파일이 없습니다.')
      : (!result.complete ? '일부만 검사' + unread + ' · ' : '') + `경고 ${result.warnings}건 · 참고 ${result.notices}건 · 선언 파일 ${result.checked}개 검사`) + (result.truncated ? ' · 파일이 많아 일부만 표시' : '');
  }
  async function loadDeps(g) {
    $('dependency-signals-summary').textContent = '의존성 변경을 확인하는 중…';
    $('dependency-signals-list').replaceChildren();
    $('dependency-signals-hint').hidden = true;
    try {
      renderDeps(await request('dependency-signals?' + new URLSearchParams({task}), undefined, g));
    } catch (error) {
      if (error !== stale) $('dependency-signals-summary').textContent = '의존성 변경 경고를 불러오지 못했습니다: ' + errText(error);
    }
  }
  // Drift check (adapters/drift_check.py): approved requirements vs this task's scoped diff.
  const DRIFT_STATE = {open: '열림', resolved: '코드에 반영함', accepted: '위험 수용', rebutted: '반박'}, DRIFT_SEVERITY = {high: '심각', medium: '보통', low: '낮음'};
  let driftTimer = null;
  async function loadDrift(g) {
    clearTimeout(driftTimer);
    try {
      const drift = await request('drift?' + new URLSearchParams({task}), undefined, g);
      const latest = drift.latest, list = $('drift-findings');
      $('drift-run').disabled = drift.running;
      $('drift-status').textContent = drift.running ? '드리프트 검사 중…' : drift.failure ? '최근 검사 실패: ' + drift.failure
        : latest ? `최근 검사 · ${latest.provider}${latest.model ? ' (' + latest.model + ')' : ''} · 파일 ${latest.files}개${latest.truncated ? ' (일부만 검사)' : ''} · 지적 ${latest.findings.length}건, 심각한 지적 ${latest.open_high}건 열림, 명세에 없는 동작 ${latest.reverse}건`
        : '아직 검사하지 않았습니다.';
      // Which acceptance criteria have a test named for them (counted from records, no AI).
      const cover = drift.criteria || {total: 0}, coverage = $('drift-criteria');
      coverage.hidden = !cover.total;
      // A snapshot holds at most 100 design criteria: the rest are counted, not hidden (T-173).
      coverage.textContent = !cover.total ? '' : `수용 기준 ${cover.total}개 중 ${cover.named}개에 확인 테스트가 지정됨` + (cover.omitted ? ` · 스냅샷에 담지 못한 기준 ${cover.omitted}개(설계 원문 참고)` : '') + (cover.unnamed.length ? ` · 지정 없음: ${cover.unnamed.slice(0, 8).join(', ')}${cover.unnamed.length > 8 ? ` 외 ${cover.unnamed.length - 8}개` : ''}` : '');
      // The project's drift gate (setup: 드리프트 검사): why publishing waits, or that it may go on.
      const gate = drift.gate || {state: 'off'}, banner = $('drift-gate');
      banner.hidden = gate.state === 'off'; banner.dataset.blocks = gate.blocks ? 'true' : 'false';
      banner.textContent = gate.state === 'off' ? '' : (gate.blocks ? '게시 차단: ' : gate.mode === 'block' ? '게시 가능: ' : '') + gate.message;
      list.replaceChildren();
      for (const f of latest?.findings || []) {
        const li = node('li', undefined, 'drift-finding'); li.dataset.severity = f.severity; li.dataset.state = f.state;
        li.append(node('strong', `${DRIFT_SEVERITY[f.severity]} · ${f.title}`), node('p', `${drift.categories[f.category] || f.category}${f.criterion_id ? ' · ' + f.criterion_id : f.requirement_id ? ' · ' + f.requirement_id : ''}${f.file ? ' · ' + f.file : ''} · ${DRIFT_STATE[f.state]}`, 'review-meta'), node('p', f.detail));
        if (f.note) li.append(node('p', '처리 메모: ' + f.note, 'review-meta'));
        const actions = node('div', undefined, 'drift-actions'), note = node('input'); note.placeholder = '처리 메모 (수용·반박은 필수)'; note.maxLength = 4000; note.setAttribute('aria-label', f.title + ' 처리 메모');
        const act = (label, state) => { const b = node('button', label, 'secondary'); b.type = 'button'; b.addEventListener('click', async () => {
          if ((state === 'accepted' || state === 'rebutted') && !note.value.trim()) { failure(new Error('수용·반박에는 이유를 적어주세요.')); return; }
          try { await request('drift-decision', {check_id: latest.id, finding_id: f.id, state, note: note.value}); loadDrift(generation); } catch (error) { failure(error); } }); return b; };
        if (f.state === 'open') actions.append(note, act('반영함', 'resolved'), act('위험 수용', 'accepted'), act('반박', 'rebutted'));
        else actions.append(act('다시 열기', 'open'));
        if (f.category === 'unspecified_behavior') { const link = node('a', '요구사항 변경 제안으로'); link.href = '/changes'; actions.append(link); }
        li.append(actions); list.append(li);
      }
      if (drift.running) driftTimer = setTimeout(() => loadDrift(generation), 4000);
    } catch (error) {
      if (error !== stale) $('drift-status').textContent = '드리프트 검사 상태를 불러오지 못했습니다: ' + errText(error);
    }
  }
  // safe-anything on this task's change (adapters/review_scan.py, T-63): warnings only, as text.
  const SCAN_ORDER = ['신규', '해소', '비교 확인 필요', '기존'], SCAN_SEVERITY = {critical: '매우 높음', high: '높음', medium: '중간', low: '낮음'};
  let scanTimer = null;
  async function loadScan(g, start) {
    clearTimeout(scanTimer);
    try {
      if (start) await request('security-scan-start', {}, g);
      const scan = await request('security-scan?' + new URLSearchParams({task}), undefined, g);
      $('scan-run').disabled = scan.state === 'running';
      $('scan-status').textContent = scan.state === 'running' ? '보안 검사 중… 변경 내용은 그대로 볼 수 있습니다.' : scan.state === 'idle' ? '아직 검사하지 않았습니다.' : '';
      const box = $('scan-modules'); box.replaceChildren();
      for (const [module, result] of Object.entries(scan.modules || {})) {
        const counts = SCAN_ORDER.map(c => `${c} ${(result.counts || {})[c] || 0}`).join(' · ');
        box.append(node('h3', `${module} · ${result.state}`), node('p', counts + (result.reason ? ' — ' + result.reason : ''), 'review-meta'));
        const list = node('ol', undefined, 'drift-findings');
        for (const item of (result.items || []).filter(i => i.class !== '기존').slice(0, 50)) {
          const li = node('li', undefined, 'drift-finding'); li.dataset.severity = item.severity;
          li.append(node('strong', `${item.class} · ${SCAN_SEVERITY[item.severity] || item.severity} · ${item.rule}`), node('p', `${item.path}:${item.line}${item.stage ? ' · ' + item.stage : ''}`, 'review-meta'));
          list.append(li);
        }
        box.append(list);
      }
      if (scan.state === 'running') scanTimer = setTimeout(() => loadScan(generation, false), 2000);
    } catch (error) { if (error !== stale) { $('scan-status').textContent = '보안 검사 결과를 받지 못했습니다(검토에는 영향 없음).'; } }
  }
  $('scan-run').addEventListener('click', () => { $('scan-run').disabled = true; loadScan(generation, true); });
  $('drift-run').addEventListener('click', async () => {
    $('drift-run').disabled = true;
    try { await request('drift-start', {}); loadDrift(generation); } catch (error) { $('drift-run').disabled = false; failure(error); }
  });
  let previewData = null, prepared = null, session = null, shot = null, element = null, relaunch = null;
  // Messages ending in "중…" mean the service or capture is still being prepared.
  // The capture summary on this line stays; only a progress message ('…중…') is cleared after a success.
  function clearProgress() { if ($('preview-status').textContent.endsWith('중…')) previewStatus(''); }
  function previewStatus(text) { $('preview-status').textContent = text; DevRosterProgress.busyAfter($('preview-status'), text.endsWith('중…'), '미리보기 준비 중'); }
  async function loadPreview(g) {
    try {
      previewData = await request('preview?' + new URLSearchParams({task}), undefined, g);
    } catch (error) { if (error !== stale) { $('preview-section').hidden=false;$('preview-empty').hidden=false;$('preview-empty').textContent='미리보기 정보를 불러오지 못했습니다. 새로고침 후 다시 확인해주세요.';$('preview-prepare').hidden=true;previewStatus('미리보기 정보를 불러오지 못했습니다: ' + errText(error)); } return; }
    $('preview-section').hidden = false;
    const services = previewData.services;
    $('preview-empty').hidden = services.length > 0;
    $('preview-prepare').hidden = !services.length;
    $('preview-service').replaceChildren(...services.map(s => new Option(`${s.id} · ${s.origin}`, s.id)));
    const active = previewData.sessions.filter(s => s.state === 'active');
    session = active.length ? active[0] : null;
    $('preview-session').hidden = !session;
    if (session) $('preview-session-text').textContent = `연결됨 · ${session.origin} · 세션 ${session.generation}${session.owned ? ' · 이 화면이 시작한 서비스 · 캡처·코멘트·결정을 30분 동안 하지 않으면 자동 종료' : ' · 기존 실행 서비스(종료하지 않음)'}${(session.isolation_notes || []).length ? ' · 격리 참고: ' + session.isolation_notes.join(' / ') : ''}`;
    // T-47: the service this screen started ended as idle; "다시 켜기" goes through the same check as a first start.
    const last = previewData.sessions[0];
    relaunch = !session && last && last.ended_message && services.some(s => s.id === last.service) ? last.service : null;
    $('preview-restart').hidden = !relaunch;
    const ending = !session && last && last.state === 'ending';
    if (ending) { previewStatus('이 화면이 시작한 서비스를 종료하는 중…'); setTimeout(() => { if (g === generation) loadPreview(g).catch(() => {}); }, 1000); }
    else if ($('preview-status').textContent === '이 화면이 시작한 서비스를 종료하는 중…') previewStatus('');  // ended without a reason to show
    if (!session && previewData.sessions[0] && previewData.sessions[0].process_lost) previewStatus('DevRoster가 다시 시작되어 이전에 시작한 미리보기 서비스가 종료되었습니다. 서비스를 다시 시작해주세요.');
    if (!previewData.browser_available && !ending) previewStatus((previewData.browser_reason || '설치된 브라우저 실행기가 설정되지 않아 캡처할 수 없습니다.') + ' 변경 검토와 Studio 목업 검토는 계속 사용할 수 있습니다.');
    if (relaunch) previewStatus(last.ended_message + (previewData.browser_available ? '' : ' 캡처하려면 설치된 브라우저 실행기도 설정해주세요.'));
    threadList($('preview-threads'), previewData.threads, '아직 화면 코멘트가 없습니다.', thread => node('span', `${thread.anchor.path} · ${thread.anchor.element.testid || thread.anchor.element.text || thread.anchor.element.path}`, 'review-meta'));
    $('preview-decisions').replaceChildren(...previewData.decisions.map(d => node('p', `${d.decision === 'approved' ? '화면 확정' : '수정 요청'} · ${d.actor} · ${d.current ? '최신 캡처 기준' : '이전 캡처 기준 (현재 결정 아님)'}${d.design ? ' · 비교한 확정 디자인 ' + d.design.approval_id.slice(0, 12) : ''}${d.note ? ' · ' + d.note : ''}`, 'review-meta')));
    const latest = previewData.captures.find(c => c.current);
    if (latest && (!shot || shot.id !== latest.id)) showCapture(await request('preview-detail?' + new URLSearchParams({task, capture: latest.id}), undefined, g));
    else if (!latest) { shot = null; $('preview-capture-view').hidden = true; compareShot(null); }
  }
  // T-28 4/4: approved designs frozen in this task, shown beside the latest capture.
  const DESIGN_RECOVERY = '확정 디자인 기록 또는 이미지가 승인 뒤에 바뀌었거나 없습니다. 참고 자료 화면에서 다시 확정한 뒤 새 작업을 승인해주세요.';
  let designs = [];
  async function loadDesigns(g) {
    designs = [];
    $('preview-design').hidden = true;
    $('preview-decision-design-label').hidden = true;
    let result;
    try { result = await request('designs?' + new URLSearchParams({task}), undefined, g); } catch (error) { return; }  // display only; decisions are checked by the server
    designs = result.designs || [];
    if (!designs.length) return;
    const options = [];
    for (const design of designs) {
      const label = `${design.screens.length ? design.screens.join(', ') : '화면 연결 없음'} · ${design.provider} · ${design.content_digest.slice(0, 12)}`;
      if (design.status !== 'ok' || !design.images.length) {
        const option = new Option(label + (design.status !== 'ok' ? ' · 손상' : ' · 이미지 없음'), design.id + ':');
        options.push(option);
        continue;
      }
      design.images.forEach((name, i) => options.push(new Option(label + (design.images.length > 1 ? ` · 이미지 ${i + 1}` : ''), design.id + ':' + name)));
    }
    $('preview-design-select').replaceChildren(...options);
    $('preview-design').hidden = false;
    showDesign();
  }
  function selectedDesign() {
    const [id, name] = ($('preview-design-select').value || ':').split(':');
    const design = designs.find(d => d.id === id);
    return design ? {design, name} : null;
  }
  function showDesign() {
    const picked = selectedDesign(), image = $('preview-design-image'), warning = $('preview-design-warning');
    const usable = Boolean(picked && picked.design.status === 'ok' && picked.name);
    warning.hidden = !picked || usable;
    warning.textContent = !picked || usable ? '' : picked.design.status !== 'ok' ? DESIGN_RECOVERY : '이 확정 디자인에는 화면 이미지가 없습니다. 구조로만 비교합니다.';
    $('preview-design-width').disabled = !usable;
    $('preview-decision-design-label').hidden = !usable;
    image.hidden = !usable;
    if (!usable) { globalThis.DevRosterUI.releaseImage(image); $('preview-design-meta').textContent = ''; return; }
    const option = $('preview-design-select').selectedOptions[0];
    image.alt = '확정 디자인: ' + option.textContent;
    globalThis.DevRosterUI.blobImage(image, '/api/review/design-image?' + new URLSearchParams({task, approval: picked.design.id, name: picked.name})).then(shown => { if (shown === false) designImageFailed(); });
    $('preview-design-meta').textContent = `출처 ${picked.design.provider} · digest ${picked.design.content_digest.slice(0, 12)} · 승인 ID ${picked.design.id.slice(0, 12)}`;
  }
  $('preview-design-select').addEventListener('change', showDesign);
  function designImageFailed() {
    $('preview-design-image').hidden = true;
    $('preview-design-warning').textContent = '확정 디자인 이미지를 불러오지 못했습니다. ' + DESIGN_RECOVERY;
    $('preview-design-warning').hidden = false;
    $('preview-design-width').disabled = true;
    $('preview-decision-design-label').hidden = true;
  }
  $('preview-design-image').addEventListener('error', () => { if ($('preview-design-image').getAttribute('src')) designImageFailed(); });
  $('preview-design-width').addEventListener('click', () => {
    const width = $('preview-design-image').naturalWidth;
    if (!width) { previewStatus('디자인 이미지를 불러온 뒤 다시 눌러주세요.'); return; }
    const value = Math.min(1920, Math.max(320, width));
    $('preview-width').value = String(value);
    previewStatus(`캡처 너비를 ${value}px로 맞췄습니다. 디자인 이미지를 2배 배율로 내보냈다면 절반 폭(${Math.max(320, Math.round(width / 2))}px)으로 캡처하세요.`);
  });
  const CAPTURE_UNREADABLE = '캡처 이미지를 불러오지 못했습니다. 화면을 새로고침하거나 새로 캡처하세요.';
  function compareShot(manifest) {
    const image = $('preview-compare-shot');
    image.hidden = !manifest;
    $('preview-compare-empty').hidden = Boolean(manifest);
    if (!manifest) { globalThis.DevRosterUI.releaseImage(image); image.alt = ''; return; }
    globalThis.DevRosterUI.blobImage(image, '/api/review/preview-screenshot?' + new URLSearchParams({task, capture: manifest.id})).then(shown => { if (shown === false) { image.hidden = true; previewStatus(CAPTURE_UNREADABLE); } });
    image.alt = `${manifest.path} 구현 캡처 (${manifest.viewport.width}×${manifest.viewport.height})`;
  }
  function showCapture(manifest) {
    shot = manifest;
    compareShot(manifest);
    element = null;
    $('preview-comment').hidden = true;
    $('preview-capture-view').hidden = false;
    // The picture and its boxes go together: an unreadable picture hides both (the element list stays).
    $('preview-image').hidden = $('preview-overlay').hidden = false;
    globalThis.DevRosterUI.blobImage($('preview-image'), '/api/review/preview-screenshot?' + new URLSearchParams({task, capture: manifest.id})).then(shown => { if (shown === false && shot === manifest) { $('preview-image').hidden = $('preview-overlay').hidden = true; previewStatus(CAPTURE_UNREADABLE); } });
    $('preview-image').alt = `${manifest.path} 화면 캡처 (${manifest.viewport.width}×${manifest.viewport.height})`;
    const overlay = $('preview-overlay'), list = $('preview-elements');
    overlay.replaceChildren();
    list.replaceChildren();
    for (const item of manifest.elements) {
      const label = item.testid || item.text || item.path;
      const choose = () => selectElement(item);
      const hit = node('button', undefined, 'preview-hit');
      hit.type = 'button';
      hit.tabIndex = -1;
      hit.setAttribute('aria-hidden', 'true');
      Object.assign(hit.style, {left: item.rect.x / manifest.viewport.width * 100 + '%', top: item.rect.y / manifest.viewport.height * 100 + '%', width: item.rect.width / manifest.viewport.width * 100 + '%', height: item.rect.height / manifest.viewport.height * 100 + '%'});
      hit.addEventListener('click', choose);
      overlay.append(hit);
      const button = node('button', `${item.tag}${item.testid ? ' · ' + item.testid : ''} · ${label}`, 'secondary');
      button.type = 'button';
      button.dataset.index = item.index;
      button.addEventListener('click', choose);
      list.append(button);
    }
    renderConsole(manifest);
    const errors = Array.isArray(manifest.console) ? ` · 콘솔 오류 ${manifest.console_total || 0}개` : ' · 콘솔 오류 수집 전 캡처';
    previewStatus(`캡처 ${new Date(manifest.created_at * 1000).toLocaleString('ko-KR')} · ${manifest.path} · 요소 ${manifest.elements.length}개${manifest.blocked_origins.length ? ' · 차단한 외부 요청 ' + manifest.blocked_origins.length + '개' : ''}${errors}`);
  }
  // T-18: the page's own text, shown as plain text only (no HTML, no links).
  function renderConsole(manifest) {
    const box = $('preview-console'), list = $('preview-console-list');
    list.replaceChildren();
    if (box.dataset.capture !== manifest.id) { box.open = false; box.dataset.capture = manifest.id; }  // a new capture starts closed
    if (!Array.isArray(manifest.console)) { box.hidden = true; return; }
    box.hidden = false;
    $('preview-console-summary').textContent = `브라우저 콘솔 오류 ${manifest.console_total || 0}개` + (manifest.console_truncated ? ` (일부만 표시: ${manifest.console.length}종)` : '');
    if (!manifest.console.length) { list.append(node('li', '오류가 없었습니다.')); return; }
    for (const row of manifest.console) {
      const item = node('li');
      item.append(node('strong', (row.kind === 'exception' ? '처리되지 않은 예외' : '콘솔 오류') + (row.count > 1 ? ` × ${row.count}` : '')), node('code', row.text));
      if (row.source) item.append(node('small', row.source));
      list.append(item);
    }
  }
  function selectElement(item) {
    element = item;
    for (const el of document.querySelectorAll('#preview-elements button, .preview-hit')) el.setAttribute('aria-pressed', 'false');
    for (const el of document.querySelectorAll(`#preview-elements button[data-index="${item.index}"]`)) el.setAttribute('aria-pressed', 'true');
    $('preview-overlay').children[shot.elements.indexOf(item)]?.setAttribute('aria-pressed', 'true');
    $('preview-anchor').textContent = `선택한 요소: ${item.testid || item.text || item.path}`;
    $('preview-comment').hidden = false;
    $('preview-body').focus();
  }
  // The preview panel is redrawn after an action (forms hide, the session block may go): focus lost
  // with the pressed control goes back to the nearest remaining part of the preview (holdFocus).
  async function previewAction(action, payload, success, form) {
    const restore = globalThis.DevRosterUI?.holdFocus ? globalThis.DevRosterUI.holdFocus(document.activeElement, ['#preview-path', '#preview-prepare button[type=submit]']) : () => {};
    try {
      const result = await request(action, payload);
      cleared(form);
      if (success) success(result);
      await loadPreview(generation);
    } catch (error) {
      failure(error, form);
      if (error && error.status === 409) await loadPreview(generation).catch(() => {});  // ended meanwhile (T-47): show it
    }
    finally { restore(); }
  }
  async function load(keepFile = false) {
    if (!task) { $('review-empty').hidden = false; return; }
    const g = ++generation;
    syncDecision('검증 근거를 확인하는 중입니다.');
    $('review-error').hidden = true;
    $('review-empty').hidden = true;
    $('review-loading').hidden = false;
    notice('');
    try {
      data = await request('bootstrap?' + new URLSearchParams({task}), undefined, g);
      token = data.token;
      $('review-task').textContent = `${data.task.id} · ${data.task.title}`;
      document.querySelector('.review-task-switch').open=false;$('review-layout').hidden = false; $('review-screen-tab').disabled=false;reviewTabs?.refresh();
      $('refresh').hidden = false;
      if (!data.complete) notice('변경 내용이 검토 한도(파일 100개·1MiB)를 넘어 일부만 표시합니다. 이 상태에서는 승인할 수 없습니다.');
      if (!keepFile) selected = null;
      signalCounts = new Map();
      renderFiles();
      renderThreads();
      renderDecisions();
      loadEvidence(g);
      loadSignals(g);
      loadDeps(g);
      loadDrift(g);
      loadScan(g, true);
      loadPreview(g);
      loadDesigns(g);
      const first = data.modules.flatMap(m => m.files.map(f => [m.id, f.stage, f.path]))[0];
      if (selected) openFile(selected.module, selected.stage, selected.path);
      else if (first) openFile(...first);
      else { openSeq++; $('diff-title').textContent = '변경 내용 없음'; $('diff-badge').replaceChildren(); $('diff-meta').textContent = ''; $('diff-body').replaceChildren(); }
    } catch (error) {
      $('review-layout').hidden = true;$('review-screen-tab').disabled=true;reviewTabs?.refresh();
      openSeq++; $('diff-badge').replaceChildren();
      failure(error);
    } finally {
      if (g === generation) $('review-loading').hidden = true;
    }
  }
  syncDecision();
  $('task-form').addEventListener('submit', event => {
    event.preventDefault();
    task = $('task-input').value.trim();
    history.replaceState(null, '', '?' + new URLSearchParams({task}));
    load();
  });
  $('refresh').addEventListener('click', () => load(true));
  $('comment-cancel').addEventListener('click', () => { $('comment-form').hidden = true; anchor = null; });
  $('comment-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (!anchor) return;
    // The comment form is hidden when the file is drawn again: focus goes back to the diff.
    const restore = globalThis.DevRosterUI?.holdFocus ? globalThis.DevRosterUI.holdFocus(document.activeElement, ['#diff-body']) : () => {};
    try {
      await request('comment', Object.assign({body: $('comment-body').value, review_digest: data.review_digest}, anchor));
      $('comment-body').value = '';
      await load(true);
      cleared(event.target);
      done('코멘트를 남겼습니다.');
    } catch (error) { failure(error, event.target); }
    finally { restore(); }
  });
  $('decision-form').addEventListener('submit', async event => {
    event.preventDefault();
    const decision = new FormData(event.target).get('decision');
    if(decision==='approved'&&approvalReason){failure(new Error(approvalReason),event.target);return;}
    try {
      await request('decision', {decision, note: $('decision-note').value, review_digest: data.review_digest});
      $('decision-note').value = '';
      await load(true);
      cleared(event.target);
      // The submit button is disabled while the evidence reloads, which drops focus to the page.
      // The decision controls are locked again while the evidence reloads (after this point too),
      // which drops focus to the page: keep it on the decision form itself, which stays usable.
      if (document.activeElement === document.body || event.target.contains(document.activeElement) && document.activeElement.disabled) { event.target.tabIndex = -1; event.target.focus({preventScroll: true}); }
      done(decision === 'approved' ? '현재 변경 내용에 대한 승인을 기록했습니다.' : '수정 요청을 기록했습니다.');
    } catch (error) { failure(error, event.target); }
  });
  $('preview-prepare').addEventListener('submit', async event => {
    event.preventDefault();
    try {
      prepared = await request('preview-prepare', {service: $('preview-service').value});
      $('preview-command').textContent = `실행 명령: ${prepared.service.argv.join(' ') || '(등록되지 않음)'} · 폴더: ${prepared.service.module}/${prepared.service.cwd} · 주소: ${prepared.service.origin} · 현재 ${prepared.running ? '실행 중' : '실행되지 않음'}. ${prepared.notice}`;
      $('preview-confirm').hidden = false;
      if (relaunch === prepared.service.id) $('preview-start').querySelector('input[value=launch]').checked = true;
    } catch (error) { failure(error); }
  });
  $('preview-restart').addEventListener('click', () => {
    if (!relaunch) return;
    $('preview-service').value = relaunch;
    $('preview-prepare').requestSubmit();
  });
  $('preview-start').addEventListener('submit', event => {
    event.preventDefault();
    if (!prepared) return;
    const mode = new FormData(event.target).get('mode');
    previewStatus(mode === 'launch' ? '서비스를 시작하고 준비 상태를 확인하는 중…' : '서비스에 연결하는 중…');
    previewAction('preview-start', {service: prepared.service.id, mode, confirm_digest: prepared.confirm_digest}, () => { $('preview-confirm').hidden = true; done('미리보기 서비스에 연결했습니다.'); previewStatus('화면 경로를 입력해 캡처하세요.'); });
  });
  $('preview-capture').addEventListener('submit', event => {
    event.preventDefault();
    if (!session) return;
    previewStatus('화면을 캡처하는 중…');
    previewAction('preview-capture', {session_id: session.id, generation: session.generation, path: $('preview-path').value, viewport: {width: Number($('preview-width').value), height: Number($('preview-height').value)}}, result => { if (result.available) showCapture(result); else previewStatus(result.reason); });
  });
  $('preview-stop').addEventListener('click', () => { if (session) previewAction('preview-stop', {session_id: session.id}, () => { previewStatus(''); done('미리보기 연결을 종료했습니다.'); }); });
  $('preview-comment').addEventListener('submit', event => {
    event.preventDefault();
    if (!shot || !element) return;
    previewAction('preview-comment', {capture_id: shot.id, element: element.index, body: $('preview-body').value}, () => { $('preview-body').value = ''; $('preview-comment').hidden = true; clearProgress(); done('화면 코멘트를 남겼습니다.'); }, event.target);
  });
  $('preview-decision').addEventListener('submit', event => {
    event.preventDefault();
    if (!shot) { previewStatus('먼저 화면을 캡처해주세요.'); return; }
    const decision = new FormData(event.target).get('screen-decision');
    const picked = selectedDesign();
    const compared = !$('preview-decision-design-label').hidden && $('preview-decision-design').checked && picked && picked.name ? {design: {approval_id: picked.design.id, name: picked.name}} : {};
    previewAction('preview-decision', {capture_id: shot.id, decision, note: $('preview-note').value, ...compared}, () => { $('preview-note').value = ''; clearProgress(); done(decision === 'approved' ? '최신 캡처 기준으로 화면을 확정했습니다.' : '화면 수정 요청을 기록했습니다.'); }, event.target);
  });
  // T-24 K12: shared tabs; the two views switch by body[data-review-view] (no panel ids).
  document.body.dataset.reviewView='code';
  reviewTabs = globalThis.DevRosterUI.tabs($('review-tabs'), choice => { document.body.dataset.reviewView = choice.id === 'review-screen-tab' ? 'screen' : 'code'; });
  task = new URLSearchParams(location.search).get('task') || '';
  $('task-input').value = task;
  load();
})();
