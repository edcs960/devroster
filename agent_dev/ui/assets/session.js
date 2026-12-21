/* T-182 D30·D37: a screen keeps its per-tab key in this origin's sessionStorage only (never
   localStorage), and every same-origin fetch carries it as X-DevRoster-Tab. The start page's script
   (launch.js) stores it after POST /launch/redeem; the server answers no API call without it (D22).
   A tab without it (a bookmark, a typed address, "open in new tab") or whose key the server refuses
   shows why at the top (④b). Loaded first on every screen, before any fetch. */
(() => {
  'use strict';
  const NAME = 'devroster-tab';
  try { localStorage.removeItem(NAME); } catch { /* storage off: nothing kept there */ }
  const NOTICE = '이 탭은 DevRoster가 연 탭이 아니어서 화면 기능을 쓸 수 없습니다. 즐겨찾기·주소 입력·"새 탭에서 열기"로 열었거나 앱이 다시 시작된 경우입니다. DevRoster 앱에서 다시 열어 주세요. 앱을 띄운 터미널에 Enter 안내가 있으면 거기서 Enter를 눌러 시작 화면을 새로 출력된 경로로 열 수 있습니다(다른 프로젝트 화면이면 시작 화면에서 그 프로젝트를 다시 여세요). 그런 터미널이 없으면 터미널에서 devroster app --no-browser를 실행하세요.';
  const notice = () => {
    if (typeof document === 'undefined') return;  // not a page (a worker that loaded this file)
    const show = () => {
      if (!document.body || document.getElementById('app-tab-notice')) return;
      const box = document.createElement('div');
      box.id = 'app-tab-notice';
      box.className = 'app-restart-notice';
      box.setAttribute('role', 'alert');
      box.textContent = NOTICE;
      document.body.insertBefore(box, document.body.firstChild);
    };
    if (document.body) show(); else document.addEventListener('DOMContentLoaded', show, { once: true });
  };
  let key = '';
  try { key = sessionStorage.getItem(NAME) || ''; } catch { /* storage off: no key */ }
  if (!key) { notice(); return; }
  if (typeof globalThis.fetch !== 'function') return;
  const send = globalThis.fetch.bind(globalThis);
  // A Request made in another window fails `instanceof Request`: tell it by its tag instead.
  const isRequest = value => Object.prototype.toString.call(value) === '[object Request]';
  globalThis.fetch = (input, init) => {
    try {
      const asked = isRequest(input) ? input : null;
      const target = new URL(asked ? asked.url : String(input), location.href);
      if (target.origin !== location.origin) return send(input, init);  // never to another origin
      const given = init ?? {};
      const headers = new Headers(given.headers ?? asked?.headers ?? undefined);
      headers.set('X-DevRoster-Tab', key);
      return send(input, { ...given, headers }).then(answer => {
        if (answer.status === 403) {
          answer.clone().json().then(body => { if (body?.code === 'session_required') notice(); }).catch(() => {});
        }
        return answer;
      });
    } catch {
      return send(input, init);  // what fetch itself does with this input (its own error, as a rejection)
    }
  };
})();
