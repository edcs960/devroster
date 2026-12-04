# 다른 프로젝트에서 사용하기

DevRoster 0.6.1. Python 3.11+와 Git을 사용하는 로컬 개발 프로젝트용이다. 기본 명령은 `devroster`이고 `fa`·`agent-dev`는 같은 명령의 별칭이다. 특정 도메인의 역할 파일이나 폴더 구조를 요구하지 않는다.

**목차**

- [1. 설치와 초기화](#1-설치와-초기화)
- [2. 프로젝트 격리와 이동](#2-프로젝트-격리와-이동)
- [3. 진단](#3-진단)
- [4. Profile과 역할 확장](#4-profile과-역할-확장)
- [5. 첫 작업 실행](#5-첫-작업-실행)
- [6. 진행 뷰](#6-진행-뷰)
- [7. 통합 백업](#7-통합-백업)
- [8. 복원](#8-복원)
- [9. 검증 범위](#9-검증-범위)
- [10. 기존 프로젝트 운영](#10-기존-프로젝트-운영)
- [11. 프로젝트 프리셋](#11-프로젝트-프리셋)
- [12. 안전한 workspace 업그레이드](#12-안전한-workspace-업그레이드)
- [13. 실행 한도와 사용량](#13-실행-한도와-사용량)
- [14. 실제 provider 샘플 검증](#14-실제-provider-샘플-검증)
- [15. 파일 편집 없는 프로젝트 설정](#15-파일-편집-없는-프로젝트-설정)

## 1. 설치와 초기화

Python 3.11 이상인 interpreter로 실행한다. 새 프로젝트의 소스를 먼저 clone하고 baseline commit이 있어야 task worktree를 만들 수 있다.

```sh
python -m venv .venv
# macOS/Linux
source .venv/bin/activate
# Windows는 .venv/Scripts/activate 사용
python -m pip install /path/to/devroster-0.6.1-py3-none-any.whl
devroster init --root /path/to/my-project --name MyProject --preset python
cd /path/to/my-project
devroster doctor
devroster dashboard
```

**설치 방식**

- 소스에서 설치할 때는 `python -m pip install /path/to/devroster`도 가능하다. wheel은 `python -m build --wheel`로 만든다.
- 기본 설치에는 Python runtime dependency가 없다.
- OpenAI Responses API legacy provider가 필요하면 `python -m pip install 'devroster[openai]'`를 사용하거나 소스 경로에 `[openai]` extra를 붙인다.
- Codex/Claude CLI는 별도 설치·인증을 사용한다.
- 기존 wheel 설치를 업데이트할 때는 같은 버전의 실행 파일도 갱신되도록 다시 설치한다.

```sh
python -m pip install --force-reinstall --no-deps /path/to/devroster-0.6.1-py3-none-any.whl
```

**초기 상태**

- 다른 프로젝트의 설정 파일을 복사할 필요가 없다. `init`은 기존 `.agent-dev`를 덮어쓰지 않는다.
- 처음 설정은 실행·게시가 꺼져 있다.
- `init --runner claude_cli`로 Claude를 선택할 수 있다. 기본은 Codex이며 내장 planner/developer/qa 3단계로 시작한다.
- 실제 runner CLI는 별도로 설치·로그인해야 한다.

## 2. 프로젝트 격리와 이동

| 위치 | 내용 |
|---|---|
| `.agent-dev/workspace.json` | format_version=1, project_id, name |
| `.agent-dev/config/runtime.json` | 실행 플래그; 새 workspace는 read=true, execute/publish=false |
| `.agent-dev/config/profile.json` | repository/phase/role/runner/verification 설정 |
| `.agent-dev/starter/` | 수정해서 사용할 design.md/tasks.json |
| `.agent-dev/state.db` | SQLite 상태·승인·attempt·event·evidence 참조 |
| `.agent-dev/worktrees/` | task별 격리 source checkout |
| `output/<시스템명>/<TASK-ID>/` | prompt/output/checkpoint/verification evidence |

**workspace 찾기**

- 하위 폴더에서도 marker를 찾아 같은 workspace를 사용한다.
- 위치 선택은 명시 `--root` → `AGENT_DEV_CONFIG_ROOT` → 현재 경로의 marker → 기존 source engine 설정 순서다.
- 설치된 package 폴더에는 프로젝트 데이터를 쓰지 않는다.
- 실행 전 `devroster doctor --root PROJECT`의 workspace 값을 확인할 수 있다.

**경로와 이동**

- Repository profile의 `path`는 프로젝트 기준 상대 경로이며 절대 경로도 명시적으로 지정할 수 있다.
- 이동 후 새 task를 만들면 새로운 경로에서 worktree를 준비한다.
- 이미 승인된 snapshot에는 당시의 절대 경로가 들어 있으므로 이동 후 자동 재개하지 않는다.

### 설정 위치를 소스와 분리하기

관리 폴더는 아래 순서로 정한다: `DEVROSTER_HOME` → 기본 앱 위치의 `bootstrap.json`이 가리키는 폴더 → OS 기본 앱 위치.

- 관리 폴더의 `app.json`은 프로젝트마다 고정 `workspace_id`와 소스·설정·실행 위치를 기록한다.
- 등록된 매핑은 소스 안에 남은 `.agent-dev/workspace.json`보다 우선한다.
- 같은 업무 `project_id`를 가진 다른 clone은 다른 폴더이므로 서로의 DB에 연결되지 않는다.

```sh
devroster settings location show --root PROJECT            # 관리 폴더와 프로젝트의 실제 저장 위치
devroster settings location plan DEST --scope workspace --root PROJECT   # 사전 점검(아무것도 쓰지 않음)
devroster settings location apply PLAN_ID --root PROJECT    # 복사 → 검증 → 마지막에 위치 전환
devroster settings location recover PLAN_ID --action resume # 중단된 이전 이어서 완료
devroster settings location recover PLAN_ID --action rollback
devroster settings location plan DEST --scope management    # 관리 폴더 전체(DEVROSTER_HOME 미지정 시)
```

**무엇이 옮겨지나**

- 외부 설정 폴더에는 `workspace.json`, `config/`, `state.db`, `studio/studio.db`, `roles/`, `cache/`가 있다.
- 비공개 환경값·OAuth는 `<관리 폴더>/credentials/projects/<workspace_id>/`에 0600으로 저장한다.
- worktree와 output은 소스 쪽에 그대로 남는다.

**점검과 실행**

- 이전 전 점검은 실행 중 작업·lease·Studio 작업·CLI 프로세스, 경로 겹침, 디스크 공간, 승인 snapshot의 worktree 경로를 확인한다. 하나라도 실패하면 실행할 수 없다.
- 실행은 SQLite backup API로 복사하고 테이블별 행 digest·파일 digest·증거 파일·`orchestrator_v2` 플래그·`refactor compare` 결과를 비교한 뒤에만 위치를 바꾼다.
- 원본은 지우지 않는다.

**되돌리기와 재시작**

- 전환 뒤 새 위치에 쓰기가 있었다면 `rollback`은 거부되고 상태가 `rollback_required`가 된다. 이때는 현재 DB를 보존하는 새 이전이 필요하다.
- 관리 폴더를 옮긴 뒤에는 웹·CLI·데스크톱 앱을 모두 다시 연다.
- Claude CLI는 macOS에서 자격 증명을 Keychain에 둘 수 있으므로 `claude auth status`로 앱 전용 로그인을 다시 확인한다. 저장된 Claude 이어쓰기 세션은 새 CLI 홈에서 새 세션으로 대체될 수 있으며 이전 실패가 아니다.

> **팁**: Git ignore에 `/.agent-dev/`와 해당 generated output 디렉터리를 추가한다. source code와 필요 business AGENTS.md는 일반 Git 관리대로 유지한다. Provider 인증 파일과 환경변수는 프로젝트 간 복사하지 않는다.

## 3. 진단

```sh
devroster doctor --json
devroster doctor --root /path/to/project --check-auth --json
```

**검사 범위**

- 기본은 offline/read-only이다.
- Python/Git, marker/runtime, DB quick_check/FK/schema, source HEAD/branch, ignore 규칙, profile 미반영, 실제 test gate 유무, runner executable/선언, tool 등록/credential 환경 참조, lease/recovery, disk를 확인한다. recovery는 실행 중인 시도나 리스 없이 실행 중으로 남은 작업이 있으면 경고한다(멈춘 프로세스가 남긴 command 행만으로는 경고하지 않음).
- DB가 없으면 생성하지 않는다.

**모델 확인**

- Codex model check는 project model 또는 inherited global model을 로컬 cache 목록과 비교한다.
- 목록 부재/모델 불일치는 warning이며 cache 성공도 live access를 보증하지 않는다.
- CLI 지원 모델을 프로젝트 `runners[].config.model`에 지정하고 새 task를 승인하면 전역 설정을 바꾸지 않아도 된다.

**결과 읽기**

- 각 check는 pass/warn/fail, message, fix를 반환한다. fail이 있으면 exit1이다.
- `healthy=true`는 fail이 없다는 뜻이며 warning이나 실제 실행 가능성을 보증하지 않는다.
- 인증을 검사하지 않은 상태를 성공으로 표시하지 않는다.

**`--check-auth`**

- 최대 10초의 Codex `login status`/Claude `auth status --json`만 실행한다. Claude는 `--version`도 한 번 읽어 2.1.314 미만이면 작업 폴더 밖 읽기·쓰기 차단을 지원하지 않는다고 경고한다(비밀 파일 차단 규칙은 적용됨).
- 계정/토큰 원문을 출력하지 않고 성공 여부만 표시한다.
- 모델 generation은 수행하지 않는다.
- Tool connection의 registered auth/health는 선언이며 live service 인증 검증이 아니다.

## 4. Profile과 역할 확장

| 항목 | 사용 방법 |
|---|---|
| **repositories** | source 경로, narrow allowed_paths, 게시 시 remote/default_branch/required_ci_checks |
| **phases** | id, capabilities(code.read/code.write), 선택 role_file(내장 역할 이름. 예: `agent/planner.md`) |
| **role_context** | 내장 역할 본문 뒤에 붙는 실행 계약(하네스 JSON·권한 지시) |
| **runners** | provider, capabilities, enabled, authenticated, config |
| **verification** | command argument array, repository, cwd, timeout_seconds, required_gates |

`allowed_paths`는 작성·게시 범위를 좁게 지정한다. 초기 `src/tests`가 맞지 않으면 init 옵션이나 profile을 수정한다. `git diff --check`는 공백 검사이며 실제 테스트가 아니다. 프로젝트의 test/lint/build를 필수 gate로 추가한다. shell 문자열 대신 배열을 사용한다.

예: Python 프로젝트의 검증 설정 부분.

```json
{
  "commands": [{"name":"unit","repository":"source","command":["python","-m","pytest","-q"],"required":true,"timeout_seconds":900}],
  "required_gates": ["unit"]
}
```

Provider 로그인 확인 후 의도한 runner의 authenticated 선언을 true로 바꾸고 적용한다. 기존 approved snapshot은 바뀌지 않는다.

```sh
devroster project profile MyProject .agent-dev/config/profile.json --json
```

초기화는 project를 이미 등록하므로 수정에는 `profile`을 쓴다. `project register`는 같은 DB에 별도 project를 처음 등록하는 명령이다. 설계 승인 전 profile을 검토한다. 승인 시 내장 룰·역할 텍스트가 snapshot에 고정된다.

### 내장 룰·역할·스킬

운영 룰(`AGENTS.md`), 기본 역할 스킬(`role_skills/`), 역할 15종, phase 지침, `dev-pipeline` 스킬, 프롬프트, 기본 `agents.json`·`pipeline.json`·프로젝트 프로필·문서 템플릿은 패키지(`agent_dev/defaults/`)에 내장되어 모든 설치에서 동일하게 적용된다.

| 구성 | 프롬프트에 들어가는 방식 |
|---|---|
| 운영 룰(`AGENTS.md`) | 모든 역할이 받는 핵심만: 목적, 역할과 흐름, 공통 원칙, 판단 우선순위, 출력 규칙·위키 변경 제안. 실행 순서·권한처럼 DevRoster가 코드로 검사하는 규칙은 적지 않는다 |
| 기본 역할 스킬 | `design-reference`(기획·UX/UI·디자이너·개발자·QA·리뷰어), `context-gathering`(아키텍트·DBA·개발자·테스트 자동화·보안), `evidence-check`(기획·FMEA 전문가·아키텍트·DBA: 1차 출처로 근거 확인, 요약 결론 2문장 + 근거, 확인 못 한 것은 역할 양식의 기존 항목에 '미해결') 세 개. 작업 승인 때 고정되고, 그 역할의 단계에만 본문과 함께 들어간다. 직접 추가한 역할은 받지 않는다(필요하면 `.ai/skills`) |
| `dev-pipeline` 스킬 | 사람이 CLI를 직접 쓸 때의 대화형 자료. `SKILL.md`는 목적·참고 파일 표·입력 최소화·코드 수정 규칙·응답 형식·중단 조건만 두고(약 3KB), 상세는 `references/`에 둔다: 역할별 기준 `roles.md`, 시작 때 확인할 것 `context.md`, 작업 모드·피드백 루프 `modes.md`, 핸드오프 체크포인트 양식 `handoff-checkpoint.md`. DevRoster 실행 프롬프트에는 넣지 않는다(`roles: []`) |

- 이 구성은 T-68([ADR 0012](adr/0012-core-rules-and-builtin-role-skills.md))부터다. 그 전에 승인한 작업은 승인 때 고정한 옛 운영 룰(핸드오프 양식 포함)을 그대로 쓴다.
- `evidence-check`와 `dev-pipeline`의 `references/` 분리는 T-75([ADR 0013](adr/0013-three-level-skill-loading.md))부터다. 그 전에 승인한 작업은 `evidence-check`를 받지 않는다. 저장소에 이미 설치한 `dev-pipeline` 사본은 다시 설치할 때까지 '새 버전 있음'으로 보인다(직접 고친 사본은 그대로 둔다).

- 프로젝트 폴더의 `AGENTS.md`, `agent/*.md`, `.agents/skills/` 파일은 읽지 않는다. 룰 변경은 패키지 업데이트로만 반영된다.
- 프로젝트별 기준 문서 경로는 프로필의 `context_files`, `role_required_context`가 지정한다.
- workspace `config/project-profiles/`·`config/templates/`에 같은 이름이 있으면 그것을, 없으면 내장본을 쓴다.

### 프로젝트 역할 구성

설정 화면 **3 개발 역할**(`/setup#roles`)에서 프로젝트별 역할과 순서를 정한다. 이 단계를 저장하면 `profile["roles"]`(`domain`, `order`, `custom`)와 `project-roles` Workflow가 함께 갱신된다.

| 구분 | 규칙 |
|---|---|
| **기본 역할 14종** | 내장 기본 순서(`project_roles.CATALOG`). 순서만 변경, 삭제 불가, 지시문 수정 불가 |
| **선택 역할 (FMEA Expert)** | 도메인 프로필 `fmea`면 기본 포함(항상 실행), `generic`이면 미포함. 직접 추가·삭제 가능. `generic`에서 추가하면 FMEA 위험이 감지된 작업에서만 실행 |
| **추가 역할 (최대 20)** | 이름·지시문 직접 작성. 권한(읽기 전용/문서 작성/코드 수정)은 생성 시 고정 |

- 역할을 바꾸지 않고 저장하거나 다른 단계만 저장하면 `/workflows`에서 적용한 Workflow를 유지한다.
- 역할별 스킬·프로젝트 AI 규칙은 다음 단계 **4 AI 지침**(`/setup#guidance`)에 있다.
- FMEA 관련 작업인데 FMEA Expert가 빠져 있으면 실행 전 차단된다.
- 이 저장소 개발자는 `agent_dev/defaults/`를 수정한 뒤 `python scripts/sync_defaults.py`로 상위 폴더 개발용 사본을 갱신한다. `--check`는 차이만 보고한다.

## 5. 첫 작업 실행

starter 파일을 실제 요구사항으로 교체한 후 아래 순서로 진행한다. project_id는 marker/doctor 결과를 사용한다.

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

- 승인된 task만 실행하며 사용자 source checkout은 보존된다.
- Native workspace에서 `devroster run TASK-ID`, `devroster verify TASK-ID`, `devroster resume TASK-ID`, `devroster status`도 지원한다.
- Publish는 별도 플래그·승인·검증·repo/PR/CI 정책이 필요하다. 원격 게시를 초기화 과정에서 자동 수행하지 않는다.

## 6. 진행 뷰

```sh
devroster task list --limit 100 --json
devroster task explain TASK-001 --limit 100 --json
devroster dashboard --port 8766
```

**대시보드가 보여주는 것**

- 터미널에 출력된 주소(`http://127.0.0.1:8766/launch?key=…`)로 연다. 한 번만 쓸 수 있는 주소이고, 연 브라우저에서는 끌 때까지 `http://127.0.0.1:8766`을 그대로 쓸 수 있다.
- 전체/진행 중/확인 필요/완료 건수, 클릭 가능한 작업 목록, 목표·완료 기준, 한글 다음 행동, 승인·진행 단계와 검증 결과를 표시한다.
  - 상태 이름과 건수 묶음은 작업실·사용량 화면과 같다(`/api/tasks`의 `group_counts`). 진행 중은 실행 준비·실행 중·검증 중·AI 사용량 대기, 확인 필요는 확인·승인 필요(승인 대기·게시 준비·사용자 검토·피드백 필요)와 조치 필요(차단됨)를 합친 수다.
  - 다음 명령은 작업실 주 버튼과 같은 다음 할 일에서 고르되, 실행(`task run`)·검증(`task verify`) 외에는 `task explain`만 제안한다.
- 명령 복사 버튼은 명령을 실행하지 않는다.
- `#task=TASK-ID`로 작업 상세를 직접 열 수 있다.
- 5초마다 갱신하며 상세 증적은 접어 볼 수 있다.
- 로컬 same-origin GET만 허용하고 변경 API·파일 browsing·원격 노출은 제공하지 않는다.

**목록과 조회**

- 웹 페이지 크기는 20개, 조회 API/CLI 기본 limit은 100개(허용 1~200)이다.
- 검색·상태·프로젝트 필터와 page 이동을 지원한다.
- 전체 상태 건수/total은 모든 작업, filtered_total/pages는 필터 결과 기준이다.
- 검색 `%`/`_`는 문자 그대로 취급한다.
- 목록에 없는 task는 ID로 explain을 조회한다.
- `task list --json`의 작업마다 상태 이름(`label`)·묶음(`group`, `group_label`)·다음 할 일(`next`: `id`, `button`, `label`, `href`, `fields`, `note`)이 붙고, 응답에 묶음별 건수(`group_counts`)와 준비 모드 여부(`preparation_mode`)가 붙는다. DB 없는 기존 환경 목록에는 `next`가 없다.
- `task explain --json`은 작업 기록 DB가 있는 작업이면 같은 다음 할 일을 `guidance`로 주고, `gates`마다 기존 `passed`(0/1)에 더해 화면 이름(`label`)과 판정(`verdict`: `pass`/`fail`)을 준다.

**기존 환경**

- DB 없는 기존 환경도 backlog 목록·상세·의존 작업·완료 기준을 읽는다.
- 기존 상태(done/review_ready/in_progress 등)는 화면에서만 정규 상태로 표시하고 원본 파일을 변경하지 않는다.
- 승인·검증 기록이 없으면 미수집으로 안내한다.
- 새 portable workspace의 기본 웹 진입점은 `devroster dashboard`다.

## 7. 통합 백업

```sh
devroster backup create /safe/my-project.zip --json
devroster backup inspect /safe/my-project.zip --json
```

- Canonical DB(`state.db`)나 Studio DB(`studio/studio.db`) 중 하나 이상이 있어야 한다.
- 둘 다 있으면 같은 시점으로 함께 담는다(format 2, manifest `studio_present`).
- 웹 화면에서 만드는 백업은 canonical DB가 필요하다.
- 실행/검증/command/attempt/lease가 활성화되어 있으면 거부한다. command 행은 그 리스(`command:`·`agent-web:`)가 살아 있거나 웹 요청이 대기한 지 1분 안일 때만 활성으로 본다(멈춘 프로세스가 남긴 행은 막지 않음, [운영 가이드](operations.md#실행이-갑자기-끝났을-때)).
- 기존 writers를 직렬화한 상태에서 SQLite snapshot과 managed 설정·task 산출물을 복사하고, 입력이 변경되면 거부한다.
- backup은 managed config/output 바깥의 새 `.zip`에 저장한다.

**포함**: canonical·Studio DB, workspace marker, config/starter/data JSON·문서, task별 canonical/attempt/checkpoint/verification 산출물.

**제외**: .env/.mcp.json/auth stores, source Git, worktrees, venv/dependencies, process registry.

**비밀값 처리**

- config의 secret key/등록된 secret은 마스킹한다.
- DB·immutable evidence에서 알려진 unredacted secret을 발견하면 digest를 조용히 바꾸지 않고 백업을 거부한다.

**한도와 무결성**

- Manifest의 경로/size/SHA256을 검사하며 전체 expanded 512MiB/10000 files, 일반 파일 64MiB(DB는 전체 한도) 제한이 있다.
- SHA 검사는 무결성 검사이며 서명/암호화가 아니다.
- 신뢰할 수 있는 bundle을 보관·복원한다.
- 검사만으로 source Git나 provider 인증이 복원 가능한 것은 아니다.

## 8. 복원

```sh
# destination은 아직 없는 새 폴더여야 한다(기존 폴더에는 복원하지 않음).
# 외부 설정을 쓰는 프로젝트도 bundle 안의 경로는 `.agent-dev/...`로 같고, 복원본은 새 project-local workspace다.
# 원래 workspace_id·소스 경로는 가져오지 않고, 공통 MCP 연결은 비활성 프로젝트 전용 연결로 복원된다.
devroster backup restore /safe/my-project.zip /path/to/restored-project --json
cd /path/to/restored-project
devroster doctor
# 소스 Git은 백업에 없으므로 별도로 준비하고 프로젝트 설정에서 모듈 경로를 다시 지정한다.
git clone SOURCE_URL /path/to/source-checkout
```

**검사와 복원 방식**

- 복원 전에 모든 entry/hash, DB integrity/FK/schema를 검사한다.
- traversal/중복/symlink/숨김 credential 경로를 거부한다.
- 임시 폴더에 풀어 검증한 뒤 덮어쓰지 않는 원자적 이동으로 새 폴더를 만들며, 이미 있는 폴더(빈 폴더 포함)에는 복원하지 않는다.
- 이 원자적 이동을 지원하지 않는 시스템에서는 복원을 거부한다.

**복원본의 초기 상태**

- 실행·게시 off, 승인 invalidated, lease fencing 증가, grants consumed, command cache 무효화, pending outbox dead, 비종료 task blocked, runner 인증 선언 false·tool disabled로 시작한다.
- 원본 DB/승인은 변경하지 않는다.
- immutable snapshot와 terminal evidence는 역사 자료로 보존한다.

**복원 후**

- 목적지 repository/profile을 검토하고 source checkout과 provider 로그인을 준비한 후 새 design/plan/task 승인을 진행한다.
- 기존 task ID/승인으로 원래 workspace를 실행하려 해도 경로 검사가 거부한다.
- 복원된 task를 즉시 resume하지 않는다.

## 9. 검증 범위

- **새 테스트**: project isolation/discovery, readonly doctor/query, auth 출력 보호, profile revision/relative worktree, backup/restore/revocation/tamper/secret/collision, HTTP 보안.
- **회귀·정적 검사**: 전체 회귀와 scoped lint/type/schema/compile/wheel 검증.
- **`scripts/smoke_wheel.py`**: clean venv에 wheel을 `--no-deps` 설치해 starter/new CLI가 legacy OpenAI 의존성 없이 동작하는지 확인. 두 프로젝트와 하위 cwd, fake phase runner/실제 local verification, bundle restore 검증. 기본 설치는 runtime dependencies가 없고 OpenAI는 선택 extra이다.
- **`scripts/bench_watch.py`**: 합성 저장소(기본 추적 파일 10만·무시 파일 10만)에서 변경 감시 단계(`capture`, 무시 항목 감시, 검증 근거, 기준선 트리)의 시간을 재서 JSON으로 출력. 시험 스위트 밖 측정 도구이고, 결과는 [architecture.md](architecture.md)의 '변경 감시 비용'에 기록.
- **브라우저**: 실제 브라우저로 desktop/mobile/API/data 렌더링, text-only evidence와 console 검사. 임시 fixture의 로컬 Codex login status probe 확인.
- **실제 AI 실행**: `scripts/smoke_live.py --run`으로 따로 확인한다(아래). GitHub/Figma/scanner 연동, Windows/Linux 실 OS와 remote GitHub CI 실행은 미검증.
- **CI 구성**: Ubuntu/macOS/Windows × Python3.11/3.14 portable 검사와 installed-wheel smoke를 구성했다.

## 10. 기존 프로젝트 운영

이전 버전(JSON 파이프라인)의 작업 공간 자료는 `devroster refactor migrate`·`compare`로 가져와 비교한다. 절차는 [실행·이관·복원 가이드](operations.md)를 따른다.

## 11. 프로젝트 프리셋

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

- 프리셋은 프로젝트 의존성을 설치하거나 파일을 수정하지 않는다.
- Python dev tools, React npm scripts, Maven wrapper는 사용자가 source 프로젝트에 준비한다.
- React 테스트 명령은 `--run`을 지원하는 script 기준이므로 Jest 등 다른 도구는 profile을 수정한다. Gradle Spring 프로젝트도 검증 명령을 변경한다.
- `--preset auto`는 manifest 기반 추정이며 여러 manifest/없는 manifest는 explicit 선택을 요구한다.
- `preset write`는 기존 파일을 덮어쓰지 않는다.
- 기존 프로젝트에는 검토한 파일을 `devroster project profile PROJECT FILE`로 적용한다.

## 12. 안전한 workspace 업그레이드

```sh
devroster upgrade --json                        # 읽기 전용 사전 검사
devroster upgrade --apply --backup /safe/pre-upgrade.zip --json
devroster upgrade --recover --json              # 중단된 journal이 있을 때만
```

**무엇을 바꾸나**

- 0.2.0→0.3.0 지원. package 자체는 pip로 먼저 설치한다.
- workspace marker에 engine_version을 기록하고 기존 최신 profile에 없는 execution limit 기본값을 추가한다.
- engine 버전 갱신과 DB schema는 별개다.
- SQLite schema는 서버·CLI가 DB를 열 때 추가형(additive) migration으로 현재 버전 4까지 올리며, 올리기 전에 같은 폴더에 `state.db.pre-v<버전>-backup`을 남긴다(v1·v2 DB는 `state.db.pre-v3-backup`). 더 새 schema의 DB는 이전 버전 엔진이 열지 않는다.
- upgrade는 새 profile revision/event를 하나의 SQLite transaction으로 기록한다. 원래 approvals/snapshots/history를 수정하지 않는다.
- 이전 snapshot에 limit이 없으면 bounded compatibility defaults가 적용된다.
- 이미 0.3.0이면 no-op이며 사용자 profile 변경은 별도 `project profile`로 적용한다.

**안전 장치**

- 실행/검증/command/lease가 활성 상태이면 거부한다. command 행은 백업과 같은 기준으로 그 리스가 살아 있거나 웹 요청이 대기한 지 1분 안일 때만 활성으로 본다.
- 적용 전 기존 bundle 규칙의 backup을 만들고, backup 중 DB/config가 바뀌면 거부한다.
- `--backup` 생략 시 프로젝트 상위의 `<project-name>-agent-dev-backups/` 아래 새 ZIP을 만든다.
- config는 private durable journal과 atomic replace로 갱신한다.
- 정상 실패는 DB/config를 rollback하고, 중단 시 `devroster upgrade --recover`가 DB commit event를 보고 finalize/rollback한다.
- journal 존재 시 작업 실행 및 추가 backup을 차단한다.
- 원본 config가 나중에 수정됐다면 자동 복구로 덮어쓰지 않고 수동 검토를 요구한다.
- 검증된 ZIP은 복구 수단이며 bundle restore는 기존 승인 해제 정책을 따른다.
- 지원하지 않는/newer workspace·schema는 거부한다.

### 0.6.0에서 0.6.1로 올릴 때

올리기 전에 `devroster backup create /safe/pre-0.6.1.zip`으로 통합 백업을 만든다. 0.6.1은 macOS 검증 격리의 보안 수정(격리 밖 Java 프로그램에 붙는 길 차단)을 담고 있어, **0.6.0으로 되돌리면 그 수정이 빠진다.** 아래 표에서 되돌린 경우를 적지 않은 것은 확인하지 않았다.

| 바뀌는 것 | 올린 뒤 | 0.6.0으로 되돌리면 |
|---|---|---|
| macOS 격리 안 Java attach | macOS 격리 실행은 사용자 임시 폴더의 JVM attach 자리(HotSpot `.java_pid`·`.attach_pid`, OpenJ9 `.com_ibm_tools_attach`)를 소켓·링크·파일·폴더 어느 형태로도 만들지 못하고, 격리 밖 JVM의 attach 소켓에 접속하거나 지우거나 옮기지 못한다. 0.6.0에서는 격리 밖에서 attach를 받고 있는 JVM(진단 도구나 프로파일러가 한 번 붙은 JVM)에 격리된 명령이 에이전트를 올려 격리 밖 권한으로 코드를 실행하거나, 그 JVM의 attach 소켓을 사칭할 수 있었다. 그래서 격리 안에서는 JVM에 실행 중에 붙는 방식(Mockito inline mock maker의 self-attach, `jcmd`, 실행 중 붙는 프로파일러)이 동작하지 않으니 에이전트는 `-javaagent`로 붙인다(Mockito self-attach는 0.6.0에서도 격리 안에서 실패했다). 작업 폴더 안 소켓과 격리 밖 동작은 그대로다([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)) | 격리된 명령이 격리 밖 JVM에 붙을 수 있는 문제가 다시 생긴다 |
| MCP 실행 문법 | 실행 확인이 실행될 코드를 잴 수 있는 형태만 허용한다. uv는 `uv run --no-sync [--directory 폴더] 경로.py`만 되고(먼저 `uv sync`, 연결 환경변수의 `UV_*`·`VIRTUAL_ENV` 불가), `go run`·`java`·`dotnet`·`ruby`·Windows `py` 같은 호스트, `node --test`·`bun test`·`deno test`, `--watch`·`--hot`, 표에 없는 node·python 옵션(`--inspect` 등)은 거부한다. **이미 저장된 `uv run server.py` 같은 연결은 이전 버전의 확인을 인정하지 않고 옮기지도 않아** 오류로 보이니, 이유에 나온 대로 고쳐 다시 등록·확인한다([업그레이드 뒤 이전](operations.md#mcp-실행-확인), [ADR 0016](adr/0016-mcp-launch-grammar.md)) | 확인하지 않았다 |
| Gemini 앱 홈 `.env` | 앱 전용 Gemini 홈의 `.gemini/.env`에서 로그인 이름과 프록시만 Gemini 실행에 들어간다. 그 밖의 이름(`NODE_OPTIONS` 등)은 빈 값으로 넘어가니 필요하면 앱 실행 환경에 둔다(앱 홈 `.env`의 `GOOGLE_GEMINI_BASE_URL`도 빈 값이 되어, 이전에 거부되던 설정이 같은 파일의 API 키로 기본 Gemini 주소에 연결될 수 있다. 앱 실행 환경에 둔 사용자 지정 주소는 계속 거부). Cloud Shell 로그인 판정이 실제 대입되는 프로젝트로 맞춰진다 | 확인하지 않았다 |
| Gemini 실행별 정책 파일 | Gemini의 관리 정책(`--admin-policy`)·시스템 설정·무시 파일을 사용자 임시 폴더 대신 관리 폴더 안 실행별 폴더(권한 0700, 새 파일로만 만들고 실행 뒤 삭제, 강제 종료로 남은 폴더는 하루 지난 것부터 다음 실행이 지움)에 만든다. 사용자 임시 폴더에서는 다른 프로젝트의 검증 명령 등이 DevRoster의 쓰기와 Gemini의 읽기 사이에 파일을 바꿀 수 있었다. DevRoster가 CLI 홈에 두는 파일도 링크를 따라가지 않고 읽고 쓴다. **Windows에서는 작업 폴더와 관리 폴더가 다른 드라이브(또는 네트워크 공유)에 있으면 Gemini를 실행하지 않으니** 같은 드라이브에 둔다 | 0.6.0은 다시 사용자 임시 폴더에 정책 파일을 만든다(이 보안 보강이 빠짐) |
| 격리 캐시 비우기 | 격리 명령마다 캐시를 준비하기 전부터 명령(과 그것이 시작한 프로세스)이 끝날 때까지 캐시 사용 잠금을 쥔다. 격리 캐시를 쓰는 명령(미리보기 서비스, 작업이 끝난 뒤 도는 훅, 검증 등)이 하나라도 실행 중이면 `devroster worktree cache-clear --apply`가 거부되니, 미리보기를 끄고 명령이 끝난 뒤 다시 한다. 멈춘 미리보기 감시 프로세스를 강제로 끝낸 경우에는 DevRoster를 다시 시작할 때까지 거부된다. 비우는 동안 시작한 명령은 기다렸다가 캐시를 다시 만들고, 30초를 넘기면 멈춘다. 캐시 위치를 알 수 없으면 오류로 알린다. 예전 배치(엔진 폴더에 설정)에서도 명령들이 쓰는 같은 캐시를 비운다. 캐시 뿌리의 `.locks`·`.state`는 격리 안에서 가린다([격리 캐시 비우기](operations.md#격리-캐시-비우기)) | 0.6.0은 실행·검증 중인 작업만 보고 거부하므로, 미리보기 등이 캐시를 쓰는 중에도 비울 수 있다 |
| 격리 참고 기록 | 격리가 일부를 빼고 실행했으면(홈 안 임시 폴더 경로에 링크가 있어 다시 열지 않음, 너무 넓은 곳을 가리키는 비밀 폴더 링크를 가리지 않음, 사용자 임시 폴더 위치 모름) 검증 증거·미리보기 세션·AI CLI 실시간 로그에 `[격리 참고: …]` 줄이 남는다. 링크가 가리키는 절대 경로는 적지 않는다. macOS 사용자 임시 폴더 위치를 알아내지 못하면 30초 뒤 다시 묻는다([검증 격리](operations.md#검증-격리)) | - |
| Linux pytest 관찰 폴더 | Linux에서 pytest 게이트의 관찰 폴더는 `TMPDIR`이 호스트 `/tmp` 아래일 때만 연다. **`TMPDIR`을 `/tmp` 밖(`/scratch`·`/var/tmp` 등)에 두었다면 pytest 게이트가 멈추니** `/tmp` 아래의 링크 없는 자기 소유 폴더나 `/tmp` 자체로 지정한다. 위 폴더가 다른 사용자 소유이거나 누구나 쓸 수 있는데 sticky 비트가 없어도 거부한다(다른 구성원이 없는 자기 전용 그룹 쓰기는 허용). macOS는 영향이 없다([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)) | 0.6.0은 `/tmp` 밖 관찰 폴더도 연다(이 보안 보강이 빠짐) |
| Linux 아직 없는 보호 위치 | 보호 위치가 아직 없으면(예: 홈 안 링크가 가리키는 홈 밖 dotfiles) bubblewrap이 묶지 못하므로, 가장 가까운 있는 상위 폴더를 격리 안에서 읽기 전용으로 묶는다. 그 폴더에 쓰는 검증 명령은 격리 안에서 실패할 수 있다. 상위 폴더가 홈 안·최상위·공용 폴더이거나 작업 폴더·캐시·임시 폴더·AI CLI 홈을 담는 경우 등은 묶지 않는다([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)) | - |
| Linux 네트워크 허용 명령 알림 | Linux에서 **네트워크 허용**을 켠 격리 명령(네트워크 허용 검증 명령·훅, 미리보기 서비스, AI CLI 격리)은 호스트 네트워크를 그대로 써서 localhost 서비스·디버그 포트·추상 유닉스 소켓(X11 등)에 닿는다. 이번 버전은 이를 증거·미리보기·AI CLI 로그에 `[격리 참고: …]`로 알리기만 하고 막지는 않는다([README의 남은 위험](../README.md#남은-위험)) | - |
| AI CLI 격리(실험) | 프로젝트 프로필 최상위 `cli_sandbox`(`off` 기본·`prefer`·`require`)가 새로 생겼다. 기본값 `off`는 저장하지 않아 기존 설정은 그대로이고 동작도 바뀌지 않는다. 켜면 새로 승인한 작업의 Claude·Gemini 작업 단계를 OS 격리 안에서 실행한다(Codex는 아직 연결 전이라 `require`는 AI 호출 전에 멈춤). 지금은 `devroster project profile`의 JSON으로만 바꾼다. 격리 안 Gemini는 홈에 쓰지 못해 로그인 갱신(OAuth)이 되지 않아 멈출 수 있고, macOS 구독 로그인 Claude는 키체인을 읽지 못해 실패할 수 있다([운영 가이드](operations.md)의 'AI CLI 격리(실험)') | `cli_sandbox`를 저장한 프로필은 0.6.0이 승인할 때 알 수 없는 설정(`Unknown profile configuration key.`)으로 거부한다(코드에서 확인). 되돌리기 전에 그 항목을 지운다. 0.6.1에서 승인한 작업을 0.6.0이 이어서 실행하는지는 확인하지 않았다 |
| 미리보기 유휴 종료 | DevRoster가 띄운 미리보기 서비스는 그 세션의 캡처·요소 코멘트·화면 검토 결정이 30분 동안 없으면 종료된다(브라우저로 서비스에 직접 접속한 것은 세지 않음). 다음 동작 때 이유와 **다시 켜기**가 나오고, 처음 시작할 때처럼 실행 정보를 확인한 뒤 다시 시작한다. 연결만 한 서비스는 종료하지 않는다([훅과 미리보기](operations.md#훅과-미리보기), [변경 검토](web-user-guide.md#6-변경-검토)) | - |
| 실행 전 확인의 하루 상한 | 계획 승인·빠른 수정·실행·이어서 실행의 실행 전 확인에 오늘 종량제 추정 사용과 하루 상한 한 줄이 나온다. 이미 닿았거나 읽지 못하면 경고로 보이지만 승인은 막지 않는다([하루 상한으로 멈췄을 때](operations.md#하루-상한으로-멈췄을-때)) | - |
| 스킬 확인 안내 | 작업 폴더의 `.ai/skills`가 바뀌어 멈출 때 바뀐 파일 목록이 작업 시작 커밋과 비교해 이미 커밋한 변경도 보여 준다. 실행 전 확인에 프로젝트 폴더 `.ai/skills`의 커밋하지 않은 수정 개수 안내가, 스킬 사본 경로가 너무 길면 `DEVROSTER_HOME`을 짧은 경로로 옮기라는 안내가 나온다([스킬 확인으로 멈췄을 때](operations.md#스킬-확인으로-멈췄을-때)) | - |
| 확인 창 `Ctrl+Enter` | 되돌릴 수 있는 확인 창(Studio의 문서 다시 생성·템플릿이나 파일 내용으로 바꾸기, 설정의 저장 전 역할 삭제·검증 명령을 기본 명령으로 바꾸기)은 `Ctrl+Enter`로 확인된다. 되돌릴 수 없는 확인은 버튼을 직접 눌러야 한다([웹 사용 가이드](web-user-guide.md#새-웹-작업실-빠른-시작)) | - |

- 작업 공간 형식(`engine_version` 0.3.0)과 DB schema(4)는 바뀌지 않으므로 `devroster upgrade`는 필요 없다.
- 이번 버전에도 남은 위험이 있다. [README의 남은 위험](../README.md#남은-위험)을 확인하고 신뢰하는 저장소에서만 쓴다.

### 0.5.1에서 0.6.0으로 올릴 때

올리기 전에 `devroster backup create /safe/pre-0.6.0.zip`으로 통합 백업을 만든다. **0.6.0에서 쓴 자료를 0.5.1로 되돌려 쓰는 것은 지원하지 않는다.** 0.6.0이 새로 쓰는 설정 항목·승인 기록·확인 기록을 0.5.1은 읽지 못하거나 다르게 읽을 수 있다.

| 바뀌는 것 | 올린 뒤 | 0.5.1로 되돌리면 |
|---|---|---|
| 검증 격리 | **새로 승인하는 작업부터** 검증 명령(최종 검증, 흐름 중간의 검증 단계, 역할이 단계 도중에 돌리는 확인 명령), 작업 훅, DevRoster가 띄우는 미리보기 서비스를 격리해 실행한다. 기본값은 **우선 사용**이다. macOS는 `sandbox-exec`, Linux는 bubblewrap(설치 필요)을 쓰고, Windows는 격리하지 않는다. 격리할 수 없으면 '우선 사용'은 격리 없이 실행하고 결과 첫 줄에 이유를 남기며, '필수'는 명령을 실행하기 전에 멈춘다. 격리 실행은 외부 네트워크를 막으므로 의존성 설치·내려받기·외부 API가 필요한 검증 명령은 설정 → 개발·검증에서 그 명령의 **네트워크 허용**을 켠다(훅은 `hooks.json`에 `"network": true`를 적고 훅을 다시 승인). 0.5.1에서 승인한 작업은 승인된 그대로 격리 없이 실행된다. 기본값은 프로필에 저장하지 않아 기존 설정과 설정 신뢰는 그대로다([운영 가이드](operations.md#검증-격리)) Mockito 5의 inline mock maker(JVM 자기 연결)를 쓰는 Java 프로젝트는 macOS 격리 안에서 시험이 "Could not self-attach to current VM"으로 실패하므로, Mockito를 `-javaagent`로 붙인다([실행 안내](operations.md)) | 0.5.1에는 검증 격리가 없다. 격리 모드·네트워크 허용을 저장한 설정과 0.6.0에서 승인한 작업을 0.5.1이 읽는지는 확인하지 않았다 |
| 홈 쓰기 차단과 프로젝트 격리 캐시 | 격리 실행은 홈 폴더, 홈 밖의 정해 둔 위치(패키지 관리자·앱 설치 위치, PATH에 있는 홈 밖 폴더 등), 홈 밖에 둔 저장소 옆 폴더에 쓰지 못한다. 도구 캐시·가상환경(npm·pnpm·yarn·uv·cargo·Gradle·Go·Maven 등)은 프로젝트별 격리 캐시(macOS `~/Library/Caches/DevRoster/sandbox/<키>`, Linux `$XDG_CACHE_HOME/devroster/sandbox/<키>`, 없으면 `~/.cache/devroster/sandbox/<키>`)로 돌리고, 처음 쓸 때 내 컴퓨터의 도구 캐시를 복사해 채운다. 네트워크가 꺼진 명령이 캐시에 없는 패키지를 받지 못해 실패하면 그 명령의 네트워크 허용을 한 번 켜서 채운다. 홈 폴더에 직접 쓰는 테스트는 임시 폴더를 쓰게 바꾼다. 격리 캐시는 작업 폴더를 정리해도 남으므로 `devroster worktree cache-clear --apply`로 비운다(`--apply` 없이는 위치만 보여 줌)([격리 때문에 실패할 때](operations.md#격리-때문에-실패할-때)) | 0.5.1에는 `worktree cache-clear`가 없다. 남은 격리 캐시 폴더는 직접 지운다 |
| 다른 프로그램·시스템 서비스 | 격리 실행은 같은 컴퓨터에서 실행 중인 다른 프로그램과 시스템 서비스에 닿는 범위가 줄어든다. macOS에서는 작업 폴더·격리 캐시·프로젝트 전용 임시 폴더(`TMPDIR`이 가리킴) 밖의 유닉스 소켓, 다른 프로세스로 보내는 시그널, Apple Events·앱 열기·클립보드, 알려진 localhost 디버그 포트(네트워크 허용 명령에서도)를 쓰지 못한다. Linux에서는 명령마다 전용 `/tmp`·공유 메모리·IPC를 쓰고 알려진 시스템 소켓을 가린다. `/tmp` 경로를 직접 쓰거나 디버그 포트를 고정하거나 Docker·`open`·`pbcopy`를 쓰는 검증 명령은 실패할 수 있다. macOS의 Java 명령은 stderr에 `Picked up JAVA_TOOL_OPTIONS: …` 한 줄이 더 찍힌다 Linux 격리의 실제 동작은 공개 CI의 시험으로만 확인하며(이 안내를 쓸 때는 확인 전), 실제 Linux에서 쓰는 것은 확인하지 못했다. 두 OS 모두 홈 폴더 읽기는 막지 않고(비밀 경로 제외), 네트워크를 허용한 명령은 로컬 서비스에도 닿는다([README의 남은 위험](../README.md#남은-위험)) | - |
| CPU 시간 상한 | 새로 승인한 작업의 검증·확인 명령과 작업 훅은 macOS·Linux에서 격리 설정과 관계없이 CPU 시간 상한(제한 시간 × 논리 CPU 수)을 받는다. 넘으면 검증 실패로 남으니, 정상 빌드가 걸리면 그 명령의 제한 시간을 늘린다 | - |
| 하루 종량제 상한 | 프로젝트 설정 → 예상 비용에서 하루 상한을 정하면 `usage_policy.daily_cap`이 저장된다(정하지 않으면 저장하지 않아 설정이 바뀌지 않음). 저장하면 이미 승인한 작업에도 바로 적용된다. 예산을 처음 입력하면 '예산에 도달하면 멈추기'가 함께 켜진다(화면에서만, 이미 저장한 설정은 그대로)([하루 상한으로 멈췄을 때](operations.md#하루-상한으로-멈췄을-때)) | 이 항목이 있는 프로젝트 설정은 0.5.1이 알 수 없는 항목으로 거부한다. 되돌리기 전에 하루 상한을 비우고 저장한다. 승인 스냅샷에는 상한을 넣지 않으므로, 상한 때문에 작업의 승인 기록이 거부되지는 않는다 |
| 같은 검사 실패 반복 | 새 실행 한도 `same_failure_limit`(기본 2). 흐름 안의 결정적 검사(필수 검증 명령·레드 체크·`after_edit` 훅)가 같은 출력으로 연속 실패하거나 수정 단계가 작업 폴더를 바꾸지 않으면 메모를 한 번 붙여 다시 시도하고, 그래도 같으면 `REPEATED_FAILURE`·`UNCHANGED_RETRY`로 멈춘다. 이미 승인한 작업에도 기본값으로 적용되며, 재진입 예산을 늘리지 않고 더 일찍 멈추게만 한다([실행 한도](#13-실행-한도와-사용량)) | 프로필에 `same_failure_limit`을 적었으면 0.5.1은 모르는 실행 한도로 거부한다. 적지 않아도 0.6.0에서 승인한 작업은 승인 기록에 이 값이 들어가, 0.5.1에서 `task explain`·`task usage`가 "Invalid execution limit keys."로 거부했다(실측). 0.5.1에서 승인한 작업은 그대로 열린다 |
| 공통 AI 지침과 기본 역할 스킬 | 새로 승인하는 작업부터 모든 역할이 받는 공통 지침이 핵심만 남긴 짧은 지침으로 바뀌고, 절차는 기본 역할 스킬(`design-reference`·`context-gathering`·`evidence-check`)로 해당 역할의 단계에만 들어간다. 재발 방지 점검은 위키 항목이 있을 때만 들어간다. **이미 승인한 작업은 승인 때 고정한 옛 지침을 그대로 쓴다.** 저장소에 설치한 관리 스킬 사본을 직접 고쳤으면 동기화가 바꾸지 않고 '직접 수정됨'으로 보인다(`devroster skills sync --replace-modified`로 교체). 이미 설치한 `dev-pipeline` 사본은 다시 설치할 때까지 '새 버전 있음'으로 보인다([내장 룰·역할·스킬](#내장-룰역할스킬)) | 확인하지 않았다 |
| 프로젝트 스킬 참고 파일(3단계 로딩) | 새로 승인하는 작업부터 프로젝트 스킬(`.ai/skills`)의 `references/` 참고 파일을 승인 때 내용 그대로 읽기 전용 사본으로 고정해, CLI 역할은 그 사본을 열어 읽고 API 도구에는 호출당 24KiB 안에서 함께 보낸다. 규칙(`.md`·`.txt`, 파일당 32KiB·스킬당 16개·합계 128KiB, 2단계 폴더, 링크·비밀값 없음) 밖의 파일은 빼고 설정 화면에 경고한다. 스킬의 `scripts/`는 실행하지 않고 역할에도 실행하지 말라고 지시한다(안내일 뿐 경계는 아님)([설정 가이드 8-1](setup-user-guide.md#8-1-프로젝트-ai-규칙스킬-ai)) | 확인하지 않았다 |
| 스킬 잠금 | 새로 승인하는 작업은 승인 때 스킬 기준을 기록하고 AI 호출 전마다 확인한다. 작업 폴더의 `.ai/skills`가 바뀌면 `SKILLS_CHANGED`, 승인한 스킬 사본이나 카탈로그 스킬 캐시를 쓸 수 없으면 `SKILL_UNAVAILABLE`로 멈춘다. 의도한 변경이면 **이어서 실행**한다. 원본 프로젝트의 `.ai/skills`를 바꾸면 기록만 남고 진행 중인 작업은 승인 때 내용을 계속 쓴다. 그 전에 승인한 작업은 확인하지 않는다([스킬 확인으로 멈췄을 때](operations.md#스킬-확인으로-멈췄을-때)) | 확인하지 않았다 |
| 역할 CLI와 스킬 폴더 | 역할을 실행하는 AI CLI는 저장소와 개인 홈의 스킬 폴더(`.agents/skills` 등)를 스스로 읽지 않는다. Codex는 실행 직전에 그 스킬을 끄는데, 설치된 Codex CLI가 이 설정을 지원하지 않으면 실행하지 않으므로("…Codex CLI를 업데이트해주세요.") Codex CLI를 업데이트한다. 스킬 폴더에 `SKILL.md`가 32개를 넘거나 너무 깊으면 Codex를 실행하지 않으니 정리한다([역할 실행과 스킬 폴더](operations.md#역할-실행과-스킬-폴더)) | - |
| MCP 실행 확인 | 로컬 실행(stdio) MCP 연결의 실행 확인이 실행 파일과 인수로 준 스크립트 파일의 **내용**까지 묶인다. 같은 경로의 서버를 업데이트(brew·npm·pip 전역 업데이트 포함)하면 '실행 확인 필요'로 바뀌어 한 번 다시 확인한다. 0.5.1에서 확인한 연결은 다시 확인하지 않아도 되고, 처음 실제로 실행할 때 그 확인을 내용 기준 확인으로 옮긴다. 실행할 때 패키지를 내려받는 명령(`npx`·`uvx`·`bun x`·`python -m pip` 등, 버전을 고정해도), 셸, `curl`·`wget`, 감싸는 명령(`env`·`sudo`·`timeout`·`pnpm`·`yarn` 등), `git+`·`github:` 패키지 주소, `@sha256:`로 고정하지 않은 `docker run`은 **이미 저장된 연결도** 거부된다. 서버를 먼저 설치하고 설치된 실행 파일을 실행 명령으로 다시 등록한 뒤 확인한다([MCP 실행 확인](operations.md#mcp-실행-확인)) | 0.6.0에서 한 번 실행한 연결은 0.5.1이 확인 기록을 알아보지 못해 '실행 확인 필요'로 보인다(실측). 0.5.1에서 다시 확인하면 실행되고, 다시 0.6.0으로 열면 옛 확인으로 인정한다 |
| AI 실행 실패 문구 | AI CLI·API 실행 실패가 원인(시간 초과·사용 한도·종료 신호·로그인·모델·네트워크·알 수 없음)별 한국어 문구와 다음 행동으로 나온다. 오류 코드와 재시도·대기 동작은 그대로이고, 도구가 낸 원문은 비밀값을 가린 실시간 로그에만 남는다 | - |
| API 실행 | 워크플로 단계의 API 호출은 서버가 일시적으로 거절한 요청(429·5xx 등)을 그 호출의 제한 시간 안에서 최대 4번까지 보낸다(보낸 뒤 끊긴 요청은 다시 보내지 않음). `anthropic_api`는 호출마다 반복되는 앞부분에 프롬프트 캐시 표시를 붙이고, `/usage`에 캐시 적중률이 나온다 | - |

- 작업 공간 형식(`engine_version` 0.3.0)과 DB schema(4)는 바뀌지 않으므로 `devroster upgrade`는 필요 없다. 0.5.1로 만든 작업 공간(신뢰한 설정, 파일에 둔 환경변수, MCP 연결 확인, 승인한 작업)을 0.6.0이 오류 없이 여는 것을 실측했다. 키체인에 둔 값과 Studio 명세는 이 실측에 넣지 않았다.
- **이미 승인한 작업:** 0.5.1에서 승인한 작업은 그 승인 기록대로 검증 격리 없이, 그때의 공통 지침으로 이어서 실행한다. 새 기본값은 0.6.0에서 새로 승인하는 작업부터 적용된다.
- 이번 버전에도 남은 위험이 있다. [README의 남은 위험](../README.md#남은-위험)을 확인하고 신뢰하는 저장소에서만 쓴다.

### 0.5.0에서 0.5.1로 올릴 때

올리기 전에 `devroster backup create /safe/pre-0.5.1.zip`으로 통합 백업을 만든다. **0.5.1에서 쓴 자료를 0.5.0으로 되돌려 쓰는 것은 지원하지 않는다.** 0.5.1이 새로 쓰는 신뢰 기록·키체인 값·설정 항목을 0.5.0은 읽지 못하거나 다르게 읽을 수 있다.

| 바뀌는 것 | 올린 뒤 | 0.5.0으로 되돌리면 |
|---|---|---|
| 설정 신뢰 기록 | 신뢰 기록 형식이 3으로 바뀐다. 이미 신뢰한 설정은 처음 열 때 지금 파일 내용으로 고정되어 다시 묻지 않는다. 그 뒤 메신저 설정·환경변수 파일이 밖에서 바뀌면 다시 확인한다 | 시험한 경우(복사한 작업 공간을 신뢰한 뒤 올렸다가 되돌림)에는 0.5.0도 신뢰 상태를 그대로 읽었지만, 지원하지 않는다 |
| 프로젝트 환경변수·OAuth 토큰 | macOS에서 새로 저장하거나 다시 저장하는 값부터 로그인 키체인에 보관한다 | 키체인에 넣은 값을 읽지 못한다 |
| 환경변수 분류 | 환경변수마다 비밀값/일반 설정을 구분한다. 0.5.0에서 저장한 값은 아직 분류되지 않았고, `devroster doctor`가 경고한다. 분류를 확정하기 전에는 이름만으로 비밀값인지 알 수 없는 값(예: `APP_PORT`)이 화면·기록에서는 가려지지만 **AI·커밋·PR로 보낼 때는 가려지지 않는다.** 올린 뒤 설정 화면의 환경변수 단계에서 비밀값/일반 설정을 표시하고 '이 표시대로 분류 확정' 뒤 저장한다 | 분류를 저장한 환경변수 파일은 형식이 바뀌어(형식 2) 0.5.0이 읽지 못한다 |
| 프로젝트 폴더 | 홈 폴더·DevRoster 관리 폴더·로그인 폴더(`.ssh`·`.aws` 등)를 프로젝트로 쓸 수 없다. 이런 폴더를 프로젝트로 쓰던 경우 열리지 않으니 저장소 폴더로 옮긴다 | - |
| 프로젝트 훅 | 이미 승인된 작업도 그 작업에 고정된 훅이 지금 프로젝트 폴더의 훅 파일과 같고 **이 컴퓨터에서 승인한 훅**일 때만 실행한다(0.5.0은 훅 파일만 같으면 실행했다). 이 컴퓨터에서 훅을 승인해 쓰던 경우는 그대로다. 폴더째 복사해 온 작업처럼 여기서 승인하지 않은 훅은 실행하지 않고 '승인 확인' 결과로 남기므로 `devroster rules approve-hooks`(또는 설정 화면)로 승인한다 | - |
| 비용과 예산 | 도구별 구독형·종량제를 구분한다. 구분 이후 새로 승인한 작업과 새 Studio 기록부터 예산에는 종량제만 계산한다(계산 기준 2). 그 전 기록은 "이전 계산 기준"으로 따로 보인다 | - |
| Gemini CLI | 개인 Google 로그인(AI Pro·Ultra·무료)은 CLI가 요청을 거부하므로 `/ai`·진단에서 안내한다. API 키나 Google Cloud 로그인으로 바꾼다. 작업 폴더와 그 위 폴더의 `.env`·`.gemini/.env`는 더 이상 Gemini 실행에 쓰지 않으므로, 그곳에 둔 `GOOGLE_CLOUD_PROJECT` 같은 Gemini 설정은 앱 실행 환경이나 `<앱 홈>/cli/gemini/.gemini/.env`로 옮긴다([AI 도구 가이드](multi-ai-user-guide.md#작업-폴더의-env는-쓰지-않는다)) | - |

- 작업 공간 형식(`engine_version` 0.3.0)과 DB schema(4)는 바뀌지 않으므로 `devroster upgrade`는 필요 없다.
- 이번 버전에도 남은 위험이 있다. [README의 남은 위험](../README.md#남은-위험)을 확인하고 신뢰하는 저장소에서만 쓴다.

### 0.4.x에서 0.5.0으로 올릴 때

올리기 전에 `devroster backup create /safe/pre-0.5.0.zip`으로 통합 백업을 만든다. **0.5.0에서 쓴 자료를 0.4.x로 되돌려 쓰는 것은 지원하지 않는다.**

| 바뀌는 것 | 올린 뒤 | 0.4.x로 되돌리면 |
|---|---|---|
| 공통 인증 값(API 키, 슬랙 토큰) | macOS에서 새로 저장하거나 다시 저장하는 값부터 로그인 키체인에 보관한다. 기존 값은 `devroster doctor --protect-credentials`로 옮긴다. Windows는 `DEVROSTER_VAULT=os`일 때만 계정 보호(DPAPI)를 쓴다 | 키체인에 넣은 값을 읽지 못한다. 0.4.x에서 같은 연결의 키를 하나 저장하면 그 연결의 다른 보호된 키 참조도 지워진다 |
| Studio 명세 문서 | SI 표준 이름으로 바뀌고 필수 13종·선택 9종으로 나뉜다. 0.4.x에서 저장한 명세는 새 이름으로 열리고, 저장된 내용과 해시는 바뀌지 않는다 | 0.5.0에서 저장한 명세는 0.4.x에서 열리기만 하고, 문서 이름이 맞지 않아 저장·확정·내보내기가 실패한다 |
| 프로젝트 설정 | 드리프트 검사를 켜면 `drift`, 프로젝트 환율을 정하면 `usage_policy.exchange_rate`가 저장된다 | 이 항목이 있는 설정은 0.4.x가 알 수 없는 항목으로 거부한다 |
| API 비용 추정 | 자동 갱신을 켜지 않아도 내장 가격표로 비용을 계산한다 | - |

- **인증 값과 백업:** 통합 백업에는 인증 값이 들어가지 않는다. 프로젝트 폴더를 직접 복사할 때는 그 안의 `environment.json`·OAuth 파일이 함께 복사되는지 확인한다. 키체인에 보관한 값은 복사본을 따라가지 않으므로 다른 컴퓨터나 다른 계정으로 옮기면 키를 다시 입력한다. 키체인이 저장을 거부한 값은 지금처럼 파일에 남는다(`devroster doctor`가 알려준다).
- **`DEVROSTER_VAULT=file`:** 새로 저장하는 값만 파일에 두게 하는 설정이다. 이미 키체인에 옮긴 값을 파일로 되돌리지는 않는다.
- **보호 범위:** 0.5.0에서 키체인 보관은 공통 연결 값만 해당한다. 0.5.1부터 프로젝트 환경변수와 OAuth 액세스 토큰도 키체인에 보관한다([설정 안내](setup-user-guide.md) "OS 보안 저장소").
- **비용과 예산:** 전에는 가격 정보가 없어 비용을 계산하지 못하던 API 실행도 이제 비용이 계산된다. 예산 알림과 예산 초과 일시정지가 전보다 일찍 걸릴 수 있으니 올린 뒤 `/usage`에서 예산을 확인한다.
- **막힌 작업 이어서 실행:** 허용 경로 밖 변경으로 막힌 작업을 이어서 실행하면 그 경로의 파일을 단계 시작 상태로 되돌린다. 되돌리기 전 파일은 `.attempts/<시도 ID>-refused`에 남는다. 막힌 뒤 같은 파일을 직접 고쳤다면 이어서 실행하기 전에 확인한다. 0.4.x에서 이미 막힌 작업에는 적용되지 않으니 직접 확인한다.
- **프로젝트에 복사된 역할 파일:** 이미 프로젝트에 복사된 역할 파일은 옛 문서 이름을 그대로 쓴다. 개발 인계 문서 앞에 이전 이름과 새 이름의 대응이 적혀 있다.
- 작업 공간 형식(`engine_version` 0.3.0)과 DB schema(4)는 바뀌지 않으므로 `devroster upgrade`는 필요 없다.

## 13. 실행 한도와 사용량

```json
{"execution_limits":{"max_attempts":20,"max_runner_seconds":7200,"phase_timeout_seconds":1800,"max_reentries":1,"same_failure_limit":2}}
```

프로젝트 profile을 적용한 뒤 새 plan 승인을 받으면 limit이 snapshot에 고정된다.

- 최대 attempts는 전체 task의 실패·quota·재진입·중단 시도를 포함한다.
- 누적 runner 시간은 여러 run/resume 요청에 걸쳐 합산한다. 중단 시 측정이 없으면 attempt 시작부터 종료/현재까지 시간을 보수적으로 사용한다.
- 재개 시 이전 lease의 running attempt는 새 fencing token으로 interrupted 처리한 뒤 limit을 검사한다.
- 한도를 이미 다 쓴 경우에도 증적을 정리하고 idle backup이 가능해진다.
- phase timeout은 남은 전체 시간과 지정 timeout 중 작은 값이다.
- `max_reentries`는 같은 이슈(이슈를 낸 단계, 되돌아갈 단계, `issue_type` 분류)마다 센다. 원인 문구만 바꾼 이슈도 같은 이슈다. 다 쓴 뒤 재개하면 이슈를 낸 단계가 다시 돌고(AI 호출 1회) 같은 이슈가 또 나오면 바로 다시 막히므로, 검증을 통과시키거나 `max_reentries`를 늘려 새 plan 승인을 받는다(한도는 snapshot에 고정).
- `same_failure_limit`(기본 2)은 흐름 안 검증 단계의 필수 명령·레드 체크·`after_edit` 훅 같은 결정적 검사가 같은 출력으로 연속 몇 번 실패하면 멈출지 정한다(AI가 낸 이슈와 최종 검증은 세지 않음). 시각·경로·줄 번호 같은 잡음은 무시하고 실패·통과 개수와 메시지(기대값·실제 값 줄은 시간·줄 번호까지)는 그대로 비교한다. 사이에 검사가 통과했으면 다시 1번부터 세고, 시간 초과는 같은 실패로 세지 않는다. 그 횟수에 닿거나 수정 단계가 작업 폴더를 바꾸지 않았으면 다음 재시도에 다른 접근을 권하는 메모를 한 번 붙이고, 그 뒤에도 같으면 `REPEATED_FAILURE`(폴더가 그대로면 `UNCHANGED_RETRY`)로 멈춘다. 이 판정은 재진입 예산을 늘리지 않고 더 일찍 멈추게만 한다.
- 기본 한도(`max_reentries`=1)에서는 같은 실패 두 번이 곧 예산 소진이라 메모는 `max_reentries`가 2 이상일 때만 붙는다.
- 이 이유로 멈춘 뒤 작업 폴더에서 아무것도 바꾸지 않고 이어서 실행하면 같은 검사가 다시 실패해 곧 다시 멈춘다. 실패한 검사 출력을 보고 원인을 고친 뒤 이어서 실행한다.
- 제한 도달 시 blocked/EXECUTION_LIMIT_REACHED가 되며 resume으로 초기화되지 않는다. 추가 작업이 필요하면 증적을 검토해 새 task를 승인한다.

**범위**: max_attempts 1~1000, 총 시간 1~86400초, phase 1~7200초, reentry 0~20, same_failure_limit 2~20(끄는 값 없음).

**사용량**

- 사용량은 provider numeric input/output/cached input 값만 저장한다. 미수집 값은 null/미수집이며 0이나 비용으로 추정하지 않는다.
- usage.measurements에 metric/value/known_attempts/unknown_attempts/complete를 제공한다.
- CLI 설정 오류나 control parser 실패는 ExecutionBlocked event의 안전한 reason으로 확인할 수 있다.

```sh
devroster task usage TASK-ID --json
devroster task list --search login --state blocked --project MyProject --limit 50 --page 2 --json
```

## 14. 실제 provider 샘플 검증

```sh
python scripts/smoke_live.py --run --provider codex_cli --report /safe/live-report.json
# 로컬 CLI가 지원하는 모델을 이 샘플에만 지정하려면 --model MODEL
```

- 소스 제공 `scripts/smoke_live.py`는 명시 `--run`에만 실제 provider를 사용한다.
- 임시 Git 프로젝트에서 기본 Workflow(분석 승인 단계는 fixture로 승인)를 AI 호출 최대 6회, 총 900초·단계 300초 안에서 실행하고 stdlib unittest gate로 검증한다.
- 원래 source checkout 보존과 게시 미수행을 확인한다.
- 전역 모델/인증을 바꾸지 않고 provider 원문·계정 정보를 report에 남기지 않는다.
- CI의 wheel smoke는 fake runner이며 live 검증과 구분한다.

## 15. 파일 편집 없는 프로젝트 설정

`devroster setup --web --root PROJECT` 또는 대화형 `devroster setup --root PROJECT`로 루트·프론트·백·AI 실행파일·모델·검증·예산·환경을 설정한다.

- `devroster init`과 기존 프로필 명령도 유지한다.
- 내보낸 파일은 `devroster setup --from FILE --copy --root NEW-PROJECT`로 인증 값 없이 재사용한다.
- 새 작업 승인에 프로필을 반영하며 기존 snapshot은 유지한다.
- 자세한 단계·진단·복구 범위는 [설정 사용 가이드](setup-user-guide.md)를 따른다.
