# 실행·이관·복원 가이드

아래 `devroster`는 설치된 명령 또는 `.venv/bin/python -m agent_dev.fa`를 뜻한다(`fa`는 호환 별칭). 실행 경로는 v2(승인 snapshot + SQLite) 하나다. 레거시 JSON 파이프라인은 2026-10-29에 제거됐고([ADR 0003](adr/0003-v2-primary-path.md)), 아래 `refactor migrate/compare`는 남아 있는 레거시 자료를 읽어 가져오는 용도다.

## 레거시 자료 가져오기

```bash
devroster refactor migrate --dry-run --json
devroster refactor migrate --json
devroster refactor compare --json
devroster refactor rollback-drill --json
```

- **dry-run**: DB·output을 생성하지 않는다. 실제 import는 `.agent-dev/state.db`와 pre-import backup/manifest를 생성한다.
- **경로**: 기본 DB/output/worktree 위치는 workspace root 기준이다. `--root`는 engine configuration/data root, `--db`와 `--data`는 별도 경로를 지정한다.
- **비교**: comparator가 zero_diff=false이면 execute/read promotion을 하지 않는다. canonical v2 task 산출물은 legacy 비교에서 제외한다.
- **보존**: 원 backlog와 metadata는 수정하지 않는다. 비밀값은 제거하고 원본 구조·의존성·상태 projection 및 산출물 digest를 보존한다.

## 새 프로젝트와 승인 실행

### Profile 작성

Profile 예 (`/tmp/profile.json`, 실제 repo/검증 명령으로 수정):

```json
{
  "repositories": {
    "source": {
      "path": "/absolute/path/to/repository",
      "allowed_paths": ["src", "tests"],
      "required_ci_checks": ["unit"],
      "publish_required": true
    }
  },
  "phases": [{"id": "developer", "capabilities": ["code.read", "code.write"]}],
  "role_context": {"developer": "승인된 scope와 허용 경로에서 구현하고 Harness Control JSON을 반환한다."},
  "runners": [{"id": "local-code", "provider": "codex_cli", "enabled": true,
               "authenticated": true, "capabilities": ["code.read", "code.write"]}],
  "verification": {
    "required_gates": ["unit"],
    "commands": [{"name": "unit", "repository": "source", "command": ["python", "-m", "pytest", "-q"]}]
  }
}
```

- Runner authenticated=true는 실제 CLI 로그인을 대신하지 않는다.
- command의 credential 참조만 profile에 두고 token을 JSON에 적지 않는다.
- ambient MCP는 신규 runner에서 제한한다.
- Claude의 기본 tools는 read이며 code.write phase에서 Edit/Write만 추가한다.

### 설계·계획 등록

설계 Markdown에는 Scope/범위, Acceptance/수용 기준, Constraints/제약을 명시한다. Plan은 배열이다:

```json
[{"id":"V2-TASK-001","title":"구현","system_name":"My Product","depends_on":[]}]
```

```bash
devroster project register PRJ-001 /tmp/profile.json --json --request-id project-001
devroster design refine PRJ-001 DESIGN-001 /tmp/design.md --json
devroster design approve DESIGN-001 1 --json
devroster plan create PRJ-001 PLAN-001 DESIGN-001 1 /tmp/tasks.json --json
devroster plan approve PLAN-001 --json
devroster refactor configure execute --json
devroster task run V2-TASK-001 --json --request-id run-001
devroster task verify V2-TASK-001 --json --request-id verify-001
devroster task checkpoint V2-TASK-001 --json
devroster task publish V2-TASK-001 source --dry-run --json
```

### 실행 조건

- 설계/계획 승인과 immutable snapshot이 있어야 실행한다.
- capacity cooldown 중에는 waiting_for_capacity이며, cooldown 이후 새 request ID로 `devroster task resume`한다.
- 같은 request ID는 기존 결과를 반환한다.
- 동일 ID의 입력 파일 내용이 바뀌면 거부한다.

## 게시와 완료

