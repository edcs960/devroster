/* T-182 D34·D36·D37·D39: the only script of the start page (GET /launch). It is served under a name
   that carries its content hash, with integrity, so no other copy runs here. In order:
   1. forget the window name and take the one-time key out of the address fragment (#k=…);
   2. go on only in a fresh top-level tab (no earlier page in this tab, no opener, no frame), so no
      other page of this origin can hold a handle to the tab that is about to receive the tab key;
   3. remove every service worker of this origin (reload once if one still controls this page);
   4. send the key once to POST /launch/redeem, which sets the session cookie and answers the tab key;
   5. keep the tab key in this tab's sessionStorage only and move on to the page. */
(() => {
  'use strict';
  const NAME = 'devroster-tab';
  const FAILED = 'DevRoster를 열지 못했습니다. 앱에서 다시 열어 주세요.';
  const NOT_FRESH = 'DevRoster를 새 탭에서 열지 않아 열지 않았습니다. 앱에서 다시 열거나, 터미널에 출력된 주소를 Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 여세요.';
  const PASTED = '주소창에 붙여 넣은 주소는 앞 페이지가 남은 탭에서 열려 열지 않았습니다. 이 주소는 아직 쓰지 않았습니다. 터미널에 출력된 주소를 Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 여세요.';
  const LEFTOVER = '이 브라우저에 이 주소의 이전 데이터가 남아 있어 열지 않았습니다. 사이트 데이터를 지운 뒤 앱에서 다시 여세요.';
  const USED = '이 주소는 이미 쓰였거나 열쇠가 없습니다. 앱에서 다시 열거나, 터미널에서 새 주소를 받아 Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 여세요.';
  const NO_STORAGE = '이 브라우저가 사이트 데이터 저장을 막고 있어 DevRoster를 열지 않았습니다. 127.0.0.1의 사이트 데이터 저장을 허용한 뒤 앱에서 다시 여세요.';
  const box = document.getElementById('launch-message');
  const say = text => {
    if (!box) return;
    const line = document.createElement('p');
    line.textContent = text;
    box.replaceChildren(line);
  };

  try { window.name = ''; } catch { /* nothing to clear */ }
  const found = /^#k=([A-Za-z0-9_-]{20,200})$/.exec(location.hash);
  const key = found ? found[1] : '';
  const params = new URLSearchParams(location.search);
  try { history.replaceState(null, '', location.pathname + location.search); } catch { /* same origin: does not happen */ }
  if (!key) {  // Opened again from history, or by hand without a key.
    say(USED);
    return;
  }
  // No earlier page at all in this tab (D34, D52). An earlier page of another origin counts too: it
  // can hold a frame of this origin that comes back from the back/forward cache and reads what this
  // tab keeps. A tab whose one earlier page is another origin's is most often a browser's new-tab
  // page with the address pasted: it gets its own advice. The key is not used either way.
  if (history.length !== 1 || window.opener !== null || window.top !== window) {
    let pasted = false;
    try {
      pasted = history.length === 2 && window.opener === null && window.top === window
        && Boolean(globalThis.navigation) && navigation.entries().length === 1;
    } catch { /* the general advice */ }
    say(pasted ? PASTED : NOT_FRESH);
    return;
  }
  try {
    sessionStorage.setItem(NAME, '');
  } catch {
    say(NO_STORAGE);  // Before the key is used, so a later try with storage allowed still works.
    return;
  }

  const run = async () => {
    const workers = navigator.serviceWorker;
    if (workers) {
      try {
        const registrations = await workers.getRegistrations();
        await Promise.all(registrations.map(registration => registration.unregister()));
      } catch {
        say(LEFTOVER);
        return;
      }
      if (workers.controller) {  // Removed, but it still answers this page until the next load.
        if (params.get('r') === '1') {
          say(LEFTOVER);
          return;
        }
        params.set('r', '1');
        location.replace(`${location.pathname}?${params}#k=${key}`);
        return;
      }
    }
    say('DevRoster를 여는 중입니다.');
    let answer;
    let data = {};
    try {
      answer = await fetch('/launch/redeem', {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        redirect: 'error',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          key,
          next: params.get('next') || '/',
          checks: { history: history.length, opener: window.opener === null, top: window.top === window },
        }),
      });
      data = await answer.json();
    } catch {
      say(FAILED);
      return;
    }
    if (!answer.ok || typeof data.tab !== 'string' || typeof data.next !== 'string') {
      say(typeof data.error === 'string' ? data.error : FAILED);
      return;
    }
    try { localStorage.removeItem(NAME); } catch { /* storage off: nothing kept there */ }
    try {
      sessionStorage.setItem(NAME, data.tab);
    } catch {
      say(NO_STORAGE);
      return;
    }
    location.replace(data.next);
  };
  run();
})();
