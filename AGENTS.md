<!-- devroster:ai begin — .ai/에서 생성됨. 이 사이는 직접 고치지 마세요 (devroster rules sync) -->
# `.ai/rules/git-release.md`

# 커밋과 공개

- 이 저장소는 개발용(private)이고, 검증한 상태만 공개 저장소에 릴리스 커밋으로 반영한다.
- 기본 브랜치에 직접 커밋하지 않는다. 기능마다 브랜치를 만들고, 커밋·푸시는 사용자가 요청할 때만 한다.
- 추적되는 파일에 개인 경로(사용자 홈 폴더 이름), 개인 이메일, 사내 프로젝트 이름, 비밀값을 넣지 않는다. 공개 반영 스크립트가 이를 검사하고 발견하면 중단한다.
- 버전을 올릴 때는 `pyproject.toml`, `agent_dev/__init__.py`, MCP 클라이언트 정보, 설치 문서의 버전을 함께 바꾼다. 작업 공간 형식 표시값(`engine_version`)은 형식이 바뀔 때만 바꾼다.
- 커밋 메시지는 한국어로 쓴다. 제목은 `feat:`·`fix:`·`docs:`·`chore:` 접두어 뒤에 무엇을 바꿨는지, 본문에는 왜 바꿨는지와 검증 결과를 쓴다. 명령·경로·코드 이름은 원문 그대로 둔다.

# `.ai/rules/project.md`

# DevRoster 저장소 개요

- DevRoster는 기획서를 바탕으로 여러 AI 도구(Claude·Codex·Gemini CLI, API 도구)로 개발을 진행하는 로컬 앱이다. Python 표준 라이브러리 위에서 동작하고, 웹 화면은 `127.0.0.1`에서만 연다.
- 코드 구조: `agent_dev/domain`(규칙·상태, 외부 접근 없음) → `agent_dev/application` → `agent_dev/adapters`(DB·파일·CLI·HTTP) → `agent_dev/ui`(서버와 `ui/assets` 정적 화면). 바깥 층이 안쪽 층을 부르고, 거꾸로 부르지 않는다.
  - 층 지도: `ports`는 application, `core`·`runners`·`scm`·`storage`·`migration`·`config`·`defaults`·`templates`는 adapters, `app.py`·`entrypoints.py`·`fa.py`는 모든 층을 조립하는 bootstrap이다. 패키지 루트(`agent_dev.__version__`)는 어느 층이든 읽을 수 있다.
  - `tests/test_architecture.py`가 함수 안 import·상대 import·`__import__`까지 검사한다. 새 패키지는 그 파일의 `LAYERS`에 층을 정한다. 다른 모듈의 `_` 이름은 import하지 않는다. 서로를 다시 import하는 순환(함수 안 import 포함)을 새로 만들지 않는다.
  - 남아 있는 위반은 같은 파일의 `KNOWN_*` 목록에 있고 줄어들기만 한다. 위반을 고치면 목록에서 지운다.
- 감사 기준(`tests/test_audit_invariants.py`): 프로세스를 직접 만드는 모듈, 800줄을 넘는 모듈과 그 상한, 파일별 함수 안 import 수(`tests/audit_known_lazy_imports.json`, T-97)는 목록에 있는 것만 허용하고 목록은 줄어들기만 한다. 사용자에게 보이는 오류 문구는 예외 목록 없이 한국어로만 쓰며, 영어 문구가 하나라도 있으면 시험이 실패한다(argparse 기본 문구는 `agent_dev/core/cli_korean.py`가 한국어로 바꾼다). 새 import는 모듈 최상위에 두며(플랫폼 전용 모듈은 모듈 최상위 `sys.platform` 가드 아래), 고친 항목은 목록에서 지우거나 낮춘다.
- `agent_dev/defaults/`의 AGENTS.md·역할 파일은 **제품이 사용자 프로젝트에 주는 기본 규칙**이다. 이 저장소를 개발하는 규칙(`.ai/rules`)과 섞지 않는다.
- 사용자에게 보이는 문구(화면, 오류, CLI 도움말)는 한국어로 쓴다. 기술 용어·명령·경로는 원문 그대로 둔다.
- 표준 예외(OSError·sqlite3·JSON 등)와 외부 도구 출력의 원문은 사용자 문구·응답·결과에 넣지 않는다(한국어 접두어만 붙이는 것도 안 됨). 문구는 `domain/public_failure.describe`, 원인은 `adapters/failure_log`로 가려서 로그에 남긴다. 새로 쓰는 로그에는 `exc_info`·`logger.exception`을 쓰지 않는다(원문이 가림 없이 찍힘).
- 기존 API 계약, 데이터, 권한, 승인 조건, 화면의 DOM id는 바꾸지 않는다. 바꿔야 하면 이유와 영향을 먼저 알린다.

# `.ai/rules/testing.md`

# 검증