```bash
devroster refactor configure publish --json
devroster task publish V2-TASK-001 source --json --request-id publish-001
devroster task review V2-TASK-001 --json
devroster task complete V2-TASK-001 PUBLISH-RECORD-ID --json
```

### 게시

- publish는 task worktree와 approved allowed_paths에 한정한다.
- 검증 후 source 변경은 게시를 차단한다.
- 커밋 메시지와 PR 제목·본문은 프로젝트 설정의 작업 언어(`output_language`, 기본 한국어)로 개발 역할 AI가 쓴 `commit_message`를 쓴다.
- PR 본문에는 그 설명 뒤에 마지막 검증 결과와 요구사항 ID가 붙는다.

### 완료 방식

완료 방식은 프로젝트 설정의 `completion_mode`다.

| 값 | 동작 |
|---|---|
| **`local`(기본)** | publish가 task 브랜치에 커밋하고, review가 HEAD 일치와 깨끗한 작업 트리를 확인하며, complete가 기본 브랜치를 빠른 병합(fast-forward)한다. push·PR·CI는 쓰지 않는다 |
| **`github`** | PR과 CI가 필요하다. PR 생성은 완료가 아니다. 모든 publish_required repository의 명시된 CI check가 SUCCESS이고, PR head가 기록 SHA와 같아야 한다 |

### 드리프트 검사와 게시

드리프트 검사를 검증·게시에 연결할지는 프로젝트 설정의 `drift_gate`다. 저장한 뒤 승인하는 작업부터 적용된다.

| 값 | 동작 |
|---|---|
| **`off`(기본)** | 변경 검토 화면에서 직접 실행할 때만 검사한다. 게시와 무관하다 |
| **`advise`** | 검증이 통과하면 검사를 한 번 자동 실행한다(AI 호출 1회). 결과는 검토 화면에 보이고 게시는 막지 않는다 |
| **`block`** | 자동 실행하고, 검증한 코드의 검사가 끝나 심각 지적이 모두 처리(반영·위험 수용·반박)될 때까지 게시를 거부한다 |

- 검사는 실행한 시점의 코드에만 유효하다. 코드를 고쳐 다시 검증하면 검사도 다시 실행된다.
- 검사가 실패하면(AI 도구 로그인·키 문제 등) 검증 결과는 그대로이고, `block`에서는 검토 화면에서 다시 실행해 통과시켜야 게시할 수 있다.
- 요구사항이 연결되지 않은 작업(Studio 인계가 아닌 작업)에는 적용하지 않는다.

### 검토 AI 성적표와 검토 비용

- 사용량 화면(`/usage`)의 '검토 AI 성적표'는 독립 검토와 드리프트 검사에서 각 AI가 낸 지적을 사용자가 어떻게 처리했는지 센다. 반영·위험 수용은 맞음, 반박은 틀림이다. 적중률은 처리한 지적이 5건 이상일 때만 표시한다. 지적을 처리하지 않으면 성적이 쌓이지 않는다.
- 이유를 적어 수용·반박한 지적은 같은 Studio 프로젝트의 다음 독립 검토, 같은 작업의 다음 드리프트 검사에 전달되어 같은 지적이 다시 열리는 것을 줄인다. 이유는 AI 도구에 전송되므로 비밀값을 적지 않는다(등록된 비밀값은 드리프트 검사에서 가려진다).
- 독립 검토의 '검토 깊이'로 모델 계열 수(1~3)를 고른다. AI 호출 수는 최대 관점 수 × 계열 수다. 기본은 3이고, 줄이면 명세 검토 적중률이 확인된 도구부터 쓴다.

### 작업 폴더 정리

작업을 **완료**하면 그 작업의 작업 폴더(워크트리)와 작업 브랜치를 아래 규칙으로 함께 정리한다.

