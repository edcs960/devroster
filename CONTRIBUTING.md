# DevRoster에 기여하기

DevRoster는 Python 표준 라이브러리만으로 동작하는 로컬 앱입니다. 실행에 필요한 외부 패키지가 없고, 웹 화면은 `127.0.0.1`에서만 엽니다.

- 처음이면 [개발 환경](#개발-환경)을 만들고 [처음 읽을 파일](#처음-읽을-파일)부터 봅니다.
- PR 전에는 `ci_local.py` 하나로 CI와 같은 순서의 확인을 돌립니다([확인 명령](#확인-명령)).
- 버그 제보와 제안은 GitHub Issues로, 보안 문제는 공개 이슈 대신 [보안 정책](SECURITY.md)의 비공개 신고로 알려 주세요.

**목차**: [개발 환경](#개발-환경) · [확인 명령](#확인-명령) · [시험을 쓸 때](#시험을-쓸-때) · [코드 구조](#코드-구조) · [처음 읽을 파일](#처음-읽을-파일) · [용어](#용어) · [화면을 바꿀 때](#화면을-바꿀-때) · [PR 보내기](#pr-보내기) · [앱과 아이콘 만들기](#앱과-아이콘-만들기)

## 개발 환경

저장소를 받고, 가상환경에 개발용 묶음과 함께 설치합니다.

```sh
git clone https://github.com/edcs960/devroster.git
cd devroster
python3 -m venv .venv                      # Python 3.11 이상
.venv/bin/python -m pip install -e ".[dev,ci]"
```

## 확인 명령

PR 전에는 첫 줄로 한 번에 돌립니다. 하나씩 돌릴 때는 아래 줄을 씁니다.

```sh
python3 scripts/ci_local.py --python .venv/bin/python   # CI와 같은 순서로 한 번에
.venv/bin/python -m pytest -q -p no:cacheprovider        # 전체 테스트
.venv/bin/ruff check agent_dev tests scripts             # lint
.venv/bin/python scripts/pyright_baseline.py             # 타입
```

CI는 Linux·macOS·Windows에서 돕니다. 파일·프로세스 입출력에는 항상 `encoding="utf-8"`을 지정하고, 파일을 원자 교체할 때는 `os.replace`·`Path.replace` 대신 `agent_dev.core.io.replace_file`을 씁니다.

<details>
<summary>자세히: 커버리지 하한, 타입 검사 기준선, 격리·스킬·서비스 감시·브라우저·실제 AI 호출 테스트</summary>

**전체 테스트**는 `pyproject.toml`의 `testpaths = ["tests"]`로 `tests/`만 모읍니다. `encoding`은 `tests/test_text_encoding.py`가, 직접 교체는 `tests/test_audit_invariants.py`가 검사합니다. Windows에서 다른 프로그램이 연 파일을 교체하면 실패하는데 `replace_file`이 그 실패를 잠깐 기다려 다시 시도합니다.

**커버리지 하한**: `.venv/bin/python -m pytest -q -n auto --dist loadgroup --cov --cov-report=` 뒤 `.venv/bin/python scripts/coverage_floor.py`. 전체와 보안 경계 모듈 19개(`scripts/coverage_floor.py`의 `PROTECTED`)가 `tests/coverage_floor.json` 하한 아래로 떨어지면 실패합니다. 하한은 라인+분기 커버리지의 정수 %이고 올리기만 합니다. 측정값이 충분히 오르면 안내만 나오고, 오른 값은 `--update`를 하기 전까지 보존되지 않습니다. 반영은 기준 측정(macOS에서 Python 3.11과 3.14 각각, 브라우저 테스트 없이) 두 데이터 파일을 함께 주어 `--update --data-file <3.11> --data-file <3.14>`로 합니다(낮은 값 기준). 여유는 전체 1점·파일 2점입니다(Linux CI에서 플랫폼별 분기가 달라서). 같은 정수 % 안의 감소와 자식 프로세스에서만 도는 코드(MCP 서버 루프, CLI 감시 프로세스)는 잡지 못합니다. ruff·pyright·coverage·build 버전은 `pyproject.toml`의 `ci` 묶음에 고정되어 있습니다.

**타입 검사 기준선**: `agent_dev` 전체(`pyproject.toml`의 `include`)를 Linux·Darwin·Windows 플랫폼으로 각각 검사합니다(다른 OS 분기는 pyright가 도달 불가로 보고 건너뛰기 때문). 기준선은 세 플랫폼 모두 비어 있고 시험이 이를 고정합니다(새 오류는 곧 회귀). 다른 OS 전용 API를 쓰는 함수는 `sys.platform`·`os.name` 비교로 가드해 그 플랫폼에서 도달 불가로 보게 씁니다(`sys.platform.startswith(...)`는 pyright가 판정하지 않음). 억제 주석이나 `hasattr` 가드로 대신하지 않습니다. pyright가 도달 불가로 보는 코드(다른 Python 버전 분기 `sys.version_info >= (3, 12)` 포함, `pythonVersion = "3.11"` 고정)는 검사되지 않습니다.

- 비교: 오류·경고를 (플랫폼, 파일, 규칙)별 개수로 `tests/pyright_baseline.json`과 비교해 늘면 실패, 줄어도 `--update`로 기준선을 낮출 때까지 실패합니다. 기준선을 올리는 것은 손 편집만이고 PR에 이유를 적습니다. pyright 버전을 올리거나 파일 이름을 바꾸면 `--show` 출력으로 기준선 파일을 바꾸고 PR에서 차이를 검토합니다. 지운 파일의 항목은 감소로 보여 `--update`가 지웁니다.
- 거부(종료 2, `--show`도 같음): pyright를 돌리기 전에 설정과 주석을 직접 검사합니다. `[tool.pyright]` 키는 `pythonVersion`(`"3.11"`)·`include`(`["agent_dev"]`)·`strict`만 둡니다. `pyrightconfig.json`(링크 포함), agent_dev 안의 파일 단위 `# pyright:` 설정 주석·주석만 있는 줄의 `# type: ignore`·보이지 않는 문자(U+FEFF)가 든 주석·`@typing.no_type_check`, 읽거나 해석하지 못하는 파일이 있으면 거부합니다. 루트 `typings/`·`src/`·`*-stubs` 스텁 패키지·agent_dev 안 심볼릭 링크·`.pyi`·pyright가 건너뛰는 이름(점으로 시작, `node_modules`, `__pycache__`) 아래의 모듈도 쓰지 않습니다(있으면 검사 거부나 시험 실패). 줄 끝 억제 주석은 게이트를 통과하지만 정해진 목록(`tests/test_pyright_baseline.py`)에 있는 것만 씁니다.
- strict 목록: `agent_dev/domain`·`agent_dev/ports` 아래 모든 `.py`(하위 폴더 포함)는 `pyproject.toml`의 `strict`와 기준선의 `not_strict`(아직 strict가 아닌 파일) 중 정확히 한쪽에만 있어야 하고, 새 파일은 `strict`에 넣습니다. 어느 쪽에도 없거나 두 쪽에 다 있거나 없어진 파일이 `not_strict`에 남으면 실패(종료 1), `strict` 항목이 실제 파일 이름과 글자 그대로 같지 않거나(폴더·glob·`./`·대소문자가 다른 이름·범위 밖 경로) strict 파일의 오류가 기준선에 있으면 거부(종료 2)입니다. `not_strict`는 줄어들기만 하고 `tests/test_pyright_strict.py`의 `KNOWN_NOT_STRICT`와 같아야 합니다. `--show`는 기존 `not_strict`를 지금 있는 파일로만 좁혀 출력하고 새 이름은 넣지 않으며(기준선을 못 읽으면 빈 목록이라 다음 실행에서 실패하니 손으로 채우고 이유를 PR에 적음), `--update`는 `not_strict`를 그대로 둡니다. strict로 올리려면 `strict`에 넣고 `not_strict`·`KNOWN_NOT_STRICT`에서 지우는 PR을 따로 냅니다(깨끗해진 파일을 게이트가 찾아 주지는 않음). domain·ports 파일 이름을 바꿀 때도 두 목록과 상수를 같이 고칩니다.

**검증 격리 테스트**: `tests/test_gate_sandbox_os.py`는 macOS(`sandbox-exec`)·Linux(bubblewrap)에서 실제 차단을 확인합니다. 격리 도구를 쓸 수 없으면 건너뛰고, `DEVROSTER_SANDBOX_TESTS=required`이면 실패합니다(CI는 macOS·Linux에서 이 값을 씀). Linux는 `bubblewrap`을 설치해야 합니다(CI Ubuntu는 `apt-get install bubblewrap`). 격리 규칙(`agent_dev/adapters/gate_sandbox.py`)을 바꿨다면 `DEVROSTER_SANDBOX_TESTS=required .venv/bin/python -m pytest -q tests/test_gate_sandbox.py tests/test_gate_sandbox_os.py tests/test_gate_sandbox_hooks.py`로 돌립니다(훅·미리보기 격리는 `tests/test_gate_sandbox_hooks.py`, 그 안의 미리보기 시험은 격리 도구가 없으면 건너뜀).

**CLI 스킬 확인 테스트**: 가짜 CLI를 쓰는 테스트는 `tests/conftest.py`가 역할 실행의 스킬 끄기 확인(Codex 확인·`--ignore-rules`, Claude `--disable-slash-commands`)을 건너뛰고 가짜 홈을 읽게 합니다. 실제 확인 코드를 시험하려면 `@pytest.mark.skill_probe`를 붙입니다.

**사용자 서비스 설정 감시 테스트**: `tests/conftest.py`가 시험 전체에 `DEVROSTER_TEST_LAUNCHD_WATCH=off`를 넣어 실제 `launchctl`을 부르지 않습니다(시험이 띄운 앱·화면 서버도 물려받음). 감시를 시험하려면 그 시험에서 값을 지우고, 읽기 함수를 주입한 `Monitor`를 `launchd_watch.install`로 넣습니다. 감시 코드를 바꿨다면 `.venv/bin/python -m pytest -q tests/test_launchd_*.py`로 돌립니다.

- 앱 화면 상단 알림의 브라우저 시험(`tests/launchd_notice_browser.cjs`)은 `tests/test_launchd_screen.py`가 아래 브라우저 테스트 환경을 지정했을 때만 실행합니다.
- `tests/test_launchd_plist_sandbox_os.py`는 macOS 실제 격리에서 launchd 설정 파일이 격리 안에서 읽히지 않는지와 격리 밖의 `launchctl print-disabled` 출력이 그 파일과 맞는지를 읽기만 해서 확인합니다(이름·값은 출력하지 않고 건수만 비교). 격리를 쓸 수 없으면 `tests/test_gate_sandbox_os.py`처럼 건너뜁니다(`DEVROSTER_SANDBOX_TESTS=required`이면 실패).

**브라우저 테스트**: `AGENT_DEV_TEST_PLAYWRIGHT_MODULE`(Playwright 모듈 경로)과 `AGENT_DEV_TEST_BROWSER_EXECUTABLE`(Chrome 실행 파일)을 지정하면 실행되고, 없으면 건너뜁니다.

**실제 AI 호출 확인**: `scripts/smoke_live.py --run --provider codex_cli`(또는 `claude_cli`)로 임시 저장소에서 따로 실행합니다([실제 provider 샘플 검증](docs/reuse.md#14-실제-provider-샘플-검증)).

</details>

## 시험을 쓸 때

브라우저 시험은 고정 대기 대신 조건 대기로, 시간 상한은 `time_budget` fixture로 씁니다. 화면 서버 요청에 필요한 세션 쿠키와 탭 열쇠는 `tests/conftest.py`가 붙입니다.

<details>
<summary>자세히: 브라우저 시험 도우미, 화면 서버 요청의 쿠키·탭 열쇠, 시간 상한이 있는 테스트</summary>

**브라우저 시험**: 고정 대기(`waitForTimeout`)나 `networkidle` 대신 `tests/browser_sync.cjs`의 도우미(요청 붙잡기 `hold`, 먼저 온 결과 `firstOf`, 응답 처리 대기 `readBy`, 화면 자리 잡기 `settled`·`settleViewport`, 가로 넘침 원인 `overflowReport`)와 조건 대기로 기다립니다. node 실행의 프로세스 한도는 브라우저 슬롯 대기를 포함하는 `timeout=browser_timeout(<자기 몫 초>)`로 주고, 줄 단위로 주고받는 node는 `tests/conftest.py`의 `NodeSession`으로 띄웁니다(`tests/test_browser_timeouts.py`가 확인).

**화면 서버 요청 시험**: 화면 서버는 표의 정적 파일 GET·시작 경로(`/launch`·`/launch/redeem`)·서버가 선언한 공개 GET(`public_routes`)은 세션 없이, 페이지 주소 GET은 세션 쿠키만으로 열고, API를 포함한 그 밖의 모든 요청에는 쿠키와 탭 열쇠(`X-DevRoster-Tab`, `session.tab_for(포트)`)를 둘 다 요구합니다.

- 자동으로 붙는 곳: `tests/conftest.py`가 시험 프로세스에서 이 컴퓨터로 보내는 `http.client`(`urllib` 포함) 요청에 둘 다 붙입니다. 시험이 따로 띄운 프로세스·스크립트는 직접 붙입니다. 브라우저 시험은 `tests/browser_session_preload.cjs`가 `page.goto`한 페이지의 sessionStorage와 `page.request` 요청에 같은 값을 넣습니다. 화면이 `window.open`으로 연 탭은 주입하지 않고 브라우저가 복사한 값을 씁니다.
- 거부를 시험할 때: 연결 클래스에 `session_tab = False`(탭 열쇠만 뺌)나 `session_cookie = False`(쿠키·탭 열쇠 둘 다 뺌)를 둡니다.
- 환경변수: 쿠키·탭 열쇠는 세션 변수(`DEVROSTER_TEST_SESSION`)가 있을 때만 넣고, 브라우저 슬롯 대기(`DEVROSTER_TEST_BROWSER_SLOT_PORT`·`DEVROSTER_TEST_BROWSER_SLOTS`)는 세션 변수와 상관없이 늘 걸립니다(세션 없는 브라우저 시험도 슬롯을 기다림).
- 시작 페이지(`/launch`)를 시험할 때는 주입한 값 없이 실제 시작 흐름(`tests/launch_client.py`·`tests/launch_page_browser.cjs`)을 씁니다.

**시간 상한이 있는 테스트**: Python 3.11은 coverage가 줄 단위 추적을 써서 느리므로 `time_budget` fixture(`tests/conftest.py`)를 씁니다. 선형(제곱 회귀) 검사는 초 단위 상한 대신 `tests/linear_child.py`로 추적 없는 자식 프로세스에서 작은 입력 8번 대 8배 입력 1번의 CPU 시간 비를 재므로 `time_budget` 배수가 필요 없습니다(자식이 coverage에 추적되면 그 테스트가 실패).

</details>

### 크래시 테스트를 쓸 때

강제 종료 뒤 재시작을 확인하는 테스트(`tests/test_crash_recovery.py`, 같은 하네스를 쓰는 `tests/test_verification_reuse.py`·`tests/test_drift_recovery.py`)는 자식을 `tests/crash_harness.py`의 `Child`로만 띄우고, 지점에 닿았다는 표식을 반드시 단언합니다.

<details>
<summary>자세히: 자식 환경, 멈출 지점, 기다리기, 재시작, 외부 호출 금지</summary>

- 자식은 허용 목록 환경(PATH·로캘·그 테스트의 `DEVROSTER_HOME`·`DEVROSTER_VAULT`, 테스트 폴더 안의 홈·임시 폴더·계정 홈 `DEVROSTER_TEST_ACCOUNT_HOME`, 실제 `launchctl` 감시를 끄는 `DEVROSTER_TEST_LAUNCHD_WATCH=off`)만 받습니다. `os.environ`을 통째로 넘기거나 목록을 넓히지 않습니다.
- 멈출 곳은 `tests/crash_child.py`의 이름 붙은 지점으로 정하고, 제품 코드에 테스트용 훅을 넣지 않습니다.
- 표식은 `child.crashed(지점)` 또는 `child.reached(지점)`로 단언합니다. 리팩터링으로 지점에 닿지 못하면 테스트가 실패해야 합니다.
- 고정 `sleep`으로 기다리지 않습니다. 표식·종료는 조건 대기로 기다리고, 리스 만료는 시계 이동(`restarted`)이나 리스 행 만료(`expire`)로 흉내 냅니다.
- 재시작은 부모(테스트) 프로세스에서 합니다(`restarted(root)`). 자식은 커버리지를 남기지 않습니다.
- 실제 AI CLI·네트워크·`gh`는 쓰지 않습니다. 하네스가 막고, 시도가 있으면 테스트가 실패합니다. 가짜 러너는 하네스의 `Runner`를 씁니다.

</details>

## 코드 구조

바깥 층이 안쪽 층을 부르고, 거꾸로 부르지 않습니다(`tests/test_workflow_runtime.py`가 `application` 층의 의존을 검사).

| 층 | 폴더 | 하는 일 |
|---|---|---|
| **도메인** | `agent_dev/domain` | 규칙과 상태. 파일·DB·네트워크에 접근하지 않습니다. |
| **계약** | `agent_dev/ports` | 바깥 층이 구현하는 인터페이스 |
| **흐름** | `agent_dev/application` | 작업 실행 흐름(단계식, 워크플로 그래프) |
| **연결** | `agent_dev/adapters` | SQLite, 파일, Git, AI CLI, HTTP |
| **화면** | `agent_dev/ui` | 로컬 웹 서버와 `ui/assets` 정적 화면 |

`agent_dev/defaults/`의 AGENTS.md·역할 파일은 제품이 **사용자 프로젝트에** 주는 기본 규칙입니다. 이 저장소를 개발하는 규칙(`.ai/rules`)과는 다릅니다.

## 처음 읽을 파일

1. `agent_dev/domain/transitions.py`: 작업 상태와 허용된 전이
2. `agent_dev/application/workflow_dag.py`: 승인된 스냅샷으로 역할 노드를 실행하는 흐름
3. `agent_dev/adapters/harness.py`: AI 결과에서 읽는 유일한 제어 형식(Harness Control JSON)
4. `agent_dev/adapters/artifacts.py`: 역할마다 AI에게 주는 입력(프롬프트 맥락)
5. `agent_dev/ui/studio_server.py`: 웹 화면과 API의 진입점

더 자세한 설명은 [아키텍처](docs/architecture.md)와 [ADR](docs/adr/)에 있습니다.

## 용어

코드와 문서에 자주 나오는 말은 스냅샷, 역할 정책, Harness Control, 게이트, 작업 폴더(워크트리)입니다.

<details>
<summary>자세히: 다섯 용어의 뜻</summary>

- **스냅샷**: 계획 승인 시점의 설정·설계·역할·권한을 고정한 기록입니다. 실행은 항상 스냅샷을 따르고, 설정을 바꿔도 이미 승인된 작업에는 영향이 없습니다.
- **역할 정책**: 역할마다 읽기 전용인지, 어느 경로를 쓸 수 있는지 정한 규칙입니다. AI가 끝난 뒤 실제 파일 변경과 대조합니다.
- **Harness Control**: AI 결과 끝에 붙는 JSON 블록(`handoff_status` 등)입니다. 이 블록만 다음 단계 결정에 씁니다.
- **게이트**: 프로젝트 설정의 검증 명령(테스트·lint)입니다. AI가 아니라 DevRoster가 실행합니다.
- **작업 폴더(워크트리)**: 작업마다 만드는 Git worktree입니다. 사용자의 원래 체크아웃에는 쓰지 않습니다.

</details>

## 화면을 바꿀 때

- 보안 정책(CSP)상 인라인 `<script>`, `style=""`, `data:` URI를 쓰지 않습니다.
- 화면 요소(`<img src>`·링크 `href`·폼 `action` 등)가 `/api/`를 직접 가리키지 않게 하고, 같은 출처 화면을 새 탭으로 열지 않습니다.
- 알림·확인·메뉴는 `ui-feedback.js`의 `DevRosterUI`를 씁니다.
- 1440·1024·768·390px 폭에서 가로 넘침이 없는지, 키보드로 조작되는지 확인하고 브라우저 테스트를 돌려 주세요.

<details>
<summary>자세히: 새 화면·정적 파일·API를 더할 때, 이미지와 내려받기, 새 탭, 공용 도우미</summary>

- **CSP**: `agent_dev/ui/responses.py`의 `CSP` 하나에서 정합니다. 화면 HTML은 첫 스크립트로 `<script src="/session.js" defer>`를 읽습니다. 스크립트는 `<script src="/이름.js"`(src가 첫 속성)인 외부 파일로만 두면 서버가 `integrity="sha256-…"`를 붙입니다.
- **이미지와 내려받기**: 이미지는 `DevRosterUI.blobImage`, 내려받기는 `DevRosterUI.download`로 화면의 `fetch`를 거칩니다(`tests/test_element_requests.py`가 검사).
- **새 화면·정적 파일**: 새 화면은 `agent_dev/ui/shared_assets.py`의 `SCREENS`(→ `PAGE_PATHS`), 새 정적 파일은 `ASSET_PATHS`에도 넣습니다(서버별 허용 목록·`pyproject.toml` package-data와 함께). `tests/test_tab_frame.py`가 세 화면 서버가 `/api/` 밖에서 답하는 경로와 이 표가 같은지 검사합니다.
- **새 API**: 화면 서버 입구(`screen_gate.admit`)가 쿠키와 탭 열쇠를 확인한 뒤에만 처리기에 닿습니다. 세션 없이 열어야 하는 GET은 서버 클래스의 `public_routes`에만 선언하고(지금은 앱·Studio·설정 서버의 `/api/app/status`와 OAuth 콜백뿐) 처리기에서 따로 열지 않습니다. 공개 응답에는 그 목적에 필요한 값만 계산해 넣고, 처리기는 자기 API 경로만 받아 나머지를 404로 답합니다.
- **새 탭**: 같은 출처 화면을 `window.open`·`target="_blank"`·`noopener`로 열지 않습니다. `noopener`로 열거나 링크로 새로 연 탭에는 탭 열쇠가 든 sessionStorage가 복사되지 않기 때문입니다. 외부 링크와, 다른 출처(다른 포트)인 다른 프로젝트 서버를 그 서버의 한 번 쓰는 시작 주소로 여는 설정 화면의 빈 탭(`setup.js`)만 `tests/test_tab_frame.py`의 `EXTERNAL_TABS`에 올려 씁니다.
- **공용 도우미**: 화면 안 탭은 `DevRosterUI.tabs`, 코드를 보여 주는 화면의 표시(현재 원문·변경 diff·연결 근거)는 `DevRosterUI.viewerBadge`를 씁니다.

</details>

## PR 보내기

- 기능마다 브랜치를 만들어 PR을 보내 주세요. 실행하지 못한 확인이 있으면 PR 설명에 이유와 함께 적습니다.
- 커밋 메시지는 한국어로 씁니다. 제목은 `feat:`·`fix:`·`docs:`·`chore:` 뒤에 무엇을 바꿨는지, 본문에는 왜 바꿨는지와 검증 결과를 씁니다.
- 개인 경로, 이메일, 비밀값을 커밋하지 마세요.
- 사용자에게 보이는 문구(화면, 오류, CLI 도움말)는 한국어로만 씁니다.
- 보안 경계(격리·설정 신뢰·비밀값·실행 인수 등)를 바꾸면 [SECURITY.md](SECURITY.md)의 보안 규칙 요약과 알려진 한계도 함께 고칩니다.

<details>
<summary>자세히: 오류 문구 규칙, 줄어들기만 하는 목록, 문서 링크 검사</summary>

**오류 문구**: 표준 예외(OSError·sqlite3·JSON 등)와 외부 도구 출력의 영어 원문은 문구에 넣지 않고(앞에 한국어만 붙이는 것도 안 됨) `agent_dev/domain/public_failure.py`의 `describe` 문구를 쓰며, 원인은 `agent_dev/adapters/failure_log.py`로 비밀값·홈 경로를 가려 로그에 남깁니다(`exc_info`·`logger.exception`은 원문을 가리지 않고 찍음). 예외 목록은 없고 영어 문구가 하나라도 있으면 시험이 실패합니다(오류 생성자뿐 아니라 매개변수를 메시지로 넘겨 raise·return하는 도우미 함수의 호출부와 조건식 문구의 두 가지까지 검사). argparse 기본 문구(사용법·도움말·인수 오류)는 `agent_dev/core/cli_korean.py`의 공용 파서가 한국어로 바꾸니 새 명령 파서는 `cli_korean.Parser`로 만듭니다.

**줄어들기만 하는 목록**(`tests/test_audit_invariants.py`): 프로세스를 직접 만드는 모듈, 파일을 직접 교체하는 모듈, 800줄 넘는 모듈과 상한, `tests/audit_known_lazy_imports.json`의 파일별 함수 안 import 수. 새 import는 모듈 최상위에 두고(플랫폼 전용 모듈은 모듈 최상위 `sys.platform` 가드 아래), 고친 항목은 목록에서 지우거나 낮춥니다. 함수 안 import 수가 줄면 시험이 고칠 줄을 그대로 보여 줍니다. 모듈을 나누며 옮길 때는 합계가 늘지 않게 하고, 올려야 하면 PR 설명에 이유를 적습니다. 큰 모듈이 상한을 넘으면 모듈을 나누거나, 같은 PR에서 상한을 올리고 옆 주석에 이유를 적습니다.

**문서 링크**: 문서의 상대 링크(코드 파일 링크 포함)와 앵커는 `tests/test_doc_links.py`가 검사하므로, 모듈 이름을 바꾸면 그 링크도 고칩니다.

</details>

## 앱과 아이콘 만들기

보통 쓰는 앱 만들기(`scripts/build_macos.command`·`scripts\build_windows.bat`)는 [README 설치 절](README.md#설치)에 있습니다. PyInstaller는 다른 OS용 파일을 만들지 못하므로 각 OS에서 만듭니다.

<details>
<summary>자세히: macOS 디스크 이미지, 아이콘, 서명 경고</summary>

다른 사람에게 줄 macOS 디스크 이미지(.dmg)는 직접 만듭니다.

```sh
python3 -m venv .build-venv && .build-venv/bin/pip install -e ".[app]"
.build-venv/bin/python scripts/build_app.py --dmg --smoke     # dist-app/DevRoster-<버전>-macos-<arch>.dmg
```

아이콘은 `packaging/DevRoster.png`이고 `python packaging/make_icon.py`로 다시 만들 수 있습니다. 서명하지 않은 앱이라 다른 컴퓨터에서 받은 파일은 처음 열 때 경고가 나옵니다(macOS: 앱을 **오른쪽 클릭 → 열기**, Windows: **추가 정보 → 실행**).

</details>
