/* Common accessible navigation. External contents never populate this menu.
   Layout: ≥1440 full sidebar · 1024–1439 icon rail (tooltips) · ≤1023 drawer opened by #app-menu-toggle.
   The page's own header.app-header becomes the sticky top bar (section / page, page actions). */
(() => {
  'use strict';
  if (document.getElementById('app-menu-toggle')) return;
  const brand = globalThis.AppBrand;
  const productName = brand?.name || '작업 공간';
  const tagline = brand?.tagline || '기획부터 개발·검증까지';
  const make = (tag, text, cls) => { const node = document.createElement(tag); if (text) node.textContent = text; if (cls) node.className = cls; return node; };
  // Supplied Feather v4.29.2 symbols live in the existing same-origin SVG asset.
  const icon = name => {
    if (!document.createElementNS) return null;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', 'app-nav-icon');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '/brand-mark.svg#nav-' + name); svg.append(use); return svg;
  };
  const iconNames = { '/home': 'home', '/studio': 'file-text', '/workflows': 'git-branch', '/agent': 'terminal', '/usage': 'bar-chart-2', '/review': 'check-square', '/source': 'search', '/traceability': 'list', '/deliverables': 'download', '/changes': 'edit-3', '/setup': 'settings', '/ai': 'sliders', '/integrations': 'link', '/references': 'image', '/wiki': 'archive', '/messengers': 'message-square', '/settings': 'settings' };
  // T-24 (D-28): groups by scope — this project's work, this project's settings, all projects.
  const sections = [
    ['홈', ['/home', '프로젝트 홈', '준비 상태와 다음 할 일']],
    ['기획', ['/studio', 'Studio', '기획서·명세서·화면 검토']],
    ['개발', ['/agent', '작업실', '작업 현황 확인과 실행'], ['/review', '변경 검토', '코드·화면 검토와 결정'], ['/traceability', '요구사항', '근거 연결과 요구사항 변경'], ['/deliverables', '납품 문서', '산출물 초안·결과서 내려받기'], ['/wiki', '위키 승인', '재발 방지·테스트 지식 검토'], ['/source', '소스 탐색', '읽기 전용 원문과 관계'], ['/usage', '사용량·진행', '토큰·예상 비용·작업 진행']],
    ['이 프로젝트 설정', ['/setup', '프로젝트 설정', '폴더·사용할 AI·개발 환경'], ['/workflows', '개발 흐름 정의', '프리셋과 단계 편집'], ['/integrations', '외부 도구 연결', 'MCP·인증·연결 검사'], ['/references', '화면 참고 자료', 'Stitch·Figma 원본과 확정 디자인']],
    ['모든 프로젝트 공통', ['/ai', 'AI 도구', '로그인·모델·API 키'], ['/settings', '공통 설정', '공통 기본값·연결·저장 위치'], ['/messengers', '메신저', '슬랙 요청·승인 연결']]
  ];
  // Pages without their own item: the standalone dashboard (작업실) and requirement changes (요구사항 탭).
  const aliases = { '/dashboard': '/agent', '/changes': '/traceability' };
  const rawPath = (globalThis.location?.pathname || '').replace(/\/$/, '');
  const currentPath = aliases[rawPath] || rawPath;
  const toggle = make('button', undefined, 'app-menu-toggle'); toggle.id = 'app-menu-toggle'; toggle.type = 'button';
  const toggleIcon = icon('menu'); if (toggleIcon) toggle.append(toggleIcon); else toggle.textContent = '☰';
  toggle.setAttribute('aria-label', '전체 메뉴 열기'); toggle.setAttribute('aria-expanded', 'false'); toggle.setAttribute('aria-controls', 'app-menu');
  const backdrop = make('div', undefined, 'app-menu-backdrop'); backdrop.hidden = true;
  const panel = make('aside', undefined, 'app-menu'); panel.id = 'app-menu'; panel.setAttribute('aria-label', '전체 메뉴');
  const heading = make('div', undefined, 'app-menu-heading');
  const home = make('div', undefined, 'app-brand');
  if (brand?.logo) { const logo = document.createElement('img'); logo.src = brand.logo; logo.alt = ''; logo.className = 'brand-mark'; home.append(logo); }
  else { const mark = make('span', 'D', 'brand-mark'); mark.setAttribute('aria-hidden', 'true'); home.append(mark); }
  const names = make('span', undefined, 'app-brand-text'); names.append(make('strong', productName), make('small', tagline)); home.append(names);
  const close = make('button', undefined, 'app-menu-close'); close.type = 'button'; close.setAttribute('aria-label', '메뉴 닫기');
  const closeIcon = icon('x'); if (closeIcon) close.append(closeIcon); else close.textContent = '×';
  heading.append(home, close); panel.append(heading);
  const nav = make('nav'); nav.setAttribute('aria-label', '빠른 이동');
  let currentSection = '', currentTitle = '';
  for (const [label, ...links] of sections) {
    nav.append(make('h2', label));
    for (const [href, title, description] of links) {
      const link = make('a'); link.href = href; link.setAttribute('data-tip', title); link.setAttribute('data-tip-pos', 'right');
      const mark = icon(iconNames[href]); if (mark) link.append(mark);
      const text = make('span', undefined, 'app-nav-text'); text.append(make('span', title), make('small', description)); link.append(text);
      if (currentPath === href) { link.setAttribute('aria-current', 'page'); currentSection = label; currentTitle = title; }
      nav.append(link);
    }
  }
  panel.append(nav);
  document.body.classList.add('app-shell');
  // Desktop (≥1024): sidebar or rail, collapsible to give the work area full width. Narrow: modal drawer.
  const desktopQuery = globalThis.matchMedia?.('(min-width:1024px)');
  const isDrawer = () => Boolean(desktopQuery) && !desktopQuery.matches;
  let prior = null;
  function setToggle(expanded) {
    toggle.setAttribute('aria-expanded', String(expanded));
    toggle.setAttribute('aria-label', expanded ? '전체 메뉴 닫기' : '전체 메뉴 열기');
  }
  function sync() {
    const drawer = isDrawer();
    panel.setAttribute('role', drawer ? 'dialog' : 'navigation');
    document.body.classList.remove('app-menu-open', 'app-nav-collapsed');
    backdrop.hidden = true;
    if (drawer) { panel.setAttribute('aria-modal', 'true'); panel.hidden = true; setToggle(false); }
    else { panel.removeAttribute?.('aria-modal'); panel.hidden = false; setToggle(true); }
  }
  function open() {
    prior = document.activeElement; panel.hidden = false; setToggle(true);
    if (isDrawer()) { backdrop.hidden = false; document.body.classList.add('app-menu-open'); close.focus?.(); }
    else document.body.classList.remove('app-nav-collapsed');
  }
  function shut() {
    panel.hidden = true; backdrop.hidden = true; setToggle(false);
    if (isDrawer()) { document.body.classList.remove('app-menu-open'); (prior || toggle).focus?.(); }
    else { document.body.classList.add('app-nav-collapsed'); toggle.focus?.(); }
  }
  toggle.onclick = () => panel.hidden ? open() : shut(); close.onclick = shut; backdrop.onclick = shut;
  panel.addEventListener('keydown', event => {
    if (event.key === 'Escape' && isDrawer()) { event.preventDefault(); shut(); return; }
    if (event.key === 'Tab' && isDrawer()) {
      const items = [...panel.querySelectorAll('button,a')];
      const first = items[0], last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  desktopQuery?.addEventListener?.('change', sync);
  const header = document.querySelector('body > .app-header');
  if (brand?.name && header?.dataset?.pageTitle) { document.title = header.dataset.pageTitle + ' · ' + productName; }
  document.querySelectorAll?.('[data-brand-name]')?.forEach(el => { el.textContent = productName; });
  if (header) {
    const identity = make('div', undefined, 'app-header-identity');
    const crumbs = make('div', undefined, 'app-crumbs');
    if (currentSection) { crumbs.append(make('span', currentSection, 'app-crumb-section')); const sep = make('span', '/', 'app-crumb-sep'); sep.setAttribute('aria-hidden', 'true'); crumbs.append(sep); }
    crumbs.append(make('span', currentTitle || header.dataset.pageTitle || '개발 작업 공간', 'app-crumb-page'));
    identity.append(toggle, crumbs);
    header.prepend(identity);
  } else {
    toggle.classList.add('app-menu-floating');
    document.body.append(toggle);
  }
  document.body.append(backdrop, panel);
  const main = document.querySelector('body > main');
  if (main) {
    if (!main.id) main.id = 'app-main-content';
    main.tabIndex = -1;
    const skip = make('a', '본문으로 건너뛰기', 'app-skip-link');
    skip.href = '#' + main.id;
    skip.addEventListener('click', event => { event.preventDefault(); main.focus(); main.scrollIntoView({ block: 'start' }); });
    document.body.insertBefore(skip, document.body.firstChild);
  }
  if (header) { const syncHeader = () => document.documentElement.style.setProperty('--app-header-height', header.getBoundingClientRect().height + 'px'); syncHeader(); if (typeof ResizeObserver !== 'undefined') new ResizeObserver(syncHeader).observe(header); window.addEventListener('resize', syncHeader); }
  // The running app keeps its old code after a pull or an upgrade; ask for a restart.
  // A double-clicked app has no terminal to stop it from: offer 앱 종료 in the menu. Only on the full
  // status (T-182 D22): a tab without this port's key gets the open answer and could not quit anyway.
  const addQuit = () => {
    if (document.getElementById('app-quit')) return;
    const quit = make('button', undefined, 'app-menu-quit'); quit.id = 'app-quit'; quit.type = 'button'; quit.setAttribute('data-tip', '앱 종료'); quit.setAttribute('data-tip-pos', 'right');
    const quitIcon = icon('x'); if (quitIcon) quit.append(quitIcon); quit.append(make('span', '앱 종료', 'app-nav-text'));
    quit.addEventListener('click', async () => {
      const UI = globalThis.DevRosterUI;
      const ok = UI ? await UI.confirmAction('DevRoster를 종료할까요?', '진행 중인 AI 실행이 있으면 멈춥니다. 다시 쓰려면 앱을 다시 실행하세요.', '종료', { danger: true }) : globalThis.confirm?.('DevRoster를 종료할까요?');
      if (!ok) return;
      // T-182 D19: the closing screen only after the server said it stops (200 comes before it does).
      let response = null, answer = {};
      try { response = await fetch('/api/app/quit', { method: 'POST', headers: { 'X-DevRoster-Action': 'quit' } }); answer = await response.json().catch(() => ({})); } catch { /* not reached: shown below */ }
      if (!response?.ok) {
        const text = answer.code === 'session_required' ? (answer.error || 'DevRoster 앱에서 화면을 다시 열어주세요.') + ' 다시 연 화면에서 종료하세요.' : response ? (answer.error || '앱을 종료하지 못했습니다.') : '서버에 연결하지 못해 종료하지 못했습니다. 앱이 이미 멈췄다면 이 탭을 닫아도 됩니다.';
        UI?.toast(text, { type: 'error' });
        return;
      }
      const done = make('main', undefined, 'app-quit-done'); done.append(make('h1', 'DevRoster를 종료했습니다'), make('p', '이 탭을 닫아도 됩니다. 다시 쓰려면 DevRoster 앱을 실행하세요.'));
      document.body.replaceChildren(done);
    });
    panel.append(quit);
  };
  // D-20: the server learns about unreadable values in the background after a screen request,
  // so look again a little later instead of only once per page.
  function secretsNotice(status) { if (!status?.secrets_incomplete || document.getElementById('app-secrets-notice')) return; const notice = make('div', undefined, 'app-restart-notice'); notice.id = 'app-secrets-notice'; notice.setAttribute('role', 'status'); const link = make('a', 'AI·환경 설정에서 다시 입력'); link.href = '/setup'; notice.append('OS 보안 저장소에서 읽지 못한 값이 있어 화면에서 비밀값이 가려지지 않을 수 있습니다. AI 실행·게시·백업 등은 다시 입력할 때까지 멈춥니다(devroster doctor에서 이름 확인). ', link); document.body.insertBefore(notice, document.body.firstChild); }
  // T-27: values never classified whose name does not look secret are not masked when sent to AI
  // tools, commits and PRs; point to the setup step that classifies them.
  function classifyNotice(status) { if (!status?.environment_unclassified || currentPath === '/setup' || document.getElementById('app-classify-notice')) return; const notice = make('div', undefined, 'app-restart-notice'); notice.id = 'app-classify-notice'; notice.setAttribute('role', 'status'); const link = make('a', '환경변수 분류하기'); link.href = '/setup'; notice.append('환경변수가 아직 비밀값/일반 설정으로 분류되지 않아, 이름만으로 비밀값인지 알 수 없는 값은 AI·커밋·PR로 보낼 때 가려지지 않습니다. ', link); document.body.insertBefore(notice, document.body.firstChild); }
  // Ask again after 3 s and 12 s, and every 5 s while the server says a check is still running
  // (a locked keychain can take tens of seconds), for at most 2 minutes; a failed request retries.
  // T-182 D45: what the app's start said about an upgrade, on top of every screen until closed in this tab.
  function upgradeNotice(status) {
    const lines = Array.isArray(status?.notices) ? status.notices.filter(line => typeof line === 'string' && line) : [];
    const text = lines.join('\n');
    let closed = '';
    try { closed = sessionStorage.getItem('devroster-upgrade-closed') || ''; } catch { /* storage off: show it */ }
    if (!lines.length || closed === text || document.getElementById('app-upgrade-notice')) return;
    const notice = make('div', undefined, 'app-restart-notice app-upgrade-notice'); notice.id = 'app-upgrade-notice'; notice.setAttribute('role', 'status');
    for (const line of lines) notice.append(make('p', line));
    const close = make('button', '안내 닫기'); close.type = 'button';
    close.addEventListener('click', () => {
      try { sessionStorage.setItem('devroster-upgrade-closed', text); } catch { /* storage off: closed until reload */ }
      notice.remove();
      document.querySelector('header a[href], header button, main a[href], main button')?.focus();
    });
    notice.append(close);
    const skip = document.querySelector('body > .app-skip-link');  // the skip link stays the first Tab stop
    document.body.insertBefore(notice, skip ? skip.nextSibling : document.body.firstChild);
  }
  function recheckSecrets(delays, started = Date.now()) { if (document.getElementById('app-secrets-notice') || Date.now() - started > 120000) return; const [next, ...rest] = delays.length ? delays : [5000]; setTimeout(() => fetch('/api/app/status').then(r => r.ok ? r.json() : null).then(status => { secretsNotice(status); if (rest.length || !status || status.secrets_checking) recheckSecrets(rest, started); }).catch(() => recheckSecrets(rest, started)), next); }
  if (typeof fetch === 'function') { fetch('/api/app/status').then(r => r.ok ? r.json() : null).then(status => { if (status?.can_quit && 'workspace_trusted' in status) addQuit(); if (status && status.workspace_trusted === false && !document.getElementById('app-trust-notice') && currentPath !== '/setup') { const notice = make('div', undefined, 'app-restart-notice'); notice.id = 'app-trust-notice'; notice.setAttribute('role', 'status'); const link = make('a', '설정 확인 후 신뢰'); link.href = '/setup#trust'; notice.append('이 프로젝트의 DevRoster 설정은 저장소와 함께 받은 것이라, 신뢰하기 전에는 설정의 명령을 실행하지 않습니다. ', link); document.body.insertBefore(notice, document.body.firstChild); } secretsNotice(status); classifyNotice(status); upgradeNotice(status); recheckSecrets([3000, 12000]); if (!status?.restart_required || document.getElementById('app-restart-notice')) return; const notice = make('div', 'DevRoster 코드가 바뀌었습니다. 앱을 종료하고 다시 실행해야 새 코드가 적용됩니다.', 'app-restart-notice'); notice.id = 'app-restart-notice'; notice.setAttribute('role', 'status'); document.body.insertBefore(notice, document.body.firstChild); }).catch(() => recheckSecrets([3000, 12000])); }
  // T-197: launchd override notices not marked seen, asked while the page is visible (every 30 s and
  // on coming back). A server without the route (the read-only dashboard command) answers 404: asking
  // stops, silently; any other failed answer waits for the next round. Names come from the record
  // (any process could have chosen them): text only.
  function launchdNotices() {
    const UI = globalThis.DevRosterUI;
    let round = 0, inflight = -1, shown = '', drawn = '', stopped = false, timer = 0, posting = false;
    const WAIT = 20000;  // an answer that never ends (headers sent, body not) is given up: the next round asks
    const timed = (url, options = {}) => {
      const control = new AbortController(), cut = setTimeout(() => control.abort(), WAIT);
      return { cut, request: fetch(url, { ...options, signal: control.signal }) };
    };
    const more = count => count > 0 ? `확인하지 않은 알림 ${count}건이 더 있습니다(확인함을 누르면 이어서 보입니다).` : '';
    const onShow = () => { if (document.visibilityState === 'visible') ask(); };
    const stop = () => { stopped = true; clearInterval(timer); document.removeEventListener('visibilitychange', onShow); };
    const item = value => value && Number.isInteger(value.seq) && typeof value.title === 'string' && Array.isArray(value.lines)
      && value.lines.every(line => typeof line === 'string') && (value.command == null || typeof value.command === 'string');
    const valid = data => data && typeof data.epoch === 'string' && Array.isArray(data.notices) && data.notices.every(item) && Number.isInteger(data.more) && typeof data.stamp === 'string';
    // Focus leaves a box being removed only from inside it (or, after 확인함, from the body the disabled button left).
    const away = (box, pressed = false) => { if (box && (box.contains(document.activeElement) || (pressed && document.activeElement === document.body))) main?.focus(); };
    function draw(data) {
      const key = JSON.stringify([data.epoch, data.notices, data.more]);
      if (key === shown) return;  // the same words: not drawn again (keeps the reader's place and focus)
      shown = key;
      const old = document.getElementById('app-launchd-notice');
      if (!data.notices.length) { away(old); old?.remove(); drawn = ''; return; }
      const list = JSON.stringify([data.epoch, data.notices, data.stamp]);
      if (old && list === drawn) {  // the same ten: only the counts change (the reader's scroll and focus stay)
        old.querySelector('.app-launchd-summary').textContent = `확인하지 않은 사용자 서비스 설정 감시 알림이 ${data.notices.length + data.more}건 있습니다.`;
        const rest = old.querySelector('.app-launchd-more');
        rest.textContent = more(data.more); rest.hidden = !data.more;
        return;
      }
      drawn = list;
      const box = make('div', undefined, 'app-restart-notice app-launchd-notice'); box.id = 'app-launchd-notice';
      box.setAttribute('role', 'region'); box.setAttribute('aria-label', '사용자 서비스 설정 변경 알림');
      box.append(make('p', `확인하지 않은 사용자 서비스 설정 감시 알림이 ${data.notices.length + data.more}건 있습니다.`, 'app-launchd-summary'));
      const items = make('div', undefined, 'app-launchd-list'); items.tabIndex = 0; items.setAttribute('aria-label', '확인하지 않은 변경');
      for (const notice of data.notices) {
        const entry = make('div', undefined, 'app-launchd-item');
        entry.append(make('strong', notice.title));
        for (const line of notice.lines) entry.append(make('p', line));
        if (notice.command) { const line = make('p', '직접 바꾸지 않았고 지금 값이 그대로라면 되돌리려면: '); line.append(make('code', notice.command)); entry.append(line); }
        items.append(entry);
      }
      box.append(items);
      const rest = make('p', more(data.more), 'app-launchd-more'); rest.hidden = !data.more; box.append(rest);
      const button = make('button', '확인함'); button.type = 'button';
      const through = Math.max(...data.notices.map(notice => notice.seq));
      button.addEventListener('click', () => seen(button, data.epoch, through, data.stamp));
      box.append(button);
      const refocus = old?.contains(document.activeElement) ? (old.querySelector('button') === document.activeElement ? button : items) : null;
      if (old) old.replaceWith(box);
      else { const skip = document.querySelector('body > .app-skip-link'); document.body.insertBefore(box, skip ? skip.nextSibling : document.body.firstChild); }
      refocus?.focus();
    }
    function ask() {
      if (stopped || posting || inflight === round || document.visibilityState === 'hidden') return;  // none while 확인함 is saved
      const mine = inflight = round;
      const { cut, request } = timed('/api/app/launchd');
      request.then(async response => {
        if (response.status === 404) { stop(); return null; }  // a server without the route
        if (!response.ok || mine !== round) return null;  // failed just now, or asked before 확인함: dropped
        const data = await response.json().catch(() => null);
        return mine === round && valid(data) ? data : null;  // a cut or odd answer: the next round asks again
      }).then(data => { if (data && mine === round && !stopped) draw(data); })
        .catch(() => { /* not reached the server, or no answer in time: next round */ })
        .finally(() => { clearTimeout(cut); if (inflight === mine) inflight = -1; });
    }
    function seen(button, epoch, through, stamp) {
      button.disabled = true;
      posting = true;
      round += 1;  // answers to requests sent before this are dropped (they may still list these)
      const { cut, request } = timed('/api/app/launchd-seen', { method: 'POST', headers: { 'X-DevRoster-Action': 'launchd-seen', 'Content-Type': 'application/json' }, body: JSON.stringify({ epoch, through, stamp }) });
      request
        .then(async response => {
          // A body cut by the 20 s limit is no answer (not a success, nor an error without its words).
          const answer = await response.json().catch(error => { if (error?.name === 'AbortError') throw error; return {}; });
          posting = false;
          if (!response.ok) throw Object.assign(new Error(typeof answer.error === 'string' && answer.error ? answer.error : '확인 표시를 저장하지 못했습니다. 잠시 뒤 다시 눌러 주세요.'), { status: response.status });
          const box = document.getElementById('app-launchd-notice');
          away(box, true); box?.remove(); shown = drawn = '';
          ask();
        })
        .catch(error => {
          posting = false;
          UI?.toast(UI.errorMessage(error, '확인 표시를 저장하지 못했습니다. 잠시 뒤 다시 눌러 주세요.'), { type: 'error' });
          if (!button.isConnected) return;
          button.disabled = false;
          if (document.activeElement === document.body) button.focus();  // unless the reader moved on
          if (error?.status === 409 || error?.name === 'AbortError') { shown = drawn = ''; ask(); }  // no answer in time: it may have been saved
        })
        .finally(() => clearTimeout(cut));
    }
    timer = setInterval(ask, 30000);
    document.addEventListener('visibilitychange', onShow);
    ask();
  }
  if (typeof fetch === 'function') launchdNotices();
  sync();
})();