- **남기기**: `devroster task complete … --keep-worktree`, 작업실에서는 "완료 후에도 작업 폴더 남기기".
- **대상 확인**: 취소한 작업이나 남겨 둔 폴더는 `devroster worktree list`로 정리 대상과 이유를 본다.
- **지우기**: `devroster worktree prune --apply`로 지운다(`--task ID`로 한 작업만).
- **지우는 조건**: 완료·취소된 작업 중 작업이 기준 브랜치에 들어갔거나 GitHub에서 병합이 확인된(squash 포함) 것만 지우고, 커밋하지 않은 변경이나 병합되지 않은 커밋이 있으면 남긴다.
- **함께 지우는 것**: 작업 브랜치와 그 작업의 중단 기준선(`.attempts`)도 함께 지운다.
- **로그 보관**: 실시간 로그는 지우지 않고 작업 폴더 밖(`<실행 데이터 폴더>/worktrees/.logs/<작업 ID>/`)으로 옮겨 정리한 때부터 30일 동안 더 보관하며, 그동안 작업실에서 그대로 볼 수 있다.
- **웹에서**: 메뉴 **모든 프로젝트 공통 → 공통 설정**의 **유지관리** 탭 → **작업 폴더 정리**(`/settings#worktrees`, 지금 열린 프로젝트 대상)에서 **정리 대상 확인**으로 같은 목록을 보고, **정리 실행**을 누르면 확인 대화상자를 거쳐 미리보기에 나온 폴더만 지운다(미리보기 뒤에 새로 끝난 작업은 다시 확인해야 지운다).

### 실행이 갑자기 끝났을 때

DevRoster 프로세스가 강제 종료되거나 컴퓨터가 꺼지면 그 실행이 잡고 있던 작업·저장소 잠금(리스)은 풀리지 않고 최대 5분(리스 유효 시간 300초) 남는다. DevRoster는 잠금을 잡은 프로세스가 살아 있는지 보지 않고, 유효 시간이 지나야만 다른 실행에 넘긴다.

