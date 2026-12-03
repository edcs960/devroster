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
- 감사 기준(`tests/test_audit_invariants.py`): 프로세스를 직접 만드는 모듈, 800줄을 넘는 모듈과 그 상한, 영어로 남은 사용자 오류 문구(`tests/audit_known_english.json`), 파일별 함수 안 import 수(`tests/audit_known_lazy_imports.json`, T-97)는 목록에 있는 것만 허용하고 목록은 줄어들기만 한다. 새 오류 문구는 한국어로 쓰고, 새 import는 모듈 최상위에 두며(플랫폼 전용 모듈은 모듈 최상위 `sys.platform` 가드 아래), 고친 항목은 목록에서 지우거나 낮춘다.
- `agent_dev/defaults/`의 AGENTS.md·역할 파일은 **제품이 사용자 프로젝트에 주는 기본 규칙**이다. 이 저장소를 개발하는 규칙(`.ai/rules`)과 섞지 않는다.
- 사용자에게 보이는 문구(화면, 오류, CLI 도움말)는 한국어로 쓴다. 기술 용어·명령·경로는 원문 그대로 둔다.
- 기존 API 계약, 데이터, 권한, 승인 조건, 화면의 DOM id는 바꾸지 않는다. 바꿔야 하면 이유와 영향을 먼저 알린다.

# `.ai/rules/testing.md`

# 검증

- 전체 테스트: `.venv/bin/python -m pytest -q -p no:cacheprovider`
- 브라우저 테스트는 `AGENT_DEV_TEST_PLAYWRIGHT_MODULE`(Playwright 모듈 경로)과 `AGENT_DEV_TEST_BROWSER_EXECUTABLE`(Chrome 실행 파일)을 지정해야 실행되고, 없으면 건너뛴다. 화면을 바꿨다면 지정해서 실행한다.
- 커버리지: `python -m pytest -q -n auto --dist loadgroup --cov --cov-report=`(코어 수만큼 병렬, 워커 수는 `PYTEST_XDIST_AUTO_NUM_WORKERS`로 줄임) 뒤 `python scripts/coverage_floor.py`(`ci_local.py`의 tests 단계가 둘 다 실행). 인자 없는 `pytest`는 지금처럼 순차로 돈다. 병렬에서 같이 돌 수 없는 테스트는 원인을 고치고, 진짜 공유 자원이면 `@pytest.mark.xdist_group("serial-<자원>")`. 하한(`tests/coverage_floor.json`)은 올리기만 하고, 내려야 하면 이유를 먼저 알린다.
- lint는 `ruff check agent_dev tests scripts`, 타입 검사는 `python scripts/pyright_baseline.py`(agent_dev 전체를 Linux·Darwin·Windows 플랫폼으로 각각 검사해 `tests/pyright_baseline.json` 기준선과 비교, 오류는 줄어들기만)를 실행한다. 줄면 `--update`로 기준선을 낮추고, 늘리는 손 편집은 PR에 이유를 적는다. 타입 억제 주석은 줄 끝 `# type: ignore[...]`·`# pyright: ignore[...]`만, 정해진 목록(tests/test_pyright_baseline.py)에 있는 것만 쓰고, `@typing.no_type_check`는 쓰지 않는다. 도구 버전은 `pyproject.toml`의 `ci` 묶음에 고정되어 있고, 올릴 때는 그 묶음만 바꾼다(pyright를 올리거나 기준선에 있는 파일을 옮기면 `--show` 출력으로 기준선을 바꾸고 PR에서 차이를 검토).
- 파일·프로세스 입출력은 항상 `encoding="utf-8"`을 지정한다(Windows 기본 인코딩 때문). `tests/test_text_encoding.py`가 이를 검사한다.
- CI는 Linux·macOS·Windows에서 돈다. 경로 구분자, 줄바꿈, 소켓 동작이 플랫폼마다 다를 수 있음을 고려한다.
- 실행하지 못한 검증은 실행하지 못했다고 이유와 함께 적는다.

# `.ai/rules/ui.md`

# 화면 (agent_dev/ui/assets)

- 보안 정책(CSP)이 `default-src 'self'; script-src 'self'; style-src 'self'`다. 인라인 `<script>`·`style=""`·`data:` URI를 쓰지 않는다. 아이콘은 `brand-mark.svg`의 `nav-*` 심볼을 쓴다.
- 새 정적 파일은 `agent_dev/ui/shared_assets.py` 허용 목록과 `pyproject.toml` package-data에 함께 등록한다.
- 색·간격·크기는 `ui-tokens.css`의 `--c-*`, `--sp-*`, `--r-*`, `--h-*`, `--fs-*` 토큰을 쓴다. 공통 스타일은 `ui-base.css`·`ui-components.css`에 둔다.
- 알림·확인·메뉴는 `ui-feedback.js`의 `DevRosterUI`(toast, confirmAction, menu, busy, errorMessage)를 쓴다. 화면 안 탭은 `tabs`, 코드 보기 화면의 표시(현재 원문·변경 diff·연결 근거)는 `viewerBadge`를 쓴다. `alert`·`confirm`을 새로 쓰지 않는다.
- 피드백 규칙: 성공은 토스트, 입력 오류는 필드 아래, 막히는 오류는 해결 행동이 있는 배너, 위험한 작업은 확인 대화상자.
- 화면을 바꾸면 1440·1024·768·390px 폭에서 가로 넘침이 없는지, 키보드로 조작되는지, `prefers-reduced-motion`을 지키는지 확인한다.
<!-- devroster:ai end -->
