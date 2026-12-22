# 다른 프로젝트에서 사용하기

DevRoster 0.6.2를 내 프로젝트에 설치해 첫 작업부터 백업·복원·버전 올리기까지 하는 순서입니다. Python 3.11+·Git 로컬 개발 프로젝트용이며 특정 도메인의 역할 파일·폴더 구조가 필요 없습니다. 기본 명령은 `devroster`(별칭 `fa`·`agent-dev`)입니다.

**목차**

- 처음: [설치](#설치와-초기화) · [설정](#파일-편집-없는-프로젝트-설정) · [Profile](#profile과-역할-확장) · [진단](#진단) · [첫 작업](#첫-작업-실행) · [진행](#진행-보기)
- 운영: [한도](#실행-한도와-사용량) · [백업](#통합-백업) · [복원](#복원) · [이동](#프로젝트-격리와-이동) · [업그레이드](#안전한-workspace-업그레이드) · [버전별](#버전별로-올릴-때) · [참고](#참고)

<a id="1-설치와-초기화"></a>

## 설치와 초기화

프로젝트마다 가상환경에 설치합니다(공용 설치는 [README](../README.md#설치), DevRoster 개발은 [기여 안내](../CONTRIBUTING.md#개발-환경)).

1. Python 3.11+를 준비하고 소스를 먼저 clone합니다(baseline commit이 있어야 task worktree를 만듦).
2. 설치·초기화·진단합니다.

   ```sh
   python -m venv .venv
   # macOS/Linux
   source .venv/bin/activate
   # Windows는 .venv/Scripts/activate 사용
   python -m pip install /path/to/devroster-0.6.2-py3-none-any.whl
   devroster init --root /path/to/my-project --name MyProject --preset python
   cd /path/to/my-project
   devroster doctor
   devroster dashboard
   ```

3. (선택) `.venv`가 있는 폴더에서 PATH에 링크합니다(예시): `ln -s "$PWD/.venv/bin/devroster" ~/.local/bin/devroster`
4. runner CLI(기본 Codex, `init --runner claude_cli`면 Claude)는 따로 설치·로그인합니다.

<details>
<summary>자세히: 다른 설치 방식, 업데이트, 초기 상태</summary>

- 소스 설치 `python -m pip install /path/to/devroster`, wheel 만들기 `python -m build --wheel`. 기본 설치는 Python runtime dependency 없음. OpenAI Responses API legacy provider는 `python -m pip install 'devroster[openai]'`(소스 경로면 `[openai]` extra).
- 업데이트(같은 버전 실행 파일도 갱신): `python -m pip install --force-reinstall --no-deps /path/to/devroster-0.6.2-py3-none-any.whl`
- 다른 프로젝트 설정 파일 복사는 필요 없고 `init`은 기존 `.agent-dev`를 덮어쓰지 않음. 처음엔 실행·게시 꺼짐, 내장 planner/developer/qa 3단계.

</details>

<a id="15-파일-편집-없는-프로젝트-설정"></a>

## 파일 편집 없는 프로젝트 설정

설정 파일을 고치지 않고 루트·프론트·백·AI 실행파일·모델·검증·예산·환경을 정합니다([설정 사용 가이드](setup-user-guide.md)).

1. `devroster setup --web --root PROJECT`(웹) 또는 `devroster setup --root PROJECT`(대화형). `devroster init`·기존 프로필 명령도 그대로 됩니다.
2. 내보낸 파일은 `devroster setup --from FILE --copy --root NEW-PROJECT`로 인증 값 없이 재사용합니다.
3. 프로필은 새 작업 승인부터 반영되고 기존 snapshot은 유지됩니다.

<a id="11-프로젝트-프리셋"></a>

## 프로젝트 프리셋

`init --preset`이 정하는 필수 검증·작성 범위 기본값입니다. 의존성 설치·파일 수정은 안 하니 Python dev tools, React npm scripts, Maven wrapper는 source 프로젝트에 준비합니다.

```sh
devroster preset list --json
devroster preset show python --json
devroster preset write react /path/to/new-profile.json
devroster init --root /path/to/project --name MyProject --preset python
```

| preset | 필수 검증 | 작성 범위 기본값 |
|---|---|---|
| **generic** | git diff --check (공백만) | src/tests |
| **python** | pytest, Ruff, python -m build | src/tests/pyproject.toml |
| **react** | npm run lint, npm run test -- --run, npm run build | src/tests/public/package manifests |
| **spring-boot** | Maven wrapper -B verify | src/pom.xml |
| **spring-boot-gradle** | Gradle wrapper build | src/Gradle 빌드·설정 파일 |

<details>
<summary>자세히: 맞지 않을 때, auto, 기존 프로젝트</summary>

- React 테스트 명령은 `--run` 지원 script 기준이라 Jest 등은 profile의 검증 명령을 고칩니다.
- `--preset auto`는 manifest 기반 추정이며 manifest가 여러 개거나 없으면 명시 선택을 요구합니다.
- `preset write`는 기존 파일을 덮어쓰지 않습니다. 기존 프로젝트에는 검토한 파일을 `devroster project profile PROJECT FILE`로 적용합니다.

</details>

<a id="4-profile과-역할-확장"></a>

## Profile과 역할 확장

`.agent-dev/config/profile.json`으로 저장소·단계·runner·검증을 맞춥니다. 내장 룰·역할 텍스트는 설계 승인 때 snapshot에 고정되니 먼저 검토합니다.

1. `allowed_paths`로 작성·게시 범위를 좁힙니다(초기 `src/tests`가 안 맞으면 init 옵션이나 profile 수정).
2. 프로젝트 test/lint/build를 필수 gate로 추가합니다(shell 문자열 대신 배열). `git diff --check`는 공백 검사일 뿐입니다.
3. Provider 로그인을 확인한 뒤 쓸 runner의 authenticated 선언을 true로 바꿉니다.
4. 적용합니다(init이 이미 등록했으니 `profile`, 기존 approved snapshot은 그대로).

   ```sh
   devroster project profile MyProject .agent-dev/config/profile.json --json
   ```

<details>
<summary>자세히: profile 항목, 검증 설정 예</summary>

- **repositories**: source 경로, narrow allowed_paths, 게시 시 remote/default_branch/required_ci_checks, PR 대상 github_repository(선택, `호스트/소유자/저장소`, 없으면 push 주소에서 정하며 ssh 별칭 주소면 적음). **phases**: id, capabilities(code.read/code.write), 선택 role_file(내장 역할 이름, 예: `agent/planner.md`). **role_context**: 내장 역할 본문 뒤 실행 계약(하네스 JSON·권한 지시). **runners**: provider, capabilities, enabled, authenticated, config. **verification**: command argument array, repository, cwd, timeout_seconds, required_gates.
- `project register`는 같은 DB에 별도 project를 처음 등록할 때 씁니다.

```json
{
  "commands": [{"name":"unit","repository":"source","command":["python","-m","pytest","-q"],"required":true,"timeout_seconds":900}],
  "required_gates": ["unit"]
}
```

</details>

### 내장 룰·역할·스킬

운영 룰(`AGENTS.md`), 기본 역할 스킬(`role_skills/`), 역할 15종, phase 지침, `dev-pipeline` 스킬, 프롬프트, 기본 `agents.json`·`pipeline.json`·프로젝트 프로필·문서 템플릿은 패키지(`agent_dev/defaults/`)에 내장되어 모든 설치에 같습니다. 프로젝트 폴더의 `AGENTS.md`, `agent/*.md`, `.agents/skills/`는 읽지 않으니 룰은 패키지 업데이트로만 바뀝니다.

<details>
<summary>자세히: 프롬프트에 들어가는 방식, 버전 차이</summary>

- **운영 룰**: 모든 역할이 받는 핵심(목적, 역할과 흐름, 공통 원칙, 판단 우선순위, 출력 규칙·위키 변경 제안)만, 코드로 검사하는 실행 순서·권한 규칙은 빼둠.
- **기본 역할 스킬**: `design-reference`·`context-gathering`·`evidence-check`(1차 출처로 근거 확인, 요약 결론 2문장 + 근거, 확인 못 한 것은 역할 양식 기존 항목에 '미해결'). 작업 승인 때 고정되어 해당 역할 단계에만 본문과 함께 들어가고 직접 추가한 역할은 받지 않음(필요하면 `.ai/skills`, 받는 역할은 [설정 가이드 8-1](setup-user-guide.md#8-1-프로젝트-ai-규칙스킬-ai)).
- **`dev-pipeline` 스킬**: 사람이 CLI를 직접 쓸 때의 대화형 자료로 실행 프롬프트에 넣지 않음(`roles: []`). `SKILL.md`(약 3KB)는 목적·참고 파일 표·입력 최소화·코드 수정 규칙·응답 형식·중단 조건만, 상세는 `references/`의 `roles.md`(역할별 기준)·`context.md`(시작 때 확인)·`modes.md`(작업 모드·피드백 루프)·`handoff-checkpoint.md`.
- 기준 문서 경로는 프로필 `context_files`·`role_required_context`가 정하고, workspace `config/project-profiles/`·`config/templates/`에 같은 이름이 있으면 그것을, 없으면 내장본을 씀.
- 0.6.0부터의 구성([ADR 0012](adr/0012-core-rules-and-builtin-role-skills.md)). 그 전 승인 작업은 승인 때 고정한 옛 운영 룰(핸드오프 양식 포함)을 쓰고 `evidence-check`를 받지 않음([ADR 0013](adr/0013-three-level-skill-loading.md)). 저장소에 설치한 `dev-pipeline` 사본은 다시 설치할 때까지 '새 버전 있음'으로 보임([설정 가이드 8](setup-user-guide.md#8-역할별-스킬), 직접 고친 사본은 그대로).

</details>

### 프로젝트 역할 구성

설정 화면 **3 개발 역할**(`/setup#roles`)에서 역할과 순서를 정하면 `profile["roles"]`(`domain`, `order`, `custom`)와 `project-roles` Workflow가 함께 갱신됩니다. 역할별 스킬·프로젝트 AI 규칙은 **4 AI 지침**(`/setup#guidance`)에 있습니다.

<details>
<summary>자세히: 역할 종류별 규칙</summary>

- **기본 역할 14종**: 내장 기본 순서(`project_roles.CATALOG`). 순서만 바꾸고 삭제·지시문 수정은 불가.
- **선택 역할(FMEA Expert)**: 도메인 프로필 `fmea`면 기본 포함(항상 실행), `generic`이면 미포함이고 직접 추가·삭제(추가하면 FMEA 위험이 감지된 작업에서만 실행). FMEA 관련 작업인데 빠져 있으면 실행 전 차단.
- **추가 역할(최대 20)**: 이름·지시문을 직접 쓰고 권한(읽기 전용/문서 작성/코드 수정)은 생성 때 고정.
- 역할을 바꾸지 않고 저장하거나 다른 단계만 저장하면 `/workflows`에서 적용한 Workflow 유지.

</details>

<a id="3-진단"></a>

## 진단

`devroster doctor`는 설치·workspace·DB·runner·검증 설정을 점검합니다(기본 offline/read-only, DB가 없어도 만들지 않음).

1. `devroster doctor --json`, 로그인까지 보려면 `devroster doctor --root /path/to/project --check-auth --json`.
2. check마다 pass/warn/fail, message, fix를 읽습니다. fail이 있으면 exit 1입니다.
3. `healthy=true`는 fail이 없다는 뜻일 뿐 warning·실제 실행 가능성을 보증하지 않고, 검사하지 않은 인증을 성공으로 표시하지 않습니다.

<details>
<summary>자세히: 검사 항목, 모델, --check-auth</summary>

- **검사 항목**: Python/Git, marker/runtime, DB quick_check/FK/schema, source HEAD/branch, ignore 규칙, profile 미반영, 실제 test gate 유무, runner executable/선언, tool 등록/credential 환경 참조, lease/recovery, disk. recovery는 실행 중인 시도·리스 없이 실행 중으로 남은 작업을 경고(멈춘 프로세스의 command 행만으로는 경고 안 함).
- **모델**: Codex model check는 project 또는 inherited global model을 로컬 cache 목록과 비교, 목록 부재/불일치는 warning이고 cache 성공도 live access 보증이 아님. CLI 지원 모델을 `runners[].config.model`에 지정하고 새 task를 승인하면 전역 설정은 그대로 둬도 됩니다.
- **`--check-auth`**: 최대 10초의 Codex `login status`/Claude `auth status --json`만 실행(모델 generation 없음). Claude는 `--version`도 읽어 2.1.314 미만이면 작업 폴더 밖 읽기·쓰기 차단 미지원을 경고(비밀 파일 차단 규칙은 적용). 계정/토큰 원문 없이 성공 여부만. Tool connection의 registered auth/health는 선언일 뿐 live 인증 검증이 아닙니다.

</details>

<a id="5-첫-작업-실행"></a>

## 첫 작업 실행

starter 파일(`.agent-dev/starter/design.md`·`tasks.json`)을 실제 요구사항으로 바꾸고 설계 → 계획 승인 → 실행 켜기 → 실행·검증 순으로 진행합니다(project_id는 marker/doctor 결과).

```sh
devroster design refine MyProject DESIGN-001 .agent-dev/starter/design.md
devroster design approve DESIGN-001 1
devroster plan create MyProject PLAN-001 DESIGN-001 1 .agent-dev/starter/tasks.json
devroster plan approve PLAN-001
devroster refactor configure execute
devroster task run TASK-001
devroster task verify TASK-001
devroster task explain TASK-001
```

- 승인된 task만 실행하고 사용자 source checkout은 보존됩니다. Native workspace에서는 `devroster run TASK-ID`, `devroster verify TASK-ID`, `devroster resume TASK-ID`, `devroster status`도 씁니다.
- Publish는 별도 플래그·승인·검증·repo/PR/CI 정책이 필요하며 초기화 중 자동 원격 게시는 없습니다.

<a id="6-진행-뷰"></a>

## 진행 보기

1. `devroster dashboard --port 8766`(포트는 `8766~8768`·`11760~11799` 안)을 실행하고, 터미널에 출력된 열기 파일 경로(`file:///…/open-….html`. Windows·WSL은 주소)를 Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 엽니다. 한 번만, 10분 안에 쓸 수 있고, 연 브라우저에서는 끌 때까지 `http://127.0.0.1:8766`을 씁니다.
2. 건수·작업 목록·다음 행동을 보고 `#task=TASK-ID`로 상세를 엽니다. 명령 복사 버튼은 명령을 실행하지 않습니다.
3. 터미널: `devroster task list --limit 100 --json`, `devroster task explain TASK-001 --limit 100 --json`(목록에 없는 task도 ID로 explain).

<details>
<summary>자세히: 여는 방법, 화면, 목록 규칙, JSON 필드, DB 없는 기존 환경</summary>

- **여는 방법**: 열기 파일 경로에는 키가 없고 파일(일회용 키가 담김)이 브라우저를 시작 주소로 넘깁니다. Windows·WSL은 `http://127.0.0.1:8766/launch?n=…&next=…#k=…` 주소를 출력합니다. 터미널에 따라 Cmd+더블클릭이 필요하고, 클릭할 수 없는 터미널이면 `devroster app`으로 엽니다. 만료됐거나 탭을 닫았으면 그 터미널에서 Enter를 눌러 새로 받습니다. 열기 파일이 브라우저가 아닌 프로그램으로 열리거나 열리지 않으면 `u`를 입력하고 Enter를 눌러 키가 든 주소를 받습니다. 백그라운드로 띄웠거나 입력을 파일·파이프로 돌렸으면 다시 시작하고, 출력이 터미널이 아니면 아무것도 출력하지 않습니다([웹 가이드](web-user-guide.md#새-웹-작업실-빠른-시작)). 화면 기능은 DevRoster가 연 탭에서만 쓸 수 있어, 즐겨찾기·주소 직접 입력·"새 탭에서 열기"로 연 탭은 화면만 보이고 다시 열라는 안내가 나옵니다.
- 전체/진행 중/확인 필요/완료 건수, 클릭 가능한 작업 목록, 목표·완료 기준, 한글 다음 행동, 승인·진행 단계·검증 결과를 5초마다 갱신(상세 증적은 접힘). 로컬 same-origin GET만, 변경 API·파일 browsing·원격 노출 없음. 새 portable workspace의 기본 웹 진입점은 `devroster dashboard`.
- 상태 이름·건수 묶음은 작업실·사용량 화면과 같음(`/api/tasks`의 `group_counts`). 진행 중 = 실행 준비·실행 중·검증 중·AI 사용량 대기, 확인 필요 = 확인·승인 필요(승인 대기·게시 준비·사용자 검토·피드백 필요) + 조치 필요(차단됨). 다음 명령은 작업실 주 버튼과 같은 다음 할 일에서 고르되 `task run`·`task verify` 외에는 `task explain`만 제안.
- 웹 페이지 크기 20개, 조회 API/CLI 기본 limit 100(허용 1~200), 검색·상태·프로젝트 필터와 page 이동. 전체 상태 건수/total은 모든 작업, filtered_total/pages는 필터 결과 기준. 검색 `%`/`_`는 문자 그대로.
- `task list --json`: 작업마다 `label`·`group`·`group_label`·다음 할 일 `next`(`id`, `button`, `label`, `href`, `fields`, `note`, DB 없는 기존 환경에는 없음), 응답에 `group_counts`·`preparation_mode`(준비 모드). `task explain --json`: 작업 기록 DB가 있으면 같은 다음 할 일을 `guidance`로, `gates`마다 `passed`(0/1)에 `label`과 `verdict`(`pass`/`fail`)를 더함.
- DB 없는 기존 환경도 backlog 목록·상세·의존 작업·완료 기준을 읽음. 기존 상태(done/review_ready/in_progress 등)는 화면에서만 정규 상태로 표시하고 원본 파일은 안 바꾸며, 승인·검증 기록이 없으면 미수집으로 안내.

</details>

<a id="13-실행-한도와-사용량"></a>

## 실행 한도와 사용량

작업 하나의 시도·시간·재진입 한도이며 profile 적용 뒤 새 plan 승인 때 snapshot에 고정됩니다.

```json
{"execution_limits":{"max_attempts":20,"max_runner_seconds":7200,"phase_timeout_seconds":1800,"max_reentries":1,"same_failure_limit":2}}
```

- **범위**: max_attempts 1~1000, 총 시간 1~86400초, phase 1~7200초, reentry 0~20, same_failure_limit 2~20(끄는 값 없음).
- **한도에 닿으면** blocked/EXECUTION_LIMIT_REACHED가 되고 resume으로 초기화되지 않습니다. 증적을 검토해 새 task를 승인합니다.
- **같은 실패 반복**(`REPEATED_FAILURE`·`UNCHANGED_RETRY`)으로 멈추면 실패한 검사 출력을 보고 원인을 고친 뒤 이어서 실행합니다(그대로면 곧 다시 멈춤, [메모 붙여 재시도](operations.md#반복-실패로-멈춘-작업에-메모-붙이기)).
- **사용량**: `devroster task usage TASK-ID --json`

<details>
<summary>자세히: 한도 계산, 같은 실패 판정, 멈춘 이유, 사용량 값</summary>

- max_attempts는 task 전체의 실패·quota·재진입·중단 시도 포함. runner 시간은 여러 run/resume을 합산하고, 중단 때 측정이 없으면 attempt 시작부터 종료/현재까지로 보수 계산. phase timeout은 남은 전체 시간과 지정값 중 작은 값. 재개 때 이전 lease의 running attempt는 새 fencing token으로 interrupted 처리 뒤 limit 검사. 한도를 다 써도 증적 정리·idle backup은 가능.
- `max_reentries`는 같은 이슈(낸 단계, 되돌아갈 단계, `issue_type`)마다 세고 원인 문구만 바꿔도 같은 이슈. 다 쓴 뒤 재개하면 이슈를 낸 단계가 다시 돌고(AI 호출 1회) 같은 이슈면 바로 막히니 검증을 통과시키거나 `max_reentries`를 늘려 새 plan 승인.
- `same_failure_limit`(기본 2): 흐름 안 검증 단계의 필수 명령·레드 체크·`after_edit` 훅 같은 결정적 검사가 같은 출력으로 연속 몇 번 실패하면 멈출지(AI 이슈·최종 검증은 안 셈). 시각·경로·줄 번호 잡음은 무시하고 실패·통과 개수와 메시지(기대값·실제 값 줄은 시간·줄 번호까지)는 그대로 비교, 사이에 통과하면 다시 1번, 시간 초과는 안 셈. 그 횟수에 닿거나 수정 단계가 작업 폴더를 바꾸지 않았으면 다음 재시도에 다른 접근을 권하는 메모를 한 번 붙이고(세션이면 새 대화), 그래도 같으면 `REPEATED_FAILURE`(폴더 그대로면 `UNCHANGED_RETRY`)로 멈춤. 재진입 예산은 늘리지 않고 일찍 멈추게만 하며, 기본 `max_reentries`=1이면 같은 실패 두 번이 곧 예산 소진이라 메모는 2 이상일 때만.
- 이 두 이유로 멈추면 작업실 '차단 원인 보기' 표와 `devroster task explain <ID> --json`의 `blocked_report`에 그 이슈의 시도별 기록(실패한 검사, 판정, 역할이 바꾼 파일 이름, 메모 받은 재시도의 AI 보고)이 들어감(조회 때 계산, 비밀값·홈 경로 가림, AI에 안 보냄). 재진입 한도 소진의 explain 사유는 `REENTRY_SPENT`("같은 지적으로 앞 단계에 되돌아가 고치는 횟수(재진입 한도)를 모두 써서 멈췄습니다"), 실행 결과의 사유 코드는 그대로.
- 사용량은 provider numeric input/output/cached input만 저장, 미수집은 null/미수집일 뿐 0이나 비용으로 추정 안 함. usage.measurements: metric/value/known_attempts/unknown_attempts/complete. CLI 설정 오류·control parser 실패는 ExecutionBlocked event의 안전한 reason으로 봄.
- 목록 검색 예: `devroster task list --search login --state blocked --project MyProject --limit 50 --page 2 --json`

</details>

### 비용 상한은 추정치입니다

예산과 하루 상한은 보고된 사용량과 가격표로 계산한 **추정 비용**이며 실제 청구액이 아닙니다(구독형·비용을 모르는 호출은 빠짐). 하루 상한은 새 AI 호출 시작 전에 막는 선이라 진행 중 호출은 끝까지 돌고, 여러 작업·Studio가 동시에 시작한 호출만큼 넘을 수 있습니다. 실제 지출 한도는 AI 제공자의 결제 설정에서도 겁니다([하루 상한으로 멈췄을 때](operations.md#하루-상한으로-멈췄을-때)).

<a id="7-통합-백업"></a>

## 통합 백업

DB·설정·작업 산출물을 ZIP 하나로 묶습니다(인증 값, source Git, worktrees, venv 제외). 업그레이드·이동 전에 만듭니다.

1. 실행·검증 중인 작업이 없을 때(있으면 거부) managed config/output 바깥의 새 `.zip`으로 만들고 검사합니다.

   ```sh
   devroster backup create /safe/my-project.zip --json
   devroster backup inspect /safe/my-project.zip --json
   ```

2. 신뢰할 수 있는 곳에 보관합니다(SHA 검사는 무결성용이며 서명/암호화가 아님).

<details>
<summary>자세히: 조건, 포함·제외, 비밀값, 한도</summary>

- Canonical DB(`state.db`)나 Studio DB(`studio/studio.db`) 중 하나 이상 필요, 둘 다 있으면 같은 시점으로 담음(format 2, manifest `studio_present`). 웹 화면 백업은 canonical DB 필요.
- 실행/검증/command/attempt/lease가 활성이면 거부. command 행은 그 리스(`command:`·`agent-web:`)가 살아 있거나 웹 요청 대기 1분 안일 때만 활성(멈춘 프로세스의 행은 안 막음, [자세히](operations.md#실행이-갑자기-끝났을-때)). writers를 직렬화한 채 SQLite snapshot과 managed 설정·task 산출물을 복사하고 입력이 바뀌면 거부.
- **포함**: canonical·Studio DB, workspace marker, config/starter/data JSON·문서, task별 canonical/attempt/checkpoint/verification 산출물. **제외**: .env/.mcp.json/auth stores, source Git, worktrees, venv/dependencies, process registry.
- config의 secret key/등록된 secret은 마스킹, DB·immutable evidence에서 알려진 unredacted secret이 나오면 digest를 조용히 바꾸지 않고 거부.
- 백업 결과에 "작업 데이터에 DevRoster 미끼 값이 남아 있습니다(미끼 값 감지가 생기기 전에 저장한 기록 등). 백업은 만들었습니다."가 붙을 수 있습니다. 미끼 값은 비밀이 아니라 백업은 정상이고, 복원해도 보낼 때 다시 가려집니다([출력 미끼 값](operations.md#출력-미끼-값)).
- Manifest의 경로/size/SHA256 검사, 전체 expanded 512MiB/10000 files, 일반 파일 64MiB(DB는 전체 한도) 제한. 검사만으로 source Git·provider 인증이 복원되지는 않음.

</details>

<a id="8-복원"></a>

## 복원

복원본은 실행·게시가 꺼지고 기존 승인이 무효인 채로 시작합니다.

```sh
# destination은 아직 없는 새 폴더여야 합니다(기존 폴더에는 복원하지 않음).
# 외부 설정을 쓰는 프로젝트도 bundle 안의 경로는 `.agent-dev/...`로 같고, 복원본은 새 project-local workspace입니다.
# 원래 workspace_id·소스 경로는 가져오지 않고, 공통 MCP 연결은 비활성 프로젝트 전용 연결로 복원됩니다.
devroster backup restore /safe/my-project.zip /path/to/restored-project --json
cd /path/to/restored-project
devroster doctor
# 소스 Git은 백업에 없으므로 별도로 준비하고 프로젝트 설정에서 모듈 경로를 다시 지정합니다.
git clone SOURCE_URL /path/to/source-checkout
```

1. 목적지 repository/profile을 검토하고 source checkout·provider 로그인을 준비합니다.
2. 복원된 task를 바로 resume하지 않고 새 design/plan/task 승인을 진행합니다.
3. 확인이 끝나면 꺼져 있는 실행을 켭니다: `devroster refactor configure execute`. 게시도 쓴다면 `devroster refactor configure publish`. 켜기 전에는 `task run`이 거부됩니다.

<details>
<summary>자세히: 검사·복원 방식, 복원본의 초기 상태</summary>

- 복원 전 모든 entry/hash, DB integrity/FK/schema를 검사하고 traversal/중복/symlink/숨김 credential 경로 거부. 임시 폴더에 풀어 검증한 뒤 덮어쓰지 않는 원자적 이동으로 새 폴더를 만들며(이미 있는 폴더는 빈 폴더도 안 됨), 이 이동을 지원하지 않는 시스템에서는 거부.
- 복원본: 실행·게시 off, 승인 invalidated, lease fencing 증가, grants consumed, command cache 무효화, pending outbox dead, 비종료 task blocked, runner 인증 선언 false·tool disabled. 원본 DB/승인은 그대로, immutable snapshot·terminal evidence는 역사 자료로 보존. 기존 task ID/승인으로 원래 workspace를 실행하려 해도 경로 검사가 거부.

</details>

<a id="2-프로젝트-격리와-이동"></a>

## 프로젝트 격리와 이동

프로젝트 데이터는 그 프로젝트의 `.agent-dev/`·`output/`에 두고 설치된 package 폴더에는 쓰지 않습니다. 하위 폴더에서도 marker를 찾아 같은 workspace를 씁니다.

- Git ignore에 `/.agent-dev/`와 generated output 디렉터리를 추가합니다. source code와 필요한 business AGENTS.md는 일반 Git 관리대로 두고, Provider 인증 파일·환경변수는 프로젝트 간 복사하지 않습니다.
- 옮긴 뒤 새 task는 새 경로에서 worktree를 준비하지만 승인된 snapshot은 당시 절대 경로라 자동 재개하지 않습니다.
- 쓰는 workspace는 `devroster doctor --root PROJECT`의 workspace 값으로 봅니다.

<details>
<summary>자세히: 파일 위치, workspace 찾는 순서, 경로</summary>

- `.agent-dev/workspace.json`: format_version=1, project_id, name. `.agent-dev/config/runtime.json`: 실행 플래그(새 workspace는 read=true, execute/publish=false). `.agent-dev/config/profile.json`: repository/phase/role/runner/verification. `.agent-dev/starter/`: 고쳐 쓸 design.md/tasks.json. `.agent-dev/state.db`: SQLite 상태·승인·attempt·event·evidence 참조. `.agent-dev/worktrees/`: task별 격리 source checkout. `output/<시스템명>/<TASK-ID>/`: prompt/output/checkpoint/verification evidence.
- 위치 선택 순서: 명시 `--root` → `AGENT_DEV_CONFIG_ROOT` → 현재 경로의 marker → 기존 source engine 설정.
- Repository profile `path`는 프로젝트 기준 상대 경로(절대 경로도 명시 가능).

</details>

### 설정 위치를 소스와 분리하기

설정·DB를 소스 밖 관리 폴더로 옮깁니다. 관리 폴더 결정 순서: `DEVROSTER_HOME` → 기본 앱 위치의 `bootstrap.json`이 가리키는 폴더 → OS 기본 앱 위치.

```sh
devroster settings location show --root PROJECT            # 관리 폴더와 프로젝트의 실제 저장 위치
devroster settings location plan DEST --scope workspace --root PROJECT   # 사전 점검(아무것도 쓰지 않음)
devroster settings location apply PLAN_ID --root PROJECT    # 복사 → 검증 → 마지막에 위치 전환
devroster settings location recover PLAN_ID --action resume # 중단된 이전 이어서 완료
devroster settings location recover PLAN_ID --action rollback
devroster settings location plan DEST --scope management    # 관리 폴더 전체(DEVROSTER_HOME 미지정 시)
```

관리 폴더를 옮기면 웹·CLI·데스크톱 앱을 모두 다시 열고 `claude auth status`로 Claude 앱 전용 로그인을 다시 확인합니다(macOS는 자격 증명을 Keychain에 둘 수 있음). 옮긴 뒤에는 실행 중인 앱을 끄고 다시 엽니다. 끄기 전에 `devroster app`을 실행하면 실행 중인 앱을 찾지 못해 앱이 하나 더 뜹니다.

<details>
<summary>자세히: 매핑, 옮겨지는 것, 점검·실행, 되돌리기</summary>

- 관리 폴더 `app.json`이 프로젝트마다 고정 `workspace_id`와 소스·설정·실행 위치를 기록. 이 매핑이 소스 안 `.agent-dev/workspace.json`보다 우선하고, 같은 `project_id`의 다른 clone은 다른 폴더라 서로의 DB에 연결되지 않음.
- 외부 설정 폴더: `workspace.json`, `config/`, `state.db`, `studio/studio.db`, `roles/`, `cache/`. 비공개 환경값·OAuth는 `<관리 폴더>/credentials/projects/<workspace_id>/`에 0600. worktree·output은 소스 쪽에 남음.
- 이전 전 점검(실행 중 작업·lease·Studio 작업·CLI 프로세스, 경로 겹침, 디스크 공간, 승인 snapshot의 worktree 경로)이 하나라도 실패하면 실행 불가. 실행은 SQLite backup API로 복사하고 테이블별 행 digest·파일 digest·증거 파일·`orchestrator_v2` 플래그·`refactor compare` 결과를 비교한 뒤에만 위치를 바꾸며 원본은 지우지 않음.
- 화면을 여는 한 번 쓰는 키는 관리 폴더 밖에 두므로 이전에 함께 옮겨지지 않습니다.
- 전환 뒤 새 위치에 쓰기가 있었으면 `rollback`은 거부되고 `rollback_required`가 되니 현재 DB를 보존하는 새 이전이 필요. 저장된 Claude 이어쓰기 세션은 새 CLI 홈에서 새 세션으로 바뀔 수 있으며 이전 실패가 아님.

</details>

<a id="12-안전한-workspace-업그레이드"></a>

## 안전한 workspace 업그레이드

패키지를 pip로 먼저 설치하고, 작업 공간 형식이 바뀌는 버전(0.2.0→0.3.0 지원)이면 `devroster upgrade`로 작업 공간을 올립니다(필요 여부는 [버전별로 올릴 때](#버전별로-올릴-때)).

```sh
devroster upgrade --json                        # 읽기 전용 사전 검사
devroster upgrade --apply --backup /safe/pre-upgrade.zip --json
devroster upgrade --recover --json              # 중단된 journal이 있을 때만
```

<details>
<summary>자세히: 무엇을 바꾸나, 안전 장치</summary>

- marker에 engine_version을 기록하고 최신 profile에 없는 execution limit 기본값을 추가. 새 profile revision/event를 한 SQLite transaction으로 기록하고 approvals/snapshots/history는 안 고치며, limit 없는 이전 snapshot은 bounded compatibility defaults 적용. 이미 0.3.0이면 no-op, 사용자 profile 변경은 `project profile`로.
- engine 버전과 DB schema는 별개. SQLite schema는 서버·CLI가 DB를 열 때 추가형(additive) migration으로 현재 버전 4까지 올리며 먼저 같은 폴더에 `state.db.pre-v<버전>-backup`을 남김(v1·v2 DB는 `state.db.pre-v3-backup`). 더 새 schema DB는 이전 엔진이 열지 않음.
- 실행/검증/command/lease가 활성이면(command 행은 백업과 같은 기준), 지원 안 하는/newer workspace·schema면 거부.
- 적용 전 bundle 규칙의 backup을 만들고 그사이 DB/config가 바뀌면 거부. `--backup` 생략 시 프로젝트 상위 `<project-name>-agent-dev-backups/`에 새 ZIP. 검증된 ZIP은 복구 수단이며 bundle restore는 승인 해제 정책을 따름.
- config는 private durable journal과 atomic replace로 갱신. 정상 실패는 DB/config rollback, 중단되면 `devroster upgrade --recover`가 DB commit event를 보고 finalize/rollback. journal이 있으면 작업 실행·추가 backup을 막고, 원본 config가 나중에 수정됐으면 덮어쓰지 않고 수동 검토 요구.

</details>

## 버전별로 올릴 때

건너뛴 버전의 절을 모두 봅니다. 순서: 통합 백업 → 새 버전 설치([업데이트](#설치와-초기화)) → **꼭 할 일**. 아래 버전들은 작업 공간 형식(`engine_version` 0.3.0)과 DB schema(4)를 바꾸지 않아 `devroster upgrade`가 필요 없습니다. 남은 위험은 [알려진 한계](../SECURITY.md#취약점으로-보지-않는-것알려진-한계)를 보고 신뢰하는 저장소에서만 씁니다. 되돌린 경우를 적지 않은 항목은 확인하지 않았습니다.

| 지금 버전 | 볼 절 |
|---|---|
| 0.6.1 | [0.6.2로](#061에서-062로-올릴-때) |
| 0.6.0 | [0.6.1로](#060에서-061로-올릴-때)부터 |
| 0.5.1 | [0.6.0으로](#051에서-060으로-올릴-때)부터 |
| 0.5.0 | [0.5.1로](#050에서-051로-올릴-때)부터 |
| 0.4.x | [0.5.0으로](#04x에서-050으로-올릴-때)부터 |

<a id="061에서-다음-버전으로-올릴-때"></a>

### 0.6.1에서 0.6.2로 올릴 때

**올리는 순서**(앞 단계를 건너뛰면 백업이나 캐시 비우기가 거부됩니다):

1. 실행·검증 중인 작업과 Studio 작업을 끝내고, 열어 둔 미리보기는 변경 검토 화면에서 **연결 종료**를 누릅니다(앱만 끄면 0.6.1에 미리보기 기록이 남아 백업이 거부됨).
2. 앱과 화면 서버를 모두 끕니다.
3. 프로젝트마다 0.6.1로 백업합니다: `devroster backup create /safe/pre-upgrade.zip`(파일 이름은 매번 새로).
4. 0.6.2를 설치합니다. 명령어로 설치했다면 `uv tool install --force git+https://github.com/edcs960/devroster`(`pipx`도 `--force`)로 이미 있는 0.6.1을 바꿉니다.
5. macOS·Linux는 앱을 열기 전에 프로젝트마다 `devroster worktree cache-clear --apply`를 실행합니다(이유는 아래 첫 항목).
6. `devroster doctor`로 확인하고 `devroster app`으로 엽니다.

문제가 생기면 3번의 ZIP을 새 폴더에 복원합니다([복원](#복원)).

**꼭 할 일**(해당하는 것만):

- **격리 캐시(위 5번)**: 0.6.1에서 검증·확인 명령·훅을 격리 실행해 내 도구 캐시(npm·uv 등)를 복사해 둔 프로젝트는 올린 뒤 격리 명령이 "프로젝트 격리 캐시에 … 사용자 캐시 사본이 있어 실행하지 않음"으로 멈춥니다. 프로젝트마다(그 프로젝트를 연 채로) 실행 중인 작업과 미리보기를 먼저 끝내고 `devroster worktree cache-clear --apply`를 한 번 실행하면 풀리고, 다음 실행이 캐시를 다시 만듭니다([격리 캐시 비우기](operations.md#격리-캐시-비우기)).
- 앱·화면 서버(데스크톱 앱 포함)와 실행 중이던 작업을 다시 시작하고, 화면은 터미널에 출력된 열기 파일 경로(Windows·WSL은 `http://127.0.0.1:…/launch?…` 주소)를 Cmd(macOS)·Ctrl(Windows·Linux)+클릭해 엽니다. 즐겨찾기·주소 직접 입력으로 연 탭은 화면 기능을 쓸 수 없습니다. `--port`는 화면 포트(`8766~8768`·`11760~11799`) 안에서만 고를 수 있고, 반대로 미리보기 서비스와 허용 origin은 이 포트를 쓰면 안 됩니다.
- 캐시·임시 폴더 밖에 파일을 쓰는 MCP 서버는 시작 직후 끝나 연결 검사가 "MCP 프로세스가 종료되었습니다." 오류가 될 수 있으니(실측: 격리 밖 경로에 로그를 쓰던 서버) 쓰기 위치를 캐시·임시 폴더로 옮기거나 쓰기 실패를 무시하게 고칩니다.
- 오류로 보이는 저장된 MCP 연결은 이유대로 고쳐 다시 등록·확인합니다(`bun ./server.ts`는 `bun install`을 한 뒤 `bun --no-install ./server.ts`로).
- 웹·DB(localhost 포함)·외부 API가 필요한 기존 MCP 연결은 **네트워크 허용 (설치된 로컬 MCP)**을 켜고 다시 확인합니다(기존 연결은 카탈로그와 관계없이 꺼진 채). 홈에 쓰는 MCP 서버(Serena 등)는 실패할 수 있습니다([고치는 법](operations.md#mcp-서버가-격리-때문에-실패할-때)).
- 네트워크를 끈 검증·확인 명령·훅이 프록시 환경변수나(macOS) 실행 전부터 떠 있던 로컬 서버(DB·개발 서버·패키지 미러 등)에 기대면 실패하니, 그 명령의 **네트워크 허용**을 켜거나(작업을 새로 승인) 허용 로컬 포트(`"local_ports": [5432]`, 훅은 다시 승인)를 적습니다. 허용 로컬 포트는 이미 승인한 기존 작업에는 적용되지 않으니 작업을 새로 승인합니다.
- macOS 격리 안에서 Playwright WebKit·Quick Look 썸네일·`shortcuts run`·백그라운드 `URLSession`·`defaults write <도메인>`을 쓰던 명령은 실패하니 Chromium으로 바꾸거나 격리 밖에서 실행하고, 설정은 작업 폴더 안 파일에 씁니다.
- 셸 시작 파일·도구 자격 파일이 있는 폴더(`~/.config/rclone`·`~/.config/op`·`~/.op` 등) 안이나 위에 등록한 프로젝트는 올린 뒤 다음 실행부터 거부되니 저장소 폴더로 다시 등록합니다.
- 작업 폴더에 폴더 밖에도 이름이 있는 일반 파일(하드 링크)이 있으면 쓰기를 허용한 격리 실행이 시작되지 않으니 복사본으로 바꾸거나 복제·복사 방식으로 다시 설치합니다.
- 작업 훅(`.ai/hooks`)은 폴더 안 모든 파일이 승인 대상입니다. 보통 폴더의 기존 승인은 그대로 유효하지만, **`.devroster-skill.json`이 `.ai/hooks` 맨 위에 있는 폴더(실측: `SKILL.md`나 보통 훅 폴더는 승인 유지. Windows는 대소문자만 다른 파일 이름이 섞인 폴더, Python 버전이 바뀐 경우도 가능)는 기존 승인이 무효가 되어 이미 승인한 작업에서도 그 훅이 "다시 승인" 안내와 함께 실행되지 않습니다.** `devroster rules hooks`로 내용과 지문을 보고 `devroster rules approve-hooks <지문>`(또는 설정 화면 4단계 '프로젝트 훅')으로 다시 승인합니다. 다시 승인한 훅은 새로 승인한 작업부터 쓰입니다. 이미 승인한 작업에서는 훅을 다시 승인해도 실행되지 않으니(코드에서 확인) 그 작업도 새로 승인합니다. 웹에서 확인한 뒤 설정 저장·훅 재승인·비밀값 등록 등으로 기준이 바뀌면 실행 시작 때 **입력·범위 확인**을 다시 누릅니다.
- 커밋 훅으로 하던 검사·서식 정리는 게시 전 훅(`before_publish`, 격리 실행)으로 옮기고, Gerrit Change-Id처럼 꼭 필요하면 설정 5단계 '게시 때 저장소 훅 실행(격리 밖)'을 켭니다. `post-checkout` 훅이 하던 작업 폴더 준비는 직접 합니다.
- `git config`로 설정을 더했거나 원격을 추가·변경했거나 `git maintenance register`·`git sparse-checkout`·훅 도구를 설치했으면 `devroster worktree git-check`로 보고, 직접 바꾼 것이면 `devroster worktree git-trust <지문>`(작업실 **Git 설정 확인**도 됨).
- 업그레이드 전에 `design refine`한 설계로 만들어 아직 승인하지 않은 계획은 설계에 이어 읽히는 등록 값이 있으면 새로 거부되니 같은 순서로 다시 만듭니다.
- GitHub 게시를 쓰면서 push 주소가 여럿이거나 ssh 별칭(`git@work:…`)이면 프로필 JSON의 `repositories.<모듈>.github_repository`에 `호스트/소유자/저장소`를 적습니다. fork로 push해 원래 저장소에 PR을 여는 흐름은 지원하지 않습니다([게시](operations.md#게시)).
- `hooks.json`에 GitLab·AWS 키 ID·Slack·Google·Stripe 운영 키 형식의 값이 있으면 환경변수 이름이나 `xoxb-…` 같은 자리표시로 바꿉니다. 0.6.2는 이런 값을 등록하지 않아도 가려 이미 승인한 훅도 실행되지 않습니다.
- 제목만 두고 아직 승인하지 않은 설계는 본문을 채워 `design refine`부터 다시 합니다(범위·수용 기준·제약 제목 아래가 비면 부족 판정, [설계·계획 등록](operations.md#설계계획-등록)).
- 작업이 하위 모듈 포인터·`.gitmodules`를 바꿨거나 중첩 Git 저장소가 있으면 게시가 거부되고, 원본 저장소 Git 폴더 안 항목이 링크면 DevRoster의 git이 멈추니 실제 폴더로 되돌리거나 `objects/info/alternates`를 씁니다([게시](operations.md#게시), [고치는 법](operations.md#원본-저장소-git-폴더-안의-링크)).

<details>
<summary>자세히: 바뀌는 것 29가지와 0.6.1로 되돌리면(할 일이 있는 것부터)</summary>

- **화면 여는 방법**: 앱·단독 서버(`studio`·`setup --web`·`dashboard`)가 터미널에 키가 든 주소 대신 키 없는 **열기 파일 경로**(`file:///…/open-….html`, 한 번만·10분 안에 사용. Windows·WSL은 `http://127.0.0.1:포트/launch?n=…&next=…#k=…` 주소)를 출력하고, Cmd(macOS)·Ctrl(Windows·Linux)을 누른 채 클릭해 엽니다. 화면 기능은 DevRoster가 연 탭에서만 쓸 수 있어 즐겨찾기·주소 직접 입력·"새 탭에서 열기"로 연 탭은 화면만 보이고 다시 열라는 안내가 나옵니다. 화면 서버 포트는 `8766~8768`·`11760~11799` 안에서만 열리고 `--port`가 범위 밖이면 거부되며, 저장된 프로젝트 포트가 범위 밖이면 기본값이나 예비 값으로 바뀝니다. 올린 뒤 이전 버전 앱·화면 서버·작업이 살아 있으면 다시 시작하라는 안내가 나오고, 이전 버전 작업이 끝날 때까지 열기 파일을 만들지 않으며, 이전 버전을 쓰던 브라우저의 `127.0.0.1` 사이트 데이터(위 포트)를 지우면 더 안전합니다([웹 가이드](web-user-guide.md#새-웹-작업실-빠른-시작)). 되돌리면: 0.6.1은 키가 든 주소를 출력해 여는 방식이었습니다(되돌려 실행해 보지는 않음).
- **MCP bun 실행 문법**: 확인 안 한 패키지 자동 설치를 막으려 진입 앞에 `--no-install` 필수(`bun --no-install [옵션] ./경로.ts`), 연결 환경변수 `BUN_OPTIONS`·`BUN_INSPECT*`(디버거) 거부([자세히](operations.md#mcp-실행-확인)).
- **MCP 실행 문법 다듬기**([ADR 0016](adr/0016-mcp-launch-grammar.md)): node `--import`·`--loader` 값에 한글·가운데 공백 경로 허용(앞뒤 공백·`?`·`#`·`%`·`\`·`|` 등은 계속 거부, Windows 절대 경로는 `file:///C:/폴더`로 안내. `C:/`는 node가 URL 스킴으로 읽어 멈추므로 거부, T-187). 경로에 `..`가 있는 node·python 파일이 없으면 바로 "찾지 못함". `node ./a/../server.js`처럼 같은 파일을 두 번 재던 연결은 확인 목록이 한 줄로 줄어 한 번 다시 확인. 미리 불러오는 이름이 프로젝트 자신의 package.json `name`, bun `--cwd`·`--config` 두 번, POSIX에서 bun 진입·`--cwd`·설정·환경 파일 경로의 `\`, `./` 없이 `.`으로 시작하는 미리 불러오기(`-r .evil/x.js`)는 저장된 연결도 오류이니 파일 경로·한 번만·`/`로 고침.
- **MCP 네트워크 허용**: 기존 연결은 내 연결 카드의 설정 > 고급 연결 설정(기본 꺼짐, 카탈로그 기본값·macOS 디버그 포트 한계·내보내기는 [자세히](operations.md#mcp-서버-격리)). 되돌리면: 0.6.1은 `network: true`(`network` 키)가 있는 연결이 하나라도 든 연결 설정 파일의 가져오기를 문서 전체로 거부하고 그 키가 없는 파일은 가져옵니다(실측)("가져오기에는 credential/자료 범위/경로를 포함할 수 없습니다.", 코드에서 확인). 0.6.2의 내보내기는 허용한 연결에만 `network: true`를 씁니다. 켠 채 저장된 연결의 0.6.1 동작은 미확인.
- **MCP 서버 격리**: 로컬 실행(stdio) MCP 서버를 macOS·Linux에서 격리 실행(범위·모드·컨테이너·Windows 예외·기록·연결별 캐시는 [자세히](operations.md#mcp-서버-격리)). 되돌리면: 격리 없음(환경변수만 제한). 캐시·임시 폴더 밖에 쓰는 MCP 서버가 0.6.2에서 시작 직후 끝나도 0.6.1에서는 실행됩니다(실측). 0.6.1의 `cache-clear`는 연결별 MCP 캐시를 지우지 않으니(코드에서 확인) 캐시 폴더 아래 그 `<키>` 폴더를 직접 지움.
- **게시 때 저장소 훅**: 게시(커밋·push)와 로컬 완료의 빠른 병합도 기본으로 저장소 Git 훅(`pre-commit`·`commit-msg`·`pre-push`·`post-merge` 등)을 실행하지 않음(건너뛴 훅 표시·켜는 시점·LFS는 [자세히](operations.md#게시-때-저장소-훅)).
- **원본 저장소 Git 설정 확인**: 저장소를 처음 쓸 때 공유 Git 설정을 관리 폴더 `git-trust.json`에 기록, 바뀌면 작업 승인·역할 시작·게시(미리보기 포함)·로컬 완료가 멈춤([자세히](operations.md#원본-저장소-git-설정-신뢰)). 되돌리면: 이 확인이 없고, 남은 `git-trust.json` 처리는 미확인.
- **네트워크를 끈 격리 명령의 프록시**: **네트워크 허용**을 켜지 않은 격리 실행(검증·확인 명령, 작업 훅, MCP 서버, 보안 검사)은 프록시 환경변수(`HTTP_PROXY`·`HTTPS_PROXY`·`ALL_PROXY`·`NO_PROXY`·`FTP_PROXY`, 대소문자 무관)를 받지 않고(프로젝트가 승인했거나 MCP 연결에 등록한 같은 이름의 값 포함) `NO_PROXY=*`를 받아 `NO_PROXY`를 따르는 도구는 직접 연결합니다. 막는 것은 프록시 환경변수의 상속뿐이라 도구별 설정 파일에 적은 프록시는 관계없습니다(macOS에서 실행 전부터 떠 있던 로컬 프록시면 아래 로컬 포트 규칙으로 막힘). **프록시 환경변수로 이 컴퓨터의 프록시를 거쳐 패키지를 받던 네트워크 차단 명령은 실패할 수 있으니 그 명령의 네트워크 허용을 켭니다.** 네트워크를 허용한 명령은 이전과 같고, 신뢰 검토의 **AI 요청에 영향** 표시에 `FTP_PROXY`가 더해집니다. macOS 네트워크 차단 실행은 `JAVA_TOOL_OPTIONS`에 `-Djava.net.preferIPv4Stack=true`가 더해져 격리 안 Java의 자기 루프백·Gradle 데몬 연결이 되고 그 Java는 `::1`에 붙지 못합니다([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)). 되돌리면: 확인하지 않았습니다.
- **네트워크를 끈 격리 명령의 로컬 서버 접속(macOS)**: **네트워크 허용**을 켜지 않은 macOS 격리 실행(검증·확인 명령, 작업 훅)은 실행 직전에 이 컴퓨터에서 이미 쓰이는 TCP·UDP 포트를 읽어 그 포트로 접속하거나 같은 포트를 열지 못합니다. 명령이 스스로 연 서버에는 그대로 닿고, 이전에는 localhost의 모든 포트에 닿았습니다. 포트 목록을 믿을 수 없거나 포트가 256개를 넘으면 로컬 주소 전체를 막습니다. 증거 첫 줄은 `네트워크 차단(실행 전부터 떠 있던 로컬 서버도 차단)`·`네트워크 차단(포트 목록을 읽지 못해 로컬 포함 모두)`이 되고, Linux는 동작은 이전과 같고 문구만 `네트워크 차단(로컬은 이 명령이 연 서버만)`이 됩니다. 읽기 전용 실행(보안 검사)·MCP 서버·네트워크 허용 명령은 이전과 같습니다. **실행 전부터 떠 있던 로컬 DB·개발 서버·로컬 패키지 미러·adb·LocalStack·에뮬레이터·Ollama에 기대거나 바깥에 이미 떠 있는 고정 포트 테스트 서버를 다시 쓰던 검증 명령은 실패할 수 있습니다.** 바깥 서버를 끄거나 0번 포트(자동 배정, 포트 목록을 읽지 못한 실행에서는 이것도 막힘)를 쓰거나, 그 명령의 네트워크 허용을 켭니다(외부 네트워크도 열리고 작업을 새로 승인해야 적용). 바깥 서버 몇 개에만 닿으면 되면 검증 명령(설정 > 개발·검증의 검증 명령 고급 설정 '허용 로컬 포트' 칸, 또는 프로필 JSON)이나 훅(`hooks.json`)에 허용 로컬 포트 `"local_ports": [5432]`(TCP, 16개까지, 49151 이하, 네트워크 허용과 함께 못 씀)를 적어 그 포트만 열 수 있습니다(0.6.2부터, 새로 승인한 작업부터, 훅은 다시 승인). **승인 기록에 `local_ports_version`이 없는 기존 작업은 포트를 열지 않고 "이 작업은 허용 로컬 포트를 쓰기 전에 승인되어 포트를 열지 않음 — 작업을 새로 승인하세요"를 남기니** 이미 승인한 작업에 쓰려면 작업을 새로 승인합니다. 그 서버가 허락하는 일은 격리 밖에서 일어나니 테스트 전용 서버만 쓰고, 허용한 포트는 그 작업에서 서버로 열 수 없습니다. Gradle은 실행마다 새 데몬을 띄워 연속 실행이 느려질 수 있습니다(`--no-daemon`이면 일정)([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)). 되돌리면: 확인하지 않았습니다.
- **시스템 서비스를 거친 대리 접속·실행·쓰기 막기(macOS)**: 모든 macOS 격리 실행(검증·확인 명령, 작업 훅, 보안 검사, 미리보기 서비스, MCP 서버, 격리한 AI CLI 실행)에서 격리 밖 시스템 서비스가 명령 대신 접속·실행·쓰기를 하는 실측한 길을 막습니다: 서비스 이름으로 찾는 XPC 서비스 전부(시스템 웹 엔진 WebKit, 명령이 직접 만든 앱 번들의 XPC 서비스), 백그라운드 다운로드(`nsurlsessiond`), Quick Look 썸네일 생성기, 설정 쓰기(`defaults`·환경설정 API 경로. 환경설정 서비스에 직접 보내는 메시지는 확인 전). 목록 밖 시스템 서비스·`launchctl kickstart`·다른 앱 설정 읽기는 남은 위험입니다([알려진 한계](../SECURITY.md#취약점으로-보지-않는-것알려진-한계)). **격리 안에서 Playwright WebKit, Quick Look 썸네일, `shortcuts run`, 백그라운드 `URLSession`, `defaults write <도메인>`(환경설정 API로 설정 저장)을 쓰던 검증 명령·훅·MCP 서버는 실패합니다.** WebKit 시험은 Chromium으로 바꾸거나 격리 밖에서 실행하고, 설정은 작업 폴더 안 파일(절대 경로 plist 포함)에 씁니다. iOS 시뮬레이터·`xcodebuild`·XCTest·SourceKit은 확인하지 못했고(XPC 서비스를 쓰면 실패할 수 있음), git·curl·Python·Node·clang·swiftc·codesign, Metal 셰이더 컴파일, 일반 `URLSession`, Playwright Chromium과 미리보기 캡처는 실측한 범위에서 같습니다([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)). 되돌리면: 0.6.1은 이 길을 막지 않아 격리 안 코드가 시스템 웹 엔진 등으로 화면·디버그 포트와 네트워크를 막은 명령의 외부 주소에 닿고 `defaults write`로 홈의 다른 앱 설정에 쓸 수 있습니다(코드에서 확인, 이 보안 보강이 빠짐).
- **셸 시작 파일·도구 자격 파일 읽기 막기**: 격리 실행(검증·확인 명령, 작업 훅, 미리보기 서비스, MCP 서버, 격리한 AI CLI 실행·보안 검사)은 셸 시작·종료 파일(`~/.zshrc`·`~/.bashrc`·`~/.profile` 등), 로그인 항목 폴더(`~/Library/LaunchAgents`, Linux autostart·systemd 사용자 설정 등), 셸·REPL 기록을 읽지 못합니다. 여러 도구의 기본 자격 파일(`~/.pgpass`·`~/.dockercfg`·`~/.cargo/credentials`·`~/.config/hub`·`~/.config/git/credentials`·`~/.vault-token`·`~/.my.cnf` 등)과 폴더 `~/.config/rclone`·`~/.config/op`·`~/.op`는 비밀 경로에 들어가 격리·Claude 차단 규칙·프로젝트 등록 거부가 모두 막습니다. **이 폴더 안이나 위에 등록한 프로젝트는 올린 뒤 다음 실행부터 거부되니** 저장소 폴더로 다시 등록합니다. 격리 안 셸에는 사용자 별칭·함수·`~/.zshenv` 설정이 없고(PATH는 DevRoster가 넘김) `bash`·`sh` 로그인·대화형 셸은 stderr에 `Operation not permitted` 한 줄을 낼 수 있습니다. 홈의 셸 시작 파일이 작업 폴더 안 파일을 가리키는 dotfiles 저장소는 격리 실행이 거부됩니다(`.zshrc` 등은 이전부터, `.zlogout`·`.bash_login`·`.bash_logout`·zsh `.zwc`·`~/.config/zsh`는 새로). Maven `~/.m2`·Gradle `gradle.properties`·`~/.terraformrc`·Yarn `~/.yarnrc`(`.yml`)·Bundler `~/.bundle/config`는 빌드 설정이 섞여 있어 막지 않습니다([검증 격리](operations.md#검증-격리)). 되돌리면: 0.6.1은 이 파일들을 격리 안에서 읽을 수 있습니다(이 보안 보강이 빠짐).
- **하드 링크로 이어진 파일**: 쓰기를 허용한 격리 실행(macOS·Linux)은 시작 직전에 작업 폴더를 훑어 폴더 밖에도 이름이 있는 일반 파일이 있으면 실행하지 않고 이유(파일 개수와 찾는 명령)를 알립니다. macOS 격리 안에서는 사용자 임시 폴더의 `X`에 쓸 수 없습니다. **해결은 복사본으로 바꾸거나 복제·복사 방식으로 다시 설치하는 것입니다**([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)). 되돌리면: 격리 안에서 바뀐 하드 링크로 보호된 원본이 바뀔 수 있습니다.
- **DevRoster 화면 포트 막기(macOS)**: 격리 실행(검증·확인 명령, 작업 훅, 미리보기 서비스, MCP 서버)은 **네트워크 허용**과 관계없이 DevRoster 화면 포트(`8766~8768`·`11760~11799`)와 알려진 디버그 포트에 어느 주소로도 접속하지 못하고(이전에는 디버그 포트를 localhost 주소로만 막음), 화면 포트를 열지도 못하며, 패킷 캡처 장치(`/dev/bpf*`)를 쓰지 못합니다. **이 포트에 서버를 띄우는 테스트는 다른 포트로 옮깁니다.** 미리보기 서비스의 포트나 허용 origin 포트가 화면 포트면 설정 저장과 미리보기 시작·캡처가 거부되고(OS와 관계없음), 예전에 승인한 작업의 캡처 보기·종료는 그대로 되며 예전에 저장한 그대로인 미리보기 항목은 다른 설정을 저장할 때 다시 거부하지 않습니다. 격리 안 코드가 시스템 웹 엔진(WebKit)에 시켜 여는 접속은 위 시스템 서비스 거부로 막습니다([검증 격리](operations.md#검증-격리)). 되돌리면: 확인하지 않았습니다.
- **작업 훅 승인 범위**: 작업 훅 승인 지문이 `.ai/hooks` 폴더 안 모든 파일(하위 폴더·이름·내용)을 한 번의 읽기로 담아 화면에 보인 명령과 승인한 내용이 다를 수 없습니다. 훅이 쓰지 않는 파일이 바뀌어도 다시 승인해야 하고(실행 권한만 바뀐 것은 담지 않음), 보통 기존 승인은 그대로 맞지만 **`.devroster-skill.json`이 맨 위에 있던 폴더와 Windows에서 대소문자만 다른 이름이 섞인 폴더(Python 버전이 바뀐 경우도)는 기존 승인이 무효가 되어 이미 승인한 작업의 훅도 멈추니 다시 승인합니다**(`devroster rules approve-hooks <지문>`). 다시 승인한 훅은 새로 승인한 작업부터 쓰이고, 이미 승인한 작업은 훅을 다시 승인해도 실행되지 않으니 그 작업도 새로 승인합니다(코드에서 확인). 되돌리면: 그 폴더는 0.6.1이 계산한 지문과 달라 다시 미승인이 되고, 거기서 다시 승인하면 0.6.2에서 또 다시 승인해야 합니다(실측). 읽기 실패·심볼릭 링크·정션·특수 파일·UTF-8이 아닌 이름·Windows가 다른 파일로 여는 이름은 훅이 안 쓰는 파일이어도 거부합니다([설정 가이드 8-2](setup-user-guide.md#8-2-프로젝트-훅-aihooks)).
- **승인 확인과 실제 승인 맞추기**: 계획 승인·빠른 수정의 실행 전 확인의 `검증 격리` 줄은 승인 때 snapshot에 실제로 고정될 값으로 계산하고, 승인은 확인한 그 설정·훅으로 snapshot을 만듭니다. **확인 뒤 프로젝트 설정 저장·훅 재승인·비밀값 등록 등으로 기준이 바뀌었으면 실행 시작 때 입력·범위 확인을 다시 누르게 합니다.** 같은 계획의 승인은 웹·CLI·메신저를 통틀어 한 번에 하나이고, 승인을 취소·강제 종료한 뒤 최대 300초 동안 같은 계획의 재승인이 "다른 실행이 이미 작업을 점유하고 있습니다"로 거부될 수 있습니다([웹 가이드](web-user-guide.md#상황별-처리)). 되돌리면: 확인하지 않았습니다.
- **설계 원문의 이어 읽히는 등록 값 가림과 승인 전 거부**: 설계 문서는 저장할 때 주석·목록 표시·표 칸·항목 안 코드 블록을 사이에 두고 이어 읽히는 등록 값도 원문 자리째 `****`로 가립니다. 직접 쓴 설계로 만든 계획은 승인할 때 설계 원문에 등록한 값이 있으면 승인을 저장하기 전에 거부합니다. **업그레이드 전에 `design refine`한 설계로 만들어 아직 승인하지 않은 계획은 새로 거부될 수 있으니** `design refine` → `design approve` → `plan create` → `plan approve` 순서로 다시 만듭니다. 업그레이드 전에 만든 스냅샷의 설계에 이어 읽히는 조각이 있으면 진행 중인 작업의 자동화 테스트 역할에 줄 수용 기준 가운데 설계에서 뽑은 기준(`DC-01`…)의 글이 모두 빠지고 설계 원문은 가려서 줍니다([설정 가이드](setup-user-guide.md#9-ai-도구-공통)). 되돌리면: 확인하지 않았습니다.
- **화면 캡처 실행 도구 조건**: 미리보기 캡처는 앱의 환경변수와 현재 폴더를 물려받지 않고 시스템 기본 환경변수와 확인을 통과한 `PATH`만으로 실행하며 브라우저 자체 샌드박스를 켭니다. `DEVROSTER_PLAYWRIGHT_MODULE`·`DEVROSTER_BROWSER_EXECUTABLE`은 절대 경로여야 하고 작업 폴더·격리 캐시·임시 폴더처럼 AI가 실행한 코드가 바꿀 수 있는 곳에 있으면 캡처하지 않으며, Node는 `PATH`에서 찾아 22.15 이상(23은 23.5 이상)이어야 합니다. **`NODE_OPTIONS`·`NODE_PATH`·`PLAYWRIGHT_*`·프록시 변수로 캡처 브라우저를 바꾸던 설정은 더 이상 적용되지 않습니다.** 조건에 맞지 않으면 **실제 화면 미리보기**에 캡처하지 않은 이유가 나옵니다([웹 가이드](web-user-guide.md#6-변경-검토), [캡처 실행 도구](operations.md#캡처-실행-도구)). 되돌리면: 확인하지 않았습니다.
- **격리가 통째로 가리는 폴더와 작업 폴더가 겹칠 때**: 작업 폴더나 격리 안에서 다시 여는 폴더가 프로젝트 격리 캐시 루트(다른 프로젝트의 캐시), 임시 폴더 루트, 화면 실행 키·브라우저 보호 폴더와 같거나 그 안에 있거나 그것을 품으면 "격리 실행을 시작하지 않았습니다(…겹침: <경로>)…"로 멈춥니다. 보호할 위치가 AI CLI 세션 폴더(Claude CLI 홈 등) 안에 있거나 다시 여는 홈 안 임시 폴더를 품어도 멈춥니다. 이런 폴더에 둔 프로젝트는 겹치지 않는 폴더로 옮깁니다([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)). 되돌리면: 확인하지 않았습니다.
- **규칙·스킬 동기화와 링크**: `devroster rules sync`·**저장소에 설치**(`devroster skills sync`)는 저장소의 `.claude`·`.agents`나 그 안 `skills`가 심볼릭 링크(예: 개인 `~/.claude`를 가리킴)면 그 안에 링크·사본을 만들거나 지우지 않고 설치할 스킬은 충돌로 알림(실제 폴더를 둠). `.ai`·`.ai/rules`가 링크면 규칙 첨부·`rules init` 거부. `CLAUDE.md` 등은 무작위 임시 이름을 거쳐 씀. Git `info/exclude`가 링크·특수 파일·하드 링크이거나 공용 Git 폴더가 다른 저장소 것(`commondir`)이면 동기화·작업 폴더 준비가 멈춤([자세히](operations.md#git이-무시하는-파일)). 되돌리면: 링크를 따라 그 너머(예: 개인 `~/.claude/skills`)에 쓸 수 있음(코드에서 확인, 보안 보강 빠짐).
- **작업 폴더를 읽는 Git의 필터**: 작업 폴더를 읽는 git(정리·변경 확인·로컬 완료의 작업 폴더 상태 확인·추적성·검토 등)은 Git 필터(LFS·git-crypt 등)를 실행하지 않음. 게시, 작업 폴더 준비, 로컬 완료에서 내 체크아웃을 확인하고 빠른 병합하는 git은 그대로 씀. **LFS·git-crypt 저장소는 시간만 바뀐 파일이 바뀐 것으로 보여 정리가 작업 폴더를 남기거나 변경 검토에 나올 수 있습니다**([자세히](operations.md#devroster가-실행하는-git이-따르지-않는-저장소-설정)). 저장소 Git 설정을 읽지 못하면(깨진 설정 파일) 그 확인이 멈추거나 바뀐 것으로 봄. 0.5.0 시작 상태로 되돌릴 때의 필터 파일은 [범위 밖 변경 처리](operations.md#범위-밖-변경으로-차단된-단계-처리).
- **pytest 관찰 파일 위치**: 관찰 plugin·결과를 시스템 임시 폴더(다른 프로그램이 plugin을 바꾸거나 결과 자리에 링크를 둘 수 있었음) 대신 관리 폴더 안 실행별 폴더에 두고 실행 뒤 삭제. **Linux에서 0.6.1의 `TMPDIR` `/tmp` 아래 제한이 없어집니다**([자세히](operations.md#격리-때문에-실패할-때)). 되돌리면: 시스템 임시 폴더와 Linux `TMPDIR` 제한이 돌아옴(코드에서 확인, 보안 보강 빠짐).
- **DevRoster가 실행하는 Git의 저장소 설정**: 격리 밖에서 자기 일로 실행하는 git(작업 폴더 준비·정리, 검토, 게시 등)과 `gh`는 저장소 훅·`core.fsmonitor`·`ext::` 전송·교체 개체(replace ref)를 따르지 않음([자세히](operations.md#devroster가-실행하는-git이-따르지-않는-저장소-설정)).
- **출력 미끼 값(기본 켜짐)**: 관리 폴더에 가짜 접근 키 파일 두 개(미끼)를 두고, AI 도구 출력·답·바뀐 파일·게시할 변경에 그 값이 나타나면 그 단계를 멈추거나 게시하지 않습니다. 작업 밖 파일을 읽은 흔적을 잡는 감지 장치이고 읽기 자체를 막지는 않으며, 멈추면 실시간 로그와 작업 폴더 변경을 보고 지시문이나 관리 폴더로 가는 링크를 점검한 뒤 이어서 실행합니다. 끄는 명령은 `devroster honeytoken off`(상태 `devroster honeytoken status`)입니다. 백업 결과에 "작업 데이터에 DevRoster 미끼 값이 남아 있습니다(미끼 값 감지가 생기기 전에 저장한 기록 등). 백업은 만들었습니다."가 붙을 수 있으나 백업은 정상입니다([출력 미끼 값](operations.md#출력-미끼-값)). 되돌리면: 확인하지 않았습니다.
- **사용자 서비스 설정 감시(macOS)**: 격리 실행이 도는 동안과 끝난 뒤 60초 동안 `launchctl print-disabled`로 사용자 서비스의 켜기·끄기 설정을 5초마다 읽어, 바뀌면 관리 폴더의 `launchd-watch` 폴더에 기록하고 터미널 명령의 stderr·AI CLI 실행 로그·앱 화면 상단 알림(**확인함**으로 지움)·`devroster doctor`의 `launchd` 항목으로 알립니다. 되돌리지는 않습니다. launchd 설정 파일(`/private/var/db/com.apple.xpc.launchd/disabled.<uid>.plist`)은 격리 안에서 읽지 못하고, 명령마다 시작 전과 끝날 때 보통 수 ms(`launchctl`이 응답하지 않으면 각각 최대 2초)가 더 걸립니다([설정 가이드 — 사용자 서비스 설정 변경 경고](setup-user-guide.md#사용자-서비스-설정-변경-경고)). 되돌리면: 0.6.1은 감시하지 않고 `launchd-watch` 폴더를 읽지 않습니다(폴더는 남음).
- **격리 캐시의 사용자 캐시 사본**: 0.6.1이 복사해 둔 내 도구 캐시 사본은 0.6.2가 보호 경로 겹침을 확인할 수 없어 그 프로젝트의 격리 명령을 "프로젝트 격리 캐시에 … 사용자 캐시 사본이 있어 실행하지 않음"으로 거부합니다. 그 프로젝트에서 실행 중인 작업 없이 `devroster worktree cache-clear --apply`를 하면 풀리고, 0.6.2가 새로 만든 캐시는 통과합니다. 되돌리면: 확인하지 않았습니다.
- **키 형식 가리기 확대**: GitLab·AWS 키 ID·Slack·Google·Stripe 운영 키 형식도 등록하지 않아도 가립니다(0.6.1은 `sk-`·`gh*_`·PEM). `hooks.json`에 이런 값이 있으면 이미 승인한 훅도 실행되지 않고 규칙·스킬 승인과 Studio 초안 확정이 거부될 수 있으니 자리표시로 바꾸고, 확정되지 않는 Studio 초안은 그대로 다시 저장한 뒤 확정합니다([설정 가이드](setup-user-guide.md)).
- **설계 승인 조건**: 범위·수용 기준·제약 제목 아래에 본문이 있어야 하고 수용 기준은 100개까지입니다(0.6.1은 세 제목만 있으면 통과). 이미 유효한 승인은 다시 검사하지 않습니다([설계·계획 등록](operations.md#설계계획-등록)).
- **GitHub 게시의 PR 저장소**: 0.6.1은 `--repo` 없이 `gh`가 골랐고 0.6.2는 게시가 정합니다. push 주소가 여러 저장소를 가리키거나 읽을 수 없으면 멈추고, ssh 별칭 주소는 `github_repository`가 필요합니다([게시](operations.md#게시)).
- **하위 모듈·Git 폴더 링크**: 하위 모듈 포인터·`.gitmodules` 변경이나 중첩 Git 저장소가 있으면 게시를 거부하고, 원본 저장소 Git 폴더 안 링크가 있으면 DevRoster의 git이 멈춥니다(0.6.1에는 두 검사가 없음)([고치는 법](operations.md#원본-저장소-git-폴더-안의-링크)).

0.6.1 작업 공간(신뢰 기록, 환경변수, MCP 연결 승인, 승인한 작업)을 0.6.2가 오류 없이 여는 것과, 0.6.2에서 승인한 작업·신뢰 기록·환경변수를 0.6.1이 오류 없이 여는 것은 macOS에서 실측했습니다(`devroster upgrade`는 변경 없음, 작업 실행·Linux·Windows는 확인하지 못함).

</details>

### 0.6.0에서 0.6.1로 올릴 때

백업: `devroster backup create /safe/pre-0.6.1.zip`. macOS 검증 격리의 보안 수정(격리 밖 Java 프로그램에 붙는 길 차단)이 들어 있어 **0.6.0으로 되돌리면 그 수정이 빠집니다.** **꼭 할 일**:

- 저장된 `uv run server.py` 같은 MCP 연결은 이전 확인을 인정·이전하지 않아 오류로 보이니 이유대로 고쳐 다시 등록·확인합니다.
- 격리 안에서는 JVM에 실행 중 붙는 방식(Mockito inline mock maker self-attach, `jcmd`, 실행 중 붙는 프로파일러)이 안 되니 에이전트는 `-javaagent`로 붙입니다.
- Linux `TMPDIR`이 `/tmp` 밖(`/scratch`·`/var/tmp` 등)이면 pytest 게이트가 멈추니 `/tmp` 아래 링크 없는 자기 소유 폴더나 `/tmp`로 지정합니다.
- Windows에서 작업 폴더와 관리 폴더가 다른 드라이브(또는 네트워크 공유)면 Gemini를 실행하지 않으니 같은 드라이브에 둡니다.

<details>
<summary>자세히: 바뀌는 것 14가지와 0.6.0으로 되돌리면</summary>

- **macOS 격리 안 Java attach**: 격리 실행은 사용자 임시 폴더의 JVM attach 자리를 만들거나 격리 밖 JVM의 attach 소켓에 접속·삭제·이동하지 못함(자리 이름은 [검증 격리](operations.md#검증-격리)). 0.6.0에서는 격리 밖에서 attach를 받는 JVM(진단 도구·프로파일러가 한 번 붙은 JVM)에 에이전트를 올려 격리 밖 권한으로 코드를 실행하거나 attach 소켓을 사칭할 수 있었음. Mockito self-attach는 0.6.0에서도 실패했고 작업 폴더 안 소켓·격리 밖 동작은 그대로. 되돌리면: 그 문제가 다시 생김.
- **MCP 실행 문법**: 실행 확인이 실행될 코드를 잴 수 있는 형태만 허용. uv는 `uv sync` 뒤 `uv run --no-sync [--directory 폴더] 경로.py`만(연결 환경변수 `UV_*`·`VIRTUAL_ENV` 불가), `go run`·`java` 같은 호스트·테스트 실행·감시·디버그 옵션은 거부([허용 형태](web-user-guide.md#stdio-mcp), [고치는 법](operations.md#mcp-실행-확인), [ADR 0016](adr/0016-mcp-launch-grammar.md)).
- **Gemini 앱 홈 `.env`**: 앱 전용 Gemini 홈의 `.gemini/.env`는 로그인 이름·프록시만 Gemini 실행에 넣고 그 밖(`NODE_OPTIONS`·`GOOGLE_GEMINI_BASE_URL` 등)은 빈 값이니 앱 실행 환경에 둠. 그래서 전에 거부되던 설정이 같은 파일의 API 키로 기본 Gemini 주소에 연결될 수 있고, Cloud Shell 로그인 판정은 실제 대입되는 프로젝트로 맞춤([자세히](multi-ai-user-guide.md#작업-폴더의-env는-쓰지-않는다)).
- **Gemini 실행별 정책 파일**: 관리 정책(`--admin-policy`)·시스템 설정·무시 파일을 사용자 임시 폴더(다른 프로젝트의 검증 명령 등이 쓰기와 읽기 사이에 바꿀 수 있었음) 대신 관리 폴더 안 실행별 폴더(0700, 새 파일로만 만들고 실행 뒤 삭제, 강제 종료로 남으면 하루 지난 것부터 다음 실행이 지움)에 두고 CLI 홈 파일도 링크를 따라가지 않음. 되돌리면: 다시 사용자 임시 폴더(보안 보강 빠짐).
- **격리 캐시 비우기**: 격리 캐시를 쓰는 명령(미리보기, 작업 뒤 훅, 검증 등)이 하나라도 실행 중이면 `devroster worktree cache-clear --apply` 거부, 미리보기를 끄고 끝난 뒤 다시 함([자세히](operations.md#격리-캐시-비우기)). 캐시 뿌리의 `.locks`·`.state`는 격리 안에서 가림. 되돌리면: 실행·검증 중인 작업만 보고 거부해 미리보기 등이 쓰는 중에도 비움.
- **격리 참고 기록**: 격리가 일부를 빼고 실행했으면 증거·미리보기 세션·AI CLI 로그에 `[격리 참고: …]`를 남김. macOS 사용자 임시 폴더 위치를 모르면 30초 뒤 다시 물음(경우 목록은 [검증 격리](operations.md#검증-격리)).
- **Linux pytest 관찰 폴더**: `TMPDIR`이 호스트 `/tmp` 아래일 때만 엶. 위 폴더가 남의 소유이거나 누구나 쓸 수 있는데 sticky 비트가 없어도 거부(구성원 없는 자기 전용 그룹 쓰기는 허용). macOS 영향 없음. 되돌리면: `/tmp` 밖 관찰 폴더도 엶(보안 보강 빠짐).
- **Linux 아직 없는 보호 위치**: 없는 보호 위치(예: 홈 안 링크가 가리키는 홈 밖 dotfiles)는 가장 가까운 있는 상위 폴더를 읽기 전용으로 묶어 그 폴더에 쓰는 검증 명령이 실패할 수 있음([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)).
- **Linux 네트워크 허용 명령 알림**: 네트워크 허용을 켠 격리 명령(검증·훅·미리보기·AI CLI)은 호스트 네트워크로 localhost 서비스·디버그 포트·추상 유닉스 소켓(X11 등)에 닿고, 이 버전은 로그에 `[격리 참고: …]`로 알리기만 함([격리 범위](../SECURITY.md#취약점으로-보지-않는-것알려진-한계)).
- **AI CLI 격리(실험)**: 프로필 최상위 `cli_sandbox`(`off` 기본·`prefer`·`require`)로 새로 승인한 작업의 Claude·Gemini 단계를 OS 격리 안에서 실행, `off`는 저장하지 않음([자세히](operations.md#ai-cli-격리실험)). 되돌리면: `cli_sandbox`를 저장한 프로필은 0.6.0이 승인 때 `Unknown profile configuration key.`로 거부하니(코드에서 확인) 그 항목을 먼저 지움. 0.6.1에서 승인한 작업을 0.6.0이 이어서 실행하는지는 미확인.
- **미리보기 유휴 종료**: DevRoster가 띄운 미리보기 서비스는 그 세션의 캡처·요소 코멘트·화면 검토 결정이 30분 없으면 종료(브라우저 직접 접속은 안 셈, 연결만 한 서비스 제외). 다음 동작 때 이유와 **다시 켜기**가 나오고 실행 정보를 확인한 뒤 다시 시작([훅과 미리보기](operations.md#훅과-미리보기), [변경 검토](web-user-guide.md#6-변경-검토)).
- **실행 전 확인의 하루 상한**: 계획 승인·빠른 수정·실행·이어서 실행 전 확인에 오늘 종량제 추정 사용과 하루 상한 한 줄. 닿았거나 읽지 못해도 경고만 하고 승인은 막지 않음([자세히](operations.md#하루-상한으로-멈췄을-때)).
- **스킬 확인 안내**: `.ai/skills`가 바뀌어 멈출 때 바뀐 파일 목록이 작업 시작 커밋 기준이라 커밋한 변경도 보임. 실행 전 확인에 프로젝트 `.ai/skills`의 커밋 안 한 수정 개수, 스킬 사본 경로가 너무 길면 `DEVROSTER_HOME`을 짧은 경로로 옮기라는 안내([자세히](operations.md#스킬-확인으로-멈췄을-때)).
- **확인 창 `Ctrl+Enter`**: 되돌릴 수 있는 확인 창(Studio 문서 다시 생성·템플릿이나 파일 내용으로 바꾸기, 설정의 저장 전 역할 삭제·검증 명령을 기본값으로)은 `Ctrl+Enter`로 확인, 되돌릴 수 없는 확인은 버튼을 직접 누름([웹 가이드](web-user-guide.md#새-웹-작업실-빠른-시작)).

</details>

### 0.5.1에서 0.6.0으로 올릴 때

백업: `devroster backup create /safe/pre-0.6.0.zip`. **0.6.0에서 쓴 자료를 0.5.1로 되돌려 쓰는 것은 지원하지 않습니다**(새 설정 항목·승인 기록·확인 기록을 0.5.1이 못 읽거나 다르게 읽을 수 있음). 0.5.1에서 승인한 작업은 승인 기록대로 검증 격리 없이 그때 공통 지침으로 이어서 실행하고, 새 기본값은 0.6.0에서 새로 승인하는 작업부터입니다. **꼭 할 일**:

- 의존성 설치·내려받기·외부 API가 필요한 검증 명령은 설정 → 개발·검증에서 **네트워크 허용**을 켭니다(훅은 `hooks.json`에 `"network": true` 후 다시 승인). Mockito 5 inline mock maker를 쓰는 Java 프로젝트는 `-javaagent`로 붙입니다.
- 실행 때 패키지를 내려받는 MCP 연결(`npx`·`uvx` 등)은 서버를 설치하고 그 실행 파일로 다시 등록·확인합니다.
- Codex CLI를 업데이트합니다(스킬 끄는 설정을 지원하지 않으면 "…Codex CLI를 업데이트해주세요."로 실행하지 않음).

<details>
<summary>자세히: 바뀌는 것 12가지와 0.5.1로 되돌리면</summary>

- **검증 격리**: 새로 승인하는 작업부터 검증 명령·작업 훅·미리보기 서비스를 격리(기본 **우선 사용**, Linux는 bubblewrap 설치 필요, Windows 제외, 외부 네트워크 차단). 대상·OS별 도구·격리할 수 없을 때·Mockito 오류("Could not self-attach to current VM")는 [검증 격리](operations.md#검증-격리). 기본값은 프로필에 저장하지 않아 기존 설정·설정 신뢰는 그대로. 되돌리면: 0.5.1에는 검증 격리가 없고, 격리 모드·네트워크 허용을 저장한 설정과 0.6.0에서 승인한 작업을 읽는지는 미확인.
- **홈 쓰기 차단과 프로젝트 격리 캐시**: 격리 실행은 홈, 홈 밖의 정해 둔 위치, 홈 밖 저장소 옆 폴더에 쓰지 못하고 도구 캐시·가상환경은 프로젝트별 격리 캐시(처음에 내 도구 캐시를 복사)로 돌림([자세히](operations.md#프로젝트-격리-캐시)). 캐시에 없는 패키지는 네트워크 허용을 한 번 켜서 채우고, 홈에 쓰는 테스트는 임시 폴더로 바꿈. 남는 캐시는 `devroster worktree cache-clear --apply`(`--apply` 없으면 위치만). 되돌리면: `worktree cache-clear`가 없어 직접 지움.
- **다른 프로그램·시스템 서비스**: 격리 실행이 닿는 범위가 줄어 `/tmp`를 직접 쓰거나 디버그 포트를 고정하거나 Docker·`open`·`pbcopy`를 쓰는 검증 명령은 실패할 수 있음(Linux 전용 `/tmp`·IPC, macOS Java의 `Picked up JAVA_TOOL_OPTIONS` 줄은 [검증 격리](operations.md#검증-격리)). Linux 격리는 공개 CI 시험으로만 확인하며(이 안내를 쓸 때는 확인 전) 실제 Linux 사용은 미확인. macOS 격리 안에서는 격리 밖 프로세스와 따로 실행한 다른 격리 실행의 경로·실행 인수·환경변수, 사용자 세션 서비스(launchd)의 상태·환경 값을 읽지 못해 격리 밖 프로세스를 묻는 `lsof -p` 같은 도구는 거부를 받음. 다만 다른 프로세스의 경로·실행 인수는 `pgrep -lf`·`pkill`이 묻는 시스템 서비스를 거쳐 보이므로(환경변수는 안 보임) **명령 인수에 비밀값을 넣지 않습니다.** 격리 안 명령은 `launchctl enable`·`disable`로 사용자 서비스의 켜기·끄기 설정을 바꿀 수 있고, 셸 설정 파일·`~/Library/LaunchAgents`의 설정 파일은 읽을 수 있음(0.6.0·0.6.1은 쓰기만 막고 읽기는 0.6.2부터 막음). Linux 격리 안의 `/proc`에서는 그 실행의 프로세스만 보이나 호스트 procfs가 다른 경로에도 마운트되어 있으면 그 경로로는 보임. 두 OS 모두 홈 폴더 읽기는 막지 않고(비밀 경로 제외) 네트워크를 허용한 명령은 로컬 서비스에도 닿음. 막지 않는 것은 [보안 정책 — 알려진 한계](../SECURITY.md#취약점으로-보지-않는-것알려진-한계).
- **CPU 시간 상한**: 새로 승인한 작업의 검증·확인 명령과 작업 훅은 macOS·Linux에서 격리와 관계없이 CPU 시간 상한(제한 시간 × 논리 CPU 수)을 넘으면 검증 실패, 정상 빌드가 걸리면 제한 시간을 늘림.
- **하루 종량제 상한**: 프로젝트 설정 → 예상 비용에서 정하면 `usage_policy.daily_cap` 저장(안 정하면 저장 안 함), 이미 승인한 작업에도 바로 적용. 예산을 처음 입력하면 '예산에 도달하면 멈추기'가 함께 켜짐(화면에서만, [자세히](operations.md#하루-상한으로-멈췄을-때)). 되돌리면: 이 항목이 있는 설정은 0.5.1이 거부하니 하루 상한을 비우고 저장(승인 스냅샷에는 상한이 없어 거부 안 됨).
- **같은 검사 실패 반복**: 새 실행 한도 `same_failure_limit`(기본 2)이 이미 승인한 작업에도 적용([실행 한도](#실행-한도와-사용량)). 되돌리면: 프로필에 적었으면 0.5.1이 모르는 실행 한도로 거부. 안 적어도 0.6.0에서 승인한 작업은 승인 기록에 이 값이 있어 0.5.1의 `task explain`·`task usage`가 "Invalid execution limit keys."로 거부(실측). 0.5.1에서 승인한 작업은 열림.
- **공통 AI 지침과 기본 역할 스킬**: 새로 승인하는 작업부터 공통 지침이 짧아지고 절차는 기본 역할 스킬로 해당 역할 단계에만 들어감([내장 룰](#내장-룰역할스킬)). 재발 방지 점검은 위키 항목이 있을 때만. 직접 고친 관리 스킬 사본은 동기화가 바꾸지 않고 '직접 수정됨'으로 보임(`devroster skills sync --replace-modified`로 교체).
- **프로젝트 스킬 참고 파일(3단계 로딩)**: 새로 승인하는 작업부터 `.ai/skills`의 `references/`를 승인 때 읽기 전용 사본으로 고정해 CLI 역할은 사본을 읽고 API 도구는 호출당 24KiB 안에서 받음. 규칙(`.md`·`.txt`, 파일당 32KiB·스킬당 16개·합계 128KiB, 2단계 폴더, 링크·비밀값 없음) 밖 파일 제외·경고, `scripts/` 미실행은 [설정 가이드 8-1](setup-user-guide.md#8-1-프로젝트-ai-규칙스킬-ai).
- **스킬 잠금**: 새로 승인하는 작업은 AI 호출 전마다 승인한 스킬을 확인해 작업 폴더 `.ai/skills`가 바뀌면 `SKILLS_CHANGED`, 스킬 사본·카탈로그 스킬 캐시를 못 쓰면 `SKILL_UNAVAILABLE`로 멈춤(의도한 변경이면 **이어서 실행**). 원본 프로젝트 `.ai/skills` 변경은 기록만 하고 진행 중 작업은 승인 때 내용을 씀. 그 전 승인 작업은 확인 안 함([자세히](operations.md#스킬-확인으로-멈췄을-때)).
- **역할 CLI와 스킬 폴더**: 역할을 실행하는 AI CLI는 저장소·개인 홈의 스킬 폴더(`.agents/skills` 등)를 읽지 않고 Codex는 실행 직전에 그 스킬을 끔. `SKILL.md`가 32개를 넘거나 너무 깊으면 Codex를 실행하지 않으니 정리([자세히](operations.md#역할-실행과-스킬-폴더)).
- **MCP 실행 확인**: 로컬 실행(stdio) MCP 연결의 실행 확인이 실행 파일·스크립트 파일의 **내용**까지 묶여 서버를 업데이트(brew·npm·pip 전역 포함)하면 한 번 다시 확인. 0.5.1에서 확인한 연결은 처음 실행 때 내용 기준으로 옮김. 실행 때 패키지를 내려받는 명령(`npx`·`uvx` 등)·셸·감싸는 명령 등 등록할 수 없는 명령은 **이미 저장된 연결도** 거부([목록](web-user-guide.md#stdio-mcp), [운영](operations.md#mcp-실행-확인)). 되돌리면: 0.6.0에서 한 번 실행한 연결은 0.5.1이 확인 기록을 몰라 '실행 확인 필요'로 보임(실측). 0.5.1에서 다시 확인하면 실행되고, 다시 0.6.0으로 열면 옛 확인으로 인정.
- **AI 실행 실패 문구·API 재전송**: AI CLI·API 실패가 원인별 한국어 문구와 다음 행동으로 나오고(오류 코드·재시도·대기 동작은 그대로, 원문은 비밀값을 가린 실시간 로그에만), 단계 API 호출은 일시적 거절(429·5xx 등)을 제한 시간 안에서 첫 요청을 포함해 최대 4번까지 보냄(보낸 뒤 끊긴 요청은 다시 보내지 않음, [AI 도구 가이드](multi-ai-user-guide.md#저장실패복구)). `anthropic_api`는 반복되는 앞부분에 프롬프트 캐시 표시를 붙이고 `/usage`에 캐시 적중률이 나옴.

0.5.1 작업 공간(신뢰한 설정, 파일에 둔 환경변수, MCP 연결 확인, 승인한 작업)을 0.6.0이 오류 없이 여는 것은 실측했습니다(키체인 값·Studio 명세 제외).

</details>

### 0.5.0에서 0.5.1로 올릴 때

백업: `devroster backup create /safe/pre-0.5.1.zip`. **0.5.1에서 쓴 자료를 0.5.0으로 되돌려 쓰는 것은 지원하지 않습니다**(새 신뢰 기록·키체인 값·설정 항목을 0.5.0이 못 읽거나 다르게 읽을 수 있음). **꼭 할 일**:

- 설정 화면 환경변수 단계에서 비밀값/일반 설정을 표시하고 '이 표시대로 분류 확정' 뒤 저장합니다. 확정 전에는 이름으로 비밀값인지 알 수 없는 값(예: `APP_PORT`)이 화면·기록에서는 가려져도 **AI·커밋·PR로 보낼 때는 가려지지 않습니다.**
- 폴더째 복사해 온 작업처럼 이 컴퓨터에서 승인하지 않은 훅은 `devroster rules approve-hooks <지문>`(또는 설정 화면)로 승인합니다.
- Gemini 개인 Google 로그인(AI Pro·Ultra·무료)은 API 키나 Google Cloud 로그인으로 바꾸고, 작업 폴더(와 그 위)의 `.env`·`.gemini/.env`에 둔 `GOOGLE_CLOUD_PROJECT` 등은 앱 실행 환경이나 `<앱 홈>/cli/gemini/.gemini/.env`로 옮깁니다([자세히](multi-ai-user-guide.md#작업-폴더의-env는-쓰지-않는다)).
- 홈·DevRoster 관리 폴더·로그인 폴더(`.ssh`·`.aws` 등)를 프로젝트로 쓰던 경우 열리지 않으니 저장소 폴더로 옮깁니다.

<details>
<summary>자세히: 바뀌는 것 7가지와 0.5.0으로 되돌리면</summary>

- **설정 신뢰 기록**: 형식 3. 이미 신뢰한 설정은 처음 열 때 지금 내용으로 고정되어 다시 묻지 않고, 뒤에 메신저 설정·환경변수 파일이 밖에서 바뀌면 다시 확인. 되돌리면: 시험한 경우(복사한 작업 공간을 신뢰 뒤 올렸다 되돌림) 0.5.0도 신뢰 상태를 읽었지만 지원하지 않음.
- **프로젝트 환경변수·OAuth 토큰**: macOS에서 새로(다시) 저장하는 값부터 로그인 키체인에 보관. 되돌리면: 키체인 값을 못 읽음.
- **환경변수 분류**: 환경변수마다 비밀값/일반 설정 구분, 0.5.0에서 저장한 값은 미분류로 `devroster doctor`가 경고. 되돌리면: 분류를 저장한 환경변수 파일은 형식 2라 0.5.0이 못 읽음.
- **프로젝트 폴더**·**Gemini CLI**: 위 꼭 할 일과 같음. 개인 Google 로그인은 CLI가 거부하므로 `/ai`·진단에서 안내하고, 작업 폴더와 그 위의 `.env`·`.gemini/.env`는 Gemini 실행에 쓰지 않음.
- **프로젝트 훅**: 이미 승인된 작업도 고정된 훅이 지금 훅 파일과 같고 **이 컴퓨터에서 승인한 훅**일 때만 실행(0.5.0은 훅 파일만 같으면 실행). 승인하지 않은 훅은 실행하지 않고 '승인 확인' 결과로 남김.
- **비용과 예산**: 도구별 구독형·종량제 구분. 이후 새로 승인한 작업과 새 Studio 기록부터 예산에는 종량제만 계산(계산 기준 2), 그 전 기록은 "이전 계산 기준"으로 따로 보임.

</details>

### 0.4.x에서 0.5.0으로 올릴 때

백업: `devroster backup create /safe/pre-0.5.0.zip`. **0.5.0에서 쓴 자료를 0.4.x로 되돌려 쓰는 것은 지원하지 않습니다.** **꼭 할 일**:

- 기존 공통 인증 값(API 키, 슬랙 토큰)은 `devroster doctor --protect-credentials`로 키체인에 옮깁니다.
- `/usage`에서 예산을 확인합니다. 가격 정보가 없던 API 실행도 비용이 계산되어 예산 알림·초과 일시정지가 일찍 걸릴 수 있습니다.
- 다른 컴퓨터·계정으로 옮기면 키체인 값은 따라가지 않으니 다시 입력합니다.

<details>
<summary>자세히: 바뀌는 것과 0.4.x로 되돌리면, 인증 값·막힌 작업</summary>

- **공통 인증 값(API 키, 슬랙 토큰)**: macOS에서 새로(다시) 저장하는 값부터 로그인 키체인에 보관, Windows는 `DEVROSTER_VAULT=os`일 때만 계정 보호(DPAPI). 되돌리면: 키체인 값을 못 읽고, 0.4.x에서 같은 연결의 키를 하나 저장하면 그 연결의 다른 보호된 키 참조도 지워짐.
- **Studio 명세 문서**: SI 표준 이름, 필수 13종·선택 9종. 0.4.x에서 저장한 명세는 새 이름으로 열리고 내용·해시는 그대로. 되돌리면: 0.5.0에서 저장한 명세는 0.4.x에서 열리기만 하고 이름이 맞지 않아 저장·확정·내보내기 실패.
- **프로젝트 설정**: 드리프트 검사를 켜면 `drift`, 프로젝트 환율을 정하면 `usage_policy.exchange_rate` 저장. 되돌리면: 0.4.x가 알 수 없는 항목으로 거부.
- **API 비용 추정**: 자동 갱신 없이도 내장 가격표로 계산.
- **인증 값과 백업**: 통합 백업에는 인증 값이 없음. 프로젝트 폴더를 직접 복사하면 `environment.json`·OAuth 파일이 함께 복사되는지 확인. 키체인이 거부한 값은 파일에 남고(`devroster doctor`가 알림), `DEVROSTER_VAULT=file`은 새로 저장하는 값만 파일에 두며 옮긴 값을 되돌리지 않음. 0.5.0의 키체인 보관은 공통 연결 값만, 0.5.1부터 프로젝트 환경변수·OAuth 액세스 토큰도([설정 가이드 9](setup-user-guide.md#9-ai-도구-공통)).
- **막힌 작업 이어서 실행**: 허용 경로 밖 변경으로 막힌 작업을 이어서 실행하면 그 경로의 파일을 단계 시작 상태로 되돌리고 되돌리기 전 파일은 `.attempts/<시도 ID>-refused`에 남김. 막힌 뒤 같은 파일을 직접 고쳤으면 먼저 확인하고, 0.4.x에서 이미 막힌 작업은 적용되지 않으니 직접 확인.
- **프로젝트에 복사된 역할 파일**: 옛 문서 이름 그대로(개발 인계 문서 앞에 이전·새 이름 대응).

</details>

## 참고

<a id="9-검증-범위"></a>

### 검증 범위

DevRoster 자체의 시험 범위입니다. GitHub/Figma/scanner 연동, Windows/Linux 실 OS, remote GitHub CI 실행은 검증하지 않았습니다.

<details>
<summary>자세히: 시험 종류별 범위</summary>

- **새 테스트**: project isolation/discovery, readonly doctor/query, auth 출력 보호, profile revision/relative worktree, backup/restore/revocation/tamper/secret/collision, HTTP 보안. **회귀·정적**: 전체 회귀와 scoped lint/type/schema/compile/wheel.
- **`scripts/smoke_wheel.py`**: clean venv에 wheel을 `--no-deps` 설치해 starter/new CLI가 legacy OpenAI 의존성 없이 동작하는지, 두 프로젝트·하위 cwd, fake phase runner/실제 local verification, bundle restore 검증.
- **`scripts/bench_watch.py`**: 합성 저장소(기본 추적 파일 10만·무시 파일 10만)에서 변경 감시 단계(`capture`, 무시 항목 감시, 검증 근거, 기준선 트리) 시간을 JSON으로 내는 시험 스위트 밖 측정 도구(결과는 [architecture.md](architecture.md) '변경 감시 비용').
- **브라우저**: desktop/mobile/API/data 렌더링, text-only evidence와 console 검사, 임시 fixture의 로컬 Codex login status probe.
- **실제 AI 실행**은 `scripts/smoke_live.py --run`으로 따로([아래](#실제-provider-샘플-검증)). **CI**: Ubuntu/macOS/Windows × Python3.11/3.14 portable 검사와 installed-wheel smoke.

</details>

<a id="14-실제-provider-샘플-검증"></a>

### 실제 provider 샘플 검증

소스에 든 `scripts/smoke_live.py`로 실제 AI 도구를 한 번 불러 봅니다. 명시 `--run`에만 실제 provider를 쓰며 `--provider`는 `codex_cli`(기본) 또는 `claude_cli`입니다.

```sh
python scripts/smoke_live.py --run --provider codex_cli --report /safe/live-report.json
# 로컬 CLI가 지원하는 모델을 이 샘플에만 지정하려면 --model MODEL
```

<details>
<summary>자세히: 무엇을 실행하고 확인하나</summary>

임시 Git 프로젝트에서 기본 Workflow(분석 승인 단계는 fixture로 승인)를 AI 호출 최대 6회, 총 900초·단계 300초 안에서 실행해 stdlib unittest gate로 검증하고 원래 source checkout 보존·게시 미수행을 확인합니다. 전역 모델/인증은 그대로, provider 원문·계정 정보는 report에 남기지 않습니다. CI의 wheel smoke는 fake runner로 live 검증과 다릅니다.

</details>

<a id="10-기존-프로젝트-운영"></a>

### 기존 프로젝트 운영

이전 버전(JSON 파이프라인) 작업 공간 자료는 `devroster refactor migrate`·`compare`로 가져와 비교합니다([절차](operations.md#레거시-자료-가져오기)).