- **5분 안**: 같은 작업을 다시 실행하면 이미 실행 중이라며 거부된다(`LEASE_CONFLICT`). 같은 원본 저장소를 쓰는 다른 작업도 이 동안 거부된다. 5분이 지난 뒤 다시 실행한다.
- **멈춘 실행 안내**: 작업 잠금이 끝난 뒤에도 실행 중으로 남은 작업은 작업실·`devroster task explain`에 "실행이 중간에 멈췄습니다"(`EXECUTION_STOPPED`)와 이어서 실행하라는 다음 행동이 나온다(잠금이 살아 있는 동안은 실행 중으로 보인다). `devroster doctor`의 `recovery` 검사도 이런 작업이 있으면 경고한다. 멈춘 프로세스가 남긴 명령 기록만으로는 경고하지 않는다.
- **5분 뒤 이어서 실행**: `devroster task resume`(또는 같은 request ID로 다시 실행)하면 끝나지 않은 단계의 시도를 중단으로 정리하고 그 단계를 다시 실행한다. 이미 통과한 단계는 AI를 다시 부르지 않는다. 중단된 단계가 남긴 변경은 아래 [중단된 단계 처리](#중단된-단계-처리)대로 판정한다. 이어서 실행하면 안내가 사라진다.
- **검증 도중**: 검증 결과가 기록되기 전에 끝났다면 기록이 남지 않으므로, 다시 검증하면 게이트를 처음부터 다시 실행한다. 검증 명령과 그 자식 프로세스는 DevRoster와 함께 끝난다.
- **검증 결과를 기록한 직후**: 결과와 작업 상태(게시 준비 또는 차단)는 남았지만 명령이 끝나지 않은 경우, 다시 검증(`devroster task verify`)하면 게이트를 다시 돌리지 않고 저장된 결과를 돌려준다(`reused: true`). 그 검증 뒤에 작업 상태가 바뀌었거나 검증 명령·검증한 코드가 달라졌으면 저장된 결과를 쓰지 않고 예전처럼 거부한다. 드리프트 검사를 켠 작업은 이어서 검사 단계를 진행하므로, 검사가 실패·중단·없음 상태이면 AI 검사를 한 번 새로 시작할 수 있다.
- **게시·완료 도중**: 같은 게시·완료 명령을 다시 실행한다. 커밋 뒤에 끝났으면 커밋을 다시 만들지 않고 기록만 남기며, push 뒤·PR을 만들기 전에 끝났으면 PR을 그때 만들고, PR을 만든 뒤에 끝났으면 그 PR을 찾아 쓴다(어느 쪽이든 PR은 하나). 완료는 이미 끝낸 병합·승인 단계를 건너뛴다.
- **Git 잠금 파일(`index.lock`)**: git이 DevRoster와 함께 끝나면 잠금 파일이 남아 다음 git 명령이 실패할 수 있다. 이때 게시·완료는 `POLICY_VIOLATION`으로 멈추고 그 파일의 위치를 알려 준다(게시는 작업 폴더의 Git 폴더, 로컬 완료는 기본 브랜치 checkout의 Git 폴더). DevRoster는 이 파일을 지우지 않는다. 그 저장소에서 다른 git 명령이 실행 중이 아닌지 확인한 뒤 직접 지우고 다시 게시·완료한다.
- **드리프트 검사 도중**: 마지막으로 시작한 검사만 센다. 그 검사가 자기 잠금(2분)을 잡은 동안, 또는 잠금을 잡기 전 30초 동안만 진행 중으로 보이고, 그 뒤에는 "드리프트 검사가 중단되었습니다. 다시 검사해주세요."로 바뀐다. 변경 검토 화면에서 다시 검사한다. 진행 중인 검사가 있으면 새로 시작하지 않는다. 새 검사로 바뀐 옛 검사는 깨어나도 AI를 부르지 않고 결과를 쓰지 않는다(이미 쓴 사용량은 기록된다).
- **Studio 생성 도중**: 생성 작업의 잠금(45초)이 끝나면 다음 화면 조회 때 그 작업이 "생성 세션이 중단되었습니다. 다시 생성해주세요."로 실패 처리된다. 다시 생성한다.
- **백업·업그레이드**: 멈춘 프로세스가 남긴 명령 기록은 잠금이 끝나면 백업·업그레이드를 막지 않는다. 다만 잠금이 남은 동안과 작업이 실행 중·검증 중 상태로 남아 있는 동안은 거부되므로, 5분 뒤 그 작업을 이어서 실행해 그 상태를 벗어난 뒤 백업·업그레이드한다. 웹에서 막 요청한 명령(1분 안)은 곧 시작될 작업으로 보고 기다린다.
- 잠금을 빼앗긴 뒤 깨어난 옛 프로세스는 시도·검증·게시 기록을 쓰지 못한다(이어서 실행한 쪽의 기록이 남음).

### 중단된 단계 처리

- AI 단계가 도중에 강제 종료되면 다음 실행 전에 그 단계가 남긴 변경을 역할 권한과 대조한다.
- 권한 안이면 이어서 실행하고, 권한 밖이면 작업 폴더의 `.attempts`에 복사한 뒤 `INTERRUPTED_CHANGES`로 멈춘다.
- 이어서 실행하면 그 파일들만 단계 시작 시점으로 되돌리고 다시 실행한다.
- 여러 단계를 한 번의 AI 호출로 묶은 역할 세션이 도중에 중단돼 세션 시작 상태만 저장된 경우도 같은 방식으로 검사한다. 그 단계가 남긴 Git이 무시하는 파일은 아래 [확인 전에 끝난 시도 정리](#확인-전에-끝난-시도-정리)와 같이 판정한다.

### AI 실행이 띄운 프로세스

- AI 실행이 끝나면(정상 종료·실패·시간 초과·중단 모두) 그 실행이 띄운 프로세스 가운데 DevRoster가 소유를 확인할 수 있는 것은 함께 끝난다: AI 도구와 같은 프로세스 그룹(Windows는 Job)에 있는 프로세스, 그리고 그룹을 떠났어도 AI 도구의 출력 파이프를 쥐고 있는 프로세스. 역할이 백그라운드로 띄운 서버는 대부분 여기에 들어 다음 단계까지 살아남지 않으므로, 서버가 필요하면 검증 명령 안에서 띄운다. 역할이 돌린 확인 명령과 최종 검증 명령도 DevRoster가 강제 종료되면 함께 끝난다.
- 예외(POSIX): 새 세션으로 빠져나가면서 출력 파이프까지 닫은 데몬은 DevRoster가 자기 것인지 확인할 수 없어 정리하지 않는다(남의 프로세스를 잘못 끝내지 않기 위해서). 이런 프로세스는 Linux cgroup 묶음 정리(T-55)·AI 도구 OS 샌드박스 실행(T-73)에서 다룬다. 단계가 끝난 뒤 남은 프로세스가 보이면 직접 종료한다.
- AI 도구의 출력을 끝까지 읽지 못하면(도구가 끝난 뒤에도 다른 프로세스가 출력을 계속 쓰는 경우 등) 그 실행 결과를 쓰지 않고 멈춘다. 같은 단계를 다시 실행한다.
- AI 도구의 출력이 64MB를 넘으면 실행을 멈춘다. 같은 단계를 다시 실행하거나 작업 범위를 줄인다. 실시간 로그에서 너무 긴 한 줄은 원문 대신 "표시하지 않습니다" 안내로 바뀐다.
- 실행 중인 AI 도구를 관리 폴더의 실행 기록에 쓰지 못하거나, 남은 프로세스를 모두 정리했는지 확인하지 못하면 그 실행을 멈추고 결과를 쓰지 않는다. 관리 폴더의 쓰기 권한·디스크 공간을 확인한 뒤 같은 단계를 다시 실행한다.
- AI 도구(CLI) 실행 파일은 PATH의 절대 경로 항목에서만 찾는다. 상대 경로 항목과 현재 폴더는 쓰지 않는다. 찾지 못하면 설정에 실행 파일의 절대 경로를 적거나 설치 폴더를 절대 경로로 PATH에 넣는다.

### 범위 밖 변경으로 차단된 단계 처리

- AI 단계가 역할이 바꿀 수 없는 파일(수정 허용 경로 밖, 다른 모듈, 읽기 전용 역할의 변경)을 바꾸면 `POLICY_VIOLATION`으로 멈추고, 차단 원인에 그 파일과 수정 허용 경로가 나온다.
- 멈춘 동안 그 변경은 작업 폴더에 그대로 남아 있어 내용을 확인할 수 있다.
- 이어서 실행하면 그 파일들만 작업 폴더의 `.attempts/<시작 상태 이름>-refused`(보통 시도 ID, 역할 세션은 `-session`, 형식 복구 호출은 `-repair`가 붙음)에 복사하고, 그 단계가 시작한 시점으로 되돌린 뒤 단계를 다시 실행한다. 역할이 바꿀 수 있는 파일의 변경은 그대로 둔다.
- 그 파일이 필요하면 프로젝트 설정의 수정 허용 경로에 추가하고 계획을 새로 승인한다. 이미 승인된 작업의 범위는 바뀌지 않는다.
- 비밀 파일·폴더([AI 도구 가이드](multi-ai-user-guide.md#비밀-파일-차단)의 목록: `.env*`, 개인 키, `credentials`·`secrets` 폴더 등)는 수정 허용 경로 안이라도 어느 AI 도구의 코드 역할도 바꿀 수 없다. 바꾸면 같은 방식으로 멈추고 이어서 실행하면 되돌린다. `src/secrets/`처럼 그런 이름의 코드 폴더는 직접 고친다.
- 되돌릴 기준이 없거나 되돌리기에 실패하면 다시 멈추고, 직접 되돌린 뒤 이어서 실행하라고 안내한다.

### 확인 전에 끝난 시도 정리

AI 호출 안에서 범위 밖 변경으로 거부되거나, 시간 초과·오류로 끝나거나, 형식 복구 호출(AI 응답 형식이 틀려 같은 대화에 한 번 더 요청하는 호출)이 파일을 바꿔 멈춘 시도는 단계 끝의 변경 확인까지 가지 못한다(T-31 2단계). 이런 시도가 남긴 변경이 다음 단계의 시작 상태에 섞이지 않도록, 다음 실행은 AI를 부르기 전에 그 변경부터 판정한다.

- **구간별 판정**: 시도마다 저장한 시작 상태(기준선)를 저장한 순서대로 이어, 마지막으로 확인된 뒤의 것들을 구간별로 본다. 각 구간은 그 구간을 시작한 단계의 권한으로 판정한다. 형식 복구 호출의 구간은 읽기 전용이다(첫 호출이 한 정상 작업은 남고, 복구 호출이 바꾼 파일만 되돌린다). 구간 사이에서 바꿨다가 원래대로 돌린 변경도 구간별로 잡힌다.
- **추적 파일**: 역할이 바꿀 수 없는 파일의 변경은 `.attempts/<시작 상태 이름>-refused`에 복사하고 그 구간이 시작한 시점으로 되돌린다(최신 구간부터). 역할이 바꿀 수 있는 파일의 변경은 그대로 둔다.
- **Git이 무시하는 파일**: 아래 [Git이 무시하는 파일](#git이-무시하는-파일)과 같은 기준을 첫 시작 상태부터 지금까지 한 번 적용한다. 빌드 산출물은 지우고 계속하고, 공유 의존성·Git 설정·훅 변경은 AI 호출 전에 멈춘 뒤 해결할 때까지 보류한다. 이미 해결한 보류는 다시 보류하지 않는다.
- **중단된 시도**: 강제 종료로 중단된 시도의 추적 파일은 위 [중단된 단계 처리](#중단된-단계-처리)대로 `INTERRUPTED_CHANGES`로 멈춘다. 이 정리는 그 시도의 Git이 무시하는 파일만 판정한다.

### Git이 무시하는 파일

AI 단계 전후로 `.gitignore`가 숨기는 파일도 비교한다(T-31). 작업 폴더의 무시 항목, 작업 폴더가 원본 저장소에서 연결한 `node_modules`, 원본 저장소의 Git 폴더(훅·설정)가 대상이다.

- **지우고 계속**: 단계가 새로 만들거나 바꾼 작업 폴더의 무시 항목(`dist/`·`build/`·`__pycache__/`·`.pytest_cache/`·`coverage/`·로그·`uv run`이 만든 `.venv/` 등)은 단계가 끝나면 항목째 지운다. 납품에 들어가지 않고, 다음 검증이 다시 만든다. 그래서 등록한 검증 명령은 필요한 빌드·설치를 스스로 해야 한다(앞 단계가 만든 산출물에 기대지 않는다). 작업 폴더의 `node_modules` 연결이 지워지거나 다른 곳을 가리키면 다시 연결한다.
- **공유 의존성 변경은 거부**: 연결된 `node_modules`의 패키지(`@범위/이름`, `.pnpm/<이름>`, `.bin`, 맨 위 파일 포함)가 바뀌면 `POLICY_VIOLATION`으로 멈춘다. 원본 저장소와 같은 폴더를 쓰는 다른 작업에도 영향을 주고, 무엇이 원래 내용인지 DevRoster가 알 수 없어 자동으로 고치지 않는다. 원본 저장소에서 `node_modules`를 지우고 의존성을 다시 설치(예: `npm ci`)해야 풀린다. 파일 시각만 바꾸거나 폴더를 다시 만들지 않는 설치로는 이어서 실행해도 AI 호출 전에 다시 멈춘다. 다시 만든 폴더는 장치·inode로 알아보고, Linux에서는 지운 폴더의 inode 번호를 새 폴더가 받을 수 있어 생성 시각(statx)을 함께 본다(생성 시각을 주지 않는 파일 시스템에서는 장치·inode만).
- **캐시 폴더**: 연결된 `node_modules`의 `.cache/<도구>`·`.vite/<하위>`·`.vitest`는 macOS·Linux에서는 바뀐 하위 폴더만 지우고 계속한다(테스트·빌드 도구가 정상적으로 쓰는 곳이라 다시 만들어진다). Windows에서는 공유 의존성과 같이 거부한다.
- **Git 설정·훅 변경은 거부**: 원본 저장소 Git 폴더의 `hooks/`, `info/`(`exclude` 제외), `config`, 작업 폴더 관리 파일(`config.worktree` 등)과 설정이 포함(`include.path`·`includeIf`)하는 파일이 바뀌면, 어떤 git 명령도 실행하기 전에 멈춘다(훅·`core.fsmonitor`는 git 명령이 실행하므로). DevRoster가 게시할 때 쓰는 `branch.<이름>.remote`·`branch.<이름>.merge` 두 설정만 비교에서 뺀다. 차단 원인에 바뀐 훅 파일·설정 키 이름이 나오므로 원본 저장소의 Git 폴더에서 그 항목을 단계 시작 전 상태로 되돌린다(새로 생긴 것은 지운다). 다른 내용으로 고치기만 해서는 풀리지 않는다. 작업 폴더의 `.git` 파일이 바뀐 경우는 DevRoster가 원래 내용으로 되돌린 뒤 한 번 멈춘다.
- **민감·실행 파일 이름은 지우고 한 번 멈춤**: 작업 폴더의 무시 항목 중 비밀 파일 이름(`.env*` 등, [AI 도구 가이드](multi-ai-user-guide.md#비밀-파일-차단)의 목록), Python 시작 파일(`sitecustomize.py`·`usercustomize.py`, 실행 환경 폴더 `.venv`·`venv`·`.tox`·`.nox`·`site-packages` 밖의 `*.pth`), 훅 폴더 `.husky/_/`, 중첩 `.git`이 생기거나 바뀌면 지우고 멈춘다. 코드 역할이 만들 이유가 거의 없어 프롬프트에 넣은 문서·이슈의 의도하지 않은 지시를 의심하라는 안내다. 이미 지웠으므로 확인한 뒤 이어서 실행하면 그대로 진행한다.
- **상한 20만 개**: 저장소마다 작업 폴더·연결된 의존성·Git 폴더에서 센 항목이 200,000개를 넘으면 "Git이 무시하는 파일이 200,000개를 넘어 AI 역할이 바꾼 것을 확인할 수 없으므로 실행하지 않았습니다"로 큰 폴더 상위 3개와 함께 멈춘다. 단계 시작 전에 넘으면 AI를 부르기 전에 멈춘다. 작업 폴더의 큰 빌드 폴더는 지워도 검증이 다시 만들고, 원본 저장소의 `node_modules`가 크면 쓰지 않는 패키지를 정리한다. 무시 파일을 권한 문제 등으로 읽지 못해도 같은 이유로 실행하지 않는다.
- **지우지 못한 경우**: 단계가 남긴 무시 항목을 지우지 못하면 그 경로와 함께 멈춘다. 작업 폴더에서 직접 지운 뒤 이어서 실행한다.
- **시작 상태 저장 실패**: 단계가 시작한 상태(기준선)를 저장하지 못하면 AI 역할을 실행하지 않고 멈춘다. 작업 폴더 옆 `.attempts` 폴더의 쓰기 권한과 디스크 공간을 확인한 뒤 이어서 실행한다.
- **보장 범위**: 단계가 끝난 뒤 실행되는 검증·다음 역할·게시가 역할이 바꾼 무시 파일을 읽지 않는 것까지 보장한다. 역할 도중 Claude 확인 명령 도구가 실행하는 코드의 격리는 T-60(AI 도구 실행 격리) 범위다. 다만 확인 명령이 공유 의존성을 바꾼 결과는 단계 뒤 비교에서 잡힌다. 오류·시간 초과·중단으로 단계 끝 확인까지 가지 못한 시도가 남긴 무시 파일 변경은 다음 실행이 AI 호출 전에 같은 기준으로 판정한다([확인 전에 끝난 시도 정리](#확인-전에-끝난-시도-정리)).

### 완료 처리 규칙

- 사용자가 실제 PR을 merge하고 complete를 실행해야 completed가 된다.
- completed 직후 프로젝트에 Graphify 그래프(`graphify-out/graph.json`)가 있으면 `graphify update`로 코드 그래프를 갱신하고 결과를 `code_graph`로 남긴다(실패해도 완료는 유지).
- SKIPPED/누락/FAILURE는 required check의 성공으로 인정하지 않는다.

## Feedback과 지식

```bash
devroster feedback add V2-TASK-001 /tmp/feedback.md --json
devroster feedback plan FEEDBACK-ID FB-PLAN DESIGN-001 1 --json
devroster knowledge candidate PRJ-001 docs/verified.md COMMIT-SHA --json
devroster knowledge confirm CANDIDATE-ID VERIFICATION-RUN-ID --json
devroster knowledge search PRJ-001 fact --json
```

- Feedback에는 별도 task/plan 승인이 필요하며 원 task를 ready/running으로 되돌리지 않는다.
- confirmed knowledge만 project 범위에서 조회하고 committed bytes/digest와 passing verification 근거를 확인한다.

## 외부 도구 연결

```bash
devroster tool register /tmp/tool-connection.json --json
devroster tool grant CONNECTION-ID design.write FILE-KEY V2-TASK-001 designer --json
```

- ToolConnection은 enabled/authenticated/healthy/capabilities/allowlist/credential_ref를 등록한다.
- privileged design.write/security.active_scan/github.write grant는 approved task/phase/scope에 묶이며 5분·일회 소비다.
- 실제 연동은 `adapters/external_tools.py`의 bounded operation 계약을 사용한다.
- 기본 read-only이고 live scanner/브라우저 도구 설치는 자동으로 하지 않는다.

## 알림

```bash
devroster notification drain PRJ-001 --json
```

- Notification은 profile의 notification.connection_id/channel_id 및 notification.send 등록 scope가 있어야 한다.
- `devroster notification drain ... --apply`는 **실제 전송**이다. 기본은 preview, 실행은 별도 worker에서 수행한다.
- outbox는 at-least-once이며 3회 실패 후 dead다.
- Discord nonce는 최근 몇 분의 중복 억제만 지원한다: [Discord message API](https://docs.discord.com/developers/resources/message#create-message).

## 롤백·백업·복원·보존·릴리스 gate

```bash
devroster refactor export /safe/backup/state.db --json
devroster refactor rollback --json
devroster refactor restore /safe/backup/state.db /safe/restored/state.db --json
devroster refactor retention --json
devroster refactor observe-release RELEASE-TAG --json
devroster refactor configure legacy-readonly --json
```

- **export**: DB+SHA manifest를 저장한다. **output artifact 파일과 runtime 설정은 별도로 백업**한다.
- **rollback**: flags off, active lease token 무효화, running attempt interrupted와 active task blocked를 기록하며 DB를 보존한다. 신규 provider supervisor가 lease loss를 감지한다.
- **restore**: existing destination을 덮어쓰지 않고 manifest hash/integrity를 확인한다. 원 경로 복귀는 worker 중단·검증 후 수행한다.
- **retention**: 기본 90일, 최소 30일. completed/cancelled task의 오래된 immutable artifact만 대상이며 active lease·범위·digest를 확인한다. `--apply` 전에 목록을 검토한다. canonical output 문서와 event history는 보존한다.
- **릴리스 gate**: `observe-release`와 `configure legacy-readonly`는 레거시 제거 전 전환 gate용으로 남은 명령이다. 레거시 쓰기 경로가 없어진 지금은 필요하지 않다(ADR 0003 후속 결정).
