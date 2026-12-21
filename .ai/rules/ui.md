# 화면 (agent_dev/ui/assets)

- 보안 정책(CSP)이 `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:`다(정의는 `ui/responses.py`의 `CSP` 하나). 인라인 `<script>`·`style=""`·`data:` URI를 쓰지 않는다. 아이콘은 `brand-mark.svg`의 `nav-*` 심볼을 쓴다.
- 화면 요소(`<img src>`·링크 `href`·폼 `action` 등)가 `/api/`를 직접 가리키지 않는다. 이미지는 `DevRosterUI.blobImage`, 내려받기는 `DevRosterUI.download`로 화면의 `fetch`를 거친다(`tests/test_element_requests.py`가 검사).
- 새 정적 파일은 `agent_dev/ui/shared_assets.py` 허용 목록과 `pyproject.toml` package-data에 함께 등록한다. 새 화면은 `SCREENS`(→ `PAGE_PATHS`), 새 정적 파일은 `ASSET_PATHS`에도 넣는다(화면 서버가 `/api/` 밖에서 답하는 경로의 단일 표, `tests/test_tab_frame.py`가 서버와 같은지 검사).
- 화면 서버 입구(`screen_gate.admit`)는 표의 정적 파일 GET·시작 경로(`GET /launch`·`POST /launch/redeem`)·서버가 선언한 공개 GET(`public_routes`)을 세션 없이, 페이지 주소 GET을 세션 쿠키만으로 열고, 그 밖의 모든 요청(API·표 밖 GET·쓰기)은 쿠키와 그 포트의 탭 열쇠(`X-DevRoster-Tab`, `session.has_tab`)를 함께 요구한다. 세션 없이 열어야 하는 새 GET은 서버 클래스의 `public_routes`에만 선언하고(지금은 앱·Studio·설정 서버의 `/api/app/status`·OAuth 콜백뿐), 처리기에서 따로 열지 않는다. 공개 응답은 그 목적에 필요한 값만 계산한다. 처리기는 자기 API 경로만 받고 나머지는 404로 답한다. 시험에서 API를 부를 때는 쿠키와 `X-DevRoster-Tab`(`session.tab_for(port)`)이 둘 다 필요하다(`tests/conftest.py`가 이 프로세스의 `http.client` 요청에 붙이고, 그 밖의 프로세스·스크립트는 직접 붙인다).
- 화면 HTML은 첫 스크립트로 `<script src="/session.js" defer>`를 읽는다. 스크립트는 `<script src="/이름.js"`(src가 첫 속성)인 외부 파일로만 두고, 서버가 `integrity="sha256-…"`를 붙여 바이트가 다른 스크립트는 실행되지 않는다.
- 같은 출처 화면을 새 탭(`window.open`·`target="_blank"`·`noopener`)으로 열지 않는다(`noopener`로 연 탭·링크로 새로 연 탭에는 탭 열쇠가 든 sessionStorage가 복사되지 않음). 외부 링크와 다른 출처 프로젝트 서버를 여는 빈 탭(`setup.js`의 프로젝트 열기)만 `tests/test_tab_frame.py`의 `EXTERNAL_TABS`에 올려 쓴다.
- 색·간격·크기는 `ui-tokens.css`의 `--c-*`, `--sp-*`, `--r-*`, `--h-*`, `--fs-*` 토큰을 쓴다. 공통 스타일은 `ui-base.css`·`ui-components.css`에 둔다.
- 알림·확인·메뉴는 `ui-feedback.js`의 `DevRosterUI`(toast, confirmAction, menu, busy, errorMessage)를 쓴다. 화면 안 탭은 `tabs`, 코드 보기 화면의 표시(현재 원문·변경 diff·연결 근거)는 `viewerBadge`를 쓴다. `alert`·`confirm`을 새로 쓰지 않는다.
- 피드백 규칙: 성공은 토스트, 입력 오류는 필드 아래, 막히는 오류는 해결 행동이 있는 배너, 위험한 작업은 확인 대화상자.
- 화면을 바꾸면 1440·1024·768·390px 폭에서 가로 넘침이 없는지, 키보드로 조작되는지, `prefers-reduced-motion`을 지키는지 확인한다.