- 전체 테스트: `.venv/bin/python -m pytest -q -p no:cacheprovider`
- 브라우저 테스트는 `AGENT_DEV_TEST_PLAYWRIGHT_MODULE`(Playwright 모듈 경로)과 `AGENT_DEV_TEST_BROWSER_EXECUTABLE`(Chrome 실행 파일)을 지정해야 실행되고, 없으면 건너뛴다. 화면을 바꿨다면 지정해서 실행한다.
- 새 브라우저 시험은 고정 대기(`waitForTimeout`)나 `networkidle`을 쓰지 않고 `tests/browser_sync.cjs`의 도우미(`hold`·`firstOf`·`readBy`·`settled`·`settleViewport`·`overflowReport`)와 조건 대기로 기다린다. node 실행의 프로세스 한도는 브라우저 슬롯 대기를 포함하는 `timeout=browser_timeout(<자기 몫 초>)`로 주고, 줄 단위로 주고받는 node는 `tests/conftest.py`의 `NodeSession`으로 띄운다(`tests/test_browser_timeouts.py`가 검사한다).
- 커버리지: `python -m pytest -q -n auto --dist loadgroup --cov --cov-report=`(코어 수만큼 병렬, 워커 수는 `PYTEST_XDIST_AUTO_NUM_WORKERS`로 줄임) 뒤 `python scripts/coverage_floor.py`(`ci_local.py`의 tests 단계가 둘 다 실행). 인자 없는 `pytest`는 지금처럼 순차로 돈다. 병렬에서 같이 돌 수 없는 테스트는 원인을 고치고, 진짜 공유 자원이면 `@pytest.mark.xdist_group("serial-<자원>")`. 하한(`tests/coverage_floor.json`)은 올리기만 하고, 내려야 하면 이유를 먼저 알린다.
- lint는 `ruff check agent_dev tests scripts`, 타입 검사는 `python scripts/pyright_baseline.py`(agent_dev 전체를 Linux·Darwin·Windows 플랫폼으로 각각 검사해 `tests/pyright_baseline.json` 기준선과 비교, 오류는 줄어들기만)를 실행한다. 기준선은 세 플랫폼 모두 0건이고 시험이 이를 고정한다(새 오류는 곧 회귀). 다른 OS 전용 API를 쓰는 함수는 `sys.platform`·`os.name` 비교로 가드해 pyright가 그 플랫폼에서 도달 불가로 보게 쓰고(`sys.platform.startswith(...)`는 pyright가 판정하지 않음), 억제 주석·`hasattr` 가드로 대신하지 않는다. 줄면 `--update`로 기준선을 낮추고, 늘리는 손 편집은 PR에 이유를 적는다. 타입 억제 주석은 줄 끝 `# type: ignore[...]`·`# pyright: ignore[...]`만, 정해진 목록(tests/test_pyright_baseline.py)에 있는 것만 쓰고, `@typing.no_type_check`는 쓰지 않는다. 스크립트는 pyright 실행 전에 설정(`[tool.pyright]` 키는 pythonVersion·include·strict만, pyrightconfig.json 없음)과 agent_dev의 파일 단위 `# pyright:` 주석·주석만 있는 줄의 `# type: ignore`·`@typing.no_type_check`를 검사해 거부한다(종료 2). agent_dev/domain·ports의 새 .py 파일은 `pyproject.toml`의 `strict`에 넣는다. 기준선의 `not_strict`(아직 strict가 아닌 파일)는 줄어들기만 하고, 파일을 strict로 올리면 `not_strict`와 tests/test_pyright_strict.py의 `KNOWN_NOT_STRICT`에서 같이 지운다. 도구 버전은 `pyproject.toml`의 `ci` 묶음에 고정되어 있고, 올릴 때는 그 묶음만 바꾼다(pyright를 올리거나 기준선에 있는 파일을 옮기면 `--show` 출력으로 기준선을 바꾸고 PR에서 차이를 검토).
- 파일·프로세스 입출력은 항상 `encoding="utf-8"`을 지정한다(Windows 기본 인코딩 때문). `tests/test_text_encoding.py`가 이를 검사한다.
- CI는 Linux·macOS·Windows에서 돈다. 경로 구분자, 줄바꿈, 소켓 동작이 플랫폼마다 다를 수 있음을 고려한다.
- 강제 종료 뒤 재시작 테스트는 `tests/test_crash_recovery.py`에 두고 `tests/crash_harness.py`의 `Child`로만 자식을 띄운다(허용 목록 환경, 제품 코드 훅 없음, 지점 도달 표식 단언 필수, 고정 sleep 금지, 재시작은 부모 프로세스에서). 자세한 규칙은 `CONTRIBUTING.md`의 "크래시 테스트를 쓸 때".
- 실행하지 못한 검증은 실행하지 못했다고 이유와 함께 적는다.
- 새 AI 입력 경로(외부 텍스트가 프롬프트로 들어가는 곳)나 새 러너를 더하면 권한 지문 차등 사례를 추가한다(깨끗한/인젝션 입력의 지문이 같고 각자 표식만 도달). 경로별 사례는 `tests/test_prompt_injection_paths.py`, 실제 실행 경로(`runtime.execute`가 러너를 직접 만드는 경우)를 거쳐야 하는 사례는 `tests/test_prompt_injection_runs.py`에 두고, 공용 도우미는 `tests/injection_fixtures.py`를 쓴다.

# `.ai/rules/ui.md`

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
<!-- devroster:ai end -->
