# DevRoster에 기여하기

DevRoster는 Python 표준 라이브러리만으로 동작하는 로컬 앱입니다. 실행에 필요한 외부 패키지가 없고, 웹 화면은 `127.0.0.1`에서만 엽니다. 이 문서는 처음 코드를 보는 분이 어디서부터 읽고, 어떻게 확인하고, 어떻게 PR을 보내면 되는지 안내합니다.

**목차**

- [개발 환경](#개발-환경)
- [확인 명령](#확인-명령)
- [코드 구조](#코드-구조)
- [처음 읽을 파일](#처음-읽을-파일)
- [용어](#용어)
- [화면을 바꿀 때](#화면을-바꿀-때)
- [PR 보내기](#pr-보내기)

## 개발 환경

```sh
git clone https://github.com/edcs960/devroster.git
cd devroster
python3 -m venv .venv                      # Python 3.11 이상
.venv/bin/python -m pip install -e ".[dev,ci]"
```

## 확인 명령

| 확인 | 명령 |
|---|---|
| **전체 테스트** | `.venv/bin/python -m pytest -q -p no:cacheprovider`. `pyproject.toml`의 `testpaths = ["tests"]`로 `tests/`만 모읍니다. |
| **lint** | `.venv/bin/ruff check agent_dev tests scripts` |
| **타입** | `.venv/bin/python scripts/pyright_baseline.py`. `agent_dev` 전체(`pyproject.toml`의 `include`)를 Linux·Darwin·Windows 플랫폼으로 각각 검사합니다(다른 OS 분기는 pyright가 도달 불가로 보고 건너뛰기 때문). 오류·경고는 (플랫폼, 파일, 규칙)별 개수로 `tests/pyright_baseline.json`과 비교해 늘면 실패, 줄어도 `--update`로 기준선을 낮출 때까지 실패합니다. 기준선을 올리는 것은 손 편집만이고 PR에 이유를 적습니다. pyright 버전을 올리거나 파일 이름을 바꾸면 `--show` 출력으로 기준선 파일을 바꾸고 PR에서 차이를 검토합니다. 지운 파일의 항목은 감소로 보여 `--update`가 지웁니다. `pyrightconfig.json`·루트 `typings/`·`src/`·`*-stubs` 스텁 패키지·agent_dev 안 심볼릭 링크·`.pyi`·pyright가 건너뛰는 이름(점으로 시작, `node_modules`, `__pycache__`) 아래의 모듈·파일 단위 `# pyright:` 설정 주석·`@typing.no_type_check`는 쓰지 않고(있으면 검사 거부나 시험 실패), 줄 끝 억제 주석은 정해진 목록에 있는 것만 씁니다. pyright가 도달 불가로 보는 코드(다른 Python 버전 분기 `sys.version_info >= (3, 12)` 포함, `pythonVersion = "3.11"` 고정)는 검사되지 않습니다. ruff·pyright·coverage·build 버전은 `pyproject.toml`의 `ci` 묶음에 고정되어 있습니다. |
| **커버리지 하한** | `.venv/bin/python -m pytest -q -n auto --dist loadgroup --cov --cov-report=` 뒤 `.venv/bin/python scripts/coverage_floor.py`. 전체와 보안 경계 모듈 18개(`scripts/coverage_floor.py`의 `PROTECTED`)가 `tests/coverage_floor.json` 하한 아래로 떨어지면 실패합니다. 하한은 라인+분기 커버리지의 정수 %이고 올리기만 합니다. 측정값이 충분히 오르면 안내만 나오고, 오른 값은 `--update`를 하기 전까지 보존되지 않습니다. 반영은 기준 측정(macOS에서 Python 3.11과 3.14 각각, 브라우저 테스트 없이) 두 데이터 파일을 함께 주어 `--update --data-file <3.11> --data-file <3.14>`로 합니다(낮은 값 기준). Python 3.11은 coverage가 줄 단위 추적을 써서 느리므로 시간 상한이 있는 테스트는 `time_budget` fixture(`tests/conftest.py`)를 씁니다. 여유는 전체 1점·파일 2점입니다(Linux CI에서 플랫폼별 분기가 달라서). 같은 정수 % 안의 감소와 자식 프로세스에서만 도는 코드(MCP 서버 루프, CLI 감시 프로세스)는 잡지 못합니다. |
| **CI와 같은 순서로 한 번에** | `python3 scripts/ci_local.py --python .venv/bin/python` |
| **검증 격리 테스트** | `tests/test_gate_sandbox_os.py`는 macOS(`sandbox-exec`)·Linux(bubblewrap)에서 실제 차단을 확인합니다. 격리 도구를 쓸 수 없으면 건너뛰고, `DEVROSTER_SANDBOX_TESTS=required`이면 건너뛰지 않고 실패합니다(CI는 macOS·Linux에서 이 값을 씁니다). Linux에서는 `bubblewrap`을 설치해야 실행됩니다(CI Ubuntu는 `apt-get install bubblewrap`). 격리 규칙(`agent_dev/adapters/gate_sandbox.py`)을 바꿨다면 `DEVROSTER_SANDBOX_TESTS=required .venv/bin/python -m pytest -q tests/test_gate_sandbox.py tests/test_gate_sandbox_os.py tests/test_gate_sandbox_hooks.py`로 돌려 주세요(훅·미리보기 격리는 `tests/test_gate_sandbox_hooks.py`, 그 안의 미리보기 시험은 격리 도구가 없으면 건너뜁니다). |
| **CLI 스킬 확인 테스트** | 가짜 CLI를 쓰는 테스트는 `tests/conftest.py`가 역할 실행의 스킬 끄기 확인(Codex 확인·`--ignore-rules`, Claude `--disable-slash-commands`)을 건너뛰고 가짜 홈을 읽게 합니다. 실제 확인 코드를 시험하려면 `@pytest.mark.skill_probe`를 붙여 주세요. |
| **브라우저 테스트** | `AGENT_DEV_TEST_PLAYWRIGHT_MODULE`(Playwright 모듈 경로)과 `AGENT_DEV_TEST_BROWSER_EXECUTABLE`(Chrome 실행 파일)을 지정하면 실행되고, 없으면 건너뜁니다. 화면을 바꿨다면 지정해서 실행해 주세요. |

> **주의**: CI는 Linux·macOS·Windows에서 돕니다. 파일·프로세스 입출력에는 항상 `encoding="utf-8"`을 지정해 주세요(`tests/test_text_encoding.py`가 검사합니다). 파일을 원자 교체할 때는 `os.replace`·`Path.replace` 대신 `agent_dev.core.io.replace_file`을 써 주세요. Windows에서 다른 프로그램이 연 파일을 교체하면 실패하는데, 이 함수가 그 실패를 잠깐 기다려 다시 시도합니다(`tests/test_audit_invariants.py`가 직접 교체를 검사합니다).

### 크래시 테스트를 쓸 때

강제 종료 뒤 재시작을 확인하는 테스트(`tests/test_crash_recovery.py`, 같은 하네스를 쓰는 `tests/test_verification_reuse.py`·`tests/test_drift_recovery.py`)는 다음을 지켜 주세요.

- 자식 프로세스는 `tests/crash_harness.py`의 `Child`로만 띄웁니다. 자식은 허용 목록 환경(PATH·로캘·그 테스트의 `DEVROSTER_HOME`·`DEVROSTER_VAULT`, 테스트 폴더 안의 홈·임시 폴더)만 받습니다. `os.environ`을 통째로 넘기거나 목록을 넓히지 않습니다.
- 멈출 곳은 `tests/crash_child.py`의 이름 붙은 지점으로 정하고, 제품 코드에 테스트용 훅을 넣지 않습니다.
- 지점에 닿았다는 표식을 반드시 단언합니다(`child.crashed(지점)` 또는 `child.reached(지점)`). 리팩터링으로 지점에 닿지 못하면 테스트가 실패해야 합니다.
- 고정 `sleep`으로 기다리지 않습니다. 표식·종료는 조건 대기로 기다리고, 리스 만료는 시계 이동(`restarted`)이나 리스 행 만료(`expire`)로 흉내 냅니다.
- 재시작은 부모(테스트) 프로세스에서 합니다(`restarted(root)`). 자식은 커버리지를 남기지 않습니다.
- 실제 AI CLI·네트워크·`gh`는 쓰지 않습니다. 하네스가 막고, 시도가 있으면 테스트가 실패합니다. 가짜 러너는 하네스의 `Runner`를 씁니다.

## 코드 구조

바깥 층이 안쪽 층을 부르고, 거꾸로 부르지 않습니다. `tests/test_workflow_runtime.py`가 `application` 층의 의존을 검사합니다.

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

| 용어 | 뜻 |
|---|---|
| **스냅샷** | 계획 승인 시점의 설정·설계·역할·권한을 고정한 기록입니다. 실행은 항상 스냅샷을 따르고, 설정을 바꿔도 이미 승인된 작업에는 영향이 없습니다. |
| **역할 정책** | 역할마다 읽기 전용인지, 어느 경로를 쓸 수 있는지 정한 규칙입니다. AI가 끝난 뒤 실제 파일 변경과 대조합니다. |
| **Harness Control** | AI 결과 끝에 붙는 JSON 블록(`handoff_status` 등)입니다. 이 블록만 다음 단계 결정에 씁니다. |
| **게이트** | 프로젝트 설정의 검증 명령(테스트·lint)입니다. AI가 아니라 DevRoster가 실행합니다. |
| **작업 폴더(워크트리)** | 작업마다 만드는 Git worktree입니다. 사용자의 원래 체크아웃에는 쓰지 않습니다. |

## 화면을 바꿀 때

- 보안 정책(CSP)상 인라인 `<script>`, `style=""`, `data:` URI를 쓰지 않습니다.
- 알림·확인·메뉴는 `ui-feedback.js`의 `DevRosterUI`를 씁니다. 화면 안 탭은 `DevRosterUI.tabs`, 코드를 보여 주는 화면의 표시(현재 원문·변경 diff·연결 근거)는 `DevRosterUI.viewerBadge`를 씁니다.
- 1440·1024·768·390px 폭에서 가로 넘침이 없는지, 키보드로 조작되는지 확인해 주세요.

## PR 보내기

- 기능마다 브랜치를 만들어 PR을 보내 주세요.
- 커밋 메시지는 한국어로 씁니다. 제목은 `feat:`·`fix:`·`docs:`·`chore:` 뒤에 무엇을 바꿨는지, 본문에는 왜 바꿨는지와 검증 결과를 씁니다.
- 개인 경로, 이메일, 비밀값을 커밋하지 마세요.
- 실행하지 못한 확인이 있으면 PR 설명에 이유와 함께 적어 주세요.
- 사용자에게 보이는 문구(화면, 오류, CLI 도움말)는 한국어로 씁니다.
- `tests/test_audit_invariants.py`의 목록(프로세스를 직접 만드는 모듈, 파일을 직접 교체하는 모듈, 800줄 넘는 모듈과 상한, `tests/audit_known_english.json`의 영어 오류 문구, `tests/audit_known_lazy_imports.json`의 파일별 함수 안 import 수)은 줄어들기만 합니다. 새 오류 문구는 한국어로 쓰고, 새 import는 모듈 최상위에 두고(플랫폼 전용 모듈은 모듈 최상위 `sys.platform` 가드 아래), 고친 항목은 목록에서 지우거나 낮춰 주세요. 함수 안 import 수가 줄면 시험이 고칠 줄을 그대로 보여 줍니다. 모듈을 나누며 옮길 때는 합계가 늘지 않게 하고, 올려야 하면 PR 설명에 이유를 적어 주세요. 큰 모듈이 상한을 넘으면 모듈을 나누거나, 같은 PR에서 상한을 올리고 옆 주석에 이유를 적어 주세요.

- 보안 경계(격리·설정 신뢰·비밀값·실행 인수 등)를 바꾸면 [SECURITY.md](SECURITY.md)의 보안 규칙 요약 표와 README 남은 위험도 함께 고쳐 주세요. 문서의 상대 링크(코드 파일 링크 포함)와 앵커는 `tests/test_doc_links.py`가 검사하므로, 모듈 이름을 바꾸면 그 링크도 고쳐야 합니다.

버그 제보와 제안은 GitHub Issues로 부탁드립니다. 보안 문제는 공개 이슈 대신 [보안 정책](SECURITY.md)의 비공개 신고로 알려 주세요.
