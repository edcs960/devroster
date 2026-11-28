# DevRoster 통합 아키텍처

> 현재 구현을 관리하는 정본. 사용자 가이드는 사용 절차를, ADR은 결정 이유를, 이 문서는 모듈 책임·실행 흐름·데이터·변경 영향을 설명한다.

| 항목 | 기준 |
|---|---|
| 기준 | 버전 0.5.1의 `main`. 절마다 현재 소스·SQL·테스트 계약과 대조해 쓴다 |
| 대상 | `agent_dev/`, `config/`, `tests/`, 패키지 진입점 및 관련 운영 문서 |
| 확인 방법 | Python 소스·SQL·테스트 계약 대조 |
| 문서 책임 | 아키텍처 경계 변경 시 Architect, 저장 구조 변경 시 DBA, 최종 문서 반영 시 Tech Writer |
| 우선순위 | 현재 코드·스키마 → 이 문서의 현재 구현 설명. 과거 설계안·계획은 구현 완료의 증거로 사용하지 않음 |

도식은 Mermaid 지원 여부와 관계없이 볼 수 있도록 PNG로 표시한다. 확대용 SVG와 수정용 Mermaid 원본도 함께 제공한다.

## 목차

1. [시스템 경계와 전체 구조](#system)
2. [계층과 모듈 책임](#modules)
3. [진입점과 실행 엔진 선택](#entrypoints)
4. [승인 기반 작업의 전체 흐름](#execution)
5. [상태·승인·완료 조건](#lifecycle)
6. [Workflow·세션·재진입](#workflow)
7. [입력 스냅샷·컨텍스트·위키·스킬](#context)
8. [AI 실행기·모델·사용량](#runners)
9. [데이터 모델과 트랜잭션](#data)
10. [저장 위치와 설정 소유권](#storage)
11. [동시성·격리·오류 처리](#safety)
12. [Studio와 개발 인계](#studio)
13. [개발 검토·추적성·요구사항 변경](#review)
14. [외부 도구·디자인 참고·소스 그래프](#integrations)
15. [레거시 제거와 남은 이전 도구](#legacy)
16. [변경 영향과 검증 지도](#maintenance)
17. [현재 운영 관측과 계획의 구분](#observations)
18. [문서 갱신 규칙과 관련 문서](#documents)

<a id="system"></a>
## 1. 시스템 경계와 전체 구조

DevRoster는 **로컬 Python 애플리케이션 안에서 개발 작업을 승인·실행·검증하는 도구**다. UI, CLI, AI CLI/API, Git 작업 폴더, SQLite를 연결한다. 개발 대상 프론트엔드·백엔드 저장소는 등록된 대상일 뿐 DevRoster 서버의 내부 계층이 아니다.

![시스템 경계와 전체 구조](assets/architecture/01-system-overview.png)

[SVG로 확대 보기](assets/architecture/01-system-overview.svg)

<details>
<summary>Mermaid 원본</summary>

```mermaid
flowchart TB
    User[사용자] --> CLI[devroster CLI]
    User --> Browser[브라우저]
    Browser --> Web[로컬 HTTP 서버와 FeatureRoutes]
    CLI --> Dispatch[명령 라우터와 조립 코드]
    Web --> Console[AgentConsole 및 기능별 Web 핸들러]
    Console --> Dispatch
    Dispatch --> Canonical[승인 기반 WorkflowRuntime]
    Canonical --> Coordinator[WorkflowCoordinator / DagExecution]
    Coordinator --> Ports[Runner / Artifact / Store / Catalog 포트]
    Ports --> Adapters[CLI·API·검증·도구 어댑터]
    Canonical --> DB[(canonical SQLite)]
    Canonical --> Files[output / worktrees / 참조 캐시]
    Adapters --> AI[AI CLI 또는 AI API]
    Adapters --> Git[Git / GitHub / 개발 대상 저장소]
    Adapters --> Tools[MCP / 등록 외부 도구]
    Web --> Studio[Studio 서비스와 별도 SQLite]
    Studio --> Handoff[개발 인계 어댑터]
    Handoff --> DB
```

</details>

- 배포 단위: `agent_dev` Python 패키지. Python 3.11+, 필수 외부 런타임 의존성은 `pyproject.toml` 기준 없음. AI CLI·Git·선택 기능의 실행 도구는 별도로 준비한다.
- 데스크톱 진입점은 loopback HTTP 서버를 시작하고 브라우저를 연다. 실행 경로는 승인 기반 Workflow 하나다. 레거시 파이프라인·마스코트·Discord 명령 리스너는 제거했다(ADR 0003).
- 핵심 상태는 SQLite, 큰 본문·로그·보고서·Git 변경은 파일에 둔다. 둘 사이에는 일반적인 단일 ACID 트랜잭션이 없다.
- Workflow는 로컬 실행을 전제로 한다. 한 작업 안의 DAG 스케줄러는 실행 가능 노드를 순서대로 처리한다. 서로 다른 저장소(모듈)의 작업은 각자 자기 저장소만 잠그므로 동시에 실행할 수 있다(§11). 분산 실행은 보장하지 않는다.
- 결정 근거: [로컬 Workflow 엔진 ADR](adr/0001-local-workflow-engine.md), [역할 세션 ADR](adr/0002-four-session-pipeline.md).

<a id="modules"></a>
## 2. 계층과 모듈 책임

승인 기반 경로는 `application → domain/ports` 의존 방향을 갖는다. 실제 I/O 구현과 조립은 `adapters/`에 있다. 레거시 `pipeline/`·`quality/`·레거시 CLI는 제거했고, v2가 쓰는 공용 기반만 남겼다(§15).

**층 지도와 검사.** 모든 패키지는 다섯 층 중 하나에 속하고, 각 층은 자기와 안쪽 층만 import한다.

| 층 | 패키지 | import 가능 |
|---|---|---|
| domain | `domain` | domain |
| application | `application`, `ports` | application, domain |
| adapters | `adapters`, `core`, `runners`, `scm`, `storage`, `migration`, `config`, `defaults`, `templates` | adapters, application, domain |
| ui | `ui` | ui, adapters, application, domain |
| bootstrap | `app.py`, `entrypoints.py`, `fa.py`, `__main__.py` | 모든 층 |

[test_architecture.py](../tests/test_architecture.py)가 함수 안 import·상대 import·`__import__`까지 모아 이 방향과 모듈 간 `_` 이름 import를 검사한다. 검사를 넣을 때 있던 바깥 층 import 6건은 모두 고쳤다: CLI가 여는 웹 화면은 진입점(`entrypoints.web_servers`)이 `command_line.register_web_servers`로 넘기고, 작업 상태 문구는 `domain/status.py`의 `STATE_TEXT`, Slack 리스너는 웹 계층 대신 Studio 서비스(`messenger.StudioService`)를, 시작 화면 결정은 `ui/studio_server.start_path`를 쓴다. 남은 `_` 이름 import 4건은 `KNOWN_PRIVATE_IMPORTS`에 있고, 고치면 목록에서 지워야 테스트가 통과한다.

같은 테스트가 **순환 import**도 검사한다. 함수 안 import까지 따라가 서로를 다시 import하는 모듈 묶음을 찾는다. 남아 있는 묶음은 없다(`KNOWN_CYCLES`는 비어 있고, 새 순환이 생기면 실패한다). 순환을 끊는 방법은 세 가지를 썼다. ① 양쪽이 함께 쓰는 부분을 둘보다 아래 모듈로 옮긴다(예: `WindowsJob`을 [windows_job.py](../agent_dev/adapters/windows_job.py)로, 회수 전 프로세스 그룹 고정·`terminate_tree`·부모 종료 판정을 표준 라이브러리만 쓰는 [process_group.py](../agent_dev/adapters/process_group.py)로 옮겨 `bounded_process`·`stdio_transport`·`process_guard`·`runners`가 함께 씀, 요구사항 변경 guard를 [change_guard.py](../agent_dev/adapters/change_guard.py)로). ② 아래 모듈이 위 모듈을 불러야 하면 위에서 함수를 넘겨받는다(예: `WorkspaceSessions`의 서버 factory, `DesignReferences.apply_profile`의 `definitions`). ③ entry point가 등록한다(웹 화면과 슬랙 리스너 명령, [cli_registry.py](../agent_dev/adapters/cli_registry.py)). 여러 모듈을 조립하는 함수는 그 모듈들보다 위에 둔다(예: [workflow_services.py](../agent_dev/adapters/workflow_services.py), [trust_approvals.py](../agent_dev/adapters/trust_approvals.py)).

| 영역 | 책임 | 주요 소스 |
|---|---|---|
| 진입점 | 앱 실행·명령 분기·짧은 별칭, 앱 홈 격리 | [fa.py](../agent_dev/fa.py), [entrypoints.py](../agent_dev/entrypoints.py), [app.py](../agent_dev/app.py) |
| application | 실행 조정, DAG 진행, 설계 평가, Studio 업무 규칙 | [workflow.py](../agent_dev/application/workflow.py), [workflow_dag.py](../agent_dev/application/workflow_dag.py), [design.py](../agent_dev/application/design.py), [studio.py](../agent_dev/application/studio.py) |
| domain | 상태 전이·계약, 역할 권한, 그래프 검증, 세션 파싱, 모델/컨텍스트/사용량 정책 | [domain/](../agent_dev/domain/) |
| ports | 실행기·상태·산출물·카탈로그의 인터페이스 | [ports/](../agent_dev/ports/) |
| 조립 및 실행 | 프로필·권한·worktree·실행기·스토어 조합 | [workflow_runtime.py](../agent_dev/adapters/workflow_runtime.py), [command_line.py](../agent_dev/adapters/command_line.py) |
| canonical 저장 | 트랜잭션·상태·승인·attempt·lease·이벤트 | [state/sqlite/](../agent_dev/adapters/state/sqlite/) |
| 실행 경계 | AI CLI/API, 역할별 파일 통제, 도구 호출, 검증, 게시 | [cli_runner.py](../agent_dev/adapters/cli_runner.py), [api_runner.py](../agent_dev/adapters/api_runner.py), [role_execution.py](../agent_dev/adapters/role_execution.py), [ignored_watch.py](../agent_dev/adapters/ignored_watch.py), [attempt_recovery.py](../agent_dev/adapters/attempt_recovery.py), [verification.py](../agent_dev/adapters/verification.py), [publishing.py](../agent_dev/adapters/publishing.py) |
| 제품 기능 | 프로젝트 설정, Studio 인계, 개발 검토, 추적성, 변경 관리, 위키, 소스 탐색, 연결 관리 | [adapters/](../agent_dev/adapters/) — 각 기능은 아래 절에서 연결 |
| UI | HTTP 라우팅·검증·정적 HTML/CSS/JS, 공통 진행바(`ui-progress.js`) | [ui/](../agent_dev/ui/) |
| 공용 실행 기반 | 제공자 CLI 프로세스·출력·사용량 파싱, 프로세스 기록, Git 게시 유틸 | [runners/](../agent_dev/runners/), [process_registry.py](../agent_dev/storage/process_registry.py), [git_publish.py](../agent_dev/scm/git_publish.py) |
| 공통·기본값 | 경로/출력/환경, 설정 항목, 번들 역할·프리셋·템플릿, 레거시 자료 가져오기 | [core/](../agent_dev/core/), [config/](../agent_dev/config/), [defaults/](../agent_dev/defaults/), [templates/](../agent_dev/templates/), [migration/](../agent_dev/migration/) |

핵심 교환 계약은 [contracts.py](../agent_dev/domain/contracts.py)의 `Command`, `TaskRecord`, `PhaseRequest`, `PhaseResult`, `GateResult`, `ToolConnection`이다. `PhaseRequest`는 snapshot digest·generation·capabilities와 세션 `node_ids`/`resume_session`을 전달한다. `GateResult`의 필수 결과가 하나 이상 있고 모두 통과해야 `aggregate_gates()`가 참이다.

<a id="entrypoints"></a>
## 3. 진입점과 실행 엔진 선택

| 진입점 | 라우팅 / 책임 |
|---|---|
| `devroster`, `fa` | `fa.main()` → 격리 환경 적용 → `app` 또는 `entrypoints.main()` |
| `agent-dev`, `python -m agent_dev` | `entrypoints.main()` → canonical `command_line`. `run`·`verify`·`resume`·`complete`는 `task` 명령, `status`는 `task list`의 짧은 형태. 그 밖의 옛 명령은 `Unknown command`로 종료(exit 2) |
| `devroster app`, `devroster-app` | `app.main()` → 명시/기억된 root 선택 → loopback 서버 → 미설정 `/setup`, 설정됨 `/agent`. 기본 8767, 충돌 시 빈 포트 |
| `studio`, `setup --web`, `dashboard` | 각 서버가 공통 기능 라우트를 탑재. 화면 진입점이 달라도 해당 업무 서비스를 사용 |
| 웹 작업실 `/agent` | `AgentConsole.prepare/preview/start` → 허용된 작업을 canonical 명령 파서·서비스로 전달. 쓰기는 POST 실행 작업으로 처리 |

**실행 형식 분기**: `WorkflowCoordinator.execute()`가 snapshot의 `workflow_graph`와 `workflow_legacy`를 확인해 DAG 또는 순차 실행을 선택한다. `workflow_legacy`는 그래프 없이 phase 목록만 있던 프로필을 canonical 스토어에서 순서대로 실행하는 호환 형식이며, 제거한 레거시 파이프라인과는 다르다.

| `orchestrator_v2` 플래그 | 의미 |
|---|---|
| `read` | canonical 조회 허용 |
| `dual_write` | 레거시 쓰기 경로 제거로 효과 없음. 옛 설정 파일과의 호환을 위해 값만 기록 |
| `execute` | 승인 기반 실행 허용. 실제 작업의 승인·상태·권한 검사는 별도 |
| `publish` | 실제 canonical 게시 허용. dry-run과 실제 게시를 구분 |
| `legacy_readonly` | 레거시 쓰기 경로 제거로 효과 없음(값만 유지) |

웹은 `FeatureRoutes`가 Agent·Workflow·Integration·Reference·Navigation·Journey·Deliverables·Changes·Review·Usage·Source·Wiki·Messenger 라우트를 묶는다. `StudioWeb`은 Studio/Setup·정적 자산과 함께 서버에 탑재된다. 주요 화면은 `/home`, `/agent`(작업실, 이전 `/dashboard`는 302로 이동), `/usage`(사용량·진행 현황), `/review`, `/traceability`, `/deliverables`(납품 문서), `/changes`, `/workflows`, `/source`, `/integrations`, `/references`, `/wiki`, `/messengers`, `/setup`, `/settings`, `/studio`다. 공통 메뉴([navigation.js](../agent_dev/ui/assets/navigation.js))는 영향 범위로 5묶음 16항목을 둔다(D-28): 홈, 기획(`/studio`), 개발(`/agent`·`/review`·`/traceability`·`/deliverables`·`/wiki`·`/source`·`/usage`), 이 프로젝트 설정(`/setup`·`/workflows`·`/integrations`·`/references`), 모든 프로젝트 공통(`/ai`·`/settings`·`/messengers`). 자기 항목이 없는 화면은 `aliases`로 주인 항목을 표시한다(`/dashboard` → 작업실, `/changes` → 요구사항). `/traceability`와 `/changes`는 공통 스타일 `nav.local-tabs`([ui-components.css](../agent_dev/ui/assets/ui-components.css))의 "근거 / 변경" 탭으로 오가고, 각 화면의 breadcrumb는 묶음 이름을 쓴다(홈·Studio는 동적 문맥). `/changes?change_id=`(선택 `project_id`)는 그 변경 요청의 프로젝트에서 상세를 열고, `/traceability?requirement_id=`·`?task_id=`는 요구사항 하나·작업 하나의 근거로 연다(없으면 안내만, [요구사항 변경 결정·진입](#change-decision)). 작업실([agent.js](../agent_dev/ui/assets/agent.js))은 `?task=`·`?task_id=`·예전 `#task=` 링크로 그 작업을 고른다(`task` 우선). 목록에 없으면 `#task-link-notice` 안내만 띄우고 다른 작업을 고르지 않으며, 링크로 받은 `operation`과 직접 고른 기능은 폴링으로 상태가 바뀌어도 유지한다. `panel=steps`가 함께 오면 실행 상태·단계 승인 칸(`#step-section`)으로 스크롤·포커스한다([실행 상태·단계 승인](#step-approval)). `/workflows`는 정의·실행 탭으로 나뉜다(`?tab=define|run` 우선, 없고 `?task=`가 있으면 실행 탭). 링크는 [task_guidance.py](../agent_dev/adapters/task_guidance.py)의 `link()`가 `urlencode`로 만들고 `journey_server._link`는 그것을 부른다. 홈의 다음 할 일·작업 표, 작업실 목록·상태 묶음·주 버튼, 독립 대시보드 요약은 같은 상태 문구·묶음·다음 행동을 쓴다([상태 문구와 다음 행동](#task-guidance)). `/messengers`는 슬랙 채널을 주기 조회하는 리스너([messenger.py](../agent_dev/adapters/messenger.py))의 설정 화면이며, 리스너는 허용한 작성자의 명령만 기존 CLI·작업실·Studio 경로로 넘긴다([설계](design/slack-messenger.md)). 저장 범위가 섞여 있다: 봇·앱 토큰은 이 컴퓨터 공통 인증 저장소, 채널·허용 대상·명령·알림·리스너(`messenger.read_settings(root)`)는 지금 연 프로젝트다. 화면은 구역마다 범위 배지('이 컴퓨터 공통'·'이 프로젝트')와 대상 프로젝트 줄(`#messenger-project`, bootstrap의 `project{name, root}`)로 이를 보인다(T-24 K25). 앱은 시작할 때 패키지 파일의 stamp를 기록하고, `/api/app/status`가 디스크와 다르면 공통 내비게이션이 모든 화면에 재시작 안내를 띄운다([code_stamp.py](../agent_dev/ui/code_stamp.py)). `/settings`는 **공통 기본값·연결** 탭(공통 기본값·API 가격 목록·프로젝트에 반영·공통 MCP 연결)과 **유지관리** 탭(저장 위치·작업 폴더 정리)으로 나뉘며 `SetupWeb`의 `/api/settings/` 읽기/쓰기 경로를 사용한다([공통 설정 화면의 탭·반영 대상·미리보기](#storage)). `/usage`는 읽기 전용 화면으로, 작업 상태별 개수·완료율·열린 작업과 선택한 기간(7·30·90일·전체)의 AI 호출·토큰·실행 시간·예상 비용을 도구·모델·역할·작업·일별로 모은다([usage_report.py](../agent_dev/domain/usage_report.py), [usage_dashboard.py](../agent_dev/adapters/usage_dashboard.py)). 비용은 작업마다 승인된 가격표로 계산하며 작업실의 작업별 비용과 같은 값이다. 세션 구성원처럼 다른 노드의 호출을 나눠 받은 기록(`ai_call: false`)은 호출로 세지 않는다. 작업 사용량은 시도(작업, attempt)마다 출처를 한 번 고른다([usage_events.py](../agent_dev/adapters/usage_events.py) `select`): `RunnerUsage`에 `usage_mode: "calls"`가 있거나 `AICallUsage`가 하나라도 있으면 호출 기록(없으면 0회), 아니면 예전처럼 `RunnerUsage`. 기간은 출처를 고른 뒤 각 호출의 시각으로 거르고, 실행 시간은 `RunnerUsage`에서만 더한다. 묶음마다 실패한 호출 수(`failed_calls`)와 용도별 호출 수(`purposes`)를 함께 준다. Studio 생성은 호출마다 Studio DB에 `job.usage` 이벤트(단계·도구·모델·토큰)를 남기고(화면 이력에는 나오지 않음), 대시보드는 이를 `handoff_imports.plan_id = tasks.plan_id`로 그 기획을 인계해 만든 작업과 묶어 기획별(기획 생성 + 작업 실행) 합계를 보여 준다. Studio 호출 비용은 생성 작업을 시작할 때의 프로젝트 가격표로 기록 시점에 계산해 이벤트에 남기므로, 나중에 가격표를 바꿔도 다시 계산되지 않는다(작업의 승인 스냅샷과 같은 기준). 기존 사용량 카운터에서 Claude CLI 결과의 캐시 읽기 토큰은 `cached_input_tokens`, 캐시 쓰기 토큰은 `input_tokens`에 더해 집계한다([usage.py](../agent_dev/runners/usage.py)). 그 옆에 응답·모델별 상세 기록(`usage_detail`)을 함께 남기며, 계산 기준 2의 비용은 이 상세 기록으로 계산한다. 화면과 `/api/usage/summary`의 묶음마다 `cost`(가격이 매겨진 전부)와 `kinds`(종량제·구독형 환산·이전 기준)를 함께 주고, 화면은 종량제를 대표 금액으로 보여 준다(이전 기준만 있는 묶음은 그 금액). 추정이 들어간 계산(`cost.flags`: 수명 가정, 대체 단가, 미보고 캐시, 예전 기록)은 횟수로 표시한다. Claude CLI는 이전 대화를 이어 받은 호출도 그 호출분만 보고하고(실측, T-08), 보조 모델 호출을 `modelUsage`에 함께 보고하므로 캐시 생성 수명(`usage.cache_creation`)은 최상위 `usage`와 숫자가 같은 모델에 붙인다. 모델별 묶음에서 호출 수·토큰은 선택 모델에, 비용은 실제로 응답한 모델에 나눈다. **CLI 기능 추가가 웹 노출을 자동으로 추가하지는 않는다.**

소스: [feature_routes.py](../agent_dev/ui/feature_routes.py), [studio_server.py](../agent_dev/ui/studio_server.py), [setup_server.py](../agent_dev/ui/setup_server.py), [settings.html](../agent_dev/ui/assets/settings.html), [settings.js](../agent_dev/ui/assets/settings.js), [agent_console.py](../agent_dev/adapters/agent_console.py).

<a id="execution"></a>
## 4. 승인 기반 작업의 전체 흐름

![승인 기반 작업의 전체 흐름](assets/architecture/04-task-execution.png)

[SVG로 확대 보기](assets/architecture/04-task-execution.svg)

<details>
<summary>Mermaid 원본</summary>

```mermaid
sequenceDiagram
    actor U as 사용자
    participant S as CLI / Web 서비스
    participant R as WorkflowRuntime
    participant DB as SQLite / WorkflowRepository
    participant W as Coordinator / DAG
    participant A as Runner / Artifact 어댑터
    U->>S: 프로젝트·설계·계획 등록 및 승인
    S->>DB: 버전과 digest에 묶인 승인 기록
    S->>R: 계획 승인 처리 중 task별 resolve_snapshot
    R->>R: 입력 해석 및 worktree 준비
    S->>DB: create_snapshot으로 불변 입력 저장
    U->>S: task 실행
    S->>R: execute(task_id, request_id)
    R->>DB: 승인·상태·요구사항 변경 guard 확인
    R->>DB: 기존 snapshot 읽기 및 경로 검증
    R->>DB: command 등록, task/repository lease 확보
    R->>W: 승인 snapshot으로 실행
    W->>A: 역할 또는 세션 호출
    A-->>W: 출력·사용량·resume 식별자
    W->>DB: attempt·노드 결과·finding·상태
    W->>A: 보고서·체크포인트 저장
    W-->>S: 실행 결과 / 차단 / 대기 / 재진입 결과
    U->>S: verify → publish → review → complete
    S->>DB: 각 단계의 현재 근거와 완료 조건 재검사
```

</details>

| 단계 | 처리와 보존 근거 | 담당 소스 |
|---|---|---|
| 준비 | 프로젝트·repository binding·AI·검증 설정 진단. 설계의 범위·수용 기준·제약 확인. 저장한 적 없는 프로젝트는 빌드 파일(package.json·pyproject·pom/gradle)이 하나로 가리키는 기술 프리셋으로 시작하고, 이 컴퓨터의 첫 프로젝트는 저장할 때 AI 도구를 공통 AI 도구로 만든다 | [project_setup.py](../agent_dev/adapters/project_setup.py), [preparation.py](../agent_dev/adapters/preparation.py), [design.py](../agent_dev/application/design.py) |
| 승인 | 설계 revision과 계획 digest 승인. task 의존성과 상태 검사 | [store.py](../agent_dev/adapters/state/sqlite/store.py) |
| 입력 고정 | 계획 승인 명령에서 task별 프로필·역할·Workflow·정책·도구·위키·worktree binding을 해석하고 불변 snapshot 저장. 인계 모듈이 정해진 task는 그 저장소만 snapshot·worktree·lease 대상(PR #34) | `WorkflowRuntime.resolve_snapshot()`, `WorkflowRepository.create_snapshot()` |
| 실행 | 중복 요청 검사, lease, attempt/generation 기록 → 노드/세션 실행 → Harness·역할 정책 확인 | `WorkflowRuntime.execute()`, `WorkflowCoordinator`, `DagExecution` |
| 재시도·재진입 | 기존 snapshot 사용. 실패·finding의 범위와 generation을 기록하고 필요한 노드 재실행. Workflow 검증 노드의 필수 명령이 실패하면 실패 출력과 함께 Developer로 재진입(§6) | `workflow.py`, `workflow_dag.py`, `store.py` |
| 검증 | 승인된 argv 명령·cwd·시간/출력 제한, 소스/commit 변경 여부, 필수 gate·테스트 근거 저장. AI 도구 샌드박스가 막은 빌드·테스트는 역할이 "미실행"으로 기록하고 이 단계가 실제로 실행 | [verification.py](../agent_dev/adapters/verification.py), [phase_catalog.py](../agent_dev/adapters/phase_catalog.py) |
| 게시·완료 | 완료 방식은 snapshot의 `completion.mode`(ADR 0003). **로컬(기본)**: 게시 = 작업 브랜치 커밋, 리뷰 = 커밋 불변·작업 폴더 깨끗, 사용자 완료 승인 때 기본 브랜치 빠른 병합(기본 브랜치가 움직였거나 그 체크아웃에 미커밋 변경이 있으면 거부). **GitHub(선택)**: commit/push/PR, 지정 CI 확인, PR 병합 후 완료. ADR 0003 이전 snapshot은 지정 CI가 있으면 GitHub. DevRoster는 게시 때만 커밋하고 그 커밋에 `DevRoster-Task: <작업 ID>` trailer를 붙인다. 재시도·재진입은 커밋하지 않는다. 작업 브랜치의 `base_commit..HEAD`에서 이 trailer가 없는 커밋(검증 명령·훅·git 훅·수동 커밋, 기본 브랜치 반영)은 `worktrees.foreign_commits`(최대 1000개 조사, 256KiB, 30초, 제목은 등록 비밀값 가림)로 찾아 변경 검토 `evidence.foreign_commits`, 게시 미리보기·결과의 `foreign_commits`, 작업실 게시 미리보기 안내, PR 본문(짧은 SHA만)에 경고한다. 게시를 막지 않는다(D-19) | [publishing.py](../agent_dev/adapters/publishing.py), [ADR 0003](adr/0003-v2-primary-path.md) |
| 단계 승인 메모 | 워크플로 게이트 승인·반려에 메모(결정 사항)를 남기면 이후 역할 context의 `user_decisions`로 전달. 설계 공백은 Developer가 Architect로 재진입 | [store.py](../agent_dev/adapters/state/sqlite/store.py) `approve_node`, [artifacts.py](../agent_dev/adapters/artifacts.py) |

snapshot은 계획 승인 처리에서 만들어지는 실행 입력의 정본이다. `execute()`는 이미 저장된 snapshot을 사용한다. 이후 프로필·역할·위키를 수정해도 이미 고정된 실행 입력을 조용히 바꾸지 않는다. 변경된 요구사항은 별도의 변경 관리와 새 승인 경로를 따른다.

<a id="lifecycle"></a>
## 5. 상태·승인·완료 조건

상태 정의는 [status.py](../agent_dev/domain/status.py), 허용 전이는 [transitions.py](../agent_dev/domain/transitions.py), 실제 근거 검사는 스토어·실행·검증·게시 어댑터에 있다. 아래는 주 경로와 대표 복구 경로다. 모든 허용 전이를 그린 표는 아니다.

![작업 상태와 주요 전이](assets/architecture/05-task-lifecycle.png)

[SVG로 확대 보기](assets/architecture/05-task-lifecycle.svg)

<details>
<summary>Mermaid 원본</summary>

```mermaid
stateDiagram-v2
    [*] --> planned
    planned --> approval_pending
    approval_pending --> ready: 유효한 승인
    ready --> running: 실행 소유권 확보
    running --> verifying: 역할 실행 완료
    running --> waiting_for_capacity: 실행기 대기
    waiting_for_capacity --> ready: 재개 가능
    running --> blocked: 이슈 또는 실행 실패
    blocked --> ready: 재진입 조건 충족
    verifying --> pr_ready: 필수 검증 통과
    pr_ready --> user_review: 게시 후 검토(로컬 커밋 또는 PR·CI)
    user_review --> completed: 사용자 완료(로컬 빠른 병합 또는 PR 병합)
    user_review --> feedback_required: 수정 요청
    feedback_required --> approval_pending: 후속 승인
    completed --> [*]
```

</details>

| 객체 / 상태 | 의미 |
|---|---|
| task | `planned`, `approval_pending`, `ready`, `running`, `blocked`, `waiting_for_capacity`, `verifying`, `pr_ready`, `user_review`, `feedback_required`, `completed`, `cancelled` |
| phase attempt | `queued`, `running`, `passed`, `failed`, `interrupted`, `superseded`, `waiting_for_capacity`. 동일 phase의 실행 이력을 덮어쓰지 않음 |
| 승인 | actor·대상 버전·digest에 결합. “과거에 한 번 승인됨”만으로 최신 입력을 승인한 것으로 취급하지 않음 |
| `pr_ready` | 필수 검증 정책 충족. PR 병합 또는 사용자 완료를 뜻하지 않음 |
| `user_review` | 게시 결과를 확인한 검토 단계. 로컬 완료는 게시 커밋이 HEAD이고 작업 폴더가 깨끗한지, GitHub 완료는 PR 상태·필수 CI를 확인 |
| `completed` | 완료 조건 충족. 로컬 완료는 사용자 완료 승인 때 기본 브랜치 빠른 병합, GitHub 완료는 PR 병합·필수 CI |

`publish()`는 검증 후 소스 digest가 바뀌면 게시하지 않는다. 로컬 완료에서는 작업 브랜치 커밋(`pr_number` 없음), GitHub 완료에서는 기존 PR 조회와 작업 식별자로 재시도를 복구한다. `review()`/`complete()`는 저장된 과거 성공만 사용하지 않고 현재 근거(로컬 HEAD·작업 폴더 상태 또는 GitHub PR·CI)를 확인한다. 로컬 코드 검토 결정과 완료는 서로 다른 기록이다.

<a id="task-guidance"></a>
**상태 문구와 다음 행동(T-24 K3·K4, [ADR 0004](adr/0004-task-state-guidance.md)).** 작업 상태를 사람에게 보여 주는 정본은 [status.py](../agent_dev/domain/status.py) 하나다.

| 정본 | 내용 | 쓰는 곳 |
|---|---|---|
| `STATE_LABEL` | 상태별 짧은 문구(예: `waiting_for_capacity` → AI 사용량 대기) | 목록·배지·칩. `execution_view.STATE_LABELS`는 이 값을 가리킨다 |
| `STATE_GROUP`·`GROUP_LABEL` | 할 일 기준 묶음: `blocked` 조치 필요, `needs_user` 확인·승인 필요, `in_progress` 진행 중, `planned` 계획 중, `completed` 완료, `cancelled` 취소됨 | `usage_report.STATE_GROUPS`(사용량 계약), 작업실 상태 묶음, 독립 대시보드 요약 |
| `GATE_LABELS` | 검증 이름(예: `unit` → 단위 테스트) | explain의 `gates[].label`, 작업실 테스트와 검증, 대시보드 |
| `STATE_TEXT` | 문장형 문구와 설명(그대로 유지) | 작업 상세 설명(`presentation.task_display`), 슬랙 상태 알림 |

다음 행동은 [task_guidance.py](../agent_dev/adapters/task_guidance.py)가 정한다. `annotate()`가 canonical 목록 행마다 `label`·`group`·`group_label`·`next{id, button, label, href, fields, note}`를 붙이고, `TaskQueries.tasks()` 응답에 `group_counts`(묶음별 건수)와 `preparation_mode`를 더한다. 실행 플래그(`execution_enabled`, `config/runtime.json`의 `orchestrator_v2.execute`)와 준비 모드(`preparation`, 설정을 읽지 못하면 준비 모드로 간주해 fail closed)는 요청당 한 번 읽고, 사실 조회(`facts`: 현재 실행 회차(generation)의 단계 승인 대기 노드와 반려 노드 여부, 게시 기록, 필수 저장소·handoff 모듈)는 목록당 쿼리 3개(`IN (...)`)로 끝낸다. 작업실 `bootstrap`은 목록에서 읽은 준비 모드를 `AgentConsole.context(preparation_mode=...)`에 넘겨 한 번만 읽는다.

| 조건 | `next.id` · 버튼 |
|---|---|
| `ready` | `task.run` · 실행 |
| `waiting_for_capacity` | `task.resume` · 이어서 실행 |
| `verifying` | `task.verify` · 검증 실행 |
| `blocked` + 현재 회차에 `rejected` 노드 | `task.explain` · 반려 내용 보기(`note`에 이어서 실행해도 진행되지 않는다는 안내). 승인 대기 노드가 함께 있어도 이쪽이 먼저 |
| `blocked` + 현재 회차에 `awaiting_approval` 노드 | `step-approval` · 단계 승인하기(`/agent?task=<id>&panel=steps`, 작업실 승인 칸). U3의 `workflow-approval`(→ `/workflows?task=`)을 대체 |
| `pr_ready` | 아직 게시하지 않은 필수 저장소(`publish_required` 기본 true)가 있으면 `task.publish`(`fields.repository`), 없으면 `task.review` · 검토 상태 확인 |
| `user_review` | `task.complete` · 완료(`fields.publish_id` 자동 입력). 필수 저장소 게시 기록이 빠졌으면 `task.explain` · 상태 확인 |
| `ready`·`waiting_for_capacity`인데 실행 꺼짐 / 준비 모드 | `task.explain`, `note`에 원인과 해결 방법 |
| `blocked`·`running`·`planned`·`approval_pending`·`feedback_required` | `task.explain` |
| `completed`·`cancelled`·알 수 없는 상태 | `task.show` · 상세 보기 |

홈([journey_server.py](../agent_dev/ui/journey_server.py), [home.js](../agent_dev/ui/assets/home.js))의 다음 할 일과 작업 표, 작업실([agent.js](../agent_dev/ui/assets/agent.js))의 주 버튼·작업 선택 시 기본 기능(task.* 가 아니면 show)·`fields` 자동 입력, 독립 대시보드([dashboard.js](../agent_dev/ui/assets/dashboard.js))의 요약, CLI 설명([presentation.py](../agent_dev/ui/presentation.py), run/verify/explain만 제안)이 이 결과를 쓴다. `task explain`은 같은 결과를 `guidance`로 주고, `gates`에는 기존 `passed`(0/1)를 유지한 채 `label`·`verdict`(`pass`/`fail`)를 더한다. 작업실은 폴링에서 상태가 같아도 `next`가 바뀌면 주 버튼을 다시 그리고(고정한 기능·입력은 유지), 목록을 새로 받을 때마다 `preparation_mode`를 반영한다. DB 없는 예전 방식 목록은 `label`·`group`만 붙고 `next`가 없어 작업실의 상태별 기본 표를 쓴다. 작업실 주 버튼 `step-approval`은 `review-page`처럼 실행 가능 여부(`unavailable`) 검사에서 빠지고, 누르면 페이지를 옮기지 않고 승인 칸으로 포커스를 옮긴다.

<a id="step-approval"></a>
**실행 상태·단계 승인(T-24 K5·K6·K7, [ADR 0005](adr/0005-step-approval-in-work-room.md)).** 단계 승인 화면은 공용 스크립트 [step-approval.js](../agent_dev/ui/assets/step-approval.js)(`DevRosterStepApproval.mount(container, {currentTask, onResume, onChanged, onRender})` → `load`·`poll`·`clear`) 하나를 작업실(`#step-panel`)과 `/workflows` 실행 탭(`#run-steps`)이 함께 쓴다. 정적 자산 허용 목록은 [shared_assets.py](../agent_dev/ui/shared_assets.py)의 `/step-approval.js`다.

| 구성 | 동작 |
|---|---|
| 조회 | `GET /api/workflows/executionstate?task_id=&optional=1`([workflow_server.py](../agent_dev/ui/workflow_server.py)). 응답은 [workflow_definitions.py](../agent_dev/adapters/workflow_definitions.py) `execution_state()`: 기존 `task_id`·`state`·`generation`·`snapshot_digest`·`document`·`nodes`·`artifacts`에 `state_label`(`STATE_LABEL`), `legacy`(snapshot `workflow_legacy`, 플래그가 없는 예전 snapshot은 선택한 Workflow가 없으면 true), `workflow{id, version, digest}`(선택한 Workflow에서, 없는 값은 `null`, `legacy`면 `workflow: null`)를 더한다. `optional=1`이고 snapshot이 없으면(`APPROVAL_REQUIRED`) 200 `{task_id, empty: true}`. CLI `devroster workflow state`는 `optional`이 없어 예전처럼 오류를 낸다 |
| 표시 | 작업 상태·실행 회차·**그래프 버전**(`id · vN · digest 앞 12자`, 일부만 있으면 "저장 버전 정보 없음(직접 지정한 그래프)" + 있는 값, legacy면 "기존 단계 흐름(n단계)")·**실행 기록 digest**(`snapshot_digest` 앞 12자)를 다른 이름으로 보인다. 단계별 진행은 작업실 '실행 현황'(`execution_view`)이 맡고, 이 칸은 승인 대기 단계와 결정 결과만 그린다. `empty`면 "아직 실행 기록이 없습니다". 작업실은 `next`가 있는 행(DB 작업)에서만 칸을 연다 |
| 결정 | 승인 대기 노드마다 승인자(그래프 노드의 `actor`가 있으면 그 값 고정·읽기 전용, 없으면 기본값)·결정 메모(4000자). `DevRosterUI.confirmAction`으로 작업·단계·그래프 버전·회차·승인자·메모 앞 200자를 확인한 뒤, 같은 출처의 `/api/workflows/executionstate`를 다시 읽어 작업이 같고 `state=='blocked'`·노드 `awaiting_approval`·`version`·`generation`이 같을 때만 `POST /api/workflows/approve`(토큰은 `/api/workflows/bootstrap`). 결정 대상은 대화상자를 열 때 고정하고, 모든 await 뒤 선택 작업·선택 회차를 다시 확인한다(A→B→A 포함). 결정 중에는 칸의 모든 결정 버튼을 잠근다 |
| 결과 | 승인은 기록만 한다(D-28 B2). 다시 읽은 상태에 승인 대기가 남으면 남은 개수, 현재 회차에 반려 노드가 있으면 이어서 실행해도 진행되지 않는다는 안내, 둘 다 없으면 '이어서 실행'(`onResume` → 작업실 `startAction('task.resume')`, 실행 불가·준비 모드·실행 전 확인 그대로). 반려는 작업을 막힌 채로 두고, 같은 단계는 같은 API로 다시 승인할 수 없다(서버 거부). 409·다른 곳에서 먼저 결정·회차 변경이면 최신 상태와 안내, 요청이 실패하면 같은 단계가 다시 승인 대기로 보일 때 승인자·메모를 되살린다 |
| 폴링 | 작업실은 선택 작업이 `running`·`blocked`이거나 상태가 바뀌면 목록 갱신 때 `poll()`한다. 결정 중이거나 승인자·메모를 고친 동안은 다시 그리지 않고 "새 상태 다시 불러오기"만 보인다 |
| `/workflows` 탭 | [workflows.js](../agent_dev/ui/assets/workflows.js): `DevRosterUI.tabs`로 정의·실행 탭. 유효한 `?tab=`(define·run)이 우선, 없으면 `?task=`가 있을 때 실행 탭. 탭을 바꾸면 `history.replaceState`로 `tab`만 바꾼다. 실행 탭은 응답의 `document`를 별도 읽기 전용 SVG(`#exec-graph`)에 그리고(초안 그래프에 `execStates`를 덧칠하던 동작은 제거), 늦게 온 이전 응답·실패한 조회는 그래프를 남기지 않는다. 기존 DOM id(`task-id`·`actor`·`execution`·`execution-state`)는 실행 탭으로 옮겨 유지한다 |
| 미저장 확인(K7) | 정의 탭은 단계 폼(`formDirty`)·고급 JSON(`jsonDirty`) 미적용 입력과 저장하지 않은 초안(`draftChanged`)을 따로 추적한다. 다른 단계 선택·단계 추가·폼↔JSON 적용·프리셋 두 버튼·저장본·버전 열기·가져오기·툴바 복제·프로젝트 변경 전에 '버리고 계속' 확인을 거치고(초안 확인은 프리셋·저장본·버전·가져오기·툴바 복제·프로젝트 변경에만), 취소하면 프로젝트 `<select>`도 되돌린다. 검사 오류 위치로 옮길 때 미적용 입력이 있으면 옮기지 않고 안내만 한다. 노드 복제·이동·연결처럼 폼을 다시 만들지 않는 동작은 묻지 않는다. 초안을 버리면 브라우저 임시 저장본도 지운다. 미적용 입력이 있으면 검사·미리보기·저장·적용·내보내기를 막고 그 입력으로 포커스한다. 저장·열기·가져오기·적용 요청은 시작 때 `{project, revision}`을 고정해, 끝났을 때 바뀌었으면 화면 상태를 건드리지 않는다(같은 문서를 저장 중 더 고친 경우는 새 버전 번호와 임시 저장본 기준 버전만 맞춘다). 내보내기는 초안이 바뀌었으면 화면 초안을 서버 `export`와 같은 규칙(로컬 경로·도구 연결 값 제거)으로 내보낸다 |

승인 API(`/api/workflows/approve`)·권한(Workflow 토큰, 같은 출처)·CLI `devroster workflow approve`·슬랙 `승인 단계` 경로는 바뀌지 않았다.

<a id="workflow"></a>
## 6. Workflow·세션·재진입

| 구성 | 현재 구현 |
|---|---|
| 정의·버전 | 프로젝트별 Workflow 정의와 불변 버전. 저장·검사·미리보기·적용은 [workflow_definitions.py](../agent_dev/adapters/workflow_definitions.py) |
| 그래프 | `role`, `condition`, `merge`, `approval`, `verification`, `tool` 노드. 순환·연결·필수 역할·scope를 [workflow_graph.py](../agent_dev/domain/workflow_graph.py)에서 검사 |
| 조건 필드 | `condition` 노드가 판단할 수 있는 항목은 `CONDITION_FIELDS`(`workstream`, `risk`, `task_type`, `design_reference_available`). `design_reference_available`의 `equals`는 `yes`/`no`만 허용한다. 이 값은 작업 입력이 아니라 서버가 계산한다: `trusted_metadata`가 작업 정의의 같은 키를 지우고, [workflow_definitions.py](../agent_dev/adapters/workflow_definitions.py) `design_metadata`가 **저장된 프로젝트 프로필**(작업별 `config_override` 아님)에 `approved_designs`나 `design_references`가 있으면 `yes`를 넣는다. 그래프가 이 필드를 검사할 때만 넣으므로 다른 snapshot의 digest는 그대로다. 미리보기와 실행(`workflow_runtime`)이 같은 계산을 쓴다(T-28 1/4) |
| 디자인 참고(역할 노드) | 노드 설정 `design_reference`: `auto`·`none`·`stitch`·`figma`·`both`([workflow_graph.py](../agent_dev/domain/workflow_graph.py) 검사). 값이 없으면 `auto`로 읽고 저장된 그래프를 고쳐 쓰지 않는다. 레거시 phase는 값을 명시했을 때만 그 값을 노드에 옮긴다. `auto`는 확정 디자인만 화면 역할(`SCREEN_ROLES`: ux-ui, designer, developer-frontend, developer, qa, reviewer)에 전달하고 일반 참고 자료는 전달하지 않는다. `stitch`·`figma`·`both`는 그 제공자의 참고 자료(`design_reference_bundles_untrusted`)와 확정 디자인을 역할과 관계없이, `none`은 아무것도 전달하지 않는다. 판정은 [domain/design_reference.py](../agent_dev/domain/design_reference.py) `receives()`. 편집 화면 기본 표시는 "자동 (확정 디자인만 화면 역할에)"(T-28 2/4, §14.1) |
| 역할 정책 | 역할의 capability와 경로 교집합을 snapshot에 저장. 사용자 정의 역할도 검증 대상 |
| 실행 | `DagExecution`이 선행 노드·승인·조건을 확인하고 실행. 노드별 실행/승인 기록은 `workflow_node_runs`, `workflow_node_approvals`. 승인 대기 단계는 작업실·`/workflows` 실행 탭의 공용 승인 칸, CLI `workflow approve`, 슬랙에서 결정하고, 승인은 기록만 한다([실행 상태·단계 승인](#step-approval)) |
| 세션 | 활성화된 역할 roster의 세션 정책에 따라 연속 역할을 한 번의 AI 호출로 묶음. AI 한 번 호출과 노드별 결과 저장은 별개 |
| 세션 설정 | 분석 `analysis`, 디자인 `design`, 개발 `develop`, 검증 `verify`, 문서 `docs`. 실제 노드 순서·포함 역할은 승인된 그래프/roster 기준 |
| 출력 계약 | 노드마다 `<<<NODE id>>>` … `<<<END NODE id>>>`, Harness Control JSON 정확히 1개. 노드 구간별 파싱·판정 |
| 이슈 | 앞 노드에서 이슈가 나면 후속 노드를 완료로 간주하지 않음. 범위가 확인된 재진입은 해당 노드와 영향을 받는 후속 경로를 갱신. QA·Reviewer·Security·Test Automation의 이슈는 Developer로, 설계 공백은 Developer가 Architect로 되돌림 |
| 검증 실패 재진입 | 검증(`verification`) 노드의 필수 gate가 실패하면 실패한 gate와 출력 끝부분(gate당 4,000자)을 `FindingDetected`로 남기고 `developer`(없으면 첫 `developer-*`)로 재진입. 같은 재시도 한도를 쓰며 소진 시 `VERIFICATION_FAILED`로 차단 |
| 복구 한도 | attempt·경과 시간·재진입 수, 같은 finding fingerprint의 반복 등을 제한. attempt 한도는 **AI 호출 수**로 센다: 재진입 때 다음 세대로 복사한 통과 기록(시작 이벤트 없음)과 세션의 한 호출을 나눠 받는 구성원 노드(`RunnerUsage.ai_call=false`)는 세지 않음. 누락된 세션 구간의 fallback도 무한 반복하지 않음 |
| 문서 역할 | Tech Writer는 코드·테스트 결함을 판정하지 않고 의견만 남긴다. 저장소의 테스트 보고서는 이전 실행의 것일 수 있고, 바로 뒤 검증 노드가 실제 명령을 실행한다 |

세션은 실행 시 각 노드의 `role_instruction`과 `output_contract`를 유지한다. 개발 가능 노드들의 허용 경로를 합친 실행 범위 안에서도 노드별 `changed_paths`를 검사한다. 읽기 전용 노드의 결과가 파일 변경 권한을 얻는 것은 아니다.

Claude/Codex의 실제 resume 식별자가 있으면 같은 제공자의 대화를 이어갈 수 있다. 이 경우 정적 컨텍스트 일부를 생략한다. resume가 불가능해 새 호출로 fallback할 때는 원래 전체 컨텍스트를 사용한다. 관련 계약: [session_output.py](../agent_dev/domain/session_output.py), [cli_runner.py](../agent_dev/adapters/cli_runner.py), [세션 ADR](adr/0002-four-session-pipeline.md).

<a id="context"></a>
## 7. 입력 스냅샷·컨텍스트·위키·스킬

### 7.1 승인 입력의 구성

`resolve_snapshot()`은 등록된 프로젝트 프로필과 허용된 task override를 합성하고 다음을 고정한다.

| 입력 묶음 | 고정 내용 / 경계 |
|---|---|
| 프로젝트·소스 | profile version, repository binding, 기준 ref·작업 worktree·허용 경로 |
| 실행 계획 | 승인 설계 본문, 그래프/phase 목록, role policy, 실행 한도·검증 정책 |
| 지시 | 번들 `defaults/AGENTS.md`·`CLAUDE.md` 및 역할 문서. 관리용 `.agent-dev/roles/<role>.md` override는 일반 UTF-8 파일·크기·symlink 검사 후 적용. 번들 규칙·역할·단계 안내는 범용이며, 프로젝트 도메인(저장된 roster 도메인 → Workflow의 FMEA Expert → `runtime.json`의 `project_profile`)에 맞는 도메인 팩 `defaults/domains/<도메인>/`이 역할·단계·프롬프트 사본과 AGENTS 부록(§12)을 더한다. 공통 원칙에 "AI 도구 실행 환경 제한으로 못 돌린 빌드·테스트는 issue가 아니라 미실행으로 기록"이 있다 |
| 모델·도구 | runner/model routing, 실행 capability, 프로젝트 연결·승인 grant·도구 schema binding |
| 참고 문맥 | 프로필 context/role context 정책, 기존 knowledge facts, 디자인 참고 자료, 역할별 위키 bundle |
| 확정 디자인 | 프로필 키 `approved_designs`(확정 기록 ID 목록, 최대 50개, `PROFILE_KEYS`)가 있으면 [snapshot_tools.py](../agent_dev/adapters/snapshot_tools.py) `approved_records`가 모든 기록과 자산을 다시 검증해 `approved_design_records`(id, provider, `content_digest`, 연결 화면, 자산 이름)로 고정한다. 기록이 없거나 바뀌었으면 snapshot을 거부한다. 작업별 `config_override`로는 바꿀 수 없다(`POLICY_VIOLATION`). 확정 디자인이 있고 받는 노드가 하나라도 있으면 `delivery_nodes`가 노드별 전달 대상 `approved_design_delivery`(`{nodes: {node_id: [확정 id…]}}`)를 함께 고정한다. 이 키가 없는 snapshot(이전에 승인한 작업 포함)은 아무것도 전달하지 않는다. 확정 디자인이 없는 프로젝트는 프롬프트에 전달 키·규칙이 생기지 않는다. 역할 문서·AGENTS 문구가 바뀌어(T-28 2/4) 새 snapshot의 digest는 이전과 달라지며, digest 동일은 보장하지 않는다(§14.1) |

프로젝트의 임의 `AGENTS.md`/`CLAUDE.md`를 승인된 역할 권한의 정본으로 승격하지 않는다. 일반 파일로 읽힌 저장소 문서·MCP 응답·위키 본문은 참고 데이터다. 자동 지시 로딩 차단과 AI가 파일을 읽을 수 있는지는 다른 경계다.

### 7.2 위키와 기존 지식의 구분

| 구분 | 정본 / 동작 |
|---|---|
| 기존 지식 | [governance.py](../agent_dev/adapters/governance.py)의 `knowledge_candidates`: 후보·확인·검색·deprecated 경로 |
| LLM 위키 | [wiki_knowledge.py](../agent_dev/adapters/wiki_knowledge.py)의 `knowledge_revisions`: candidate → 승인 시 active, 개정 시 superseded, reject/retire |
| 승인 검증 | 본문 digest, 원본 Git OID/파일 digest, 프로젝트·task 소유의 등록된 검증/phase/test 근거 확인. 해결 선언 문자열만으로 활성화하지 않음 |
| 선택 | 프로젝트·역할·모듈 필터 후 역할/모듈 구체성·중요도·task의 태그 일치·ID로 결정적 정렬 |
| 예산 | 노드 최대 8개·6,000자, 세션 최대 24,000자. 실제 모델 토큰/청구 한도와는 별도 |
| snapshot | 선택한 revision·본문·digest·출처와 노드별 bundle을 입력에 저장. 재시도 시 최신 위키를 다시 선택하지 않음 |
| 프롬프트 | `id`, `page`, `title`, `check`, `condition`, `sources`, `trust` 등 검증된 참고 필드. 선택용 roles/tags/modules는 역할 지시로 주입하지 않음 |
| 세션 전달 | 공통 `wiki_items`와 노드별 `wiki_item_ids`로 중복을 줄임. 진짜 resume에서만 정적 본문 생략 가능 |
| Markdown | 프로필 `wiki_dir`(프로젝트 기준 상대 경로, 기본 `docs/wiki/`)에 DB에서 렌더링한 열람용 결과. Markdown 직접 수정은 승인·활성화가 아님 |
| 적용 경계 | 승인 기반 snapshot 실행에 적용 |

위키 승인·반려·폐기는 웹 `/wiki`([wiki_server.py](../agent_dev/ui/wiki_server.py))와 CLI가 같은 `WikiKnowledge` 규칙을 쓴다. 상태를 바꾸면 이 작업 공간 프로젝트의 Markdown 열람본을 다시 만든다. 제안·개정(propose/revise)은 Tech Writer와 CLI 경로다. 설계: [위키 승인 웹 화면](design/wiki-approval-web.md).

### 7.3 역할별 스킬

검토·고정한 공개 스킬을 프로젝트·저장소별 묶음으로 골라 Claude Code·Codex가 같은 파일을 쓰게 한다. 위키와 같은 방식으로 snapshot에 고정하고 역할별로만 전달한다.

| 구성 | 정본 / 동작 |
|---|---|
| 카탈로그 | `defaults/skill_catalog/catalog.json`: 스킬 72개, 묶음 13개(core, security-scan, web-react, spring, postgres, container, terraform, mobile-expo/flutter/ios/android, `ui-style`, `ui-quality`). 스킬마다 원본 저장소 commit·폴더 tree digest·라이선스·대상 역할. `ui-style`(디자인 방향 6개)은 `"selectable": false`라 묶음째 고르지 않는다. 패키지에 포함되는 로컬 스킬(source `devroster`)은 DevRoster 자체 스킬(`dev-pipeline`, 원격 fetch를 없앤 `web-design-guidelines` 고정본, 소유자 제공 원문을 고친 `modern-web-guidance`(T-29, D-27: `SKILL.md`·`ADAPTER.md`만, `adapted_from`·LICENSE 없음, `ui-quality` 맨 뒤))와 MengTo/Skills(source `mengto`, 고정 commit `3cc9345…`)를 검토해 고친 로컬 어댑터 11개(`<이름>/SKILL.md`·`ADAPTER.md`·`LICENSE`, 디자인 방향은 DevRoster 적용 규칙 + 원본 본문)다. MengTo 원본 고정은 `no-ai-design-slop`·`audit-verify-explain-grade-5` 두 개. `skill_store.check_catalog`가 항목 키 허용 목록과 선택 키(`note` 200자, `needs`: `browser`, `adapted_from`: 로컬 어댑터만·알려진 원본 저장소·commit·안전한 경로, `studio_brief` 600자·`studio_tone`: 디자인 방향만)를 검사. 판단 기록: [MengTo/Skills 선별 통합](design/mengto-skills.md) |
| 선택 | [skill_selection.py](../agent_dev/domain/skill_selection.py): 프로필 `skills`(프로젝트 묶음 + 저장소별 묶음 + 역할 추가 + 제외) 검증, 노드의 module 저장소 묶음 중 그 역할에 매핑된 스킬. 노드당 12개(`NODE_SKILLS`, T-29에서 10 → 12)·설명 4,000자(`NODE_CHARS`) 상한(카탈로그 묶음 순서로 남기므로 뒤쪽 묶음 스킬부터 빠짐). 한도는 작업 승인 때 적용되고, 승인된 snapshot의 목록은 다시 자르지 않는다. 디자인 방향은 새 키 없이 `skills.roles` 추가 선택으로 ux-ui·designer·developer-frontend에 저장(`DIRECTION_ROLES`). `validate`는 `ui-style` 묶음 선택, 방향 두 개, 고르면서 제외한 방향을 거부하고 빈 역할 목록은 저장하지 않음. `sanitize`는 저장된 방향이 둘 이상이면 카탈로그 순서로 첫 번째만 남기고 경고 |
| 캐시 | [skill_store.py](../agent_dev/adapters/skill_store.py): `git fetch`로 고정 commit을 받아 digest가 일치할 때만 `<관리폴더>/skills/<digest>/<name>/`에 읽기 전용 저장. 캐시 전에 링크 검사(`check_links`, 코드 블록 밖의 인라인·참조 정의·`href`/`src` 링크): 폴더 밖을 가리키는 상대·절대·`file:` 링크는 거부하되, 옆 스킬 폴더의 Markdown(`../<스킬 이름>/<파일>.md`, 고정 Android 스킬끼리의 상호 참조)은 허용, `SKILL.md`가 가리키는 파일(확장자가 있는 대상)이 없거나 제외 폴더이면 거부, 보조 문서 안의 깨진 링크는 허용. 카탈로그 고정 스킬 71개 모두 고정 commit에서 받아 통과를 확인했다(2026-11-18). 불일치·네트워크 실패는 설치하지 않음. `ensure()` 결과에 스킬별 `origin`(`cache`: 검증 캐시 재사용·오프라인 가능, `fetched`: 지금 받음, `local`: 내장)과 실패 `codes`(`CAPABILITY_UNAVAILABLE`: 캐시 없고 받지 못함, `POLICY_VIOLATION`: digest·링크 불일치, 원본에 고정 commit이 없음) |
| 저장소 설치 | `devroster skills sync`·Setup "저장소에 설치": `<저장소>/.agents/skills/<name>` 복사(관리 marker) + `.claude/skills/<name>` 상대 symlink + `.git/info/exclude`. marker 없는 같은 이름 폴더는 덮어쓰지 않음. 선택 해제된 관리 스킬은 제거. 설치 보고에 `origin`·`codes`를 함께 담음. 디자인 방향(역할 추가 선택)도 저장소에 설치 |
| 설정 화면 | Setup 4단계 **AI 지침**(`#guidance`, T-24 K19에서 개발 역할 단계와 분리)의 역할별 스킬([setup.js](../agent_dev/ui/assets/setup.js)). 스킬 선택은 단계 저장·되돌리기 대상이고, 규칙 첨부·삭제·동기화·저장소 설치·훅 승인은 즉시 반영되는 별도 API 호출이다. `devroster skills catalog`의 묶음 `selectable`이 false인 `ui-style`은 표에 넣지 않고 **디자인 방향** 선택(`#skill-direction`)으로 하나만 고름(저장 시 위 세 역할의 추가 선택으로 들어감). 묶음마다 **스킬 보기**에 스킬별 출처(`origin`: 원본 고정 `pinned`·검토한 로컬 어댑터 `adapter`·`devroster`)·`note`·`needs`. 설치 결과는 저장소별 캐시 사용·새로 받음·내장 수와 실패 원인(네트워크 필요·무결성 실패). `skills/status`는 저장소마다 `limits`(역할별로 노드 상한 때문에 빠지는 스킬, 실행과 같은 규칙, 설명은 캐시된 뒤에만 셈)를 주고 화면은 경고로 표시 |
| Studio | [studio_generation.py](../agent_dev/adapters/studio_generation.py) `design_guidance`: 스킬 파일을 읽지 않고 프로필 스킬 선택에서 `project_guidance.design`(`ui_quality`: `ui-quality`를 프로젝트나 저장소 어디서든 골랐을 때, `direction{name, brief, tone}`: 고른 디자인 방향의 `studio_brief`·`studio_tone`)을 만든다. 디자인 참고 자료가 붙어 있으면 `references_attached`. `design_rule`이 "PROJECT RULES"와 따로, 사용자인터페이스설계서를 쓰는 `spec_documents` 호출에만 UI 품질 항목·"시각 방향" 절 지시를, 목업 호출에는 주 행동·샘플 표시 지시(UI 품질)와 방향의 `tone`(강조색)을 넣는다. 참고 자료가 있으면 그것이 방향보다 앞선다고 적는다. 선택이 없으면 프롬프트는 이전과 같음. 목업의 모양은 프롬프트가 아니라 DevRoster가 정한다(T-23 2/2, D-25): 생성 결과에 모델이 넣은 `style`은 버리고, 생성 입력의 방향 이름이 `MOCK_STYLES`에 있으면 그것을 `style`로 넣는다([§12 목업 스타일](#studio)). `design_direction(config_root)`은 현재 프로필의 방향 이름(`MOCK_STYLES`에 있을 때만, 없거나 프로필 저장소를 읽지 못하면 None)으로, Studio bootstrap의 `design_direction`과 `mock-carry`가 쓴다 |
| snapshot | `resolve_snapshot()`이 캐시에 검증된 스킬만 `approved_skills`(items·nodes·warnings)로 고정. 미동기화 스킬은 경고만 남김 |
| 프롬프트 | 노드 context의 `approved_skills`·`skills_rule`, 세션은 공통 `approved_skills` + 노드별 `skill_names`, resume 시 정적 본문 생략. 전달 직전 digest를 다시 확인해 바뀐 캐시는 제외. 카탈로그에서 사라진 이름·스킬 오류는 경고만 남기고 실행을 멈추지 않음 |
| 권한 | 스킬은 참고 지침이며 운영 규칙·역할 지시·쓰기 범위보다 아래. Claude·Gemini는 캐시 폴더만 읽기 추가 디렉터리로 받음. Codex는 쓰기 권한이 생기는 `--add-dir`를 쓰지 않음 |
| 감지 | `devroster skills suggest`·Setup "스택 감지로 제안": `package.json`·`build.gradle`·`pom.xml`·`pubspec.yaml`·`Package.swift`·`Dockerfile`·`*.tf` 등을 읽어 제안만 함 |

DevRoster CLI 홈은 모든 프로젝트가 공유하므로 홈에 스킬을 넣지 않는다. Codex는 실행한 git 저장소 루트까지만 `.agents/skills`를 찾기 때문에 저장소마다 설치한다.

<a id="runners"></a>
## 8. AI 실행기·모델·사용량

| 영역 | 책임 / 구현 |
|---|---|
| 제공자 연결 | [ai_providers.py](../agent_dev/adapters/ai_providers.py): `codex_cli`, `claude_cli`, `gemini_cli`, `openai_api`, `anthropic_api`, `gemini_api`, `xai_api`(Grok), `exaone_api`(LG K-EXAONE), `compatible_api` |
| 공통 AI 도구 | 구현. 첫 프로젝트 저장 시 그 AI 설정이 공통 AI 도구가 됨. 편집 책임(T-24 K18, [ADR 0008](adr/0008-setup-step-saves-and-ai-editing.md)): 도구별 모델·강도·`routing`(작업별 자동 선택)은 `/ai`([ai.js](../agent_dev/ui/assets/ai.js), 기존 공통 AI 저장 API·`expected_revision` 그대로)만 편집하고, 프로필에 `ai_tools` 객체가 있는 프로젝트의 `/setup#ai`는 `ai_tools.selected`(선택·순서)만 편집하며 도구별 현재 값과 공통 revision을 읽기 전용으로 보인다(프로필의 자체 `ai`는 숨긴 채 저장본 그대로 보존). `ai_tools`가 없으면 legacy로 보고 자체 `ai`를 편집한다 |
| 실행기 선택 | [runner_registry.py](../agent_dev/adapters/runner_registry.py): enabled/auth/capability·요청 조건 확인. canonical 파일 수정은 그 capability가 있는 CLI 실행기로 연결 |
| CLI 어댑터 | `CliRunnerAdapter`가 phase/session 요청·출력·usage·resume를 공통 계약으로 변환. 실제 제공자 프로세스는 [runners/](../agent_dev/runners/) |
| API 어댑터 | [api_runner.py](../agent_dev/adapters/api_runner.py)의 API 실행은 `text.generate`. 네이티브 저장소 파일 도구를 제공하는 CLI 개발 실행과 구분 |
| 모델 라우팅 | [model_routing.py](../agent_dev/domain/model_routing.py): fixed 또는 simple/standard/complex 규칙 기반 선택, 지원 effort 및 상한 반영. 분류용 AI 추가 호출 없음 |
| 컨텍스트 정책 | [context_policy.py](../agent_dev/domain/context_policy.py): 작업·노드·resume에 맞는 컨텍스트 구성 |
| 프롬프트 순서(제공자 캐시) | [prompt_cache.py](../agent_dev/domain/prompt_cache.py): 호출마다 반복되는 내용을 앞에 둔다. 작업 context는 프로젝트 규칙 → 승인 설계 → 작업 → 역할별 값 순서, 명세 검토는 명세 → 관점, 문서 묶음 생성은 기획서·요구사항 → 묶음 순서다. 호출별 부분은 `THIS CALL:` 줄로 시작한다. OpenAI·xAI·Gemini는 같은 앞부분을 스스로 재사용하고, `anthropic_api`만 요청에 반복 구간의 끝(`cache_control`)을 표시한다. 캐시에서 읽은 입력은 `cached_input_tokens`로 기록한다(제공자가 보고할 때만). 적중 여부·절감액은 제공자가 정하며 보장하지 않는다 |
| 사용량·추정 비용 | [usage_policy.py](../agent_dev/domain/usage_policy.py): 보고된 usage와 사용자가 입력한 가격표로 계산. 미보고는 미산정이며 0원으로 확정하지 않음. 계산 기준(T-16): 새로 승인한 작업의 스냅샷에 서버가 `cost_basis: 2`를 넣고(프로필 키 아님), 없으면 기준 1. 기준 1은 기존 카운터와 `call_cost`로 계산하고 가격이 매겨진 호출 전부를 예산에 넣는다(종류 `previous`). 기준 2는 상세 기록([usage_record.py](../agent_dev/domain/usage_record.py), 응답·모델별로 겹치지 않는 새 입력·출력·캐시 읽기·캐시 생성과 5분·1시간 수명)이 있으면 `detail_cost`로 부분마다 계산하고(없으면 기존 카운터로 계산하고 `legacy_record` 표시), 응답한 도구마다 `billing_kind`(직접 선택, 없으면 API 종량제·CLI 구독형·직접 가격 있는 CLI 종량제)로 나눈다. 구독형 CLI는 같은 회사 API 단가로 환산한다. `estimate`의 `known_cost`(가격이 매겨진 전부)는 의미 그대로이고, `kinds`와 `budget_cost`(기준 2는 종량제만)가 더해지며 예산 비율·알림·일시정지·재개 기준 금액은 `budget_cost`를 쓴다. Studio·납품 초안 사용량은 기록할 때 기준 2로 계산해 종류·부분별 비용과 함께 저장하고 다시 계산하지 않는다 |
| 호출별 사용량 기록 | [ai_calls.py](../agent_dev/adapters/ai_calls.py) (T-26, D-16 A): 실제 AI 호출 하나마다 그 호출이 끝나는 곳에서 성공·실패와 상관없이 기록 하나(`AICallUsage`: `call_id`, 시도·단계 id, 용도 `phase`·`repair`·`session`·`fallback`·`cross_check`·`drift`·`studio`, 도구·모델, 보고된 `usage`·`usage_detail`, `failed`, `recorded_at`)를 남긴다. CLI는 프로세스가 시작된 뒤, API는 요청을 보낸 뒤부터 호출로 세고, 사전 검사에서 멈춘 경우는 남기지 않는다. 실패 경로(잘린 응답, HTTP 오류, 0이 아닌 종료, 시간 초과·중단)도 그때까지 보고된 사용량을 읽고, 보고가 없으면 빈 사용량으로 남긴다. 어댑터의 `usage_sink`는 실행기(`WorkflowRuntime.registry`)가 작업의 모든 실행기가 기록을 쓸 때만 연결하고, 그 시도의 `RunnerUsage`에 `usage_mode: "calls"`를 붙인다. 기록 저장은 같은 `call_id`로 세 번까지 시도하고, 그래도 실패하면 시도의 `RunnerUsage`에 `unsaved_calls`로 실어 남긴다(읽는 쪽은 같은 기록으로 읽음). 기록이 저장될 때마다 예산 알림을 확인한다(실패해도 기록은 유지). 예산 일시정지는 시도 전과, 실패한 호출을 다시 부르기 직전(레지스트리의 재시도·실행기 전환, CLI 세션 재시작; `check_gate`)에 확인하며 아직 저장 못 한 기록도 센다. 수리·교차 검토와 세션 직후 단계별 실행은 도중에 멈추지 않는다(재개 때 같은 작업을 다시 결제하게 되므로). Studio·납품 초안은 같은 기록을 `job.usage`(`failed` 포함)로 남긴다 |
| 자동 가격표 | [price_catalog.py](../agent_dev/domain/price_catalog.py)·[adapters/price_catalog.py](../agent_dev/adapters/price_catalog.py): 사용자가 가격을 입력하지 않은 API 모델(OpenAI·Anthropic·Gemini·xAI)을 공개 가격 목록(LiteLLM, MIT)의 USD 기본 단가로 추정(입력·캐시 읽기·출력, 캐시 생성 `cache_creation_input_token_cost`와 1시간 `..._above_1hr`; 12시간 등 다른 수명과 구간 단가는 읽지 않음). 직접 입력한 가격표가 항상 우선. 계산 기준 2에서는 구독형 CLI도 같은 회사 API 단가로 환산하고, Anthropic의 날짜 붙은 모델 이름은 실제 날짜일 때만 날짜 없는 이름과 맞춤. USD가 아닌 프로젝트는 `usage_policy.exchange_rate`(1 USD당 프로젝트 통화, 사용자가 입력)가 있을 때만 그 환율로 바꿔 계산하고, 직접 입력한 가격표는 바꾸지 않음. 앱에 포함된 목록이 기본이고, 갱신은 사용자가 버튼을 누르거나 하루 한 번 자동 갱신을 켰을 때만 공개 주소를 한 번 GET(키·프로젝트 내용 미전송, 리디렉션 거부). 자동 갱신 켜기와 '지금 갱신'은 공통 설정 `/settings#prices`에 있고, `/setup` 개발·검증 단계는 상태만 읽기 전용으로 보인다(T-24 K20). 받은 값은 관리 폴더 `global/price_catalog.json`에 모델별 최근 5개 가격 기간(입력·캐시 읽기·출력 단가가 같은 구간)으로 쌓이고(같은 날의 변경은 마지막 값으로 덮어씀, 기간 안의 캐시 생성 단가 변경 행은 모두 남김, 모델당 100행 상한; 캐시 생성 단가가 없던 행은 세 단가가 같을 때 한 번 그 자리에서 채움, 저장된 목록에 없으면 같은 기간의 포함 목록 값으로 채움), 작업 비용은 조회할 때 이 이력으로 다시 계산하므로 오래된 호출의 그때 가격은 보장하지 않음. Studio 생성 비용은 호출 시점 금액으로 따로 고정. 갱신 실패는 이전 목록을 유지하고 작업을 막지 않음. 포함 목록은 `scripts/update_price_catalog.py`로 다시 만듦 |
| 실행 한도 | [execution_limits.py](../agent_dev/domain/execution_limits.py): 실행 횟수(기본 20, AI 호출 기준 §6)·시간·재진입 한도. 예상 비용 알림 임계치만으로 강제 중단하지 않음 |
| Studio 생성 | [studio_generation.py](../agent_dev/adapters/studio_generation.py): 명세·목업 생성은 15분 제한. 시간 초과는 로그인 문제와 구분해 안내하고 실패 이벤트에 예외 유형만 기록. 화면 진행바는 같은 종류 최근 5회 소요 시간 중앙값(`job_estimates`)과 경과 시간을 비교 |

**CLI 설정 격리**: [cli_home.py](../agent_dev/core/cli_home.py)가 `DEVROSTER_HOME` 아래 전용 CLI 홈과 내부 설정을 생성한다. `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GEMINI_CLI_HOME`을 사용하며 개인 CLI 홈에서의 로그인 성공과 앱 전용 로그인 성공을 구분한다. `cli_login.py`와 Setup UI가 앱 전용 로그인 프로세스를 관리한다(Codex·Claude만. Gemini는 로그인 명령이 대화형이라 대신 실행하지 않는다). [gemini_login.py](../agent_dev/adapters/gemini_login.py)는 앱 전용 Gemini 홈(`settings.json`·`.env`·`oauth_creds.json` 존재)과 실행 환경만으로 Gemini CLI 로그인 종류(`api_key`·`vertex`·`google_org`·`google_personal`·`adc`·`external`·`gateway`·`none` 등)를 판정한다. 프로세스·네트워크·키체인 없이 값은 결과에 넣지 않고, `/ai`·실행 후보(승인마다 다시 판정)·러너 `preflight`·진단(종류별 pass/warn/fail)·Studio 실패 문구가 같은 판정(`probe_environment`)을 쓴다. 개인 Google 로그인은 2026-06-18부터 CLI가 거부하고, `gateway`는 비대화형 미지원이라 준비 안 됨이다. 작업 폴더의 `.env`·`.gemini/settings.json`은 보지 않는다(CLI는 읽음). `/ai` 공통 API 키는 러너별로 주입한다: API 러너는 자기 `credential_ref`, Gemini CLI는 `GEMINI_API_KEY`, Codex·Claude에는 넣지 않으며(프로젝트·OS 환경 값 우선), 넣은 값은 마스킹 목록에 들어간다. Studio `runner_config`도 같다.

`CliRunnerAdapter`는 shared MCP 주입을 기본 차단하고, 읽기/쓰기 정책별 도구와 sandbox를 제한한다. Claude의 설정 소스·자동 지시 로딩, Codex의 project doc/MCP, Gemini의 컨텍스트·확장 정책을 제공자별로 구성한다. Claude는 러너가 `--strict-mcp-config`·`--setting-sources ""`를 정확히 한 번 넣는다(지원 확인 없음): user·project·local 설정 파일 없이 `--settings` 파일만 읽고, 관리 정책은 별도로 적용된다. `--settings` 파일(`claude_settings_file`, 내용 해시 이름, POSIX 0600)에는 `claudeMdExcludes`와 함께 `permissions`(T-30)가 들어간다: 작업 폴더·`--add-dir` 폴더마다 그 폴더 기준 비밀 이름 규칙(대소문자 무시, 상위 폴더 이름에는 걸리지 않음), 홈 로그인 폴더(`~/.ssh`·`~/.aws`·개인 `~/.claude`·`~/.codex`·`~/.gemini` 등), 관리 폴더 `cli/`·`credentials/`·`app.json`, 이 작업 공간의 `environment.json`·OAuth 폴더·상태·Studio DB(`workflow_runtime`이 경로만 `sensitive_locations`로 넘김)에 `Read(…)`·`Edit(…)` deny를 쓰고(Grep·Glob에는 Read deny, 모든 편집 도구에는 Edit deny가 적용), `blockReadsOutsideWorkingDirectories`·`blockWritesOutsideWorkingDirectories`·`disableBypassPermissionsMode: "disable"`을 켠다. Windows에서는 Claude가 경로를 POSIX 형식(`C:\Users\x` → `/c/Users/x`)으로 바꿔 맞추므로 규칙 경로를 `//c/...`로 쓰고, 드라이브 뒤 ASCII 글자는 대소문자를 가리지 않게(`[aA]`) 쓴다. `claudeMdExcludes`는 Windows에서 `C:/x`와 `/c/x` 두 형식을 함께 쓴다(Claude 문서에 Windows의 대소문자 처리와 제외 목록 형식이 없어 방어적으로, T-100). 작업 폴더 밖 차단 키는 Claude Code 2.1.257(읽기)·2.1.314(쓰기)부터 동작하고, 그보다 낮은 버전도 파일을 무효 처리하지 않는다(2.1.191 수동 실측). `--check-auth` 진단이 `claude --version`을 한 번 읽어 2.1.314 미만이면 경고한다. 비밀 이름 목록은 [sensitive_paths.py](../agent_dev/domain/sensitive_paths.py) 하나이고 소스 탐색 `forbidden()`과 코드 역할 사후 검사(`role_policy.path_refusal`, 모든 러너)가 같은 목록을 쓴다. Gemini는 실행마다 임시 폴더에 관리 정책(`--admin-policy`, [gemini_policy.py](../agent_dev/runners/gemini_policy.py))과 무시 파일을 쓴다(T-30 2단계). 중앙 관리 정책 파일(`*.toml`)이 있으면 Gemini가 이 정책을 무시하므로, 중앙 정책 폴더(`gemini_cli.central_policy_dirs`: macOS `/Library/Application Support/GeminiCli/policies`, Linux `/etc/gemini-cli/policies`, Windows는 Gemini CLI 0.71.1이 쓰는 고정 `C:\ProgramData\gemini-cli\policies`와 환경변수 `ProgramData` 위치 둘 다(T-100))를 호출마다 확인해 어느 곳에든 정책이 있으면 `POLICY_VIOLATION`으로 실행하지 않는다. 정책 우선순위는 관리 계층 안의 100(모든 도구 거부)·500(목록 도구 `list_directory`·`glob` 허용, 경로 도구 `read_file`·`write_file`·`replace`는 작업 폴더와 추가 폴더(입력 경로와 실경로) 아래 절대 경로일 때만 허용)·900(거부)이고 가장 높은 규칙이 이긴다. 900은 경로 도구의 상대 경로·`@`·`file:`·`~`, 정규형이 아닌 경로(`.`·`..`, 구분자 연속, `%` 인코딩, NUL, 따옴표, 끝 구분자, Windows는 드라이브 뒤 `:`·끝 점·공백·8.3 이름), 비밀 파일 이름, 작업 폴더 아래 비밀 폴더, 목록 도구의 무시 규칙을 끄는 인수(`respect_*_ignore: false`)를 거부한다. 내용을 패턴으로 돌려주는 `grep_search`·`read_many_files`는 허용하지 않는다: 0.71.1은 공용 파일 탐색을 사용자 지정 무시 파일 없이 만들고 ripgrep이 없으면 무시 파일을 보지 않는 grep으로 바꾸므로 비밀 파일 내용이 나올 수 있다. 목록 도구는 이름만 보여 준다(비밀 파일 이름은 보일 수 있으나 내용은 `read_file` 규칙이 막는다). 목록·읽기 도구는 건드린 폴더에서 지시 파일(`context.fileName`)과 그 `@import`를 찾아 결과에 붙이므로, 지시 파일 이름은 앱 홈마다 무작위(`DEVROSTER-<20자 16진>.md`, `cli_home.gemini_context_file`)로 정해 저장소가 같은 이름 파일을 둘 수 없게 한다(고정 이름 `DEVROSTER.md`였을 때는 저장소의 그 파일이 비밀 파일을 가져올 수 있었음). 이 이름은 모델이 읽는 전역 컨텍스트에 보이므로 `DEVROSTER-`로 시작하는 파일은 읽기·편집 모두 거부한다(코드 역할이 그 이름 파일을 써서 `@import`로 비밀 파일을 끌어오지 못하게). 작업 폴더는 호출자가 준 경로와 실경로 둘 다, macOS에서는 한글 등 비ASCII 경로의 NFC·NFD 두 형태를 모두 허용한다. IDE 연동은 열린 파일·선택 내용을 정책을 거치지 않고 프롬프트에 넣으므로 실행별 시스템 설정 `ide.enabled=false`로 끄고(사용자 설정보다 우선) `GEMINI_CLI_IDE_*` 환경변수도 넘기지 않는다. 절대 경로만 받는 이유는 CLI가 상대 경로에만 파일 이름 보정·`@` 제거를 하고 절대 경로는 실경로 변환만 하기 때문이다(0.71.1 소스 확인): 규칙이 보는 문자열이 도구가 쓰는 경로와 같다(링크 제외). 루트는 Gemini의 JSON처럼 비ASCII 문자를 그대로 쓰고, Windows 루트 안의 구분자는 `/`·`\` 둘 다 받는다. 거부 규칙이 Gemini의 컴파일 크기 한도를 넘으면 조용히 빠지므로 작업 폴더·추가 폴더 경로가 400자(`MAX_ROOT_LENGTH`)를 넘거나 생성된 패턴이 1,500자(`MAX_PATTERN_LENGTH`, Windows는 구분자마다 패턴이 넓어짐)를 넘으면 `POLICY_VIOLATION`으로 실행하지 않는다. 무시 파일(`sensitive.ignore`, 공통 목록에서 생성)은 시스템 설정 `context.fileFiltering.customIgnoreFilePaths`에 **작업 폴더 기준 상대 경로**로 넘긴다. Gemini가 프로젝트 루트에 이어 붙여 읽기 때문이고, 상대 경로를 만들 수 없으면(다른 Windows 드라이브) `POLICY_VIOLATION`으로 실행하지 않는다. 무시 파일은 Gemini가 적용하는 곳(목록 등)에서만 도움이 되고 경계는 정책이다. Gemini는 `)` 뒤에 수량자(`*`·`+`·`?`·`{`)가 오는 패턴을 ReDoS 위험으로 보고 그 규칙을 조용히 건너뛰므로(차단이 풀림) 모든 패턴을 수량자 붙은 그룹 없이 쓰고 테스트로 고정한다. 검증한 Gemini CLI는 0.71.1이다. [verify_gemini_policy.py](../scripts/verify_gemini_policy.py)(CI 밖, 수동)는 임시 폴더에 설치한 `@google/gemini-cli-core`(`npm install --ignore-scripts --prefix <폴더> @google/gemini-cli-core@<버전>`)를 받아(`python scripts/verify_gemini_policy.py <폴더>/node_modules/@google/gemini-cli-core`) Gemini 자체의 TOML 로더·정책 엔진(RE2)·파일 탐색 서비스로 실제 판정을 확인한다(모델 호출·API 키 없음). 추가 폴더·비ASCII 루트, 400자 루트와 Windows 최악 루트(짧은 폴더가 많은 경로)에서 모든 규칙이 로드되고 비밀 폴더가 거부되는지, 도구가 절대 경로를 바꾸는 결과(정규형은 그대로)도 단언한다. 0.71.1 결과는 규칙 74개 로드, 거부·건너뜀 0, 판정 32건 기대대로다. 지원하는 Gemini CLI 버전을 올릴 때 다시 실행해 거부·건너뛴 규칙 0과 판정을 PR에 기록한다. 작업 폴더 안의 다른 이름 링크를 거친 읽기·편집은 정책이 막지 못한다(편집은 코드 역할 사후 검사가 잡는다). 홈·관리·로그인 폴더 등록 거부는 T-30 3단계(§10.1 프로젝트 폴더 제한), Codex의 신뢰하지 않는 저장소 처리는 T-30 4단계다. `extra_args`로 이 격리 옵션(`--settings`·`--append-system-prompt` 포함)을 넣으면 `POLICY_VIOLATION`. Codex는 exec·재개 모두에 `-c approval_policy="never"`를 넣는다(`codex exec`는 `-a`를 받은 적이 없음, 버전 확인 없음). 설정의 `approval`은 `"never"`만 허용하고, `extra_args`의 승인·샌드박스·프로필 인수(`-a`·`-s`·`-p`, 우회 플래그, `-c approval_policy`·`sandbox_mode`·`profile` 등)는 실행 전에 거부한다. `--help` 확인은 [common.py](../agent_dev/runners/common.py)의 `cli_help`가 실행 파일·인수·cwd·환경 단위로 10분 캐시하며(성공만 저장), 지금은 Gemini `preflight`만 쓴다. Codex 쓰기 sandbox는 네트워크·소켓을 막으므로 Gradle 같은 빌드는 역할 안에서 실행되지 않을 수 있고, 등록 검증 명령은 호스트가 실행한다.

**Gemini 실행 환경의 `.env`(T-58).** headless Gemini CLI는 신뢰하지 않은 작업 폴더에서 실행 자체가 실패하므로 러너는 `GEMINI_CLI_TRUST_WORKSPACE=true`로 실행한다. 그러면 Gemini 로더는 작업 폴더에서 파일 시스템 루트까지 올라가며 처음 찾은 `.gemini/.env`·`.env` 하나를, 없으면 Gemini 홈의 `.gemini/.env`·`.env`를 읽고, 이미 환경에 있는 이름은 빈 값이라도 덮지 않는다. 그래서 [gemini_env.py](../agent_dev/runners/gemini_env.py) `prepared_environment`가 프로세스를 만들기 전에 ① 로그인 판정(`gemini_login.app_home_env`)과 같은 앱 홈 `<GEMINI_CLI_HOME>/.gemini/.env` 하나로 환경에 없는 이름만 채우고, ② Gemini가 고를 수 있는 다른 모든 파일(작업 폴더와 그 위 폴더마다의 `.gemini/.env`·`.env`, `<GEMINI_CLI_HOME>/.env`, 사용자 홈의 두 파일)에 있는 이름을 빈 값으로 미리 넣어 그 값이 실행 환경에 들어가지 못하게 한다(그 파일들은 이름을 찾는 데만 읽고 값은 남기지 않는다). ③ 실행 환경에 `CLOUD_SHELL=true`가 있으면 Gemini가 고른 파일의 `GOOGLE_CLOUD_PROJECT`를 이 규칙과 상관없이 넣으므로, 고를 파일이 앱 홈 `.gemini/.env`도 아니고 "없음"도 아니면 `POLICY_VIOLATION`으로 실행하지 않는다. 일반 파일이 아니거나(FIFO·장치) 1MB를 넘거나 읽다 실패한 `.env`도 실행을 멈추고, 오류에는 전체 경로 대신 폴더 이름만 쓴다(권한이 없어 Gemini도 못 읽는 파일과 `.env`라는 이름의 폴더는 Gemini도 아무것도 읽지 않으므로 건너뛴다). `.env` 해석은 Gemini CLI 0.71.1이 묶은 dotenv와 같은 결과를 내는 [dotenv_format.py](../agent_dev/domain/dotenv_format.py)(고정 입력 [dotenv_golden.json](../tests/fixtures/dotenv_golden.json)), 이름 비교와 "없는 이름만 채움"은 Windows에서 대소문자를 구분하지 않는 [env_names.py](../agent_dev/domain/env_names.py)다. 로그인 판정·실행 환경·앱 홈 인증 값 가림(`app_home_secrets`)이 같은 두 모듈을 써서 같은 파일에 같은 답을 낸다. 실행별 시스템 설정은 작업 폴더의 `.gemini/settings.json`이 켜지 못하게 `telemetry`(전송·프롬프트 기록·수집기)와 `experimental.gemmaModelRouter`(로컬 모델 서버 자동 시작)를 끈 값으로 고정한다. DevRoster가 정하지 않은 다른 작업 공간 설정 키와, 이름을 읽은 뒤 Gemini가 파일을 읽기 전 사이에 바뀐 파일은 남는 위험이다. [verify_gemini_env.py](../scripts/verify_gemini_env.py)(CI 밖, 수동)는 임시 폴더에 설치한 Gemini CLI의 로더를 임시 홈에서 실행해(모델 호출·네트워크 없음) 로드 순서·빈 값 유지·Cloud Shell 대입을 기록하고 `--write-golden`으로 고정 입력을 갱신한다. Gemini CLI 버전을 올릴 때 다시 실행해 결과를 PR에 남긴다.

**Claude·Codex 쪽 확인(T-58).** Claude·Codex 러너를 만드는 곳은 `cli_runner` 하나이고 `.env` 자동 로드(`load_env_files`)를 끈 채 만든다. DevRoster는 앱 전용 `CODEX_HOME`에 Codex 프로젝트 신뢰 항목(`[projects.…] trust_level`)을 쓰지 않으므로 저장소의 `.codex/config.toml`은 적용되지 않는다. Codex 0.163.0 소스(`rust-v0.163.0`, `codex-rs/config/src/loader/mod.rs`의 `load_config_layers_state`·`disabled_reason_for_decision`)로 확인했다(T-94): 프로젝트 `.codex/config.toml` 층은 사용자 설정·실행 인수에서 그 프로젝트가 `trust_level = "trusted"`일 때만 적용되고, 신뢰 판정은 프로젝트 층을 읽기 전 값으로만 하므로 저장소가 스스로 신뢰를 줄 수 없다. 신뢰된 프로젝트라도 `openai_base_url`·`model_providers`·`notify`·`profiles` 같은 키는 프로젝트 층에서 빠지고, 실행 인수 `-c`가 프로젝트 층보다 우선한다. Codex 버전을 올릴 때 다시 확인한다. [test_runner_trust_invariants.py](../tests/test_runner_trust_invariants.py)가 이 둘을 고정한다. 사용자가 앱 전용 Codex 설정에 프로젝트 신뢰 항목을 직접 넣었으면 환경 진단이 `codex_project_trust` 경고로 개수를 알려 준다.

승인된 스킬 폴더는 검증 캐시 안의 경로만 허용하며 `skill_dirs`로 전달한다(§7.3).

확정 화면 디자인(T-28 2/4, §14.1)은 `workflow_runtime`이 snapshot에 `approved_design_delivery`가 있을 때만 그 작업 폴더(`cache/design-delivery/<task_id>/`)를 `design_dirs`로, 그 상위 폴더를 `design_root`로 넘긴다. `cli_runner`는 `design-delivery` 바로 아래의 폴더 정확히 하나(심볼릭 링크 아님, 이름 `[A-Za-z0-9_.-]{1,120}`)만 받고 그 밖은 `POLICY_VIOLATION`으로 거부한다. Claude·Gemini는 읽기 추가 폴더로 받고, Codex는 `--add-dir`(쓰기 권한이 생김) 없이 프롬프트의 경로만 받는다. API 실행기는 폴더를 받지 않는다. `anthropic_api`·`openai_api`·`gemini_api`는 `design_cache_root`(snapshot에 `approved_design_delivery`가 있을 때만 넘김)에서 이미지를 다시 읽어 요청에 첨부하고(4/4, §14.1), 나머지 API 실행기는 구조 요약만 받는다. 복사본은 호출마다 예측할 수 없는 새 폴더(`<node_id>-<무작위>`)에 링크를 따라가지 않는 폴더 핸들로 쓰고, 그 단계의 이전 폴더는 지운다(링크는 링크 자체만 지움). 폴더 핸들이 없는 Windows에서는 복사본을 만들지 않고 CLI에는 구조 요약만 준다(`files_unavailable`). API 실행기의 이미지 첨부는 복사본을 쓰지 않으므로 Windows에서도 된다.

<a id="data"></a>
## 9. 데이터 모델과 트랜잭션

프로젝트 정본 스키마: [schema.sql](../agent_dev/adapters/state/sqlite/schema.sql). 공통 설정은 별도 DB의 [global_schema.sql](../agent_dev/adapters/global_schema.sql)로 관리한다. 아래는 프로젝트 DB의 주요 FK 관계이며 모든 테이블/참조를 표현한 ERD는 아니다. global DB와의 revision·digest 연결은 논리 참조다.

![주요 데이터 관계](assets/architecture/09-data-model.png)

[SVG로 확대 보기](assets/architecture/09-data-model.svg)

<details>
<summary>Mermaid 원본</summary>

```mermaid
erDiagram
    projects ||--o{ project_profile_versions : versions
    project_profile_versions ||--o| configuration_provenance : provenance
    projects ||--o{ shared_connection_bindings : binds
    tool_connections ||--o{ shared_connection_bindings : local_connection
    projects ||--o{ repository_bindings : repositories
    projects ||--o{ design_documents : designs
    design_documents ||--o{ task_plans : plans
    task_plans o|--o{ tasks : contains
    tasks ||--o{ input_snapshots : freezes
    tasks ||--o{ phase_attempts : attempts
    tasks ||--o{ workflow_node_runs : nodes
    tasks ||--o{ verification_runs : verifies
    verification_runs ||--o{ verification_results : results
    tasks ||--o{ publish_records : publishes
    projects ||--o{ knowledge_revisions : knowledge
```

</details>

| 데이터 묶음 | 주요 테이블 | 유지해야 할 의미 |
|---|---|---|
| workspace·프로젝트 | `workspace_settings`, `projects`, `project_profile_versions`, `repository_bindings` | 설정 revision과 프로젝트별 불변 프로필 이력 |
| 설정 출처 (v4) | `configuration_provenance` | `(project_id, profile_version)` FK로 공통 revision·digest, 프로젝트 override·필드별 origins 고정 |
| 공통 연결 사용 (v4) | `shared_connection_bindings` | 프로젝트·로컬 `tool_connections` FK, binding별 공통 연결 ID·version·digest·scope·operation·credential 참조 고정 |
| 설계·승인·계획 | `design_documents`, `approvals`, `task_plans`, `tasks`, `task_dependencies`, `input_snapshots` | 입력 버전·승인 digest·의존성·snapshot 연결 |
| 실행 | `phase_attempts`, `workflow_node_runs`, `workflow_node_approvals`, `findings`, `feedback_tasks`, `artifacts` | generation별 결과·이슈·산출물 근거 |
| Workflow 정의 | `workflow_definitions`, `workflow_versions` | 프로젝트별 그래프 버전 |
| 검증·게시 | `verification_runs`, `verification_results`, `publish_records` | 실제 gate·정책·소스·PR 근거 |
| 연결·지식 | `tool_connections`, `capability_grants`, `knowledge_candidates`, `knowledge_revisions` | 인증 참조/권한과 검증된 지식의 lifecycle |
| 신뢰성·운영 | `leases`, `commands`, `capacity`, `events`, `notification_outbox` | 소유권 fencing·중복 요청·실행기 대기·감사·알림 |
| 이전·전환 | `legacy_sources`, `legacy_projections`, `releases` | 레거시 자료 가져오기의 원본 digest·projection·비교 근거. 레거시 쓰기 경로 제거 후에도 이력 보존 |
| 인계·검토·변경 | `handoff_imports`, `imported_requirements`, `requirement_links`, `preview_sessions`, `review_threads`, `review_decisions`, `requirement_changes`, `requirement_change_impacts` | 명세→task→검증 근거와 변경 영향 이력 |

- `Database`는 짧게 연결하고 FK·busy timeout을 적용한다. 쓰기는 WAL + `BEGIN IMMEDIATE`, 읽기 전용은 `mode=ro` + `query_only`다.
- `database.py`의 `SCHEMA_VERSION`과 `schema_versions`의 현재 지원 상한은 **4**. v4는 `configuration_provenance`, `shared_connection_bindings` 및 각 테이블의 UPDATE/DELETE 금지 trigger를 추가한다. 위키 revision 테이블은 v3의 additive 변경이다.
- snapshot·프로필·설계 본문/계획의 특정 필드는 SQL trigger로 변경을 막는다. 상태/승인 변경은 업무 서비스의 version·digest·guard를 거친다.
- 기존 v1/v2/v3 DB는 사전 SQLite 백업·integrity/FK 검사 후 업그레이드한다. 백업 이름은 `state.db.pre-v{max(3, 현재 version + 1)}-backup`: v1/v2는 기존 `.pre-v3-backup`, v3는 `.pre-v4-backup`이며 충돌 시 `.UUIDhex`를 붙여 기존 파일을 보존한다. v4보다 최신 스키마는 거부한다.
- Studio DB는 독립 저장소이며 `user_version=1`. canonical DB와 같은 연결/한 트랜잭션으로 갱신되는 구조가 아니다.

공통 DB `<관리폴더>/global/settings.db`는 `PRAGMA user_version=1`로 독립 버전 관리한다. `global_settings_versions`는 공통 기본값 revision, `global_connection_versions`는 공통 연결 version, `global_connection_state`는 활성 상태·state revision, `global_events`는 감사 이력이다. 과거 설정·연결 version·event는 UPDATE/DELETE 금지 trigger로 보호한다. 공통 DB 저장과 프로젝트 반영은 서로 다른 트랜잭션이며, 프로젝트에는 선택한 revision·digest를 고정한다. 비밀 원문은 어느 설정 DB에도 저장하지 않는다.

소스: [database.py](../agent_dev/adapters/state/sqlite/database.py), [store.py](../agent_dev/adapters/state/sqlite/store.py), [global_settings.py](../agent_dev/adapters/global_settings.py), [global_schema.sql](../agent_dev/adapters/global_schema.sql), [studio_store.py](../agent_dev/adapters/studio_store.py).

<a id="storage"></a>
## 10. 저장 위치와 설정 소유권

### 10.1 portable·external workspace

portable은 설정·DB를 프로젝트 안에 두는 기존 배치다.

```text
<project>/
├── .agent-dev/
│   ├── workspace.json               # portable workspace 표시
│   ├── config/{runtime,profile}.json # 실행/프로필 로컬 설정
│   ├── state.db                     # canonical 상태
│   ├── studio/studio.db             # Studio 상태
│   ├── roles/                       # 관리용 역할 override
│   ├── environment.json             # 프로젝트 비공개 환경값(macOS는 키체인 항목 참조)
│   ├── oauth/                       # 연동 인증 자료
│   ├── design-references/           # 검증·동결한 디자인 참고 캐시
│   ├── design-approvals/            # 확정 디자인 기록 <id>.json (불변, §14.1)
│   ├── design-assets/               # 확정 디자인 이미지·HTML <sha256>.<ext>
│   ├── design-delivery/             # 역할 호출마다 새로 만드는 확정 디자인 읽기용 복사본 <task_id>/ (백업·이전 대상 아님)
│   ├── integration-artifacts/       # 연결별 자료 캐시
│   ├── source-graphs/               # 선택적 소스 그래프
│   └── worktrees/                   # task별 개발 작업 폴더
├── output/                          # task 산출물·보고서·체크포인트
└── docs/wiki/                       # 위키 렌더 결과
```

external은 설정·DB를 소스 밖에 두고, 실행 worktree·output은 소스 쪽에 유지하는 배치다. 외부 설정 폴더는 관리폴더의 `projects/` 아래 또는 검증된 별도 경로로 지정할 수 있다.

```text
<OS 기본 앱 위치>/bootstrap.json     # management_root 포인터 (DEVROSTER_HOME 우선)
<관리폴더>/
├── app.json                        # workspace_registry: workspace_id → source/config/runtime
├── global/settings.db              # 공통 기본값 revision·연결 version·활성 상태·이벤트
├── credentials/
│   ├── projects/<workspace_id>/     # 프로젝트별 private 디렉터리 0700
│   │   ├── environment.json         # 비공개 값 파일 0600(macOS는 키체인 항목 참조)
│   │   └── oauth/                   # OAuth 자료 파일 0600(macOS는 토큰이 키체인에)
│   └── shared/<connection_id>.json  # 공통 연결 비밀값(또는 OS 보안 저장소의 항목 이름)·resource binding, 파일 0600
├── cli/{claude,codex,gemini}/       # 앱 전용 CLI 홈
├── skills/<tree_digest>/<name>/     # 검증한 스킬 캐시, 읽기 전용 (§7.3)
└── migrations/<plan_id>/journal.json # 저장 위치 이전·복구 기록
<외부 설정 폴더>/                   # 예: <관리폴더>/projects/<프로젝트>/
├── workspace.json                  # workspace_id·source_root·runtime_root
├── config/{runtime,profile}.json
├── state.db
├── studio/studio.db
├── roles/
└── cache/{design-references,integration-artifacts,source-graphs,design-approvals,design-assets,design-delivery}/  # design-delivery는 역할 전달용 임시 복사본(백업·이전 대상 아님)
<소스 폴더>/
├── .agent-dev/worktrees/            # runtime_root/worktrees; 설정 이전 시 그대로 유지
├── output/                         # 실행 근거·산출물·체크포인트
├── .agents/skills/<name>/           # DevRoster 관리 스킬 (git 제외, §7.3)
├── .claude/skills/<name>            # 위 폴더로의 상대 symlink
└── docs/wiki/                      # 위키 렌더 결과
```

선택 기능의 디렉터리는 사용 시 생성된다. 경로 계약은 [storage_locations.py](../agent_dev/core/storage_locations.py)의 `WorkspaceLocations`, 레이아웃 탐지는 [workspace_locator.py](../agent_dev/adapters/workspace_locator.py), 매핑 저장·검증은 [storage_registry.py](../agent_dev/adapters/storage_registry.py)다. `external`/`portable`/`legacy`/`local`을 명시하고 source/config/runtime root와 DB·role·credential·cache·output 경로를 분리한다. 등록 매핑 → workspace marker → 기존 local/legacy 탐지 순이다. 등록된 설정 폴더·DB가 없으면 새 빈 DB로 대체하지 않고 복구를 요구한다. 미등록 external marker의 ID만으로 다른 workspace의 credential 폴더에 접근하지 않는다.

작업 공간이 어디에 있는지는 `workspace_locator` 한 곳에서만 결정한다. `locate(root)`가 설정 폴더·소스 폴더·`WorkspaceLocations`·표식을 한 번에 돌려주고, 일부만 필요한 호출자는 `configuration_root()`, `workspace_locations()`, `project_root()`, `settings_root()`, `state_db_path()`를 쓴다. 이 모듈은 registry와 경로 계약만 import하고 `workspace`, `workflow_runtime`, `project_setup`, `workspace_registry`를 import하지 않는다([test_architecture.py](../tests/test_architecture.py)가 검사). 예전 이름은 [workspace.py](../agent_dev/adapters/workspace.py)와 `workflow_runtime.project_root`에서 그대로 다시 내보낸다. `ProjectSetup`, `WorkflowRuntime`, `StudioStore`, 앱의 프로젝트 목록(`workspace_registry.configuration_for`)도 이 결정을 사용한다. 설정 신뢰가 필요한 배치인지는 `WorkspaceLocations.needs_trust`가 답하고, 신뢰 결정 자체는 `workspace_trust`가 맡는다.

**설정 신뢰.** 설정이 프로젝트 폴더 안에 있는 작업 공간(portable·local, 등록되지 않은 external 표식)은 저장소와 함께 받은 것일 수 있다. [workspace_trust.py](../agent_dev/adapters/workspace_trust.py)가 그 state DB를 이 컴퓨터의 DevRoster가 만들었는지(`Database`가 새 `state.db`를 만들 때 기록), 사용자가 확인하고 신뢰했는지, 이 기능 도입 전에 이미 등록된 프로젝트인지로 판단하고, 결정은 관리 폴더의 `workspace-trust.json`에 DB 경로와 파일 식별자로 남긴다. 식별자는 장치·inode이고, Linux에서는 파일 생성 시각(`statx`의 btime)을 더한다. Linux 파일 시스템(ext4·XFS·Btrfs·overlayfs)은 지운 파일의 inode 번호를 다음 새 파일에 다시 주기 때문에, 장치·inode만으로는 같은 경로에 바꿔 놓인 DB를 같은 파일로 볼 수 있다. 생성 시각을 알려 주지 않는 파일 시스템(일부 네트워크·FUSE 마운트, inode 크기 128바이트 ext4)에서는 장치·inode만 쓰므로 이 구분이 되지 않는다. 형식 1(장치·inode만)의 결정은 그 파일이 그대로 있을 때 한 번만 새 식별자로 옮긴다. 신뢰 전에는 작업 승인·실행·검증, Studio 생성, 프로젝트 CLI 로그인 확인·로그인, 프로젝트 MCP 연결(stdio 서버 실행·원격 주소 사용), 미리보기 서비스 실행, 알림 발송(`notification drain --apply`), 슬랙 리스너 시작·조회, 공통 AI 도구 전환을 거부하고(`APPROVAL_REQUIRED`), 모든 화면에 배너, 프로젝트 설정의 '설정 신뢰'에 실행될 명령 목록을 보여 준다. 훅 승인도 같은 파일에 두며 프로젝트 안의 `ai-hooks-approval.json`(이전 버전)은 읽지 않는다. stdio MCP 서버는 프로젝트 연결이든 공통 연결이든 **실행 확인**을 따로 받는다: [integrations.py](../agent_dev/adapters/integrations.py)의 `launch`가 해석한 실행 파일 경로·인수·환경변수 이름의 digest를 같은 파일의 `commands`에 연결 ID별로 남기고, 값이 다르면 `_client`가 `APPROVAL_REQUIRED`로 거부한다. 확인은 경로와 인수에 대한 것이고 실행 파일의 내용이 바뀐 것까지 알아내지는 않는다. 진입점(`fa.py`, `entrypoints.py`, `app.py`)은 폴더를 등록하기 전에 신뢰 목록을 먼저 만든다.

**신뢰가 고정하는 내용(T-58).** 신뢰 기록 형식 3은 결정마다 DB 밖에서 폴더와 함께 오는 설정 두 파일(`config/messenger.json`, local 배치의 `environment.json`)의 digest(`outside`)를 함께 남긴다. [trust_outside.py](../agent_dev/adapters/trust_outside.py)가 두 파일을 엄격하게 읽는다: 없으면 "없음", 링크·폴더·FIFO·상한(메신저 1MB, 환경 500KB) 초과·형식 오류는 기본값으로 바꾸지 않고 "읽지 못함"이다. 메신저는 `slack` 객체 그대로, 환경 파일은 값의 해시·OS 보관소 참조(`kind`·`token`, 보관소는 열지 않음)·일반 설정 분류로 digest를 만들고 키 순서·들여쓰기는 무시한다. 판정은 다음과 같다.

- DevRoster 밖에서 두 파일이 바뀌면 신뢰가 풀린다(`reason`: `outside_changed`). 읽지 못하면 `outside_unreadable`이다. DevRoster 자신의 저장(프로젝트 설정의 환경 저장, 평문 값을 OS 보관소로 옮기는 `protect_existing`, 메신저 설정 저장)은 설정 잠금 안에서 쓰기 직전에 신뢰였는지와 그때의 두 파일 내용(`trust_approvals.before_write`)을 보고, 신뢰였을 때만 쓴 뒤 "직전 내용 + 이번에 쓴 내용"의 digest로 고정값을 갱신한다(`after_write` → `record_outside(expected=…)`). 지금 파일이 그 digest와 다르면(잠금을 거치지 않은 다른 변경이 섞임) 고정값을 그대로 두어 다시 확인을 받는다. 저장이 밖에서 바뀐 내용을 신뢰로 바꾸지 않는다. 메신저 저장·`protect_existing`은 `saving_outside`로, 프로젝트 저장은 `ProjectSetup._save` 안에서 같은 순서로 부른다.
- state DB가 없는 폴더는 두 파일이 모두 없을 때만 신뢰다(있으면 `outside_unreviewed`). DevRoster가 DB를 새로 만들면 고정값을 "없음"으로 기록하므로, 그때 이미 있던 파일은 검토 전으로 남는다(D9). 그래서 DB를 지우거나 새로 만든 폴더는 한 번 더 확인을 받는다.
- 형식 2의 기존 결정은 진입점의 `ensure_seeded()`가 형식을 올릴 때 지금 파일 내용으로 고정하고 신뢰를 유지한다(D2). 그때 폴더를 찾지 못한 결정은 그 폴더의 첫 `status()`가 신뢰 파일 잠금 안에서 식별자를 다시 확인한 뒤 고정한다.
- 고정값과 지금 내용이 다르면 진행 중인 DevRoster 저장이 끝날 때까지 설정 잠금을 기다렸다가 한 번 더 판정한다(파일을 쓴 뒤 고정값을 갱신하기 전 순간을 미신뢰로 보지 않도록). 일치하는 평상시에는 설정 잠금을 잡지 않는다.

**신뢰 승인은 사용자가 본 목록에만 한다.** [trust_review.py](../agent_dev/adapters/trust_review.py) `collect`가 신뢰 여부와 상관없이 목록을 만든다. 화면용 `items`는 설정 행(`workspace_settings`)과 작업 실행이 실제로 읽는 프로젝트마다의 최신 프로필(`project_profile_versions`)을 함께 읽어 만든다. AI 도구 실행파일(꺼진 도구는 기본 이름과 다를 때), API 도구의 주소와 인증 환경변수 이름(켜졌거나 기본값과 다를 때, 다르면 경고 표시), 검증·미리보기 명령과 실행 폴더, 공유하지 않는 MCP 연결(stdio는 명령과 넘길 환경변수, 원격은 주소와 인증 환경변수 이름), 프로필의 작업 대상 저장소 폴더(프로젝트 폴더 밖이면 경고), DB에 이미 있는 작업 수(작업별 설정·이전 프로필에 고정된 작업·승인된 실행 입력 개수)와 그 작업들이 실행할 설정(작업별 설정과 작업에 연결된 승인된 실행 입력의 러너·검증·저장소·환경변수 이름·훅을 프로필과 같은 방식으로), 프로필의 알림 발송(채널·연결·인증 환경변수), 메신저 리스너(채널 ID, 허용 사용자·봇 ID 10개까지, 켠 명령, 알림), 실행 환경으로 넘길 환경변수 이름(값 없음, AI 요청 주소·인증·프록시를 바꾸는 이름은 [env_routing.py](../agent_dev/domain/env_routing.py) 기준 "AI 요청에 영향" 표시, 막지는 않음), 훅(별도 승인)을 담는다. 승인 digest는 요약이 아니라 실행으로 이어지는 행 전체(`canonical`: 설정 행의 AI 도구·검증·미리보기, 최신 프로필과 작업이 고정된 이전 프로필, 저장된 프로필 내용 digest 집합, 작업별 설정, 승인된 실행 입력 digest, MCP 연결, 알림 발송 설정과 그 연결 행(있을 때만), 메신저·환경 파일; 훅 제외)와 설정 폴더·DB 경로·DB 식별자로 만든다. 화면이 저장할 수 없는 러너 설정(샌드박스·권한 모드 같은 키)이 프로필·작업별 설정·승인된 실행 입력에 있거나, 설정·프로필·MCP·메신저·환경 파일 중 하나라도 읽지 못하면(형식이 다른 DB 값 포함) 빈 목록 대신 `unreadable`과 원인(`causes`)으로 알리고 승인을 막는다. 승인된 실행 입력은 작업에 연결된 것만, 실행과 같은 `json.loads`로 읽는다. 승인된 실행 입력의 훅은 실행 때도 이 작업 공간의 프로젝트 폴더·지금 훅 파일·이 컴퓨터의 훅 승인이 모두 맞을 때만 돈다(`ai_hooks.run`의 `config_root`). `/api/setup/trust/approve`는 화면이 받은 `digest`를 보내야 하고, `trust_review.approve`가 설정 잠금 안에서 목록을 다시 만들어 digest가 같을 때만 `trust_approvals.trust` → `workspace_trust.record_trust`로 기록한다. 다르면 `STALE_VERSION`이다. 기록 트랜잭션 안에서도 DB 식별자와 `outside`를 다시 대조해 잠금을 거치지 않은 변경을 잡는다. DB가 없는 폴더를 승인하면 같은 트랜잭션에서 DB를 만들고 신뢰를 기록한다.

**공통 AI 전환과 메신저.** 공통 AI 도구 전환(`ai_tools_service.import_project` 적용, 터미널 `devroster ai import --apply` 포함)은 설정 신뢰를 요구하고, 미리보기 응답에 `trust_required`를 넣는다. 첫 프로필 저장의 자동 전환(`first_shared_ai`)은 신뢰 전이면 건너뛴다(`shared_ai.skipped = "trust_required"`, 저장 자체는 성공). 새 공통 설정을 만들 때 프로젝트의 소스 루트·설정·관리·캐시·worktree 폴더 안을 가리키는 CLI 실행파일은 공급자 기본 이름으로 바꾸고 보고서 `differences`에 `reason: "project_local"`로 남긴다(경로 없는 이름은 사용자 PATH를 따르므로 그대로). 슬랙 리스너는 `MessengerListener.start()`·`run()`(Socket Mode 연결 전)에서 신뢰를 요구하므로 앱 자동 시작·화면 시작·저장 뒤 재시작·`devroster messenger listen`이 모두 막힌다. 실행 중에는 매 조회 전에 판정해 신뢰가 풀렸으면 슬랙을 부르지 않고 소켓과 함께 스스로 멈춘다. 다시 신뢰해도 자동으로 켜지지 않는다. `messenger.status`의 `trust_required`로 `/messengers`가 배너를 보인다.

**모듈 방향과 잠금 규칙.** `trust_outside`(판독·digest·설정 잠금) ← `workspace_trust`(신뢰 기록) ← `trust_approvals`(DB 생성 + 기록) ← `messenger`·`environment`·`project_setup`(저장), 승인 조립은 그 위 `trust_review.approve`다. `trust_outside`는 `workspace_locator`·`core`·`domain`만 import해 순환이 생기지 않는다. 설정 잠금(`managed/setup`)은 `trust_outside.setup_lock`·`lock_managed` 한 곳에 있고 같은 스레드는 다시 들어갈 수 있다(`environment.setup_lock`은 위임만). 규칙은 세 가지다.

1. 잠금 순서는 설정 잠금 → 신뢰 파일 잠금뿐이다. 신뢰 파일 잠금 안에서 설정 잠금을 잡지 않는다.
2. DB 밖 신뢰 대상 파일(메신저·환경)을 쓰는 코드는 설정 잠금 안에서 쓰고 자기가 쓴 내용만 고정값에 반영한다(`trust_approvals.saving_outside`, 또는 `before_write`·`after_write`). 새 쓰기 경로가 이를 빼먹으면 사용자 자신의 변경이 "밖에서 바뀜"으로 보인다.
3. 신뢰 파일 기록은 한 번 잠그는 트랜잭션(`record_trust`·`record_outside`, 안쪽 `record_created` 포함)으로만 한다. 같은 스레드의 중첩 기록은 열린 값에 변경만 더하고 바깥이 한 번 쓴다. 예외가 나면 아무것도 쓰지 않는다. 트랜잭션 안에서 `status()`를 부르거나 설정 잠금을 잡지 않는다.


**프로젝트 폴더 제한(T-30 3단계).** AI 도구는 프로젝트 폴더 안을 읽고 고치고 백업하므로, [project_roots.py](../agent_dev/adapters/project_roots.py) `protected_root_problem(path)`가 홈 폴더(또는 그 상위), 관리 폴더(`app_home()`)와 그 안·위, 홈 로그인 폴더(`sensitive_paths`의 `HOME_SECRET_PATHS` 중 폴더: `.ssh`·`.aws`·`.gnupg`·`.kube`·`.docker`·`.azure`·`.config/gcloud`·`.config/gh`·`.password-store`·`Library/Keychains`·`.claude`·`.codex`·`.gemini`)와 그 안·위를 거부 이유로 돌려준다. 입력 경로와 그 실제 경로(심볼릭 링크를 푼 경로) 둘 다의 부모 체인을 비교한다. 있는 폴더는 장치·inode 정체성으로만(대소문자를 구분하는 볼륨에서 `Work`와 `work`를 같게 보지 않음), 아직 없는 경로는 정규화한 경로 문자열(macOS는 대소문자 접음)로 비교해 대소문자·심볼릭 링크(보호 폴더 안을 가리키는 링크, `링크/..` 포함)·`/var`→`/private/var` 차이를 막는다. 홈이 링크이면 실제 홈의 상위도, 로그인 폴더가 다른 곳으로 연결돼 있으면(`~/.ssh`→다른 볼륨) 그 실제 위치의 상위도 보호한다. 모듈 경로는 git을 실행하기 전에 입력 폴더를, 그 뒤 git이 알려 준 저장소 최상위를 검사하고, 공통 AI 가져오기(`ai import --apply`)는 공통 설정을 쓰거나 CLI 로그인을 확인하기 전에 프로젝트·모듈 폴더를 검사한다. 등록·초기화·저장(`ProjectSetup.save`, 모듈 경로 포함)·`workspace_registry` 등록·CLI `project register|profile`은 `INVALID_INPUT`으로 거부한다. 규칙 전에 등록된 프로젝트는 목록에 이유와 함께 표시되고, 열기(`workspace_sessions`)는 서버 시작 전에 `INVALID_INPUT`으로, 소스 탐색(`source_explorer`, 판정 재사용은 검색·색인 한 번 안에서만)과 실행(`project_roots.require_unprotected`: 승인 때 worktree 만들기 전, 모든 실행·검증 직전, 러너 후보 만들 때 — 프로세스 시작 전)은 `POLICY_VIOLATION`으로 거부한다. 홈 폴더에서 시작한 첫 화면은 열리고 `root_problem`(저장하지 않는 파생값)을 폴더 칸 아래에 보여 준다. `devroster app --root`의 소스 폴더가 보호 폴더이면 `remember_root`하지 않는다(external 설정 폴더는 소스 폴더로 판정).

**신뢰하지 않는 저장소(T-30 4단계, D-32).** DevRoster가 Codex CLI를 실행하는 방식(`--sandbox`)으로는 작업 폴더 밖 파일 읽기를 제한하지 않는다(읽기 차단 permission profile은 `--sandbox`와 함께 쓸 수 없어 T-92에서 실험). 프로젝트 설정 `untrusted_repository`(개발·검증 단계 체크박스 `untrusted-repository`, 기본 꺼짐)를 켜면 그 프로젝트의 작업용 Codex 호출을 모두 뺀다. 켰을 때만 프로필에 `repository_trust={"untrusted": true}`를 넣어(끄면 키를 지움) 기존 프로필 digest는 바뀌지 않는다. 저장에 값이 없으면 유지, bool이 아니면 거부, 켜 둔 AI 도구가 Codex뿐이면 저장 경고(`CODEX_ONLY`). 판정은 [repository_trust.py](../agent_dev/adapters/repository_trust.py) 한 곳이다: `TrustScope`(실행 DB·`project_id`·snapshot 값)로 `effective_untrusted` = snapshot 표시 **또는** 최신 프로필 표시(읽기 전용 열기, 판독 실패는 표시로 봄, Studio는 DB가 없으면 꺼짐). 그래서 승인 뒤 켜면 다음 호출부터 적용되고, 표시된 채 승인한 작업은 나중에 꺼도 계속 빠진다. 호출 직전 판정 위치: `workflow_runtime`이 `attach`로 `RunnerRegistry.provider_gate`(단계·재시도·후보 전환·교차 검토, 남은 후보가 없으면 `RepositoryTrustRefused` = `POLICY_VIOLATION` 고정 문구)와 `CliRunnerAdapter.trust_gate`(재시작 포함 프로세스 시작 전 마지막 방어선)를 건다. `cli_generate`는 grant의 `trust_scope`로 다시 판정하고 키가 없으면 Codex를 거부한다 — 드리프트 검토(`drift_check.reviewer`가 선택과 호출에 같은 범위), Studio 생성(`trusted_provider`: 기본 도구가 Codex면 다음으로 켜진 도구, 직접 고른 Codex는 409)·독립 검토(`trusted_team`: 팀에서 제외, 대기 중에 켜지면 `SKIPPED_REVIEWER` 메모 또는 남은 검토자가 없으면 거부 이유 그대로), 납품 문서 초안(`handoff_trust_scope`: 인계 계획의 snapshot과 실행 프로젝트). 승인 때 `check_snapshot_inputs`가 작업별 override의 `repository_trust`와 형식 위반 프로필 값을 거부하고, CLI `project profile`도 형식을 검사한다. 승인 미리보기 `trust_warning`(웹 `plan.approve`·`task.quick` 미리보기는 `approval_prices.trust_preview`, 터미널·메신저 승인 결과는 `approved_warning`)은 경고만 하고 승인을 막지 않으며, 실행할 수 없는 단계 이름(Codex 고정 단계, 필요한 권한을 가진 다른 켜진 도구가 없는 단계)을 함께 보여 준다. 로그인·진단은 영향받지 않는다. 비밀 이름 차단 규칙이 있는 Claude·Gemini와 API 도구는 그대로 쓴다.

**자식 프로세스 환경.** 프로젝트 설정에서 오는 명령의 환경변수와 제한 시간은 [exec_policy.py](../agent_dev/domain/exec_policy.py)의 표 하나로 정하고 [process_launcher.py](../agent_dev/adapters/process_launcher.py)가 적용한다. 훅은 시스템 기본값만, stdio MCP는 기본값·프록시·인증서와 연결에 등록한 값, 검증 명령과 Claude 코드 역할의 프로젝트 점검(`check_server`)과 미리보기는 기본값·툴체인(`JAVA_HOME`, `GOPATH` 등)·프록시·앱 전용 CLI 홈과 프로젝트가 승인한 환경변수(`environment_keys`)만 받는다. 셸의 나머지 값(클라우드 키, 토큰)은 넘기지 않는다. git은 사용자의 인증 도구가 필요해 전체 환경을 쓰되 `GIT_TERMINAL_PROMPT=0`과 300초 제한을 둔다. AI CLI 자체의 환경은 아직 바꾸지 않았다. 단일 `root` 변수가 항상 “설치 폴더” 또는 “개발 대상 저장소”를 뜻하는 것은 아니다.

### 10.2 레거시 배치 (이전 버전 작업 공간)

이전 버전은 설정을 엔진(설치) 폴더의 `config/`에, 상태 DB를 개발 대상 workspace의 `.agent-dev/state.db`에, Studio DB를 엔진 폴더의 `.agent-dev/studio/`에 나눠 두었다. 이 배치는 읽기만 지원한다. `devroster settings location plan <새 위치> --scope workspace --root <엔진 폴더>`로 external 배치로 옮기면 이후 `--root <workspace>`가 새 위치로 해석된다(§10.4의 이전 절차와 같은 복사 → 검증 → 전환, 원본 보존).

### 10.3 공통 설정과 프로젝트 설정의 현재 경계

| 설정 소유자 | 현재 저장 / 적용 |
|---|---|
| 관리폴더 | `DEVROSTER_HOME` → OS 기본 앱 위치의 `bootstrap.json.management_root` → OS 기본 앱 위치. macOS `~/Library/Application Support/DevRoster`, Windows `%APPDATA%/DevRoster`, Linux `${XDG_DATA_HOME:-~/.local/share}/devroster`. 잘못되거나 접근 불가능한 포인터는 오류 |
| CLI 로그인·내부 설정 | 앱 홈의 `cli/claude`, `cli/codex`, `cli/gemini` |
| AI 도구·API 키 | 관리폴더 `global/settings.db`(schema v2: `global_ai_versions`, `global_ai_auth`, 첫 쓰기 때 v1에서 추가형 업그레이드)와 공유 credential `credentials/shared/ai-providers.json`(0600, macOS는 값 대신 로그인 키체인 항목 이름). 실행 env는 프로젝트 키 → 공통 키 순서(공통 키는 그 키를 쓰는 러너에만)이며 snapshot·DB·응답에는 키 이름만 |
| 최근 workspace/위치 매핑 | [workspace_registry.py](../agent_dev/adapters/workspace_registry.py), [storage_registry.py](../agent_dev/adapters/storage_registry.py). 관리폴더 `app.json`을 공유하며 고정 `workspace_id`로 source/config/runtime 경로 연결 |
| 공통 기본값 | [global_settings.py](../agent_dev/adapters/global_settings.py), `global/settings.db`. AI provider/model/effort·실행 한도 기본값/상한·선택 복사할 역할 template를 revision으로 저장 |
| 프로젝트 실행 설정 | [settings_resolution.py](../agent_dev/domain/settings_resolution.py)가 항목별 공통값·프로젝트 override를 합성. `ProjectSetup.apply_global()`로 새 프로필 revision을 만들고(먼저 `apply_global_preview()`로 쓰기 없이 바뀌는 값을 계산) `configuration_provenance`에 공통 revision·digest·override·origins 기록 |
| 프로젝트 연결·권한 | canonical `tool_connections`/grants, 명시적으로 지정한 공통 연결의 불변 `shared_connection_bindings`. 비밀 원문은 별도 credential 저장소 (§11) |
| 기존 설정 항목 메타데이터 | [managed_settings.py](../agent_dev/config/managed_settings.py)는 label·저장 위치 설명 registry. 실제 경로·상속·이전은 위 모듈들이 담당 |

- 공통값 저장만으로 프로젝트가 바뀌지 않는다. 선택한 revision을 프로젝트에 **명시적으로 반영**해야 하며 기존 승인·snapshot은 유지한다. 반영하지 않은 공통 revision은 UI에 변경 안내로 표시한다.
- 프로젝트 key 누락은 상속, 빈 문자열은 명시적 값(모델의 경우 CLI 기본값), `null`은 거부한다. 필드별 합성이며 재귀 merge는 하지 않는다. 공통 상한은 프로젝트 override·기존 값에도 적용한다. 역할 template는 요청한 경우에만 복사한다.
- 저장소·허용 경로·검증 명령/gate·execute/publish 권한·환경/credential은 상속하지 않는다. 실행 범위와 인증을 공통 기본값으로 확장하지 않는다.

**공통 설정 화면의 탭·반영 대상·미리보기(T-24 K20~K22, [ADR 0009](adr/0009-settings-apply-target-and-preview-digest.md)).** [settings.html](../agent_dev/ui/assets/settings.html)은 `DevRosterUI.tabs`로 두 탭이다: **공통 기본값·연결**(`#common`: `#global`·`#prices`·`#effective`·`#connections`)과 **유지관리**(`#maintenance`: `#location`·`#worktrees`). 구역 hash로 열거나 같은 문서 앵커로 이동하면(`hashchange`) 그 구역이 든 탭을 먼저 연다. 탭을 직접 바꾸면 hash를 탭 id로 `history.replaceState`(뒤로 가기 기록을 늘리지 않음)하고, 숨기는 패널 안 포커스는 탭으로 옮긴다.
- 가격 목록(K20): 앱 전체 설정인 자동 갱신 켜기와 '지금 갱신'은 `/settings#prices`가 `/api/setup/prices`·`/api/setup/prices/refresh`로 쓴다(API는 그대로). `/setup` 개발·검증 단계는 `#setup-prices-status`에 상태(자동 갱신 켜짐/꺼짐 포함)만 읽기 전용으로 보이고 `/settings#prices`로 연결한다. 프로젝트의 직접 입력 가격표·구독형/종량제·환율은 `/setup`에 남는다.
- 반영 대상(K22): `settings_target(web, root)`([setup_web.py](../agent_dev/ui/setup_web.py)) 한 절차로 대상을 정한다. 비었으면 열린 작업 공간, 아니면 절대 경로를 resolve해 열린 작업 공간이거나 `workspace_registry.roots()`에 등록된 폴더여야 하고, 설정 위치는 서버가 고른다(`configuration_for`). 그 서비스가 해석한 소스 폴더가 요청 경로와 다르거나 폴더가 없으면 400이다. `GET /api/settings/effective?root=`·`POST /api/settings/apply-global/preview`·`POST /api/settings/apply-global`이 모두 이 절차를 쓴다. 저장 위치 이전·작업 폴더 정리는 대상 선택과 무관하게 열린 작업 공간에만 작용한다(화면 상태 `workspaceRoot`와 `targetRoot` 분리). 공통 연결 지정은 `/integrations#shared`로 옮겼고(T-24 K23) 그 화면 서버의 작업 공간에만 작용한다.
- 프로젝트 목록: `GET /api/settings/projects`는 `project_list()`의 각 행에 `pending_global`·`applied_global_revision`·`profile_version`을 붙인다(각 프로젝트의 `effective()`를 읽기만 함). 읽기에 실패한 프로젝트는 `available: false`와 `error`로 표시하고 대상 선택지에서 뺀다. 화면은 최신 공통값을 반영하지 않은 프로젝트 수와 목록('반영 대상으로 선택')을 공통 탭 위에 보인다.
- 미리보기: `ProjectSetup.apply_global_preview()`는 `apply_global()`과 같은 `_global_candidate()`(공통값 + override + 선택 시 역할 template)로 저장할 값을 만들고, `prepare()`를 메모리에서만 돌려 새 프로필을 계산한 뒤 `check_limits`로 최신 공통 상한을 검사한다. 아무것도 쓰지 않는다. 응답은 `changes`(`path`·`label`·`before`·`after`: 기본 AI 도구, 켜진 AI 도구, 그 도구의 모델·추론 강도, 실행 한도 각각, 역할 구성의 도메인·순서·세션 실행·세션 승인·추가 역할별), `workflow_regenerated`(프로필 workflow digest 비교), `warnings`(공통 AI 도구(`ai_tools`) 프로젝트의 AI 값, 공통 상한으로 낮아지는 한도), `global_revision`·`latest_global_revision`, `preview_digest`다. POST라 다른 쓰기처럼 토큰이 필요하다.
- `preview_digest`: 대상 설정 위치·프로젝트 설정 revision·`profile_version`·선택한 공통 revision·최신 공통 revision과 digest·override·template 여부·결과 프로필 digest의 digest다. `apply-global`의 `preview_digest`는 선택 필드다. 주면 서버가 같은 미리보기를 다시 계산해 다르거나 다시 계산이 거부되면(낮아진 상한 등) `STALE_VERSION`(409, "미리보기 뒤에 설정이 바뀌었습니다")으로 거부한다. 그래서 설정 revision을 바꾸지 않는 `/workflows`의 프로필 변경, 공통 상한 변경, 새 공통 revision이 미리보기 뒤에 생기면 반영되지 않는다. 주지 않으면 예전처럼 `expected_revision` 검사만 한다(기존 호출 계약 유지). 문자열이 아니면 400이다.
- 화면 흐름([settings.js](../agent_dev/ui/assets/settings.js)): '변경 미리보기' → 바뀌는 값 표(없으면 공통 revision 기록만 남는다는 안내)와 경고 → '미리보기대로 반영'(미리보기 전에는 꺼짐) → 대상 프로젝트 이름·경로를 적은 확인 대화상자(`danger: false`, 새 프로필 버전이라 Ctrl/⌘+Enter 허용) → `preview_digest`를 붙여 반영. 대상·지정 방식·값·template 체크가 바뀌면 미리보기를 지운다. `targetGen`·`inputGen` 세대로 늦게 온 effective·미리보기 응답(성공·실패 모두)을 버리고, 확인 뒤에도 세대가 그대로인지 다시 본다. 아직 반영하지 않은 항목별 지정은 대상 프로젝트별로 보관하고, 반영에 성공하면 그 프로젝트의 지정만 지운다. 409면 미리보기를 지우고 대상의 effective 값을 다시 읽은 뒤(화면의 revision도 낡았으므로) 다시 미리보기하라고 안내한다.
- 저장 위치(K21): '이전 실행'은 서버가 점검한 계획(`state.plan`)의 범위·원본·새 위치를 적은 확인 대화상자(`danger: true`)를 거치고, 확인한 계획이 그대로일 때만 `plan_id`·registry revision으로 실행한다. 점검 뒤 옮길 대상이나 새 위치를 바꾸면 계획을 버리고 실행을 끈다(다시 점검). 늦게 온 점검 응답은 `planGen`으로 버린다. '복구 실행'도 확인을 거친다(이어서 완료 `danger: false`, 되돌리기 `danger: true`). 되돌리기는 전환 뒤 새 위치에 쓰기·설정·인증 변경이 있으면 서버가 거부한다(`storage_migration.recover_move`, `rollback_required`).
- 공통 MCP 연결 구역(T-24 K23·K27, [ADR 0010](adr/0010-shared-connection-use-and-reference-targets.md)): `#connections`는 정의 등록·**새 버전 등록**·비활성화만 한다. '새 버전 등록'은 `/api/settings/global`이 주는 그 연결의 현재 정의 전체(`connections[].definition`)를 복사해 폼에서 고친 자료 범위·인증 이름만 덮어 `expected_version=row.version`으로 `/api/settings/connections`에 보낸다(ID·제공자 잠금, transport·endpoint·command·operations 등은 그대로). 409면 폼을 버리고 최신 정의에서 다시 시작하라고 안내한다. 프로젝트에서 쓰는 지정 폼은 `/integrations#shared`로 옮겼고, `#connection-bind`는 그 화면으로 가는 안내 문단(호환 앵커)으로 남았다. 등록·비활성화 성공은 toast다. 기존 `POST /api/settings/connections/bind`(X-Setup-Token)는 CLI·호환용으로 그대로다.

**프로젝트 설정 화면의 단계별 저장(T-24 K17·K19, [ADR 0008](adr/0008-setup-step-saves-and-ai-editing.md)).** 서버 계약(`/api/setup/save`, 페이로드 형식과 revision 검사)은 그대로이고 [setup.js](../agent_dev/ui/assets/setup.js)가 부분 저장을 만든다. 화면은 마지막 저장본(`state.settings`)을 들고, 단계 저장 요청은 `저장본 + 그 단계 초안`이다. 단계별 소유 필드(`STEP_COLLECT`)는 project=`name`·`project_id`·`modules`·`create_directories`, ai=`ai`·`ai_tools`·`context_policy`(+`check_auth`), roles=`roles`, guidance=`skills`, development=`verification`·`verification_scope`·`completion_mode`·`drift_gate`·`output_language`·`test_paths`·`document_paths`·`wiki_dir`·`preview_services`·`usage_policy`·`limits`·`ports`, environment=`environment`·`environment_classified`이고 diagnosis는 저장하지 않는다. 저장·검사는 보내는 단계의 입력만 하므로(폼 `noValidate`) 다른 단계의 미완성 입력이 막거나 섞이지 않는다. 성공하면 응답 전체를 새 저장본으로 삼고 저장한 단계만 다시 그린다(`STEP_RENDER`). 저장은 한 번에 하나(`state.pending`·`saveSeq`), 시작 때의 프로젝트 폴더와 다르면 늦은 응답을 버린다. 409는 초안을 두고 저장본만 다시 읽는다. 첫 등록(`profile_version` 0)은 전체를 한 번에 저장하고, 실패하면 bootstrap을 다시 읽어 실제로 저장됐으면 그 저장본을 채택한다. 모듈(ID·경로·순서)이 저장본과 다르면 project 저장은 development·guidance를 함께 보낸다고 항상 확인하고, development·guidance만 저장하려 하면 막는다. 모듈 이름 변경·삭제는 다른 단계 값을 바꾸지 않는다: 없는 모듈을 가리키는 검증·미리보기 선택은 `(없는 모듈 · 다시 선택 필요)`로 남아 저장 때 다시 고르게 하고, 없는 모듈의 스킬 저장소 연결은 숨겨 보존한다(함께 저장할 때는 화면의 모듈 열만 보내므로 저장되지 않는다). 역할 저장만 프로젝트 Workflow를 다시 만들 수 있다(다른 단계 저장은 저장본 `roles`를 그대로 보냄). `#roles`·`#ai` 주소는 그대로다.

**외부 중앙 관리와 위치 이전은 구현되어 있다.** [storage_migration.py](../agent_dev/adapters/storage_migration.py)는 `workspace`(프로젝트 설정/DB/credential/cache, cache는 `CACHE_DIRS`의 `design-references`·`integration-artifacts`·`source-graphs`·`design-approvals`·`design-assets`)와 `management`(registry/global DB/관리폴더 내부 projects/credential/CLI 홈) scope를 분리한다. `DEVROSTER_HOME`만 변경하는 것은 기존 자료를 이전하는 작업과 다르다.

| CLI | 책임 |
|---|---|
| `devroster settings location show --root PROJECT` | 관리폴더·선택 프로젝트의 실제 저장 위치 표시 |
| `devroster settings location plan DEST --scope workspace --root PROJECT` | 실행/lease·경로 중첩·공간·snapshot 경로 사전 점검과 이전 계획 |
| `devroster settings location plan DEST --scope management` | 관리폴더 전체 이전 점검. 명시적 `DEVROSTER_HOME` 지정 시 거부 |
| `devroster settings location apply PLAN_ID --root PROJECT` | registry revision·정지 조건 재검사 → SQLite backup API/파일 복사 → digest·무결성 검증 → registry/bootstrap 전환 |
| `devroster settings location recover PLAN_ID --action resume` | journal 기준 중단된 이전 재개 |
| `devroster settings location recover PLAN_ID --action rollback` | 전환 이후 새 위치의 쓰기·설정·인증 변경이 없을 때만 포인터 되돌림 |

이전 journal은 `planned → copying → verified → switched → completed`를 기록하고 실패/복구 상태를 구분한다. 원본은 삭제하지 않는다. 전환 후 변경이 있으면 rollback을 거부하고 `rollback_required`로 표시하여 현재 자료를 보존하는 역방향 이전을 요구한다. 관리폴더 이전 뒤 웹·CLI·앱을 다시 연다. 레거시 배치(§10.2)는 `--root <엔진 폴더>`로 계획해야 Studio DB·설정이 함께 잡힌다. 명령 진입점은 [setup_cli.py](../agent_dev/adapters/setup_cli.py), 사용자 절차는 [설정 가이드 §7](setup-user-guide.md#7-공통-설정과-저장-위치)·[재사용 가이드](reuse.md)의 “설정 위치를 소스와 분리하기”를 따른다.

### 10.4 백업·복원

[backup.py](../agent_dev/adapters/backup.py)/[backup_capture.py](../agent_dev/adapters/backup_capture.py)는 portable·external workspace의 허용 목록·정지/소유권 조건·DB 무결성·파일 digest를 검사한다. `physical_sources()`가 external 설정 폴더의 canonical/Studio DB와 cache를 읽되 bundle 안에는 기존 `.agent-dev/state.db`, `.agent-dev/studio/studio.db`, `.agent-dev/integration-artifacts/...` 등 논리 경로로 저장한다. canonical v1~v4를 검사하며 v4 bundle은 두 v4 테이블 모두 필수다. 위키 revision/동결 입력은 DB에 보존되며 `docs/wiki/` Markdown 자체는 현재 파일 허용 목록에 없다.

확정 디자인(T-28)은 `.agent-dev/design-approvals/<64hex>.json`과 `.agent-dev/design-assets/<64hex>.<png|jpg|webp|html>` 논리 경로로 담는다(`_approved_designs`). 기록은 1MB 이하, `trust: untrusted_data`, 파일 이름 = `id` = 나머지 내용의 digest여야 하고, 구조 읽기마다 같은 bundle의 `integration-artifacts` 캐시와 내용이 맞아야 한다(출처 증명, 잘린 내용은 앞부분 일치). 자산은 읽기 전에 크기(5MB)를 보고, 이름의 sha256·형식 서명·크기를 다시 계산한다. 어느 프로필 버전이든 `approved_designs`에 든 기록은 반드시 있어야 한다(이전 프로필을 고정한 인계·실행이 있을 수 있어서). 어떤 기록도 가리키지 않는 자산(중단된 확정)은 백업을 만들 때 빼고, 그런 자산이 든 bundle은 복원 때 거부한다. 해시는 무결성 증명일 뿐이고, 사용자가 확정했다는 근거는 프로필 revision(`ProfileRevised`)과 기록 자체다. format 1 bundle에는 이 두 폴더를 넣을 수 없다. 이미지 자산은 복원 때 비밀값 문자열 검사에서 빼고(해시·서명으로 검사), HTML 자산은 검사한다.

소스 저장소·worktree·의존성·비공개 환경값·OAuth/공통 credential·미등록 캐시는 백업 대상이 아니다. 프로젝트 bundle은 관리폴더 전체나 `global/settings.db`의 백업이 아니다. marker의 `workspace_id`·`source_root`·`runtime_root`를 제거하며 복원 시에도 다시 제거한다.

복원은 새 프로젝트 로컬 portable workspace를 만든다. 실행·게시·승인을 해제하고, 공통 MCP 연결은 `shared` 실행 metadata를 제거한 비활성 프로젝트 전용 연결로 만든다. 보존된 snapshot·출처/연결 binding 이력을 활성 권한으로 해석하지 않는다. 원래 registry·source·credential 폴더를 연결하지 않으며, 프로젝트 경로 재바인딩과 인증/도구 재확인이 필요하다. 관리폴더 전체의 위치 이전(§10.3)은 이 프로젝트 bundle 복원과 별도다. 운영 절차는 [재사용 가이드](reuse.md), [운영 가이드](operations.md)를 따른다.

<a id="safety"></a>
## 11. 동시성·격리·오류 처리

| 경계 | 현재 보호 장치 | 주요 소스 |
|---|---|---|
| 중복 명령 | request key와 요청 digest 결합. 같은 키·다른 입력 거부, 완료 결과 재사용 | [safety.py](../agent_dev/adapters/state/sqlite/safety.py) |
| 실행 소유권 | task/repository lease, 만료·heartbeat·단조 fencing token 검사. 실행 중에는 snapshot에 든 저장소만 잠근다 | `ExecutionSafety`, `WorkflowRepository.assert_lease()` |
| 실행 복구 | 중단 attempt 기록·재진입, 외부 부작용은 작업 key/기존 PR 조회로 복구. 외부 호출의 exactly-once 보장은 없음 | `safety.py`, `publishing.py` |
| 알림 | 상태 변경과 outbox 등록을 트랜잭션에 묶고 전달 재시도. Discord 전송 어댑터 분리 | [notifications.py](../agent_dev/adapters/notifications.py), `notification_outbox` |
| 소스 격리 | task별 owned worktree, 경로·repository 소유권 검사, 허용된 sibling worktree만 추가. 인계 모듈 task는 그 저장소 worktree만 만든다. worktree 준비 때 원본의 설치된 의존성(`node_modules`)을 링크하고 git에서 숨긴다(`.gitignore`의 `node_modules/`가 링크를 거르지 못하면 `info/exclude`에 `/node_modules` 추가). 링크 도우미(`DEPENDENCY_DIRS`·`is_link`·`link_dependencies`)는 무시 파일 감시와 순환 import 없이 함께 쓰도록 [dependency_links.py](../agent_dev/adapters/dependency_links.py)에 둔다 | [worktrees.py](../agent_dev/adapters/worktrees.py), [dependency_links.py](../agent_dev/adapters/dependency_links.py), `validate_snapshot_paths()` |
| 역할 쓰기 | planner/설계/QA/security/reviewer는 읽기 전용. 개발 역할은 code, test-automation/tech-writer는 구조화된 변경 제안을 호스트가 검증·적용 | [role_policy.py](../agent_dev/domain/role_policy.py), [role_execution.py](../agent_dev/adapters/role_execution.py) |
| 쓰기 감시 | project/module/node/test/docs 정책 교집합, 실행 전후 Git tracked/untracked 파일 관측, 경로 이탈·symlink 검사. 경로 항목은 폴더/파일 접두사 또는 파일 이름 패턴(`*.test.*`처럼 `/` 없는 패턴은 파일 이름만 비교). 이 감시의 모든 git 호출과 `worktrees`의 역할 뒤 변경 판정 git 호출(`changed_repositories`·증거 요약)은 `-c core.fsmonitor=false`로 실행한다(역할이 공유 설정에 넣은 fsmonitor 명령이 실행되지 않게). 노드 실행 전 캡처(`phase_catalog.role_before`)는 `capture(..., ignored=True)`로 Git이 무시하는 부분(`IGNORED` 키, T-31)을 함께 만든다: 작업 폴더 무시 항목(`ls-files --others --ignored --directory`, `dist/`는 한 항목), 원본 저장소에서 연결한 `node_modules`(패키지 키 단위, 키 최상위의 루트 식별자 포함), Git 내부(작업 폴더 `.git` 파일, 공통 Git 폴더 `hooks/`·`info/`(`exclude` 제외)·`config`·작업 폴더 관리 파일과 중첩 include, git 명령 없이 파일만 읽음). 지문은 `lstat` 필드(링크는 따라가지 않음, POSIX는 ctime 포함)에 첫 캡처 2초 전 이후 바뀐 파일과 Windows의 모든 파일은 내용 해시를 더하고, 캐시는 쓰지 않는다. `enforce()`는 추적 파일보다 먼저 Git 내부를 git 명령 전에 비교해 거부하고(`.git` 파일은 되돌림), 새로 생기거나 바뀐 작업 폴더 무시 항목은 지우며(POSIX `dir_fd` 상대 삭제, Windows는 작업 폴더 안에서 단계마다 `lstat` 재확인), 공유 의존성 변경은 거부(캐시 하위 폴더는 POSIX에서 지움), 민감·시작 파일 이름(`sensitive_paths.secret_relative()`, 실행 환경 밖 `*.pth`·`sitecustomize.py`, `.husky/_/`, 중첩 `.git`)은 지우고 거부, 의존성 링크는 다시 만든다(`IgnoredChangesRefused`). 저장소마다 20만 항목을 넘으면 `IgnoredWalkTooLarge`로 멈춘다(실행 전이면 AI 호출 전). `phase_catalog`는 거부를 `IgnoredChangesHeld`로 남기고, `recover_interrupted` 맨 앞의 `settle_held_ignored`([attempt_recovery.py](../agent_dev/adapters/attempt_recovery.py))가 오염이 남아 있으면(공유 의존성은 폴더를 다시 만들지 않음, Git 항목은 실행 전 지문과 다름) AI 호출 전에 다시 거부한다. 풀리면 `IgnoredChangesResolved`. 기준선 저장 실패는 이벤트만 남기지 않고 `POLICY_VIOLATION`으로 역할을 실행하지 않는다. 기준선 파일에는 그 구간을 판정할 정책·모듈·노드를 함께 쓰고(`direct_policy` 하나로: 노드 직접 검사와 같은 정책, 구조화 역할은 readonly, 역할 세션(`<시도>-session`)은 노드 정책 합집합, 형식 복구 직전에 저장하는 `<시도>-repair`는 readonly), 저장 순서는 `AttemptBaselineSaved` 이벤트 version으로 남긴다. 노드 `_enforce`는 통과·거부 모두 `<시도>`와 `<시도>-repair`에 `AttemptChangesChecked`를 남긴다. 확인되지 않은 시도(T-31 2단계, D5: 호출 단위 거부·시간 초과·오류·형식 복구 거부로 `_enforce`에 못 간 경우)는 `recover_interrupted`에서 `settle_held_ignored` 다음의 `settle_unchecked`가 정리한다: 마지막으로 확인된 기준선 뒤의 미확인 기준선 사슬(실행 중 시도 제외)에서 무시 파일은 사슬 첫 기준선 → 지금을 한 번 판정하고(`judge_ignored`, Git 먼저, 이미 해결된 공유 의존성 보류 키는 다시 보류하지 않음), 추적 파일은 구간별(기준선 i 캡처 → i+1 캡처, 마지막은 지금)로 기준선 i의 정책·모듈로 `refused_between`이 판정해 최신 구간부터 `RefusedChangesHeld`로 남긴다. 바로 뒤 `discard_refused`가 각 구간 시작으로 되돌리고 사본은 기준선 키 단위 `.attempts/<기준선 키>-refused`에 둔다. 처리한 기준선마다 `AttemptChangesChecked{source:"recovery", parts}`. 중단(interrupted) 시도의 추적 파일은 기존 `INTERRUPTED_CHANGES` 흐름이 맡고(`parts:["ignored"]`), `-session` 기준선만 있는 중단도 검사한다 | `role_execution.capture()/enforce()/judge_ignored()/refused_between()`, `role_policy.path_matches()`, [ignored_watch.py](../agent_dev/adapters/ignored_watch.py) `snapshot()/check_git()/settle()/still_held()`, [attempt_recovery.py](../agent_dev/adapters/attempt_recovery.py) `settle_held_ignored()/settle_unchecked()` |
| 프로세스 | timeout·출력량 제한·취소·프로세스 그룹 소유권. owned POSIX 자식은 `waitid(...WNOWAIT)` 관측 후 정리하여 재사용 PID 신호 방지(그룹 고정은 하위 모듈 `process_group`). AI CLI는 `runners/process.run_cli`(러너는 `launch`)로만 시작한다: 리스 유무와 상관없이 새 세션(Windows는 Job), 시작 직전에 잡은 기한 하나가 등록부 기록·stdin 프롬프트·읽기·종료 대기를 덮고, 읽는 중에 출력을 묶는다(stdout 64MiB, stderr 꼬리 256KiB, 실시간 로그 줄 상한을 넘는 줄은 원문 대신 고정 안내). 정상 종료 뒤에도 그룹·Job을 끝내고(실행 중이면 SIGTERM → 5초 → 고정 SIGKILL), 정리를 증명하지 못하거나 등록부에 쓰지 못하면 결과를 쓰지 않고 멈춘다. 등록부([process_registry.py](../agent_dev/storage/process_registry.py))는 기록·조회만 하고 신호를 보내지 않는다. 항목마다 OS 시작 시각(`start`: macOS `proc_pidinfo`, Linux `boot_id`와 `/proc/<pid>/stat` 22번째 값, Windows `GetProcessTimes`)을 남겨 같은 값일 때만 자기 프로세스로 본다(T-95). exec로 다시 실행된 프로세스도 그대로 인정하고, 끝난 프로세스·좀비·다른 프로세스가 받은 PID는 `active()` 결과와 파일에서 지운다. 시작 시각을 읽지 못하거나 기록이 없는 옛 항목은 남기되 `confirmed: false`로 돌려준다. 저장 위치 이전 점검(`storage_migration._active_processes`)도 같은 판정(`entry_state`)을 써서 재사용된 PID는 이전을 막지 않고, 식별하지 못한 항목은 막는다. Windows 생존 확인은 `os.kill(pid, 0)`(Windows에서는 `CTRL_C_EVENT`) 대신 `process_group.parent_alive`를 쓴다. CLI 실행 파일은 절대 경로 설정이거나 PATH의 절대 경로 항목에서 찾은 절대 경로로 고정한다(상대 경로·빈 항목·현재 폴더 제외). 감시 프로세스 `process_guard`는 신호 처리기를 `Popen` 전에 등록하고, 직접 자식이 먼저 끝나도 명령 그룹을 끝낸다(SIGTERM → 2초 → 고정 SIGKILL). 리스 모드 외에 부모 감시 모드(`--parent`만, 시작 결과 상태 채널 `--status-fd`, 대기 항목 `--record`)가 있어, 확인 명령(`check_server`)과 최종 검증 게이트는 `run_bounded(watch_parent=True, record_dir=...)`로 돌아 DevRoster나 확인 서버가 죽으면 함께 끝난다. `CliRunnerAdapter`는 역할 범위 검사(`enforce`) 전에 확인 명령 대기 항목이 모두 지워질 때까지 기다리고, 남으면 결과를 쓰지 않는다 | [bounded_process.py](../agent_dev/adapters/bounded_process.py), [stdio_transport.py](../agent_dev/adapters/stdio_transport.py), [process_group.py](../agent_dev/adapters/process_group.py), [process_guard.py](../agent_dev/adapters/process_guard.py), [runners/process.py](../agent_dev/runners/process.py) |
| HTTP | loopback 바인딩, 브라우저 세션 쿠키(아래), Host/Origin/Sec-Fetch 검사, 인스턴스 쓰기 토큰, 파라미터/본문 크기 제한, CSP·정형 오류 | [session.py](../agent_dev/ui/session.py), [local_server.py](../agent_dev/ui/local_server.py), [local_web.py](../agent_dev/ui/local_web.py), [studio_server.py](../agent_dev/ui/studio_server.py) |
| 비밀값 | `CredentialStore.resolve()`가 실행 시에만 `project:<KEY>` 또는 `shared:<connection_id>:<KEY>`를 해석. workspace ID·선택적 resource binding을 검사하고 비공개 파일(0600)에서 읽음. 공통 연결 값은 [os_vault.py](../agent_dev/adapters/os_vault.py)를 거쳐 OS 보안 저장소(macOS 키체인, Windows DPAPI는 선택)에 두고, 넣지 못하면 파일에 둠. 프로세스별 환경 선택·결과/로그 redaction, snapshot/DB/내보내기/event에 원시 인증값을 넣지 않음. 가리기 목록은 `secrets.registered_secrets`(셸·`.env`의 비밀 이름 값, 프로젝트 값, 공유 값). 프로젝트 값은 환경변수 파일의 `settings`(일반 설정으로 표시한 이름, T-27)를 빼고 넣는다. `settings`가 없는 파일은 분류 전이라 모두 넣는다(이전과 같음). 일반 설정으로 둘 수 없는 이름·값은 `project_setup.validate_settings`가 거부한다. OS 저장소에서 읽지 못한 값은 목록에서 빠지므로 `secrets.unreadable_values`가 이름을 모으고, 밖으로 나가거나 저장되는 입구(작업 실행, 게시, Studio 생성·검토, 드리프트 검사, 외부 연결 저장, 소스 캡처, 백업, Studio 인계, 납품 문서, 확정 디자인 지정)는 `require_readable`/`strict_secrets`로 다시 입력할 때까지 거부하고, 슬랙은 고정 안내만 보낸다. 화면은 `/api/app/status`의 `secrets_incomplete` 플래그로 경고, 이름은 `devroster doctor`의 `secret_masking`에만(D-20). 보내기 직전 가리기(T-27 2/2): `secrets.boundary`가 같은 읽기에서 확인한 목록에서 보낼 때 가리지 않는 값(분류 전 파일의 비밀 이름이 아닌 값, 인증에 쓰이는 이름 제외, 비밀값과 같은 문자열 제외)을 빼고 실행·작업이 고정한 인증값을 더한다. 러너는 이 목록(`mask_secrets`)으로 프롬프트만 가리고(`content.outbound_text`: JSON 문자열·키·문자열 속 JSON, 키가 겹치면 거부) 작업 정의·경로·범위는 원본을 쓴다. 드리프트 검토 입력 전체(ID 제외, ID·경로·모듈 이름에 비밀값이 있으면 거부), 커밋 제목(`DevRoster-Task` trailer 제외)·PR 본문, 납품 초안 입력도 이 목록으로 가린다. 러너·납품 초안은 요청마다 목록을 다시 읽는다. GitHub 게시는 작업 번호·브랜치·원격·모듈 이름과 각 push URL(`ls-remote`)에 없는 커밋 메시지를 검사해 거부한다. 가리기(`content._mask_text`, 저장용 `redact`도 같은 방식)는 원본 글에서 원문·JSON 이스케이프 표기(글 전체의 이스케이프를 풀어 위치 대응)·이스케이프 든 문자열 리터럴(재귀)을 한 번에 찾아 겹친 범위를 합쳐 한 번만 바꾼다. 자를 때는 `content.cut`으로 값 중간을 피한다. Studio 생성·독립 검토는 입력에 이 목록의 값이 있으면 보내지 않는다(`studio_generation.outbound_guard`, 큐에 넣을 때 409). 분류 전 프로젝트는 `/api/app/status`의 `environment_unclassified`로 화면 위 안내 | [credential_store.py](../agent_dev/adapters/credential_store.py), [environment.py](../agent_dev/adapters/environment.py), [secrets.py](../agent_dev/adapters/secrets.py) |
| 설정 신뢰(덮는 것) | 저장소와 함께 받은 `.agent-dev` 설정은 사용자가 이 컴퓨터에서 검토·신뢰하기 전에는 그 설정의 명령·연결을 쓰지 않는다. 신뢰는 ① state DB 식별자(경로·장치·inode, Linux는 생성 시각) ② DB 밖에서 폴더와 함께 오는 메신저·환경 파일의 digest(DevRoster 밖에서 바뀌면 신뢰 해제, DB가 없거나 새로 만든 폴더의 기존 파일은 검토 전) ③ 승인 시점에 사용자가 본 목록의 digest(목록을 본 뒤 바뀌면 `STALE_VERSION`, 못 읽은 부분이 있으면 승인 불가)에 묶인다. 막는 곳: 작업 승인·실행·검증, Studio 생성, 프로젝트 CLI 로그인 확인, 프로젝트 MCP 연결(stdio·원격), 미리보기, 알림 발송, 슬랙 리스너 시작·매 조회, 공통 AI 도구 전환(§10.1) | [workspace_trust.py](../agent_dev/adapters/workspace_trust.py), [trust_outside.py](../agent_dev/adapters/trust_outside.py), [trust_review.py](../agent_dev/adapters/trust_review.py), [trust_approvals.py](../agent_dev/adapters/trust_approvals.py) |
| 설정 신뢰(덮지 않는 것) | 저장소 **코드**와 그 안의 파일을 AI 도구가 읽는 것(신뢰하지 않는 저장소 `repository_trust`, 비밀 파일 차단 T-30), 훅·stdio MCP 실행 명령(각각 별도 digest 승인·실행 확인), 신뢰 뒤 DB 안 설정 내용의 변경(같은 DB 파일이면 신뢰 유지, D1), 실행 파일의 **내용**이 바뀌는 것, 이미 시작한 단일 러너 호출(다음 신뢰 검사 지점에서 멈춤), 사용자가 직접 정한 프로젝트 환경변수(이름으로 거르지 않고 검토 목록에 표시만, D7). Gemini 작업 폴더 쪽 `.env`는 신뢰와 별개로 러너가 막는다(§8) | [repository_trust.py](../agent_dev/adapters/repository_trust.py), [ai_hooks.py](../agent_dev/adapters/ai_hooks.py), [integrations.py](../agent_dev/adapters/integrations.py), [gemini_env.py](../agent_dev/runners/gemini_env.py) |
| 프롬프트 인젝션 경계(T-49) | 저장소·작업 정의·이전 단계·도구 결과 등 AI 프롬프트로 들어가는 외부 텍스트는 데이터일 뿐, 권한(쓰기 범위·도구·권한 모드·샌드박스·추가 디렉터리·MCP·승인·검증·민감 경로 규칙)은 승인 스냅샷·요청 capability·고정 코드에서만 정한다. 저장된 기록에서 실행 인수로 가는 유일한 값인 이어하기 대화 ID는 형식(`domain/session_ids`)을 입구·DB 출구·실행 직전에 확인하고, 형식 복구 호출은 읽기 전용으로 돈다. 회귀는 실행 시점 권한 지문(argv·전체 환경·설정 파일)을 깨끗한/인젝션 입력으로 비교해 고정한다. 2단계(경로별)는 남은 프롬프트 입력 경로마다 사례 하나씩(이전 단계·drift·Studio·인계 폴더·스킬 경로 등, 다른 테스트가 이미 고정한 경로는 docstring에 대응표), 실제 실행 경로는 러너 없이 `runtime.execute`가 프로필 CLI 러너를 직접 만들어 `process.run_cli`까지 간다: 형식이 틀린 저장 대화 ID가 더 최근 기록으로 있어도 CLI에 `--resume`/`exec resume`으로 닿지 않고, 형식이 맞는 ID는 정확히 그 값으로 이어간다(이어하기 전 구간). 가짜 CLI는 제공자별 실제 출력 형태를 내고, Gemini 중앙 관리 정책 폴더 위치는 `gemini_cli.central_policy_dirs()` 한 곳에서 정해 시험이 작업 폴더 밖 빈 폴더로 바꾼다 | [session_ids.py](../agent_dev/domain/session_ids.py), [test_prompt_injection.py](../tests/test_prompt_injection.py), [test_prompt_injection_paths.py](../tests/test_prompt_injection_paths.py), [test_prompt_injection_runs.py](../tests/test_prompt_injection_runs.py), [injection_fixtures.py](../tests/injection_fixtures.py) |
| 파일 잠금 | `core.io.locked(path, timeout=None)`: `timeout` 없이 부르면 두 플랫폼 모두 잠금을 얻을 때까지 기다린다(POSIX `flock(LOCK_EX)`, Windows는 `LK_NBLCK`을 최대 0.5초 간격으로 반복 — 예전 `LK_LOCK`은 약 10초 뒤 `OSError`였다). 유한 `timeout`이면 두 플랫폼 모두 비차단 시도를 반복하다 기한 뒤 `TimeoutError`(T-39 실행 등록부). 경합 판별(`contended`: `EAGAIN`·`EWOULDBLOCK`·`EACCES`·`EDEADLK`)은 두 대기가 함께 쓰고, 그 밖의 오류는 바로 올린다. 잠금을 쥔 채 멈춘 프로세스가 있으면 기다림도 끝나지 않는다(프로세스가 끝나면 OS가 푼다). `read_regular_file(path, limit, follow_links=)`는 FIFO·장치에서 멈추지 않고 일반 파일만 상한까지 읽는다(신뢰 판독·Gemini `.env`·로그인 판정) | [io.py](../agent_dev/core/io.py) |

**브라우저 세션.** loopback 포트에는 같은 컴퓨터의 다른 프로그램과 다른 사용자도 접속할 수 있고, Host·Origin 검사는 헤더를 직접 넣는 로컬 프로그램을 막지 못한다. 그래서 `LocalHTTPServer`가 모든 handler를 [session.py](../agent_dev/ui/session.py)의 `guarded()`로 감싸 세션 쿠키가 있는 요청만 통과시킨다. 비밀값은 프로세스마다 새로 만들어 메모리에만 두고, 쿠키(`devroster_session_<포트>`, `HttpOnly; SameSite=Strict`)는 `/launch?key=<한 번 쓰는 키>&next=<화면>`으로만 발급한다. 키는 앱이 직접 브라우저를 열 때 만들거나(주소를 명령줄에 넣지 않으려고 관리 폴더의 0600 파일을 거쳐 연다), 터미널 실행에서 `직접 열기` 주소로 출력한다. 브라우저가 그 파일을 읽지 못해(샌드박스 브라우저, `.html`이 다른 프로그램에 연결된 경우) 8초 안에 키가 쓰이지 않으면 주소를 직접 넘겨 다시 연다. 이때와 WSL에서는 한 번 쓰는 키가 브라우저 명령줄에 잠깐 보인다. 패키징된 앱은 키를 출력하지 않는다. 이미 실행 중인 앱을 다시 여는 두 번째 프로세스는 관리 폴더 `launch/`에 10분짜리 ticket 파일(이름은 키의 해시)을 두고, 실행 중인 서버가 한 번 쓰고 지운다. 세션 없이 응답하는 것은 정적 파일(`.css`·`.js`·`.svg`·`.ico`·`.png`·`.woff2`, 데이터 없음), `GET /api/app/status`(실행 중인 앱을 찾는 데 쓰는 boolean 값), OAuth callback(자체 `state`로 보호)뿐이다. 그 밖의 화면 요청은 403 안내 화면, API 요청은 403 `session_required`를 받는다. 앱이 다른 프로젝트용으로 여는 서버([workspace_sessions.py](../agent_dev/ui/workspace_sessions.py))는 같은 프로세스의 비밀값을 쓰므로 같은 쿠키로 열린다. 한계: 브라우저는 쿠키를 포트로 구분하지 않으므로, 같은 컴퓨터의 다른 사용자가 `127.0.0.1`의 다른 포트에 서버를 띄우고 사용자가 같은 브라우저로 그 주소를 열면 쿠키가 그 서버에 전달된다. 기존 Host/Origin/Sec-Fetch 검사와 쓰기 토큰은 그대로 둔다.

검증 실행은 shell 문자열 대신 argv 배열과 등록 worktree 안의 cwd를 사용한다. timeout은 `124`, 실행 파일 없음은 `127`, 출력 한도 초과는 `125`, 정리 능력을 증명할 수 없는 `CAPABILITY_UNAVAILABLE`는 `126` 근거로 남긴다. 다른 도메인 오류까지 성공/일반 검증 실패로 바꾸지 않는다.

`verification.scope=changed`는 변경 없는 저장소의 gate에 명시적 skip 근거를 남길 수 있다. 이 경우 실행하지 않은 테스트를 실제 실행 성공으로 해석하면 안 된다. 필수 gate 누락, 검증 중 소스 또는 Git revision 변경은 실패 조건이다. 최종 검증뿐 아니라 워크플로 중간 검증 노드(`phase_catalog.verify_node`)도 같다(`source_unchanged`·`commit_unchanged`). 테스트 먼저 프리셋의 red check(`expect: fail`)는 이 두 무결성 실패를 '예상한 실패'로 넘기지 않고 `VERIFICATION_CHANGED_SOURCE`로 막는다. 등록 테스트 보고서·pytest attestation과 임의 stdout 성공 문자열도 구분한다.

<a id="studio"></a>
## 12. Studio와 개발 인계

| 구성 | 책임 |
|---|---|
| `application.Studio` | 기획서·명세 revision, 화면 목업, 요소 코멘트(수정 요청·참고, 일괄 처리 `process_comments`, 종류 변경 `set_comment_kind`), 화면 승인, 목업 스타일 변경(`mock_style`), bundle 구성 |
| `StudioStore` | 별도 SQLite의 projects/specs/mocks/comments/comment_kinds/approvals/jobs/leases/events. `comment_kinds`에는 참고 의견만 적고 줄이 없으면 수정 요청(T-17 이전 의견 포함). DB 버전 1 그대로, 이 표가 없는 DB·백업도 읽는다 |
| `StudioJobs` | [studio_generation.py](../agent_dev/adapters/studio_generation.py)의 비동기 CLI/API 생성, job lease·heartbeat·취소·복구 |
| 개발 인계 | [studio_handoff.py](../agent_dev/adapters/studio_handoff.py)의 preview/commit. digest·revision·승인 화면·미해결 수정 요청·활성 job(아래 인계 준비 판단)·대상 프로필 재검사. 열린 참고 의견은 정렬해 `source.notes`(있을 때만, 없으면 digest 그대로)와 설계 문서의 "Studio reference notes"에 고정 문구(요구사항 아님)와 JSON 한 덩어리로 넣는다(비밀값을 먼저 가린 뒤 백틱·`<` 이스케이프). 목업에 `style`이 있으면 설계 문서의 "Studio mock snapshot"과 ZIP의 `development-handoff.md` "확정 목업" 절 앞에 검토용 미리보기 모양이지 추가 범위가 아니라는 고정 문구(ZIP은 `application.studio.MOCK_STYLE_NOTE`, 설계 문서는 같은 뜻의 영어 한 줄)를 넣는다. `style`이 없으면 두 문서 모두 이전과 같다 |
| 인계 준비 판단(T-24 K15, [ADR 0007](adr/0007-handoff-readiness-and-studio-address.md)) | [handoff_readiness.py](../agent_dev/domain/handoff_readiness.py)의 순수 함수 `conditions()`가 Studio 원본 조건을 조건별 `{key, label, ok, detail, code, message}`로 돌려준다: 최신 명세·목업(프로젝트 포인터 = 최신 revision), 명세 확정·목업 있음, 목업 `spec_revision` = 명세 revision, 명세·목업 화면 범위(빈·중복 ID 없음, 두 집합 일치), 모든 화면 확정, 화면 확정 근거(digest), 미해결 수정 요청 없음, 진행 중 생성 없음, `findings`를 넘기면 독립 검토 모든 관점의 열린 high 지적 없음(`spec_review.blocking(..., 'handoff')`). `registration=True`일 때만 payload 해시·요구사항 ID·수용 기준 형식을 더 본다. 세 곳이 같은 함수를 쓴다: 인계 등록 `studio_handoff._read_bundle`(첫 실패 조건의 `code`·`message`로 이전과 같은 오류, 검토 지적은 따로 `review_gate`; traceability도 `_read_bundle`을 쓰므로 여기에는 검토 지적을 넣지 않는다), 확정 인계 ZIP `Studio.bundle(final=True)`(자기 트랜잭션에서 `StudioStore.handoff_conditions`로 다시 판단, 열린 심각 지적도 409), Studio 화면(`StudioStore.detail()`이 같은 읽기 트랜잭션에서 계산한 `handoff_readiness` = `key`·`label`·`ok`·`detail`; 명세 전·생성 중에도 예외 없이 조건별 실패). 일반 명세 ZIP(`final=False`)은 검사하지 않는다 |
| 인계 대상 표시(T-24 K15) | `GET /api/studio/project` 응답에 `handoff_targets`(`[{project_id, import_id}]`, `studio_handoff.handoff_targets`: 이 Studio 프로젝트를 등록한 개발 프로젝트별 최신 인계)를 붙인다. 설계·계획 승인 상태는 담지 않는다. 화면은 인계 단계표(Studio 확정 → 인계 초안 등록 → 개발 설계 승인 → 계획 승인 → 실행; 대상·저장 위치·할 일)에 '등록됨'과 대상 프로젝트 `/home?project_id=` 링크만 보인다. 인계 단계 배지와 `#download-handoff`·`#prepare-development`는 `handoff_readiness`가 모두 `ok`일 때만 열린다 |
| 확정 디자인(T-28 3/4) | 이 Studio 화면에 연결된 확정 디자인을 Studio 화면에 보여 주고(작업 공간 프로젝트 프로필 기준), 개발 인계(선택한 대상 프로젝트 프로필 기준)와 인계 ZIP(작업 공간 프로젝트 프로필 기준)에 고정 필드로 넘긴다. 연결이 없으면 인계 preview·bundle digest와 ZIP 데이터 항목이 이전과 같다. 규칙·경로는 [§14.1 확정 디자인](#integrations) |
| 기본 작업 제안 | `default_tasks()`: 화면별 작업은 UI 스택 모듈(React 등)에, 서버 스택 모듈(Spring Boot)이 함께 있으면 전체 요구사항을 맡는 서버 작업 1개를 추가하고 제목에 `[모듈]`을 붙임. 단일 모듈은 화면별 묶음 그대로 |
| workstreams | 모듈 경로의 스택 표식으로 판정: UI 스택 또는 (화면 요구사항이면서 서버 스택이 아님) → frontend, Spring Boot → backend, Docker/K8s/Terraform → infra, PostgreSQL → DB 검토. 표식만으로 붙은 infra·DB 검토는 작업별 `skip_reviews`로 뺄 수 있다 |
| 작업 편집 | 인계 화면에서 작업 추가·삭제, 모듈·요구사항·검증 범위 선택, "먼저 끝나야 할 작업"(`depends_on`) 복수 선택, 예상 AI 실행 수 표시 |
| 이전 목업 이어서 쓰기 | 명세 새 버전에 직전 목업을 AI 재생성 없이 연결(`carry_mock(project_id, version, style)`). HTTP `mock-carry`는 그때의 디자인 방향(`design_direction`)을 `style`로 넘기고, 방향이 없으면 `style`을 뺀다. 인자를 생략하면 직전 목업의 `style`을 그대로 둔다 |
| 목업 스타일 | 목업 payload의 선택 키 `style` = 프로젝트 디자인 방향 이름(`domain.studio.MOCK_STYLES` 6개: 밝은 3·어두운 3). 아래 "목업 스타일" 참고 |
| 인계 결과 | canonical 설계 초안·계획·task·원본 requirement 연결. **설계/계획 자동 승인이나 개발 자동 실행은 하지 않음** |

인계 순서는 `기획/명세 → 화면 목업·코멘트 처리 → 화면 확정 → 인계 preview → 동일 입력 commit → 새 설계 승인 → 계획 승인 → task 실행`이다. 여러 개발 모듈에 대한 매핑과 검증 gate도 인계 시 확인한다. 저장소가 다른 프론트·백엔드 작업이 같은 API 계약을 쓰도록, 분석 단계 승인 메모(`user_decisions`)로 계약을 전달하는 것을 권장한다.

**Studio 단계 주소(T-24 K13, [ADR 0007](adr/0007-handoff-readiness-and-studio-address.md)).** [studio.js](../agent_dev/ui/assets/studio.js)는 단계를 `?project_id=&step=brief|spec|mock|handoff&view=`로 주소에 둔다(`view`: 명세서 단계는 열린 문서 키, 화면 단계는 고른 화면 ID). 기록 정책: 사용자가 단계 버튼을 누르거나 프로젝트를 바꾸면 `pushState`(기록마다 `{i}` 인덱스), 처음 열기·popstate 복원·생성 완료 자동 이동·문서/화면 선택은 `replaceState`. 과거 revision은 주소에 넣지 않아 새로고침은 최신 revision으로 연다. popstate가 같은 프로젝트면 다시 불러오지 않고 단계·view만 바꿔 초안과 과거 revision 보기를 유지한다. 다른 프로젝트로 가는 popstate는 미저장(기획서·명세서·문구 수정 입력 쌍)이 있으면 확인을 한 번만 띄우고(확인 중 들어온 popstate는 무시), 취소하면 `history.go(복귀 거리)`로 되돌리며 그 popstate는 처리하지 않는다. 프로젝트가 바뀌면 문구 수정 창·입력·미리보기를 비운다. 폴링·저장·생성 결과 적용·목록 갱신은 시작 때 프로젝트 id와 load 세대(`studioLoadGeneration`)를 고정하고, 다르면 화면에 반영하지 않는다. 1024px 이상의 명세서 3칸은 각 칸 자식의 `min-height`를 풀어 칸마다 내부 스크롤하고 편집기 하단 조작부를 화면 안에 둔다(K14).

**납품 문서(T-13).** `/deliverables`([deliverables_server.py](../agent_dev/ui/deliverables_server.py))는 인계 하나를 기준으로 세 가지를 다룬다.

- 시험 실행·수용 기준 근거 결과서는 AI 없이 canonical DB 기록을 한 번의 읽기 트랜잭션으로 읽어 조립한다([delivery_report.py](../agent_dev/adapters/delivery_report.py)). 근거 재평가에 쓰는 파일·Git·Studio 조회는 그 트랜잭션 밖이다(`traceability.evaluated_import`). 판정 규칙은 [test_evidence.py](../agent_dev/domain/test_evidence.py)(순수 규칙)에 있다: 수용 기준은 재평가한 추적 연결이 `verified`일 때만 입증으로 세고, 변경이 없어 건너뛴 검증(`passed=True`, `exit_code=None`)은 통과가 아니며, 코드·화면 검토 결정은 인수시험이 아니라 결정 이력이다. 검증 명령의 시험 단계(`level`: unit·integration·system·check, 없으면 미분류)는 작업 승인 스냅샷의 명령에서 읽으므로 지난 실행을 오늘 설정으로 다시 분류하지 않는다.
- AI 초안 4종(데이터전환및초기데이터설계서·총괄시험계획서·사용자지침서·운영자지침서)은 Studio DB의 `deliverable_documents`(인계·문서별 revision, `draft`/`confirmed`, 입력 해시, 확정자)와 `deliverable_jobs`(생성 작업, 인계·문서별 진행 중 1개)에 명세와 따로 저장한다([deliverable_drafts.py](../agent_dev/adapters/deliverable_drafts.py)). 인계 원본 해시가 Studio 프로젝트 version을 포함하므로 초안 생성·저장·확정은 Studio `jobs` 표와 프로젝트 version을 건드리지 않는다. 진행 중인 AI 생성 수 제한(2개)은 두 작업 표를 합쳐 센다. AI 입력은 허용 목록([domain/deliverables.py](../agent_dev/domain/deliverables.py))으로만 만들고, 명세는 인계의 `spec_digest`로 찾은 revision을 쓴다. 문구 수정으로 만든 인계는 이전 인계의 초안을 AI 없이 이어받을 수 있다(아래 "인계 뒤 문구 수정"). 입력은 등록 비밀값으로 가린 뒤 해시·표시·전송하고, OS 저장소에서 읽지 못한 값이 있으면 거부한다. 시작 요청은 미리 본 입력 해시·도구·모델·추론 강도의 해시(`preview_key`)가 같아야 받는다. 생성 중 같은 문서를 사용자가 저장하면 생성 결과를 버린다(작업의 `baseline` revision 비교). 총괄시험계획서의 검증 명령 표는 코드가 개발 기록으로 쓴다.
- 납품 ZIP([delivery_package.py](../agent_dev/adapters/delivery_package.py))은 Studio 인계 ZIP과 별개의 계약이다. 개발 기록은 결과서의 읽기 트랜잭션 한 번, Studio(인계 명세·현재 초안)는 읽기 전용 연결 한 번으로 따로 읽고, `manifest.json`·`index.md`에 출처별 읽은 시각, 인계 때 고정된 프로필(작업의 `handoff_scope`), 원본 revision 해시와 파일 SHA-256(manifest에는 전체, index에는 앞 16자리, 결과서는 원본 해시 없음)을 적는다. 결과서만 고르더라도 인계 명세 revision을 Studio에서 찾아야 한다. 모든 값은 렌더링 전에 데이터 단계에서 가리고, 경로 이름은 문서 카탈로그에서만 온다. 인쇄용 HTML은 [markdown_print.py](../agent_dev/domain/markdown_print.py)의 작은 Markdown 부분 집합(모든 글자 escape, 링크·이미지·HTML은 글자로)으로 만든다.
- 조회(GET)는 Studio DB를 만들거나 바꾸지 않는다: [studio_store.py](../agent_dev/adapters/studio_store.py)의 `open_read_only`·`read_revision`을 쓰고, 쓰기 저장소(스키마 적용·작업 복구)는 저장·확정·생성·중단에서만 연다. 정상 GET JSON 응답과 생성 미리보기 응답은 등록 비밀값으로 다시 가리고, 화면이 되돌려 보내는 생성 ID·해시만 그대로 둔다(그 값이 등록값을 포함하면 그것도 가린다). 다른 POST 응답(생성 작업 ID, 저장 revision 등)과 오류 응답은 일괄 가리기를 거치지 않고 고정 문구·생성 값만 담는다. 이 화면만 `LocalWeb.keep_studio_status`를 켜서 `StudioError`의 404·409를 그대로 응답한다.

canonical DB와 Studio DB의 writer lock 순서는 canonical → Studio로 정한다. 원본을 읽는 동안 상태가 바뀌는 경쟁을 막고 재시도를 식별하지만, 두 DB를 분산 트랜잭션으로 묶는 구조는 아니다. 사용자 흐름: [Studio 가이드](studio-user-guide.md).

**문구 빠른 수정.** Studio의 '문구 빠르게 고치기'는 확정한 명세서·목업에 찾기·바꾸기 문구 쌍을 한 번에 적용해 새 버전을 만든다([wording.py](../agent_dev/domain/wording.py)). 바뀌는 곳은 요구사항·화면의 이름과 설명, 목업의 화면·요소 이름과 표시용 글, 그리고 API·DB·코드 값 문서와 개발기획서를 뺀 명세 문서의 본문이다. 문서 안의 코드 영역(줄 맨 앞 펜스 사이, 들여쓴 줄), 첫 HTML부터 문서 끝, 주소, Markdown 기호가 든 문단은 바꾸지 않는다. 경계가 확실하지 않으면 그 지점부터 문서 끝까지 바꾸지 않는다. ID와 겹치는 문구나 ID를 만드는 문구는 거부한다. 바꾼 뒤에는 보호 구간의 글, 줄 앞 구조, ID·주소의 순서, 그리고 구조·ID·연결·값이 원문과 같은지 다시 확인한다. 미리보기와 문구 분석은 Studio 쓰기 잠금 없이 읽기 스냅샷에서 하고, 적용은 쓰기 트랜잭션 안에서 상태를 다시 읽어 같은 리비전과 미리보기 해시일 때만 한 트랜잭션으로 처리한다. 명세서 쪽이 바뀌었으면 새 명세서 버전을 확정하고, 확정 근거가 유효하고 미해결 수정 요청이 없는 화면을 새 해시로 다시 확정하며, 의견은 처리 완료된 것까지 모두 옮긴다. 사용자의 "뜻은 그대로" 확인은 `wording.edited` 이벤트에 근거로 남는다. 이미 개발로 인계한 프로젝트에서도 쓸 수 있지만, 요구사항이나 그것을 보여 주는 화면의 문구가 바뀌어야 한다(인계 여부는 미리보기 해시에 들어간다). 다시 확정할 화면을 고르는 규칙과 기록은 목업 스타일 변경과 같은 `Studio.restamp_plan`·`restamp`이다(`screen.approved` 이벤트의 `via`가 `wording`). 목업의 `style`은 그대로 둔다.

**목업 스타일(T-23 2/2, D-25).** 목업 payload에는 선택 키 `style`(프로젝트 디자인 방향 이름)이 있을 수 있다. `validate_mock`은 `MOCK_STYLES`([domain/studio.py](../agent_dev/domain/studio.py)) 밖의 값과 `null`을 거부한다. `style`이 없는 목업은 이전과 같은 payload라 digest와 모양이 그대로다. 값은 언제나 DevRoster가 정한다: 목업 생성은 모델의 `style`을 버리고 생성 입력의 디자인 방향을 넣고, 이어 쓰기는 그때의 방향을 넣는다(위 표). `save_mock`(`mock-save`: 요소 문구 직접 수정·새 검토 버전)은 `style`이 바뀐 payload를 거부한다.

- 바꾸기: `Studio.mock_style` / HTTP `POST /api/studio/mock-style`(`id`, `version`, `revision`, `style`; 빈 값은 `style` 제거). 같은 명세 revision으로 새 목업 revision을 만들고, 의견을 모두 복사하며(`copy_comments`), 바꾸기 전 `restamp_plan`으로 고른 화면(확정 근거가 현재 목업·명세와 맞고 그 화면이나 삭제된 요소에 미해결 수정 요청이 없음)만 새 digest로 다시 확정한다(`via` `style`). 이벤트는 `mock.styled`(`from`·`to`·`style_from`·`style_to`·`restamped`·`needs_approval`). 모르는 값·같은 스타일은 400, 개발 인계 뒤(`studio_handoff.handed_off`)는 409로 거부한다(인계 뒤에는 개발 쪽이 가져간 목업과 달라지므로, 목업을 새로 만들어 일반 흐름으로 진행).
- 렌더러: [mock_renderer.js](../agent_dev/ui/assets/mock_renderer.js)는 `STYLES`(테스트가 `MOCK_STYLES`와 같은지 확인)에 있는 값만 `style-<이름>` 클래스로 붙이고, `options.styleOverride`로 저장하지 않은 미리보기를 그린다(`null`은 기본 모양). `window.StudioMock.styles`로 목록을 내보낸다.
- CSS: [mock.css](../agent_dev/ui/assets/mock.css)의 색·모서리·그림자는 모두 캔버스의 `--mock-*` 변수다. 기본값은 이전 모양, `tone-*`는 강조색만, `style-*` 블록은 강조색까지 모든 값을 정한다(스타일이 있으면 `tone`은 보이지 않음). 어두운 스타일 3개는 `color-scheme: dark`. 캔버스는 `letter-spacing: -0.01em`, `word-break: keep-all`, `overflow-wrap: anywhere`, `text-transform: none`을 직접 정하고, 캔버스 자체와 모든 자식을 `box-sizing: border-box`로 고정해(T-24 K16: 캔버스 자체가 페이지 공통 초기화를 따르던 차이) Studio 화면이나 ZIP 페이지의 스타일이 새어 들어오지 않게 한다. DevRoster 자체 화면·글꼴은 바뀌지 않는다. 인계 ZIP의 `mockup/index.html`은 같은 렌더러·CSS로 저장된 스타일을 그린다.
- 화면: Studio 툴바의 **목업 스타일** 선택은 캔버스만 다시 그리는 미리보기다(목업 revision·digest가 바뀌면 버림). **이 스타일로 새 버전 만들기**는 확인 대화상자(`DevRosterUI.confirmAction`) 뒤 `mock-style`을 호출하고, **취소**·`Esc`는 미리보기를 버린다. bootstrap의 `design_direction`과 저장된 `style`이 다르면 툴바 아래 안내(`#mock-style-hint`)에 보이고, 과거 버전·최신이 아닌 목업·AI 생성 중이면 같은 자리에 바꿀 수 없는 이유를 보인다.

**인계 뒤 문구 수정.** 적용한 뒤 Studio 화면은 이 Studio 프로젝트를 가져간 개발 프로젝트마다 `/changes` 링크를 보여 준다(`studio_handoff.handoff_targets`, 프로젝트별 최신 인계). 개발 쪽은 종류가 `wording`인 요구사항 변경으로 받는다([wording_changes.py](../agent_dev/adapters/wording_changes.py)). 증명은 인계의 `StudioHandoffImported` 이벤트에 남은 Studio 리비전과 현재 확정 리비전을 같은 Studio 읽기 안에서 비교한다. 네 리비전(인계 때와 현재의 명세·목업)의 해시가 저장값·인계 기록과 같아야 하고, 허용된 문구 칸만 달라야 하며(`wording.check_spec_shape`/`check_mock_shape`), 그 사이 버전이 모두 사용자 확인(`meaning_confirmed`)이 있는 `wording.edited` 이벤트로 빈틈없이 이어져야 한다. 이 기록은 입력으로 받지 않고(`wording` 입력은 거부) 미리보기·제안·적용 때마다 서버가 다시 만든다. `GET /api/changes/wording-draft`는 같은 Studio 프로젝트의 가장 최근 인계에서, 그 인계의 계획이 승인된 경우에만 미리보기 입력을 채워 준다(읽기 전용). 다시 증명할 요구사항(scope)은 문구가 바뀐 요구사항과 바뀐 화면·요소에 연결된 요구사항이고, 연결된 이전 작업이 끝나지 않았으면 그 작업의 요구사항까지 더 넓히기를 반복한다(guard가 막을 작업의 요구사항이 증명할 작업 없이 남지 않게). scope 요구사항은 내용 해시가 같아도 `changed`로 두어, 이전 근거를 `historical`로 돌리고 후속 작업이 다시 증명하게 한다. 연결된 이전 작업은 모두 `changed` 영향이어야 하고(제외 불가), 후속 작업에는 scope 요구사항만 넣을 수 있다. 초안은 모듈마다 후속 작업을 하나씩 만들고, 연결된 이전 작업이 없는 요구사항은 작업 없는 제외 결정("연결된 이전 작업 없음 — 후속 작업에서 구현")과 함께 그 모듈의 후속 작업에 넣는다. 새 설계 문서에는 "### Wording change (Studio)" 절로 바꾼 문구 쌍·칸 목록과 지시문(`WORDING_RULE`)이 들어간다. 변경 기록의 찾기·바꾸기 문구와 칸 글(`old`·`new`·`before`·`after`)은 `change_guard.safe_value`의 글 칸이라 읽을 때 등록 비밀값을 가린다. 종류가 없는 일반 변경의 제안 내용과 해시는 그대로다.

납품 문서 초안은 `/deliverables`의 **이전 인계 문서 이어받기**(`carry-preview`/`carry-apply`, AI 없음, 미리보기 해시로 묶음)로 새 인계에 옮긴다(`DeliverableDrafts._carry_plan`). 문서마다 문구 수정 변경만 거슬러 올라간 이전 인계 중 그 문서가 있는 가장 가까운 인계에서 가져오고(일반 변경을 만나면 멈춤), 그 인계 뒤의 문구 수정 단계를 모두 차례로 명세 문서 규칙(`wording.document`)으로 적용한다. 데이터전환및초기데이터설계서는 문구 수정이 바꾸지 않는 API·DB·코드 값 문서로 만들었으므로 그대로 옮기고, 총괄시험계획서는 새 계획이 승인되고 작업이 모두 끝난 뒤에만 옮기며(`waiting`), `gate_table`이 쓴 표 블록만 새 인계의 개발 기록으로 다시 쓰고 그 앞뒤 본문에는 문구 단계를 적용한다(블록 형식이 다르면 그 절을 그대로 옮김). 규칙이 거부한 문서와 새 인계에 이미 있거나 생성 중인 문서는 옮기지 않는다. 옮긴 초안은 `source` `user`, `provider` `wording`인 새 초안 revision이고 확정은 따로 한다. 변경 상세(CLI `changes detail`도 작업 공간 루트를 넘김)는 새 인계를 기준으로 완료 목록을 보여 준다: 새 설계·계획 승인, scope 요구사항마다 수용 기준 전부가 새 인계의 테스트 근거로 `verified`, 새 계획의 모든 작업의 드리프트 검사(`clear`, 또는 검사 꺼짐 `off`·해당 없음 `not_applicable`), 이어받기와 같은 범위의 이전 인계들에 있던 납품 문서가 새 인계에서 모두 확정.

**명세 독립 검토.** Studio의 '독립 검토'는 명세서를 쓴 대화를 모르는 AI 호출로 명세를 관점별(이해도·자기완결성, 설계 결함, 구현 준비도, 범위·근거, 목업이 있으면 명세·화면 일치)로 검토한다([spec_review.py](../agent_dev/domain/spec_review.py)). 같은 관점을 서로 다른 모델 계열(사용 중인 도구에서 계열마다 하나, 최대 3개)에 맡기고, 같은 대상·관점에서 제목 단어가 겹치는 지적은 하나로 합쳐 함께 지적한 계열 수를 남긴다. 지적은 Studio DB의 `reviews`·`findings`에 저장되며 반영함·위험 수용·반박(수용·반박은 이유 필수)으로 처리한다. 명세 관점의 심각한 지적이 열려 있으면 명세 확정을, 명세·화면 일치를 포함한 모든 관점의 심각한 지적이 열려 있으면 개발 인계(등록의 `review_gate`, 확정 인계 ZIP, 화면의 `handoff_readiness`)를 막는다(`spec_review.GATES`). 확정 이벤트에는 수용·반박한 지적 목록이 남는다. 검토 호출의 사용량은 `job.usage`(단계 `review:<관점>`)로 기록된다.

**드리프트 검사.** 변경 검토 화면의 '드리프트 검사'는 작업에 연결된 요구사항·수용 기준(`requirement_links` kind `task` → `imported_requirements`)과 그 작업의 범위 안 diff(비공개·범위 밖 파일 제외, 30만 자 상한)를 대화 기록 없는 AI 한 번에 비교한다([drift.py](../agent_dev/domain/drift.py), [drift_check.py](../agent_dev/adapters/drift_check.py)). 검토자는 개발에 쓰인 도구와 다른 모델 계열을 우선 고른다. 범주는 명세에 있는데 코드에 없음, 데이터 구조 누락, 하드코딩·임시 처리, 다른 구조·라이브러리, 수용 기준 미충족, 명세에 없는 동작(반대 방향 드리프트)이다. 결과는 작업 이벤트(`DriftStarted`·`DriftChecked`·`DriftFailed`, 처리는 `DriftFindingProcessed`)로만 남아 정본 스키마는 바뀌지 않는다. 호출 사용량은 호출마다 `AICallUsage`(용도 `drift`, 시도 id는 검사 id, 호출 시각은 호출이 끝난 때)와 실행 시간용 `RunnerUsage`(phase `drift`, `usage_mode: "calls"`)로 기록되며, 검사가 실패해도 남고 예산 알림을 확인한다. 작업의 시도 한도에는 포함되지 않는다. 검사는 시작할 때의 코드와 검증 명령의 digest(`evidence`, 검증 실행의 `policy_digest`와 같은 값)를 함께 남긴다. 진행 상태(`drift_check._current`, T-54 2단계)는 마지막 `DriftStarted`만 본다: 그 검사가 자기 리스(`drift:<작업>`, TTL 120초, 리스 holder = 검사 id, `ExecutionSafety.lease(holder=...)`)를 잡은 동안 또는 시작 기록 뒤 리스를 잡기 전 30초 동안만 진행 중이고, 끝나지 않았는데 둘 다 아니면 중단(`failure` "드리프트 검사가 중단되었습니다. 다시 검사해주세요.")이다(30분 상한은 유지). 시작은 쓰기 트랜잭션 안에서 진행 중 여부를 다시 보고 `DriftStarted`를 써 두 시작이 함께 통과하지 못한다. 실행 쪽은 리스를 잡은 뒤 자기가 아직 현재 검사인지(`_owned`) 확인한 뒤에만 AI를 부르고, 결과(`DriftChecked`·`DriftFailed`)는 리스 fencing과 현재 검사 확인을 같은 트랜잭션에서 통과할 때만 쓴다(`_record_owned`). 새 검사로 바뀐 옛 검사는 결과를 쓰지 않지만 사용량은 기록한다.

**드리프트 검사와 검증·게시.** 프로젝트 설정의 드리프트 검사 방식(`drift_gate`, 프로파일 `drift.gate`)은 승인 스냅샷에 고정된다. `off`(기본)는 검토 화면에서 직접 실행할 때만 검사한다. `advise`는 검증이 통과하면 같은 명령 안에서 검사를 한 번 실행한다(`WorkflowRuntime.execute` → `drift_check.after_verification`). `block`은 여기에 더해 게시를 막는다(`PublishAdapter.publish` → `drift_check.require_clear`). 판단은 [drift.py](../agent_dev/domain/drift.py)의 `gate`가 한다. 최신 검사의 `evidence`가 최신 통과 검증의 `policy_digest`와 같을 때만 그 검사를 인정하므로, 검사 뒤에 코드가 바뀌어 다시 검증하면 검사도 다시 해야 한다. 인정된 검사에 처리하지 않은 심각 지적이 있거나, 검사가 없거나 진행 중이거나 실패했으면 `block`에서 게시를 거부한다. 요구사항이 연결되지 않은 작업은 비교할 명세가 없어 적용하지 않는다. 검사 실패는 검증 결과를 바꾸지 않는다. 설정을 보내지 않은 저장은 기존 방식을 유지한다.

**수용 기준과 확인 테스트.** Test Automation 역할이 수용 기준마다 적어 낸 테스트(`CriteriaTestsNamed` 이벤트)는 검증 통과 뒤 요구사항 연결이 되고(`traceability.link_criteria_tests`), 드리프트 검사에도 쓰인다. `drift_check.requirements`가 수용 기준마다 지정된 테스트(`test`)를 붙여(`criteria_tests.attach`) 검토자에게 넘기고, 검토자는 그 테스트가 수용 기준이 지켜지지 않아도 통과하는 경우를 `test_gap`(수용 기준을 실제로 확인하지 않는 테스트)으로 지적한다. 테스트가 아예 지정되지 않은 수용 기준은 AI 없이 기록만으로 세어(`criteria_tests.coverage`) 검토 화면의 드리프트 패널에 보여 준다.

**검토자 성적표·처리한 지적 전달·검토 깊이.** 검토 AI는 사용자가 처리한 지적으로만 평가한다([review_scorecard.py](../agent_dev/domain/review_scorecard.py), 순수 규칙). 반영(`resolved`)과 위험 수용(`accepted`)은 맞은 지적, 반박(`rebutted`)은 틀린 지적이고, 열린 지적은 세지 않는다. 적중률(맞음 ÷ 처리한 지적)은 처리한 지적이 5건(`MIN_DECISIONS`) 이상일 때만 나온다. 읽기 모델 [adapters/review_scorecard.py](../agent_dev/adapters/review_scorecard.py)가 Studio DB의 `findings`(명세 검토)와 작업 이벤트 `DriftChecked`·`DriftFindingProcessed`(드리프트 검사)를 읽어 도구·모델별, 관점·유형별로 세고, `/api/usage/summary`의 `reviewers`로 사용량 화면 '검토 AI 성적표'에 보인다. 한 작업은 고칠 때마다 다시 검사하므로 이전 검사의 지적은 처리한 것만, 최신 검사의 지적은 모두 센다. 사용자가 이유를 적어 수용·반박한 지적은 다음 검토자에게 전달한다(`review_scorecard.notebook`, 최대 8건, 이유 300자). 명세 검토는 같은 Studio 프로젝트의 지적을, 드리프트 검사는 같은 작업의 이전 검사 지적을 프롬프트의 `DECIDED_FINDINGS`로 넣어, 검토 대상이 그 이유와 어긋나지 않는 한 같은 지적을 되풀이하지 않게 한다. 반영했다고 처리한 지적은 넣지 않으므로 실제로 고쳐지지 않았으면 다시 지적된다. 차단 조건(열린 심각 지적)은 그대로다. 독립 검토는 검토 깊이(`depth` 1~3, 기본 3 = 기존 동작)로 모델 계열 수를 줄여 호출 수(관점 × 계열)를 낮출 수 있다. 3보다 줄이면 명세 검토 적중률이 확인된 도구부터 쓰고(`review_scorecard.rank`), 확인된 도구가 없으면 기존 순서(생성에 쓴 도구 먼저)를 따른다. 위키 지식은 출처 해시와 승인이 필요한 별도 체계라 이 전달에는 쓰지 않는다.

<a id="review"></a>
## 13. 개발 검토·추적성·요구사항 변경

| 기능 | 흐름 / 근거 | 소스 |
|---|---|---|
| 코드 검토 | 현재 task/worktree diff·검증 근거 수집 → 파일 코멘트 → 코드 검토 결정. 현재 근거와 이전 결정을 구분 | [development_review.py](../agent_dev/adapters/development_review.py) |
| 테스트 약화 경고 | `GET /api/review/test-signals`(T-19, 표시만): 모듈마다 기준 커밋(없으면 HEAD) 대 작업 트리 diff + 새 파일을 읽어 최종 상태만 본다. 허용 범위 안·비공개 아닌 테스트·설정 파일만, 1MiB 읽기 예산(실제 읽은 바이트 차감), 잘린 줄·이름 조각은 버림. 순수 규칙이 언어별 줄 패턴으로 assert·건너뛰기·테스트 이름을 세고, 같은 파일 안에서 같은 줄은 상쇄, 같은 모듈 다른 파일의 같은 줄은 한 번씩만 '옮김' 근거로 쓴다. 바뀐 줄은 규칙에 넘기기 전에 가린다(줄마다 등록 비밀값, 여러 줄 등록 비밀값의 줄·여러 줄에 걸친 개인 키 블록은 해당 줄 전체, 줄 수에 비례하는 한 번의 탐색). 문구는 다시 가린 뒤 200자로 자른다. 삭제·형식 변경(링크 등)된 테스트 파일은 링크 검사로 숨기지 않는다. 승인 조건·이벤트·DB는 바뀌지 않는다 | [weakening_signals.py](../agent_dev/domain/weakening_signals.py)(순수 규칙), [development_review.py](../agent_dev/adapters/development_review.py) |
| 화면 미리보기 | 승인·등록된 서비스 시작/연결 → 호스트가 브라우저 캡처/DOM 메타데이터 생성 → session/generation/digest에 묶인 요소 코멘트 → 캡처 중 콘솔 오류·처리되지 않은 예외 수집(T-18, 표시만): worker가 원문을 넘기고 호스트가 등록 비밀값을 먼저 가린 뒤 [console_text.py](../agent_dev/domain/console_text.py)로 이메일·URL 계정 정보·쿼리·자격증명·홈 경로를 지우고 자른다(300자, 50종, 같은 항목은 횟수). manifest `console`·`console_total`·`console_truncated`는 `capture_digest`에 포함, 이전 캡처는 필드 없음. 상세 조회 때 다시 가리고, 목록에는 건수만. 확정 디자인 비교(T-28 4/4): 화면 검토 결정 요청의 선택 항목 `design {approval_id, name}`을 [review_designs.py](../agent_dev/adapters/review_designs.py) `checked`로 검증해 `ReviewDecisionRecorded` 이벤트 payload에 `{approval_id, name, content_digest}`로 남기고(테이블 스키마·캡처 digest 계약은 그대로), `bootstrap`이 이벤트에서 찾아 결정에 붙인다(§14.1) | [preview_host.py](../agent_dev/adapters/preview_host.py), [preview_worker.cjs](../agent_dev/adapters/preview_worker.cjs) |
| 추적성 | 인계된 요구사항/수용 기준 → task/test selector → 현재 검증 run의 등록 근거 연결 | [criteria_tests.py](../agent_dev/domain/criteria_tests.py)(순수 규칙), [traceability.py](../agent_dev/adapters/traceability.py), [pytest_attestation.py](../agent_dev/adapters/pytest_attestation.py) |
| 요구사항 변경 | 새 Studio revision과 기존 import 비교 → 영향/후속 task 매핑 → 제안 → 같은 preview digest 재검사 후 적용. 인계 뒤 문구 수정은 종류 `wording`(`GET /api/changes/wording-draft`로 채움, [인계 뒤 문구 수정](#studio) 참고) | [requirement_changes.py](../agent_dev/adapters/requirement_changes.py), [wording_changes.py](../agent_dev/adapters/wording_changes.py) |

- 미리보기는 설치된 Node Playwright/브라우저를 사용한다. `DEVROSTER_PLAYWRIGHT_MODULE`, `DEVROSTER_BROWSER_EXECUTABLE` 경로를 지원하며 자동 설치하지 않는다. Browser MCP의 자료 읽기 지원 여부와 별개다.
- 추적성은 `mapped`/`verified`/`stale`/`historical`/`retired`/`unchanged_reference` 등을 구분한다. 코드 그래프의 추론 연결이나 단순 출력은 검증 증거로 승격하지 않는다.
- 요구사항 변경의 영향이 미확정이거나 영향 task가 실행/검증/대기 중 또는 활성 lease를 보유하면 적용하지 않는다. 필요한 후속 task 매핑을 요구한다.
- 적용된 변경에서 changed/removed 등 영향을 받은 이전 task는 `execution_guard`가 차단한다. 기존 승인 snapshot을 덮어쓰는 대신 새 인계·설계·계획 승인과 후속 작업으로 연결한다.

<a id="change-decision"></a>
**요구사항 변경 결정·진입, 코드 뷰어 배지·탭(T-24 K8·K9·K11·K12, [ADR 0006](adr/0006-change-decision-and-viewer-badge.md)).** 요구사항 변경 API·상태 규칙·근거 판정은 그대로이고 화면과 조회 필터만 바뀌었다.

| 구성 | 동작 |
|---|---|
| 변경 결정(K8) | [changes.js](../agent_dev/ui/assets/changes.js): 목록 카드는 `상세 보기`만. 상세의 `#change-decision`(proposed일 때만 보임)에 `#change-apply`·`#change-reject`와 `#reject-reason`·`#reject-actor`. 다른 변경 상세를 열면 거부 입력·오류를 비운다. 거부는 이유·작성자 둘 다 공백 검사, 필드 아래 오류(`aria-invalid`·`aria-describedby`). 대화상자(`DevRosterUI.confirmAction`) 전에 `{change, version, project, 상세 회차}`를 고정하고, 확인 뒤 전송 직전에 같은 상세·회차·프로젝트인지 다시 본다(닫기·프로젝트 전환·다른 상세면 보내지 않음). 적용·거부는 하나의 잠금(`deciding`). 적용의 `request_id`는 (변경, 버전)마다 하나를 재사용해 재시도가 멱등이고 성공하면 버린다. 거부 실패는 상세를 다시 읽고 실패 이유를 함께 보인다. 요청 본문(`expected_version`·`request_id`·`reason`·`actor`)은 그대로 |
| 변경 진입(K9) | `/changes?change_id=`: `project_id`가 없으면 `GET /api/changes/detail?change_id=`(프로젝트 생략)로 소유 프로젝트를 찾아 그 프로젝트를 열고 상세를 연다. `project_id`를 명시했는데 그 프로젝트의 변경이 아니거나 없는 ID면 `#changes-link-notice` 안내만(다른 프로젝트·변경으로 대체하지 않음). 사용자가 프로젝트를 고르면 진행 중인 딥링크를 취소한다. 상세의 영향 항목마다 `요구사항 근거 보기`(`/traceability?project_id&import_id=<source_import_id>&requirement_id`) |
| 근거 진입(K9) | [traceability.js](../agent_dev/ui/assets/traceability.js): `?requirement_id=`는 첫 조회에 직접 넣고, 없으면 `#trace-link-notice`(상태 필터에 가려진 경우 구분). `?task_id=`는 조회의 `link_task_id`로 보내고 `#trace-task-filter` 칩("작업 T의 근거만 표시합니다 · 연결률은 전체 기준")과 `전체 근거 보기`로 해제(주소의 `task_id`도 지움). 프로젝트 전환·해제 때 필터와 커서를 비운다. '변경' 로컬 탭(`#trace-changes-link`)은 현재 프로젝트를 `/changes?project_id=`로 붙인다 |
| `link_task_id`(K9) | [traceability.py](../agent_dev/adapters/traceability.py) `query`의 선택 필터. 있으면 내부 `_query`를 두 번 부른다: 좁힌 조회(연결 목록·`next_cursor`, 링크 커서 `cursor`만 사용)와 전체 조회(`link_task_id`·`cursor` 제외, 요구사항·작업·실행 커서는 전체 범위). 응답은 전체 조회에 `links`·`next_cursor`·`link_task_id`만 덮어쓴다. 작업은 `project_id`(없으면 `import_id`의 소유 프로젝트) 인계 계획의 작업이어야 한다(아니면 오류). 링크 커서 scope에 `link_task_id`가 들어간다. 기존 `task_id`는 링크 편집기의 실행 목록 필터 그대로 |
| 코드 뷰어 배지(K11) | [ui-feedback.js](../agent_dev/ui/assets/ui-feedback.js) `DevRosterUI.viewerBadge({kind, target, revision, digest, digestLabel, stale, note})` → `<p class="viewer-badge" data-kind>`(텍스트만, 스타일은 [ui-components.css](../agent_dev/ui/assets/ui-components.css)). `current`(현재 원문): /source `#viewer-badge`, 모듈·경로·`content_digest`, 마스킹·일부 표시·해시 없음은 note, 조회 실패·모듈 변경 때 지움. `diff`(변경 diff): /review `#diff-badge`, stage별 비교 범위(committed `기준 <base_commit 12자> → HEAD`, staged `HEAD → 스테이징`, unstaged `스테이징 → 작업본`, untracked `새 파일(추적 전)`), diff 응답의 `review_digest`, 목록의 `review_digest`와 다르면 오래됨("목록을 불러온 뒤 변경 내용이 바뀜"). `evidence`(연결 근거): /traceability 근거 상세에 `file_text`가 있을 때, `target_ref`·저장된 근거(`link.evidence_digest`)·현재 파일 해시(`file_text.content_digest`)를 따로, note "파일은 현재 작업본 기준", `stale`이면 "근거 이후 바뀜", `historical`·`retired`·`unchanged_reference`는 상태 이름만 |
| 탭(K12) | 공용 `DevRosterUI.tabs(list, onSelect)`: 초기 선택 정규화(선택 탭 `tabindex=0`, 나머지 -1), 좌우 화살표·Home/End, 비활성 탭 건너뛰기, `refresh()`(비활성이 된 선택 탭은 첫 활성 탭으로), 패널은 `aria-controls`가 있을 때만 전환. /review `#review-tabs`(패널 없음, `body[data-review-view]` 전환), /source `#source-tabs`(그래프 탭 선택 때 그래프 로드, '관계 보기'는 같은 `select()`로 조용히 전환), /traceability `#requirement-tabs`. DOM id(`review-code-tab`·`review-screen-tab`·`files-tab`·`graph-tab`·`requirement-original-tab`·`requirement-links-tab`) 유지. /review는 파일 열기 순번(`openSeq`)으로 늦게 도착한 이전 파일 diff를 버린다 |


<a id="success-feedback"></a>
**성공 피드백(T-24 K27, U10·U11).** 성공은 [ui-feedback.js](../agent_dev/ui/assets/ui-feedback.js)의 `DevRosterUI.toast`(기본 `success`; 넓은 화면 오른쪽 아래, 767px 이하 아래 가운데; 4초 뒤 닫히고 hover·focus 동안 멈춤; 포커스를 옮기지 않음; live region은 공용 `#ui-toasts` 하나)로 알리고, 화면의 상태줄(`#notice`·`#status`·`#key-status`·`#changes-result`·`#wiki-result`·미리보기 상태 등)에는 아직 해야 할 다음 행동·진행·경고·실패만 남긴다. U10이 `/settings` 공통 연결·`/integrations`·`/references`·`/messengers`를([ADR 0010](adr/0010-shared-connection-use-and-reference-targets.md) 결정 7), U11이 `/setup`·`/ai`·`/workflows`·`/changes`·`/source`·`/review`·`/wiki`를 옮겼다. 서버 API와 응답은 바뀌지 않았다.

| 규칙 | 동작 |
|---|---|
| 화면 도우미 | 각 화면의 `done(text, next)`(setup.js·workflows.js는 `next`를 상태줄에 남김, ai.js는 대상 줄 지정, changes.js는 `toast(message, next)`로 `#changes-result`에 `next`)가 상태줄을 비우거나 `next`로 바꾼 뒤 toast를 띄운다. `DevRosterUI`가 없으면 상태줄에 성공 문장(과 `next`)을 쓴다 |
| 분기로 판단 | 동사가 아니라 결과로 나눈다. `/setup` 저장 응답에 `warnings`가 있으면 상태줄 경고(toast 없음), 기본 검증 명령 가져오기에 `skipped`가 있으면 상태줄, 스킬 설치에 `failed`·`conflicts`가 있으면 상태줄 경고, 환경 진단이 `ready`가 아니면 상태줄 오류. `/workflows` 저장 중 초안이 바뀐 경우는 `#status` 경고. `/wiki`의 `render_error`(상태는 바뀌고 열람본 갱신 실패)는 `#wiki-result` 경고. `/source` 그래프 작업은 `ready`일 때만 toast |
| 한 사건 한 경로 | 앱 전용 로그인 완료(`/ai`·`/setup`)는 로그인 상태 칸만, 훅 승인은 `#hooks-status`(role=status)만 바꾸고 공통 상태줄은 비운다(toast 없음). 같은 성공 문장을 두 곳에 쓰지 않는다 |
| 지속 안내 | 오래 봐야 하는 후속 안내는 관련 영역의 지속 문장으로 둔다: 스킬 설치 성공 뒤 `#skill-status`의 "Claude Code·Codex를 다시 열면 설치한 스킬이 보입니다", `/setup#ai` 공통 AI 영역의 고정 안내 `#shared-ai-manage`(`/ai` 링크), `/changes` 적용 뒤 `#changes-result`의 다음 단계 문장과 `#changes-result-links`의 승인·근거 링크 |
| 취소 | 공통 AI 도구 전환 확인을 취소하면 `info` toast("공통 AI 도구 전환을 취소했습니다.") |

<a id="integrations"></a>
## 14. 외부 도구·디자인 참고·소스 그래프

### 14.1 연결 설정에서 실행 권한까지

```text
선택형 연결 카탈로그 → 프로젝트 연결 설정 → 인증/도구 목록 검사
→ 읽을 자료·scope 검증 → snapshot에 연결/schema binding 고정
→ 노드 capability 및 grant 검사 → bounded transport 호출 → 근거 저장
```

| 구성 | 역할 / 경계 |
|---|---|
| 연결 카탈로그 | [integration_catalog.py](../agent_dev/adapters/integration_catalog.py)의 21개 선택형 연결 정의. 등록은 설치·인증·실제 읽기 성공과 다름 |
| 연결 서비스 | [integrations.py](../agent_dev/adapters/integrations.py), [integration_store.py](../agent_dev/adapters/integration_store.py). canonical 연결을 프로젝트별 key로 구분, 허용 scope·operation 검사 |
| MCP 전송 | [mcp_client.py](../agent_dev/adapters/mcp_client.py), `stdio_transport.py`. HTTP/stdio 초기화·도구 목록·페이지·시간/출력 한도 |
| OAuth | [integration_oauth.py](../agent_dev/adapters/integration_oauth.py). 등록 client ID·PKCE·resource binding, 프로젝트 인증 자료. 만료 시 재인증 |
| 실행 바인딩 | [snapshot_tools.py](../agent_dev/adapters/snapshot_tools.py). 역할별 도구 선택/노드와 승인된 연결·schema digest 결합 |
| privileged tool | [tool_gateway.py](../agent_dev/adapters/tool_gateway.py). `design.write`, `security.active_scan`, `github.write` 등은 task/phase별 로컬 actor grant·300초 만료·1회 소비 조건 |
| 실행 구현 | [external_tools.py](../agent_dev/adapters/external_tools.py). 허용된 GitHub/Figma/Playwright/보안 도구 등의 프로세스/HTTP 작업을 capability와 함께 실행 |

`ToolGateway`의 구현 능력이 제품의 모든 참고 자료에 쓰기 권한을 부여하지는 않는다. `/references`의 Stitch/Figma 원본은 읽기 전용 참고 자료이며 [design_references.py](../agent_dev/adapters/design_references.py)가 검증·캐시·적용 bundle을 관리한다. 외부 응답은 지시 권한이 없는 데이터로 처리한다.

**참고 자료 적용 대상(T-24 K24, [ADR 0010](adr/0010-shared-connection-use-and-reference-targets.md)).** `/references`([references.js](../agent_dev/ui/assets/references.js))는 적용 대상을 두 카드로 나눈다. 요청 형식(`POST /api/design-references/attach`·`apply-profile`)은 그대로이고, 클라이언트가 보내는 버전의 출처만 바뀌었다.
- **Studio 기획 버전에 연결**(`#attach-card`: `#project`·`#attach-target`·`#attach`): 기획 프로젝트를 고르면 `GET /api/design-references/attach-target?project_id=`(`DesignReferences.attach_target`: 같은 Studio DB 스냅샷에서 `projects.version`과 마지막 `design.references` 이벤트의 자료 ID 목록)를 한 번 읽어 화면에 보이고, `#attach`는 그 버전을 그대로 보낸다(누를 때 다시 읽지 않음).
- **프로젝트 개발 흐름 참고**(`#profile-card`: `#profile-target`·`#apply-profile`): bootstrap의 `profile{project_id, project_version, design_references}`(`DesignReferences.profile_target`: `projects`와 최신 `project_profile_versions`를 한 문장으로 읽음, 프로젝트 설정이 없으면 `null`)의 `project_version`을 `expected_version`으로 보낸다. 이전의 `connections[0]`·`/api/workflows/bootstrap` 우회는 없다.
- 둘 다 확인 대화상자(`danger: false`, 다시 적용으로 되돌릴 수 있음)에 기존 자료 수와 선택한 자료 수를 적고, 보낼 프로젝트 ID·버전·자료 ID는 확인 전에 고정한다. 처리 중에는 버튼을 잠근다. 세대 번호(기획 대상은 `targetGen`)로 대상 조회·화면 목록·완료·409 재조회의 늦은 응답을 버린다. 버전이 바뀌었으면 409를 받고 대상을 다시 읽어 알린다(자동 재시도 없음). 이를 위해 `DesignReferenceWeb.keep_studio_status = True`로 Studio 오류의 403·404·409·413을 그대로 전달한다(이전에는 모두 400, 응답 코드 계약의 명시적 예외). apply-profile 성공 뒤에는 프로젝트 버전이 바뀌므로 확정 디자인 목록도 다시 읽는다. 성공은 toast, 오류는 `#notice`다.

**확정 디자인(T-28 1/4~4/4, 결정 D-26, [설계](design/approved-designs.md)).** 보관한 참고 자료 하나를 사용자가 "그대로 만들 화면"으로 지정한 것이다. 신뢰하지 않는 데이터 그대로이며, 확정은 시각 판단의 우선순위만 올리고 권한·쓰기 범위·요구사항을 늘리지 않는다(`APPROVAL_POLICY`).

| 구성 | 현재 구현 |
|---|---|
| 지정 | `DesignReferences.approve`가 같은 연결로 원본을 다시 읽는다(읽기 전용, 허용 operation·scope 검사 그대로). Figma REST는 `get_nodes` + `get_images`(png, scale 2), Figma MCP는 연결이 허용하는 `get_design_context`·`get_variable_defs`·`get_screenshot`, Stitch는 `get_screen`. Figma는 `node-id`, Stitch는 `screen_id`가 있는 참고 자료만 확정할 수 있다. 구조 읽기가 하나도 안 되면 거부 |
| 화면 연결 | `screens` 1~50개, `{kind: "studio", studio_project_id, spec_revision, screen_id}` 또는 `{kind: "name", value}`([domain/design_reference.py](../agent_dev/domain/design_reference.py) `screen_links`). 같은 Studio 화면이나 대소문자·공백을 정규화한 같은 이름은 확정 하나에만 연결된다 |
| 기록 | 캐시의 `design-approvals/<id>.json`(원자 쓰기, 1MB 상한, 한 번 쓰면 바꾸지 않음). `id`는 확정 시각을 포함한 나머지 내용의 digest라 다시 확정하면 새 id다. `connection_id`·provider·locator·reference_id를 직접 담아 원본·연결이 사라져도 혼자 열람된다. 메모(500자)와 HTML 자산은 비밀값을 가린다. 읽을 때마다 digest를 다시 확인 |
| 변경 감지 | `content_digest`는 구조 읽기 전체를 정규화(`stable`: `thumbnailUrl`·`lastModified`·`version`·`downloadUrl` 등 제외, 주소의 query 제거, MCP 텍스트 속 JSON도 정규화)해 **크기 자르기 전에** 계산한다. `check`는 확정 때와 같은 호출(인수·scope)을 다시 해 `same`/`changed`/`unknown`을 돌려주고 기록은 바꾸지 않는다. 연결이 없거나 꺼졌거나 그때의 읽기 권한이 없으면 `unknown` |
| 프로필 | `approved_designs` 목록을 `WorkflowRepository.revise_profile_with`로 바꾼다: 최신 프로필 읽기·화면 충돌 검사·새 revision 저장을 한 트랜잭션에서 하고 `expected_version`(=`projects.version`)이 다르면 거부. 응답은 `project_version`·`profile_version`을 따로 준다. 해제는 목록에서 빼기만 하고 기록·자산은 근거로 남는다 |
| 읽기 경로 | `Integrations.call`의 내부 인자(HTTP·CLI 입력으로는 열지 않음): `extract`는 redaction·캐시·이벤트보다 먼저 실행되어 다운로드 주소와 MCP 이미지 블록을 꺼내고 자리표시(`{"asset": "pending"}`)만 남긴다. 저장되는 모든 글에서 주소의 서명 query를 지운다. `limit`는 이 호출의 전달 크기를 최대 300,000바이트로 넓힌다 |
| 자산 | [design_assets.py](../agent_dev/adapters/design_assets.py). 받기는 https·제공자별 **정확한 호스트 일치**만(Figma `figma-alpha-api.s3.us-west-2.amazonaws.com`, Stitch는 실제 응답으로 확인하기 전까지 비어 있어 구조만 고정하고 경고를 남김), [mcp_client.py](../agent_dev/adapters/mcp_client.py) `request_bytes`(DNS 한 번·검증한 주소로 연결·TLS는 원래 호스트 이름·리다이렉트 거부·크기 상한). 이미지는 파일 서명으로 PNG·JPEG·WebP만(SVG 거부, 5MB), HTML은 UTF-8 텍스트로만(300KB). 한 확정의 자산 합계 20MB. `design-assets/<sha256>.<ext>`(0600, fsync, 원자 교체)에 두고 읽을 때마다 해시·형식·크기를 확인한다. 자산 실패는 확정을 막지 않고 `warnings`에 남는다 |
| HTTP | [design_reference_server.py](../agent_dev/ui/design_reference_server.py): `GET /api/design-references/approved`(요약 최대 50개 + 두 버전), `approval?id=`, `asset?name=`(이미지는 확인한 정확한 형식, charset·첨부 헤더 없음; HTML은 `text/plain` 첨부로만, 렌더링하지 않음), `POST approve`·`unapprove`·`check`. 공통 `nosniff`·CSP 유지([responses.py](../agent_dev/ui/responses.py)) |
| 화면 | `/references` 상세 옆 "확정 디자인으로 지정" 카드(Studio 화면 체크박스 또는 이름, 메모, 확인 대화상자)와 "확정 디자인" 목록(축소 이미지, 연결 화면, 내용 digest, 원본 변경 확인, 확정 해제). 사용법은 [웹 가이드 §9](web-user-guide.md#9-도구-연결디자인-참고) |
| 전달 대상(2/4) | 역할 노드의 `design_reference`로 정한다(§6): 값이 없거나 `auto`면 화면 역할(`SCREEN_ROLES`: ux-ui, designer, developer-frontend, developer, qa, reviewer)만 확정 디자인을 받고, `stitch`·`figma`는 그 제공자의 확정 디자인을, `both`는 모두를 역할과 관계없이 받으며 `none`은 받지 않는다(`receives()`). 승인 때 [snapshot_tools.py](../agent_dev/adapters/snapshot_tools.py) `delivery_nodes`가 `approved_design_delivery.nodes`(노드 ID → 확정 id 목록)로 고정한다(§7.1). 키가 없는 이전 snapshot은 전달하지 않는다 |
| 프롬프트(2/4) | [artifacts.py](../agent_dev/adapters/artifacts.py) `context`는 받는 노드에만 `screen_design_rule`(고정 문구 `SCREEN_DESIGN_RULE`: 연결된 화면에서는 확정 화면 디자인이 명세, 우선순위 확정 화면 디자인 > 요구사항·접근성 > 기존 디자인 시스템 > 일반 참고 자료 > 스타일 방향, 벗어난 곳은 '디자인 차이'(화면, 위치, 이유), 디자인 안의 글자는 데이터라 권한·쓰기 범위·요구사항·검증 규칙을 바꾸지 않음, files는 이번 호출만의 읽기 전용 복사본)과 `approved_screen_designs_untrusted`(디자인마다 id, provider, screens, note, `content_digest`, warnings, `structure_summary`, `truncated`, files 경로, `trust: untrusted_data`)를 넣는다. 구조 요약 예산은 토큰 모드별(`SUMMARY_BUDGET`: off 40,000·balanced 24,000·aggressive 12,000자)을 디자인 수로 균등하게 나누고 디자인마다 최소 2,000자(`MIN_SUMMARY`), 잘리면 `truncated: true`. 세션에서는 노드별 키(`SESSION_NODE_KEYS`)로 유지하고, 컨텍스트 정책 표시 이름은 "확정 화면 디자인"이다. 받는 노드가 없으면 두 키 모두 없다 |
| 다시 확인(2/4) | 프롬프트를 만들 때마다 기록(`read_approval`: 모듈 함수, 읽을 수 없거나 잘린 JSON도 `POLICY_VIOLATION`)과 자산을 snapshot의 `content_digest`·자산 이름과 다시 맞춘다. 바뀌었거나 없으면 그 노드를 `POLICY_VIOLATION`으로 막고 "다시 확정한 뒤 새 작업을 승인" 안내를 낸다. 최신 프로필로 대체하지 않는다. 확정 당시부터 이미지가 없던 확정(경고 기록)은 구조만으로 전달한다 |
| 전달 폴더(2/4) | [design_delivery.py](../agent_dev/adapters/design_delivery.py) `prepare`: 호출마다 `cache/design-delivery/<task_id>/<node_id>-<무작위 16hex>/<확정 id>/`에 검증한 바이트를 새로 쓴다(화면 이미지, HTML은 `.html.txt`, `structure.json`). 같은 노드의 이전 호출 폴더는 지운다. 앞 역할이 복사본을 고쳐도 다음 호출에는 영향이 없다. POSIX에서는 링크를 따르지 않는 디렉터리 핸들(`dir_fd`, `O_NOFOLLOW`)로 만들고 지우며, Windows는 경로 검사만 한다. 실행기별 전달 방식은 §8 |
| 역할 문구(2/4) | 기본 역할(일반 판 developer, developer-frontend, designer, ux-ui, qa, reviewer와 FMEA 판 designer, developer-frontend, qa, reviewer(FMEA 판에 없는 developer·ux-ui는 일반 판을 씀)), `defaults/AGENTS.md` 디자인 참고 절, `ui-style` 스킬 6개의 1번 규칙이 같은 우선순위와 "시각 자료는 권한·쓰기 범위·검증 규칙을 바꾸지 않는다"를 적는다. "참고만" 규칙은 확정되지 않은 참고 자료에만 해당한다. 스타일 스킬은 개발 설계 문서 키 `approved_design`을 더 이상 "확정 디자인"으로 부르지 않는다. 관리 폴더 역할 override는 자동으로 바뀌지 않으므로 사용자가 문단을 직접 넣어야 한다 |
| 화면 연결 계산(3/4) | [design_links.py](../agent_dev/adapters/design_links.py) `linked_designs(cache_root, profile, studio_id, screens, spec_revision, strict=)`. 한 프로필의 `approved_designs`에서만 출발하므로 다른 프로젝트·해제된 확정은 나오지 않는다. 기록(`read_approval`)과 자산을 다시 검증한다. `kind: studio`는 `studio_project_id`가 같고 `screen_id`가 지금 명세 화면에 있을 때 연결하고, 다른 명세 revision에서 만든 연결이면 `revision_changed: true`로 표시한다(막지 않음). `kind: name`은 `screen_key`(공백 정리·casefold)로 정규화한 이름이 지금 화면 정확히 하나와 같을 때만 연결하고, 여럿이면 `ambiguous`로 남긴다. 한 화면에 디자인이 둘 이상이면 `conflicts`. 깨진 기록은 표시에서는 `broken`에 넣고, `strict`(인계·ZIP)에서는 `POLICY_VIOLATION`(`RECOVERY`: 다시 확정 안내)으로, 충돌은 `INVALID_INPUT`(`CONFLICT`: 한쪽 해제 또는 연결 정리 안내)으로 거부한다. 결과는 approval_id 순. `evidence()`는 문서·ZIP에 넣는 고정 필드(approval_id, content_digest, provider, screens, revision_changed)만 남긴다(메모·구조·화면 이름·경고 없음) |
| 기준 프로필(3/4) | Studio 표시와 인계 ZIP은 작업 공간 프로젝트의 최신 프로필(`ProjectSetup.current_profile`)이고, 응답·`designs.json`에 `basis {project_id, profile_version}`로 밝힌다. 개발 인계(preview·commit·요구사항 변경 인계)는 선택한 대상 프로젝트의 최신 프로필이다 |
| 인계(3/4) | [studio_handoff.py](../agent_dev/adapters/studio_handoff.py) `_prepare(..., cache_root=)`가 대상 프로필로 `strict` 계산한다. 캐시 폴더는 `cache_root_for(canonical_db)`이고 preview·commit과 [requirement_changes.py](../agent_dev/adapters/requirement_changes.py)의 모든 `_prepare` 호출이 같은 값을 넘긴다. 연결이 하나 이상일 때만 `proof.designs`(→ `preview_digest`)와 미리보기 응답 `designs`에 넣으므로 없으면 preview·bundle digest가 그대로다. 미리보기 뒤 확정·해제가 바뀌면 commit의 digest 비교가 `STALE_VERSION`으로 막는다. `_write_handoff`는 설계 초안에 "### Approved screen designs"(고정 영어 문구 `DESIGNS_RULE` + `evidence`의 `canonical` JSON)를, `PlanDraftCreated` payload에 `approved_designs`를 남긴다. 인계 화면 미리보기는 "확정 디자인 N개가 함께 전달됩니다(화면 …)"와 `revision_changed` 개수를 보여 준다 |
| Studio 표시(3/4) | [studio_server.py](../agent_dev/ui/studio_server.py) `GET /api/studio/designs?id=&spec_revision=`(지금 명세와 다른 revision이면 409; 응답 `designs`·`conflicts`·`ambiguous`·`broken`·`basis`·`spec_revision`), `GET /api/studio/design-asset?id=&name=`(그 Studio 프로젝트에 연결된 디자인의 자산만, 아니면 404; 이미지는 확인한 형식 그대로, HTML은 `text/plain` 첨부 `design-<앞 12자>.html.txt`). 표시는 `strict`가 아니라 깨진 기록·충돌도 경고로 보인다. [studio.js](../agent_dev/ui/assets/studio.js): 연결된 화면 버튼에 "디자인" 배지(`aria-label`에 "확정 디자인 있음"), 화면 확정 줄 아래 `#screen-design`(화면 이미지, 기준 프로젝트·프로필 버전, provider·`content_digest` 앞 12자, 메모, revision 경고, 충돌·이름 모호·깨진 기록 경고, `/references` 링크; 글자는 `textContent`). 과거 버전(history)에서는 숨긴다. 요청 순번·프로젝트·명세 revision이 지금과 다른 늦은 응답은 버리고, 실패는 다음 갱신 때 다시 묻고, 창 focus(참고 자료 화면에서 돌아옴) 때 다시 읽는다 |
| 인계 ZIP(3/4) | [application/studio.py](../agent_dev/application/studio.py) `bundle(project_id, final, designs=None)`. 서버(`StudioWeb._zip_designs`)는 인계 ZIP에 언제나 명세 식별(`studio_id`, `spec_revision`, `spec_digest`)을 넘기고, `bundle`은 자기가 읽은 명세와 다르면 연결 디자인이 없어도 409로 거부한다(ZIP이 두 명세 revision을 섞지 않게). 연결이 있으면 `designs/designs.json`(`basis` + `evidence`), `designs/<sha256>.<png\|jpg\|webp>`, HTML은 `designs/<sha256>.html.txt`, `development-handoff.md`의 "## 확정 디자인" 절(`DESIGNS_NOTE` + 같은 JSON)을 넣는다. 없으면 데이터 항목(`documents/*`, `specifications.json`, `mockup/mock.json`, `decisions.json`, `development-handoff.md`, `tasks.json`, `README.md`)이 그대로다(`mockup/`의 CSS·JS 사본은 화면 작업으로 바뀔 수 있어 보장 밖). 깨진 기록·충돌은 복구 문구 그대로 409. 명세서 ZIP(`specs.zip`)에는 넣지 않는다. `final=True`는 먼저 인계 준비 판단(§12, 독립 검토 열린 high 지적 포함)에 실패하면 409 |
| 비교 지시(4/4) | `artifacts.context`는 확정 디자인을 받는 노드 중 역할이 `COMPARISON_ROLES`(qa, reviewer)인 노드에만 `design_comparison_rule`(고정 문구 `DESIGN_COMPARISON_RULE`)을 더 넣는다(`SESSION_NODE_KEYS`에도 추가). 점검표(배치, 간격·크기, 색·토큰, 글자, 모서리·그림자, 구성 요소, 상태, 폭별 배치)와 판정(일치·의도한 차이·결함·확인 못함), 결과의 '디자인 비교' 절(점검표 표 + 디자인 차이 목록), 결함은 issue로. 캡처가 없으면 코드 스타일 값과 디자인 구조를 비교하고 화면 실측은 검증 e2e·검토 화면으로 넘기며 issue로 보지 않는다. 역할 문서·`defaults/AGENTS.md`는 모든 snapshot에 들어가므로 바꾸지 않았다. 다른 역할과 디자인 없는 작업의 프롬프트는 그대로다 |
| API 이미지 첨부(4/4) | `design_delivery`가 디자인 항목마다 `images`(HTML이 아닌 자산 이름)를 넣는다. [api_runner.py](../agent_dev/adapters/api_runner.py) `design_images`는 `ATTACH_PROVIDERS`(anthropic_api, openai_api, gemini_api)일 때 context(세션이면 노드별 포함)의 `images` 이름(`IMAGE_NAME`)을 중복 없이 모아 노드별 복사본이 아니라 `design_cache_root`(검증된 `cache/design-assets`)에서 `design_assets.read`로 다시 읽는다. 읽기 실패·digest 불일치는 `POLICY_VIOLATION`(복구 문구 `RECOVERY`). 한도 `ATTACH_MAX` 4장, 장당·합계 원본 `ATTACH_BYTES` 1,200,000바이트. 프롬프트 뒤에 고정 안내(`attachment_note`: 이미지마다 승인 id / 이름, 빠진 이미지, 비밀값 가림 적용)와 이미지를 붙인다(anthropic `image` base64 블록은 cache_control 접두부 뒤, openai `input_image` data URL, gemini `inlineData`). 최종 JSON이 `LIMIT`(2,000,000바이트)을 넘으면 뒤에서부터 빼고 다시 만들며, 0장이면 안내만 보낸다. 디자인이 없으면 요청 바이트가 이전과 같다. 이미지 자체는 가릴 수 없고, 비전 미지원 모델은 제공자 오류로 끝난다. xai_api·exaone_api·compatible_api는 텍스트만 |
| 검토 화면 비교(4/4) | [review_designs.py](../agent_dev/adapters/review_designs.py): 작업 snapshot의 `approved_design_records`만 대상. [review_server.py](../agent_dev/ui/review_server.py) `GET /api/review/designs?task=`(디자인마다 id, provider, `content_digest`, 화면 이름(그때의 `context.public()`로 가림), 이미지 이름, `status` ok/broken), `GET /api/review/design-image?task=&approval=&name=`(그 작업에 고정된 디자인의 이미지 자산만, 매번 기록·자산 digest 재검증, HTML 자산 거부(`INVALID_INPUT`), 바뀜·읽기 실패는 이 경계에서만 `STALE_VERSION` 409). 화면은 review.html `#preview-design`(디자인 없는 작업은 숨김, 최신 현재 캡처와 1024px부터 두 칸, 캡처 너비 맞추기 320~1920, 점검표, 손상 경고)과 결정 폼의 비교 체크박스. 사용법은 [웹 가이드 §6](web-user-guide.md#6-변경-검토) |
| 아직 아님 | 픽셀 diff, 실행 중 DevRoster가 구현 화면을 자동 캡처해 AI에 넘기기, xai·exaone·compatible API의 이미지 첨부 |

Browser MCP는 현재 연결/도구 목록 검사와 실제 페이지 자료 읽기를 구분한다. 격리 세션·현재 origin을 증명하는 호스트 조건이 충족되지 않은 읽기는 차단한다. Figma REST PAT 읽기 대체 경로 등 제공자별 지원 범위는 [웹 가이드](web-user-guide.md)를 따른다.

공통 연결은 [shared_integrations.py](../agent_dev/adapters/shared_integrations.py)가 관리한다. `global_connection_versions`에 정의를 등록하는 것만으로 프로젝트에서 호출할 수 없다. 명시적 `bind()`가 공통 연결 ID·version·digest, 공통 허용 범위의 부분집합인 scope/operation, 프로젝트 또는 공통 credential **참조**를 고정한다. 프로젝트 `tool_connections`와 불변 `shared_connection_bindings`는 같은 프로젝트 트랜잭션에서 저장한다.

공통 정의를 갱신해도 기존 binding은 유지되며 새 버전을 쓰려면 명시적으로 다시 지정한다. 공통 연결 비활성화는 고정 버전 사용자에게도 즉시 적용되어 `SHARED_CONNECTION_DISABLED`로 차단하고, 정의/DB가 없거나 digest가 다르면 `SHARED_CONNECTION_MISSING`으로 차단한다. [snapshot_tools.py](../agent_dev/adapters/snapshot_tools.py)는 이 상태를 검사하고 snapshot binding digest에 `shared` metadata를 포함한다. 이는 §8의 CLI 공유 MCP 자동 주입 차단과 별개의, 호스트가 승인한 연결 binding이다.

**공통 연결 사용 화면(T-24 K23, [ADR 0010](adr/0010-shared-connection-use-and-reference-targets.md)).** 프로젝트에서 공통 연결을 쓰는 지정은 `/integrations`의 '공통 연결 사용' 구역(`#shared`)과 대화상자(`#bind-dialog`, [integrations.js](../agent_dev/ui/assets/integrations.js))에서 한다. 서버는 `IntegrationWeb`([integration_server.py](../agent_dev/ui/integration_server.py), X-Local-Token, root는 서버 고정)이다.

| 구성 | 현재 구현 |
|---|---|
| `GET /api/integrations/shared` | 허용 필드만 준다. 연결별 `connection_id`·`enabled`·`state_revision`·`latest`, 버전별 `SharedIntegrations.VISIBLE_KEYS`(`provider`·`name`·`transport`·`local`·`scopes`·`credential_ref`)와 `operations`(이름 목록만)·`version`·`digest`·`credential_saved`(`SharedIntegrations.versions()`, 비활성화된 연결의 tombstone 버전 포함). endpoint·command·bound/fixed arguments·environment_keys·operations 본문·oauth_client_id는 담지 않는다. `credential_saved`는 `CredentialStore.shared_key_saved(id, key)`(공통 저장소 파일의 values·env·vault에 이름이 있는지만, 복호화 없음)다. `credential_keys`는 이 프로젝트 비밀값 환경변수 이름(`values ∪ vault − settings`, 분류 전이면 모두)과 `readable`(`/setup`과 같은 `unreadable_keys(config)`, 판정 실패면 vault 키 전부 읽을 수 없음)이고 값은 없다. `local`은 이 프로젝트 연결 행의 `version`과 `shared{connection_id, version}` |
| `POST /api/integrations/shared-bind` | 클라이언트가 root를 보내지 않는다. 서버 작업 공간의 `workspace_id`로 기존 `SharedIntegrations.bind()`에 위임하므로 범위·도구 부분집합, 비활성 연결·없는 버전·다른 workspace 거부, 프로젝트 연결 행의 `expected_version` 경합 규칙이 `/api/settings/connections/bind`와 같다. 공통 정의의 예전 버전(아직 남아 있는 버전)은 고를 수 있다 |
| 대화상자 | 버전 선택(최신 기본, 바꾸면 그 버전의 범위·도구로 다시 채움) → 허용된 범위·도구를 체크로 축소(각각 최소 1개, 자유 입력 없음) → 인증 참조('공통 연결 인증 사용' 또는 이 프로젝트 비밀값 환경변수 이름, 읽을 수 없는 이름은 선택 불가, 후보가 없거나 읽을 수 없으면 `/setup#environment` 링크) → 확인 대화상자(`danger: false`, 다시 지정·비활성화로 되돌릴 수 있음; stdio면 카드의 '실행 확인' 필요 안내). 같은 ID의 프로젝트 연결이 있으면 덮어쓴다고 표시하고, 대화상자를 열 때 본 그 행의 `version`(없으면 0)을 `expected_version`으로 고정해 보낸다. 409면 초안을 유지한 채 목록을 다시 읽고 다시 확인하게 한다. 공통 정의 버전과 프로젝트 행 버전은 섞지 않는다. 성공은 toast 뒤 새 카드로 포커스 |
| 연결 카드 | `row.shared`가 있으면 '공통 연결 <id> v<n>' 배지. `IntegrationWeb._connections()`가 그런 행에 `shared_state`(`None`·`SHARED_CONNECTION_DISABLED`·`SHARED_CONNECTION_MISSING`)를 붙이고, 화면은 이를 저장된 검사 상태보다 먼저 차단 사유로 표시한다 |

### 14.2 소스 탐색과 Graphify

| 경로 | 현재 역할 |
|---|---|
| 파일 탐색·검색 | [source_explorer.py](../agent_dev/adapters/source_explorer.py), [source_search.py](../agent_dev/adapters/source_search.py). 등록 모듈·허용 파일만 descriptor 기반으로 열고 경로/링크 이탈 차단, bounded 검색/cursor |
| 그래프 생성 | [source_jobs.py](../agent_dev/adapters/source_jobs.py). 허용된 코드 snapshot을 분리해 선택적 Graphify CLI 실행, 기본은 코드 추출·LLM 추가 호출 없음 |
| 그래프 적용 | 노드/경로 정규화·원문 근거 확인. EXTRACTED와 INFERRED의 신뢰 수준 구분 |
| Workflow 문맥 | `snapshot_tools`의 `graphify` 연결은 docs 앞 도구 단계 등에 사용. 연결이 없으면 optional skip하고 이유를 남김 |
| 병합 후 갱신 | [code_graph.py](../agent_dev/adapters/code_graph.py)의 선택적 갱신. 미등록/도구 없음 등의 skip 가능; 항상 최신이라고 보장하지 않음 |

파일 탐색·검색은 macOS/Linux에서 폴더 기준 열기(`dir_fd`, `O_NOFOLLOW`)로 읽는다. Windows에는 폴더 기준 열기가 없어, 경로의 단계마다 심볼릭 링크·정션(이름을 돌리는 재분석 지점)이 아닌지 확인하고, 연 파일이 확인한 파일과 같은지(`st_dev`, `st_ino`) 대조하며, 폴더 목록은 다 읽은 뒤 경로를 다시 확인해 그사이 바뀌었으면 버린다. OneDrive 자리 표시자처럼 이름을 돌리지 않는 재분석 지점은 일반 파일로 읽는다. Windows에서 모듈 경로가 절대 경로이면(설정 화면이 그렇게 저장한다) 실경로가 프로젝트 폴더 안일 때만 프로젝트 기준 상대 경로로 바꿔 읽고, 밖이면 거부한다(T-100). Graphify가 없어도 기본 소스 탐색은 가능하다. `/source`의 파일 보기는 '현재 원문' 배지(모듈·경로·`content_digest`)를 붙이고, 파일 보기·관계 그래프 탭은 공용 `DevRosterUI.tabs`를 쓴다([코드 뷰어 배지·탭](#change-decision)). 그래프는 탐색·영향 후보를 찾는 보조 자료이며, inferred 관계를 실제 호출·테스트 성공의 증거로 사용하지 않는다.

<a id="legacy"></a>
## 15. 레거시 제거와 남은 이전 도구

레거시 JSON 파이프라인은 0.3.0에서 제거했다([ADR 0003](adr/0003-v2-primary-path.md)). 실행 경로는 승인 snapshot 기반 v2 하나다.

| 구분 | 내용 |
|---|---|
| 제거 | 레거시 CLI·셸(`dev-pipeline`, `ask`, `new-task`, `auto`, `shell`, `mascot`, `discord-listen`, `feedback-watch` 등), 오케스트레이터 `pipeline/`, 레거시 품질 검사 `quality/`, 레거시 큐·상태 저장소(`storage/task_queue`·`agent_status`·`control`·`handoff_store`·`live_log`·`operator_actions`), 실행기 전환(`runners/factory`·`failover`·`agent_runner`·`openai_agent`·`handoff`), Discord 명령 리스너·알림, 데스크톱·웹 마스코트, `ApplicationFacade`·`LegacyPipelinePort`·`LegacyPipelineAdapter`, 작업실의 "기존 CLI 대응표" |
| 남김 | v2가 쓰는 공용 기반(`core/`, 제공자 CLI 실행기 `runners/*_cli`, `storage/process_registry`·`state`, `scm/git_publish`, `config/settings`·`managed_settings`) |
| 이전 도구 | [legacy.py](../agent_dev/migration/legacy.py)와 `devroster refactor migrate/compare`: 옛 작업 공간의 `data/backlog.json` 등을 canonical `legacy` 프로젝트로 가져오고 비교. 입력 원본을 삭제·재작성하지 않음 |
| 레거시 배치 해석 | 설정이 엔진 폴더에 있는 이전 배치(§10.2)를 읽는 코드는 남겼다. 저장 위치 이전으로 옮길 수 있다 |
| 읽기 전용 gate | ADR 0003의 "릴리스 2회 관찰 → 읽기 전용" 절차는 적용하지 않았다. 레거시 쓰기 경로 자체를 지웠기 때문이다. `orchestrator_v2.dual_write`·`legacy_readonly`는 값만 남는다(§3) |

판정 근거: 레거시 CLI와 연결 모듈을 뺀 import 그래프에서 v2 진입점(CLI·웹 앱)이 닿지 않는 모듈을 제거했고, 남은 코드·테스트·스크립트에 제거 모듈 참조가 없음을 확인했다.

<a id="maintenance"></a>
## 16. 변경 영향과 검증 지도

아래 테스트는 변경 시 우선 확인할 위치다. 이 문서 작성 중 전체 테스트/실제 CLI/브라우저 실행을 새로 통과시켰다는 의미는 아니다.

| 변경하려는 것 | 먼저 볼 경계 | 대표 회귀 검증 |
|---|---|---|
| task 상태·승인·SQLite | domain transitions/contracts → store/schema → runtime/publish | [test_workflow_sqlite.py](../tests/test_workflow_sqlite.py), [test_execution_states.py](../tests/test_execution_states.py), [test_workflow_runtime.py](../tests/test_workflow_runtime.py) |
| DAG·역할·세션·재진입 한도 | workflow_graph/project_roles/role_policy/session_output → workflow_dag/phase_catalog → store.execution_usage | [test_workflow_dag.py](../tests/test_workflow_dag.py) — 검증 실패 재진입·체크포인트 복사·AI 호출 기준 시도 수, [test_workflow_sessions.py](../tests/test_workflow_sessions.py), [test_workflow_session_execution.py](../tests/test_workflow_session_execution.py), [test_workflow_session_resume.py](../tests/test_workflow_session_resume.py), [test_workflow_session_attribution.py](../tests/test_workflow_session_attribution.py) |
| 모델·CLI·격리 | ai_providers/runner_registry/cli_runner → runners/cli_home | [test_model_routing.py](../tests/test_model_routing.py), [test_multi_ai.py](../tests/test_multi_ai.py), [test_cli_isolation.py](../tests/test_cli_isolation.py), [test_cli_argv_uniqueness.py](../tests/test_cli_argv_uniqueness.py) — 세 CLI 최종 인수의 격리 옵션 1회·Codex 승인 정책·추가 인수 거부, [test_cli_help_cache.py](../tests/test_cli_help_cache.py) — `--help` 공용 캐시 키·만료·동시 호출, [test_sensitive_paths.py](../tests/test_sensitive_paths.py) — 공통 비밀 목록·`forbidden()` 일치, Claude 권한 규칙(작업 폴더 기준·상위 `secrets` 폴더에 막히지 않음·추가 폴더·홈·관리 폴더·작업 공간 비밀·Windows 경로·0600), 코드 역할의 비밀 경로 변경 거부(작업 폴더 안 링크 경유 포함), 진단 버전 읽기, [test_gemini_policy.py](../tests/test_gemini_policy.py) — Gemini 정책 판정을 파이썬으로 재현(작업 폴더 아래 절대 경로만 읽기·편집, 비밀·비정규 경로 거부, 검색·여러 파일 읽기 도구 거부, 비ASCII 루트, 파일 시스템별 대소문자, Windows 경로, 무시 규칙 끄는 인수, 400자 넘는 루트 거부), 수량자 붙은 그룹 금지·우선순위 범위, 무시 파일 목록, 러너가 쓰는 정책·무시 파일·상대 경로 설정과 상대 경로 불가 시 거부, [test_gemini_login.py](../tests/test_gemini_login.py) — Gemini 로그인 종류 판정 표·경계(앱 홈만 읽음·값 미포함·프로세스 없음)·러너 실패 문구·`/ai` 갱신·진단·Studio, [gemini_login_browser.cjs](../tests/gemini_login_browser.cjs) — Gemini 카드·배너·`?login=`·4개 폭, [test_usage_policy.py](../tests/test_usage_policy.py), [test_ai_calls.py](../tests/test_ai_calls.py), [test_ai_call_readers.py](../tests/test_ai_call_readers.py) |
| 검증·프로세스·worktree | verification/guarded_verification/pytest_attestation/bounded_process/worktrees → publish | [test_verification_scope.py](../tests/test_verification_scope.py), [test_workflow_runtime.py](../tests/test_workflow_runtime.py) — 로컬 완료·`node_modules` 링크, [test_setup_structured_paths.py](../tests/test_setup_structured_paths.py) — 테스트 경로 패턴, [test_bounded_process_waitid.py](../tests/test_bounded_process_waitid.py), [test_git_publish.py](../tests/test_git_publish.py), [test_traceability_current_run.py](../tests/test_traceability_current_run.py) |
| Studio·인계 | application.studio → studio_store/generation/handoff | [test_studio.py](../tests/test_studio.py) — 생성 시간 초과·소요 시간 추정, [test_comment_notes.py](../tests/test_comment_notes.py) — 의견 종류·일괄 처리·인계 참고 사항, [test_wording_edit.py](../tests/test_wording_edit.py) — 문구 빠른 수정, [test_wording_after_handoff.py](../tests/test_wording_after_handoff.py) — 인계 뒤 문구 수정·납품 문서 이어받기·완료 목록, [wording_after_handoff_browser.cjs](../tests/wording_after_handoff_browser.cjs), [test_mock_styles.py](../tests/test_mock_styles.py) — 목업 스타일(T-23 2/2): 테마 값·대비·격리, 렌더러 목록 = `MOCK_STYLES`, 검증, 생성·이어 쓰기의 방향 적용, 스타일 변경·다시 확정·거부, 인계 문구, HTTP, [mock_styles_browser.cjs](../tests/mock_styles_browser.cjs) — 미리보기·취소·적용, 4개 폭, 인계 ZIP `mockup/index.html`, Studio 대 mock.css 단독 비교(캔버스 자체·모든 요소·35개 속성), [test_handoff_readiness.py](../tests/test_handoff_readiness.py) — 인계 준비 조건별 결과·미준비에도 예외 없음, 모든 관점 high 지적의 ZIP·화면 차단과 일반 명세 ZIP 유지, 등록 오류 순서, [studio_address_browser.cjs](../tests/studio_address_browser.cjs)(`test_mock_styles.py`에서 실행) — 단계 주소·view 복원·뒤로/앞으로가기·미저장 확인 취소·지연 응답, 명세서 3칸 스크롤, 인계 패널·단계표·차단, [test_studio_handoff.py](../tests/test_studio_handoff.py) — 다중 모듈 기본 작업·workstreams·모듈 범위 snapshot, [studio_handoff_race.cjs](../tests/studio_handoff_race.cjs) |
| 코드/화면 검토·변경 | development_review/preview_host/traceability/requirement_changes; 화면 changes.js·traceability.js·review.js·source.js → ui-feedback.js(`viewerBadge`·`tabs`) | [test_development_review.py](../tests/test_development_review.py), [test_preview_host.py](../tests/test_preview_host.py), [test_requirement_changes.py](../tests/test_requirement_changes.py), [test_requirement_changes_contract.py](../tests/test_requirement_changes_contract.py), [test_changes_viewer.py](../tests/test_changes_viewer.py) — `link_task_id`가 연결 목록만 좁히고 연결률·요구사항은 전체 기준, 다른 프로젝트·없는 작업 거부, 편집기 `task_id` 실행 목록 유지, 링크 커서만 좁힌 조회로 보냄, [source_viewer_browser.cjs](../tests/source_viewer_browser.cjs)(같은 파일이 실행) — /source '현재 원문' 배지·조회 실패 시 배지 제거·탭 키보드·그래프 1회 로드·CSP 오류 0, [wording_after_handoff_browser.cjs](../tests/wording_after_handoff_browser.cjs) — 카드에 결정 버튼 없음·상세 경유 확인 뒤 적용·거부 필수 입력 오류·거부 실패 시 최신 상태와 이유·Esc는 보내지 않음·`?change_id=` 진입과 없는 ID 안내, [test_signals_browser.cjs](../tests/test_signals_browser.cjs) — /review '변경 diff' 배지(비교 범위·digest)·탭 Tab 진입점, [task3c_ui_behavior.cjs](../tests/task3c_ui_behavior.cjs) — `/traceability?requirement_id=`·`?task_id=` 칩·해제 |
| 위키·출처·재시도 | wiki_knowledge → resolve_snapshot → phase_catalog/session_output → backup | [test_wiki_knowledge.py](../tests/test_wiki_knowledge.py), [test_workflow_session_context.py](../tests/test_workflow_session_context.py), [test_integrated_backup.py](../tests/test_integrated_backup.py) |
| 연결·권한·참고 | integrations/mcp_client/oauth/snapshot_tools/tool_gateway | [test_integrations.py](../tests/test_integrations.py), [test_integration_protocol.py](../tests/test_integration_protocol.py), [test_tool_boundaries.py](../tests/test_tool_boundaries.py) |
| 확정 디자인 | domain/design_reference → design_references/design_assets/mcp_client.request_bytes → store.revise_profile_with → snapshot_tools.approved_records/delivery_nodes/workflow_definitions.design_metadata → artifacts.context/design_delivery → workflow_runtime.runners/cli_runner → backup/storage_migration → design_reference_server/references.js; 4/4는 artifacts.context(`design_comparison_rule`) → api_runner.design_images, review_designs → review_server/preview_host.decide·bootstrap → review.js; 3/4는 design_links → studio_handoff._prepare/_write_handoff·requirement_changes → studio_server/studio.js → application.studio.bundle | [test_approved_designs.py](../tests/test_approved_designs.py) — Figma REST·MCP·Stitch 가짜 연결, node-id·screen_id 요구, 화면 충돌, 서명 주소 미저장, 자산 호스트·리다이렉트·크기·서명, 변경 확인, 프로필 버전, snapshot 고정, 조건 필드, 백업 왕복·변조·고아 자산, HTTP 응답 헤더, [approved_designs_browser.cjs](../tests/approved_designs_browser.cjs) — 지정·축소 이미지·해제 확인·4개 폭, [test_approved_design_delivery.py](../tests/test_approved_design_delivery.py) — 받는 역할 판정·`auto` 값 검사·레거시 명시값 유지·노드별 전달 고정·새 복사본과 요약 예산·변경/손상 시 노드 차단·링크/이름 거부·실행기 폴더 검사·화면 역할 프롬프트와 읽기 폴더·확정 디자인 없는 프로젝트의 키 부재·역할 문구와 스타일 스킬 우선순위, [test_approved_design_handoff.py](../tests/test_approved_design_handoff.py) — 프로필 출발·화면 맞춤·이름 모호·깨진 기록(strict만 거부)·고정 필드, 디자인 없는 인계의 digest 유지, 인계 초안·`PlanDraftCreated`의 고정 필드와 악성 메모·구조 미포함, 미리보기 뒤 변경 시 `STALE_VERSION`, 충돌 시 미리보기 거부, ZIP의 다른 명세 거부·`designs/`·데이터 항목 유지, `/api/studio/designs`·`design-asset` 응답과 연결 안 된 자산 404, 요구사항 변경 인계의 같은 `cache_root`, [approved_design_studio_browser.cjs](../tests/approved_design_studio_browser.cjs) — 배지·`aria-label`·상세 패널·실패 뒤 재시도·다른 revision 응답 버림·메모 글자 처리·4개 폭·과거 버전 숨김, [test_approved_design_qa.py](../tests/test_approved_design_qa.py) — QA·reviewer 비교 점검표와 디자인 없는 작업의 부재, `WorkflowRuntime.runners()`의 `design_cache_root`, 세 공급자 첨부 형식·anthropic cache 표시 위치·세션 중복 제거·디자인 없는 요청 바이트 동일·텍스트 전용 공급자·장수/바이트/요청 한도와 0장 안내·바뀐 이미지 차단, 검토 목록의 작업 범위와 화면 이름 가림·경로와 비교 디자인 기록·읽기 실패 손상 처리, [approved_design_review_browser.cjs](../tests/approved_design_review_browser.cjs) — 나란히 보기·폭 맞추기·비교 결정 기록·손상 경고·디자인 없는 작업 숨김·4개 폭 |
| 공통 기본값·상속·출처 | global_settings/global_schema → settings_resolution → ProjectSetup.apply_global/configuration_provenance | [test_settings_resolution.py](../tests/test_settings_resolution.py), [test_global_settings.py](../tests/test_global_settings.py) — 상속/빈 값/null·상한·revision 충돌·불변 snapshot·v4 업그레이드/백업 |
| 공통 MCP·비밀값 | shared_integrations → integration_store/shared_connection_bindings → credential_store/snapshot_tools | [test_shared_integrations.py](../tests/test_shared_integrations.py), [test_credential_boundaries.py](../tests/test_credential_boundaries.py) — 버전 고정·권한 축소·전체 비활성화·workspace/resource 경계·redaction |
| 소스·그래프 | source_explorer/source_search/source_jobs/code_graph | [test_source_browser.py](../tests/test_source_browser.py), [test_source_search.py](../tests/test_source_search.py) |
| 프로젝트 폴더 제한(T-30) | project_roots.protected_root_problem → project_setup/workspace/workspace_registry/command_line(등록) · workspace_sessions/source_explorer/workflow_runtime(이미 등록된 경우) · app.main(`--root` 기억) | [test_project_roots.py](../tests/test_project_roots.py) — 홈·관리·로그인 폴더 거부, 기존 등록 목록 표시·열기·탐색·실행 거부, 첫 화면 폴더 칸 안내 |
| 신뢰하지 않는 저장소(T-30, D-32) | repository_trust(`effective_untrusted`·`attach`·`trusted_provider`·`trusted_team`·`trust_warning`) → project_setup(`untrusted_repository`)/command_line · workflow_runtime → runner_registry.provider_gate/cli_runner.trust_gate · studio_generation.cli_generate(`trust_scope`)/drift_check/deliverable_drafts · approval_prices/agent_console/messenger(`trust_warning`) | [test_untrusted_repository.py](../tests/test_untrusted_repository.py) — 최신 프로필·판독 실패 차단, 설정 왕복과 기존 digest 불변, Codex만 켠 저장 경고, override·형식 거부, 레지스트리·CLI 어댑터 호출 직전 판정, Studio 생성·검토단·범위, 드리프트 검토자, 승인 경고의 실행 불가 단계, 승인 뒤 표시 반영과 snapshot 고정, [untrusted_repository_browser.cjs](../tests/untrusted_repository_browser.cjs) — 체크박스 키보드 저장·새로고침 유지·4개 폭 |
| 설정 신뢰 고정·검토 목록·리스너·공통 AI 전환(T-58) | trust_outside(엄격 판독·`outside_digest`·`setup_lock`) → workspace_trust(형식 3, `_update` 트랜잭션, `record_trust`·`record_outside`, `status`의 `reason`) → trust_approvals(`trust`·`before_write`·`after_write`·`saving_outside`) → environment(`protect_existing`·`setup_lock`)/messenger(`save_settings`·`MessengerListener.start`·`run`·`poll_once`·`status`)/project_setup(`_save`) → trust_review(`collect`·`approve`) → setup_web(`/api/setup/trust/approve`의 `digest`, `first_shared_ai`)/messenger_server(`autostart`, 저장 뒤 재시작)/setup.js·messengers.js; ai_tools_service.import_project(`trust_required`·`project_local`) | [test_trust_pinning.py](../tests/test_trust_pinning.py) — 목록의 실행 폴더·메신저·환경변수 이름, 못 읽은 부분은 승인 거부, FIFO에서 멈추지 않음, digest 필수·목록 뒤 변경·DB 교체는 stale, 승인 기록 1회, 저장과 승인 경합, 잠금을 거치지 않은 변경, 밖에서 바꾸면 해제·DevRoster 저장은 유지, 환경 지문의 모든 부분, DB 없는 폴더·첫 저장, 저장 중 판정 대기, 설정 잠금 재진입, 트랜잭션 1회 쓰기·오류 시 쓰지 않음, 형식 2 고정. [test_messenger_trust.py](../tests/test_messenger_trust.py) — 미신뢰 조회는 슬랙 호출 0회·정지, 시작·`run`·터미널·자동 시작 거부, 고정값이 깨지면 스스로 정지, 저장 뒤 재시작은 정지 유지. [test_ai_import_trust.py](../tests/test_ai_import_trust.py) — 미신뢰 전환·첫 저장 자동 전환 거부, 프로젝트 안 실행파일은 기본 이름. [test_workspace_trust.py](../tests/test_workspace_trust.py), [test_core_io.py](../tests/test_core_io.py) — Windows 무기한 대기·유한 기한·경합 판별 공유·`read_regular_file` |
| Gemini 실행 환경 `.env`·Claude/Codex 불변식(T-58) | domain/dotenv_format·env_names → gemini_login(`app_home_env`·`login_state`·`app_home_secrets`) → runners/gemini_env(`prepared_environment`·`selected_env_file`·`search_boundary`) → gemini_cli(시스템 설정·환경 조립); diagnostics(`codex_project_trust`) | [test_gemini_env.py](../tests/test_gemini_env.py) — 작업 폴더 쪽 이름 가림·앱 홈 값 채움, 판정과 실행이 같은 파일, 입력 환경 불변, Windows 대소문자, 못 읽는 파일은 실행 전 정지(경로 없음), 링크 따라감, 모든 읽기가 테스트 폴더 안, 러너가 준비한 환경으로 시작. [test_dotenv_format.py](../tests/test_dotenv_format.py) — [dotenv_golden.json](../tests/fixtures/dotenv_golden.json) 일치. [test_env_names.py](../tests/test_env_names.py) — 판정·가림 같은 규칙. [test_runner_trust_invariants.py](../tests/test_runner_trust_invariants.py) — Claude·Codex 러너는 `.env` 자동 로드 없이 한 곳에서만, Codex 프로젝트 신뢰 항목을 쓰지 않음, 진단 경고. 수동: [verify_gemini_env.py](../scripts/verify_gemini_env.py) |
| 저장 위치·외부 설정·이전/복구 | storage_locations → storage_registry → workspace_locator → workspace/project_setup/workflow_runtime/studio_store → storage_migration | [test_storage_locations.py](../tests/test_storage_locations.py), [test_external_workspace_storage.py](../tests/test_external_workspace_storage.py), [test_storage_migration.py](../tests/test_storage_migration.py), [test_settings_review_regressions.py](../tests/test_settings_review_regressions.py) — 레이아웃·포인터 우선순위·빈 DB 대체 금지·복사/검증/전환·중단 재개·변경 후 rollback 거부 |
| 프로젝트 bundle·레거시 자료 가져오기 | backup/backup_capture/database/migration | [test_external_settings_backup.py](../tests/test_external_settings_backup.py), [test_integrated_backup.py](../tests/test_integrated_backup.py), [test_reusable_workspace.py](../tests/test_reusable_workspace.py), [test_workspace_switching.py](../tests/test_workspace_switching.py), [test_refactor_migration.py](../tests/test_refactor_migration.py) — external 논리 경로·credential 제외·portable 복원·기존 이전 호환 |
| 공통 설정 UI·CLI | setup_server/settings.html/settings.js → ProjectSetup/SharedIntegrations/storage_migration, setup_cli/command_line | [test_settings_management_web.py](../tests/test_settings_management_web.py), [settings_management_browser.cjs](../tests/settings_management_browser.cjs), [test_settings_management_e2e.py](../tests/test_settings_management_e2e.py) — `/settings`·프로젝트 반영(미리보기 → 확인)·공통 연결 등록·비활성화(성공 toast, 지정 폼 대신 `/integrations#shared` 링크)·이전/복구 확인 대화상자·location show/plan/apply/recover, [test_settings_apply_target.py](../tests/test_settings_apply_target.py) — 미리보기와 반영 결과 일치·미리보기는 설정·프로필을 쓰지 않음, 기본값 필드 유지와 빈 값(명시값) 구분, `preview_digest` 뒤 공통 상한 추가·더 낮은 상한·`/workflows`식 프로필 변경 시 409와 digest 없는 기존 계약 유지, 미등록·상대 경로 대상 400(effective·preview·apply), 토큰 없는 미리보기 403, 등록된 다른 프로젝트의 `pending_global` 목록·그 프로젝트만 반영, 역할 template 변경 미리보기와 digest 차이, 그리고 [settings_tabs_browser.cjs](../tests/settings_tabs_browser.cjs)(브라우저 환경변수 지정 시) — 구역 hash로 탭 열기·화살표 키·`replaceState`·tab/tabpanel 역할, 가격 자동 갱신이 `/settings`에만 있고 `/setup`은 링크만, 반영 대상 목록·A→B→A 늦은 응답 버림·대상별 지정 보관, 입력 변경·대상 변경 시 미리보기 무효, 확인 취소 시 요청 없음, 공통값 변경 뒤 반영 409와 `preview_digest` 전송, 다른 프로젝트 반영 확인 문구, 이전 실행 확인 취소·새 위치 변경 시 계획 무효, 두 탭 4개 폭 가로 넘침·콘솔 오류 없음 |
| 공통 연결 사용·참고 자료 대상·메신저 범위(T-24 U10) | integration_server(`shared`·`shared-bind`·`shared_state`)/integrations.js → SharedIntegrations.versions·bind, CredentialStore.shared_key_saved, environment.unreadable_keys; settings.js(새 버전 등록); design_reference_server(`attach-target`·bootstrap `profile`·`keep_studio_status`)/references.js → DesignReferences.attach_target·profile_target; messenger_server(bootstrap `project`)/messengers.js | [test_shared_connection_use.py](../tests/test_shared_connection_use.py) — 공통 연결 목록의 허용 필드만(제외 필드 표식 문자열이 응답 JSON 어디에도 없음)·비밀값 이름만(일반 설정 제외, 분류 전이면 모두), `shared-bind`의 토큰 필요(403)·클라이언트 root 무시·버전 고정과 기존 bind 규칙(범위·도구 밖과 일반 설정 이름을 인증으로 쓰면 400·덮어쓰기 경합 409·비활성 뒤 지정 거부), 비활성화 뒤 카드 `shared_state`와 tombstone 버전 목록 유지, 새 버전 등록이 나머지 정의 보존, 참고 자료 대상 잠금과 409, 메신저 bootstrap `project`, stdio 공통 연결은 실행 확인 전 검사 거부, 그리고 [connections_references_browser.cjs](../tests/connections_references_browser.cjs)(브라우저 환경변수 지정 시) — 버전 바꾸면 후보 변경·범위 최소 1·인증 후보·확인 취소 시 요청 없음·409 뒤 초안 유지와 포커스 복귀·성공 뒤 배지 카드, `/settings` 지정 폼 없음·새 버전 등록, `/references` 두 카드·늦은 응답 버림·409 뒤 다시 읽기·확인 취소, `/messengers` 범위 배지·프로젝트 줄·승인 명령 켤 때 위험 확인(Ctrl+Enter 불가, 이미 켜져 있으면 묻지 않음), 4개 폭 가로 넘침 없음 |
| 성공 피드백 toast(T-24 U11 K27) | setup.js·ai.js·workflows.js·changes.js·source.js·review.js·wiki.js의 `done`/`toast` → ui-feedback.js `DevRosterUI.toast`(`#ui-toasts`) | [test_success_toast.py](../tests/test_success_toast.py)가 실행하는 [success_toast_browser.cjs](../tests/success_toast_browser.cjs)(브라우저 환경변수 지정 시) — `/setup` 단계 저장 성공은 toast이고 상태줄에는 다음 행동(환경 진단)만, `/ai` 저장은 toast·상태줄 비움, `/source` 경로 복사는 toast, 저장 409 실패는 상태줄에 남고 toast 없음, 포커스가 toast로 가지 않음, live region은 `#ui-toasts` 하나만 추가(reduced-motion 환경에서 실행), 7개 화면 4개 폭 가로 넘침 없음. 바뀐 기대값: [billing_settings_browser.cjs](../tests/billing_settings_browser.cjs)(설정 저장 성공 → toast), [wording_after_handoff_browser.cjs](../tests/wording_after_handoff_browser.cjs)(변경 적용 성공 → toast) |
| 스킬 번들 | skill_selection → skill_store/skill_cli → workflow_runtime.approved_skills → artifacts → cli_runner | [test_skill_bundles.py](../tests/test_skill_bundles.py) — 카탈로그 고정·선택·상한·digest 불일치·캐시 변조·저장소 설치/정리·충돌·snapshot·실행기 읽기 경로, [test_ui_skills.py](../tests/test_ui_skills.py) — UI 품질·디자인 방향(T-23): 어댑터 기록·카탈로그 선택 키·방향 하나·한도·링크 검사·설치 출처/실패 원인·Studio `design` 안내·설정→설치→역할 `approved_skills` 흐름, `modern-web-guidance` 카탈로그 항목·가드 문구·12개 한도(T-29), [ui_skills_browser.cjs](../tests/ui_skills_browser.cjs) — `/setup#guidance`에서 디자인 방향 선택·스킬 출처·설치 결과·한도 경고(12개)·4개 폭 |
| 프로젝트 설정 단계별 저장·AI 편집 책임 | setup.js(`STEP_COLLECT`·`STEP_RENDER`·`saveSteps`) → setup_server `/api/setup/save`, ai.js(`routingBox`·`routingOf`) → 공통 AI 저장 API → domain/model_routing | [test_setup_steps.py](../tests/test_setup_steps.py)가 실행하는 [setup_steps_browser.cjs](../tests/setup_steps_browser.cjs) — 다른 단계에 잘못된 초안을 둔 채 한 단계 저장·서버 값 불변·초안 유지, 되돌리기, 저장하는 단계의 잘못된 입력은 보내지 않음, 모듈 변경 시 개발·검증 단독 저장 차단과 함께 저장 확인·취소, 409에서 초안 유지, 모듈 이름 변경 시 다른 단계 값 보존·없는 모듈 선택 저장 차단·이름 되돌리면 스킬 연결 복귀, `#roles`·`#guidance` 진입, `/ai` 작업별 자동 선택 세 모델 필수·중복 강도 필드 오류·저장 중 잠금·HTTP 왕복(1440px, 브라우저 환경변수 지정 시), [test_global_ai_tools.py](../tests/test_global_ai_tools.py)·[test_project_setup.py](../tests/test_project_setup.py) — 공통 AI 판별·첫 프로젝트가 공통 AI 도구를 만드는 서버 동작 |
| CLI/Web 노출 | entrypoints/command_line/feature_cli/agent_console → feature_routes/기능별 web handler/assets | [test_workflow_web.py](../tests/test_workflow_web.py), [test_preparation_mode.py](../tests/test_preparation_mode.py), [test_cli_branding.py](../tests/test_cli_branding.py), [test_project_setup.py](../tests/test_project_setup.py) — 기본 명령 가져오기, [workflow_ui_regression.js](../tests/workflow_ui_regression.js) |
| 상태 문구·다음 행동 | domain/status(`STATE_LABEL`·`STATE_GROUP`·`GROUP_LABEL`·`GATE_LABELS`) → task_guidance(`facts`·`guidance`·`annotate`) → task_queries(`tasks`·`explain`)·journey_server → home.js·agent.js·dashboard.js·presentation | [test_task_guidance.py](../tests/test_task_guidance.py) — 상태마다 문구·묶음 하나, 다음 행동 규칙(반려가 승인 대기보다 먼저, `step-approval` 링크 인코딩), 필수 저장소별 게시→검토→완료, 목록당 쿼리 수, 홈과 작업실 일치, gates `passed` 유지와 `label`·`verdict`, 설정을 읽지 못하면 실행 대신 안내, [task_guidance_browser.cjs](../tests/task_guidance_browser.cjs) — 홈 행 버튼 = 작업실 주 버튼, 실패한 검증 표시, 완료·취소 분리, 같은 상태에서 다음 행동 변경 시 다시 그리기, 준비 모드 반영 |
| 실행 상태·단계 승인·개발 흐름 탭 | workflow_definitions.execution_state(`workflow`·`legacy`·`state_label`) → workflow_server(`optional=1`) → step-approval.js → agent.js(`#step-panel`·`panel=steps`)·workflows.js(정의·실행 탭, `#exec-graph`, 미저장 확인) | [test_step_approval.py](../tests/test_step_approval.py) — 저장 Workflow·직접 지정 그래프·legacy 버전 표시, 승인은 기록만·서버 규칙(actor 불일치·오래된 version·반려 재승인 거부), CLI·슬랙이 읽는 키 유지, 앱 서버 경유 Workflow 토큰·Origin 검사, [step_approval_browser.cjs](../tests/step_approval_browser.cjs) — 홈 링크→승인 칸 포커스·확인 대화상자·재조회 뒤 기록·409·먼저 결정·실패 입력 복원·연속 클릭·선택 바꿈 경합·새 회차·취소된 작업·반려·남은 승인 대기·준비 모드 재개 차단·`/workflows` 탭 우선순위와 고정 그래프·미적용 입력 확인·4개 폭, [workflow_ui_regression.js](../tests/workflow_ui_regression.js)(vm, [test_workflow_web.py](../tests/test_workflow_web.py)가 끝까지 실행됐는지 확인) — 실행 탭 별도 그래프·탭·미저장 확인 |
| 메뉴·화면 이동 | navigation.js(묶음·`aliases`·breadcrumb) → 각 화면 breadcrumb·`nav.local-tabs`, agent.js 작업 링크 → journey_server `_link`(task_guidance `link`) | [test_ia_navigation.py](../tests/test_ia_navigation.py) — 링크 인코딩·화면별 묶음 이름과 요구사항 탭, [ia_navigation_browser.cjs](../tests/ia_navigation_browser.cjs) — 5묶음·`/settings`·`/changes` 활성 표시·탭 키보드('변경' 탭이 현재 프로젝트를 붙임)·작업 링크(폴링·수동 선택·없는 작업 안내·특수문자 ID), [navigation_ui_regression.js](../tests/navigation_ui_regression.js) — 메뉴 목적지 허용 목록·묶음 순서·헤더 breadcrumb·끝 `/`·모르는 경로([test_shared_styles.py](../tests/test_shared_styles.py)가 실행) |
| 브라우저 세션·로컬 접근 | local_server.LocalHTTPServer → session.guarded/admit → app.main(브라우저 열기·ticket) | [test_web_session.py](../tests/test_web_session.py) — 세션 없는 요청 거부, 한 번 쓰는 키, 모든 서버 적용. 다른 테스트는 [conftest.py](../tests/conftest.py)가 쿠키를 붙인다 |
| 품질 검사·커버리지 하한 | `.github/workflows/refactor-quality.yml`(quality job) → [ci_local.py](../scripts/ci_local.py) `test_commands` → [coverage_floor.py](../scripts/coverage_floor.py) `PROTECTED` → [coverage_floor.json](../tests/coverage_floor.json) | [test_coverage_floor.py](../tests/test_coverage_floor.py) — 라인+분기 비율·하한 검사·`--update`의 여유와 내리지 않음·`ci_local.py` tests 단계와 workflow 명령 일치·CI 명령의 병렬(`-n` 양수·auto)과 `--cov` 필수, `coverage run` 감싸기·`--no-cov` 거부·테스트 실패 시 하한 검사 생략·측정 데이터 오류(종료 코드 2). 병렬 안전: [test_browser_slots.py](../tests/test_browser_slots.py)(브라우저 동시 실행 슬롯 상한·실패 시 반환·대기 초과 실패), [test_preview_host.py](../tests/test_preview_host.py) `test_worker_port_blocks_do_not_overlap`(워커별 포트 블록, 재시작 워커 거부) |
| AI CLI 프로세스 수명주기(T-39) | runners(claude/codex/gemini) → runners/process.launch(`pin_executable`·리스 감시 접두·등록부) → run_cli → process_group·pipe_ownership; check_server·verification → bounded_process.run_bounded(`watch_parent`) → process_guard 부모 감시 → cli_runner 대기 항목 확인 | [test_cli_process_lifecycle.py](../tests/test_cli_process_lifecycle.py) — 정상 종료 뒤 손자 정리, 그룹을 벗어나 stdout을 쥔 손자, 시간 초과·SIGTERM 무시 뒤 종료, 읽지 않는 큰 stdin, 출력 상한, 긴 줄이 실시간 로그에 원문으로 나가지 않음, 등록 실패·등록부 잠금 기한, Ctrl+C, 실행 파일 절대 경로 고정, 리스 감시(정상 종료·만료), 확인 명령 대기 항목, 부모가 죽으면 게이트 종료, 시작 실패 127 계약. [test_cli_lifecycle_integration.py](../tests/test_cli_lifecycle_integration.py) — 실제 어댑터+확인 명령 서버(반환 순간 확인 명령 없음·`settle_checks` 뒤 `enforce`), 감시 프로세스 시작 경합(SIGSTOP), 상태 전달 전 감시 프로세스 사망 126, 세 러너 실제 진입점(가짜 CLI 실행 파일), 정리 중 Ctrl+C, 잘린 추론 사건이 실시간 로그에 원문으로 안 나감, 끝까지 못 읽은 출력은 성공 아님, 단일 기한, 고정한 배치 파일의 cmd 인용 유지. 공용 도우미 [process_helpers.py](../tests/process_helpers.py) — 좀비를 뺀 생존 판정(`alive`)·`wait_gone`·`GONE_WAIT`·시작 식별이 같을 때만 정리(`cleanup_record`). [test_process_registry.py](../tests/test_process_registry.py) — exec 뒤에도 같은 프로세스, 다른 프로세스가 받은 PID·끝난 프로세스·좀비 제거, T-95 전 항목과 시작 시각을 읽지 못한 항목은 `confirmed: false`로 유지, Linux stat 파싱, 저장 위치 이전 점검이 재사용 PID를 무시, Windows 생존 확인이 콘솔 이벤트를 보내지 않음, 등록부에 신호 경로 없음(CI `portable` 작업 목록에 포함) |
| Git이 무시하는 파일 감시(T-31) | phase_catalog.role_before(`capture(ignored=True)`)·save_baseline(실패 시 거부) → role_execution.enforce(`IGNORED`) → ignored_watch(`snapshot`·`check_git`·`settle`·`still_held`) → dependency_links·domain/sensitive_paths; phase_catalog._enforce(`IgnoredChangesHeld`)·attempt_recovery.settle_held_ignored | [test_ignored_changes.py](../tests/test_ignored_changes.py) — 빌드 산출물은 지우고 계속, 민감·시작 파일 이름은 지우고 한 번 멈춤, 바뀐 연결 패키지는 폴더를 다시 만들 때까지 거부, 새 패키지 거부·지우면 해제, 캐시 하위 폴더만 지우고 나머지 유지, 지워지거나 바뀐 의존성 링크 다시 만듦, 새 훅은 지울 때까지 거부, fsmonitor 설정은 어떤 git 명령보다 먼저 거부, 게시용 branch 두 키만 통과, 중복 설정 값 순서 변경도 변경, `.git` 파일은 되돌리고 거부, 상한 초과는 AI 호출 전 멈춤, 새 항목이 많으면 걷지 않고 지움, 기준선 저장 실패는 AI 호출 전 멈춤, 같은 크기 덮어쓰기+mtime 되돌리기를 ctime으로 잡음, 최근 파일 내용 해시, 지우기가 링크 밖으로 따라가지 않음, 캡처 동등 비교는 추적 파일만, 이 모듈의 git 호출은 fsmonitor를 실행하지 않음 |
| 확인되지 않은 시도 정리(T-31 2단계, D5) | phase_catalog.save_baseline(정책·모듈 저장, `AttemptBaselineSaved`)·workflow_dag.parse_with_repair(`<시도>-repair` 기준선) → recover_interrupted → attempt_recovery(`settle_held_ignored` → `settle_unchecked`) → role_execution(`judge_ignored`·`refused_between`) → phase_catalog.discard_refused(기준선 키 단위 보관) | [test_unchecked_attempts.py](../tests/test_unchecked_attempts.py) — 호출 안에서 거부된 시도의 범위 밖 파일은 다음 실행에서 역할 실행 전에 `.attempts/*-refused`에 복사되고 되돌려짐, 같은 시도의 허용된 작업은 유지(보류 없음), 오류 전 공유 의존성 변경은 다음 실행이 AI 호출 전에 멈춤, 오류로 끝난 시도의 빌드 산출물은 지우고 다음 실행 계속, 파일을 바꾼 형식 복구 호출은 차단 뒤 다음 실행에서 복구 구간(readonly) 변경만 되돌리고 첫 호출 작업은 유지, 시도 사이에서 바꿨다 되돌린 변경(A→B→A)도 구간별로 판정해 되돌림. [test_unchecked_sessions.py](../tests/test_unchecked_sessions.py)(T-96) — 역할 세션이 정상 확인·호출 안 거부·시간 초과·용량 소진·예외·중단 어느 쪽으로 끝나도 다음 실행 전 작업 폴더가 같음(`-session` 기준선, 노드 정책 합집합 판정), 세션 형식 복구 호출의 변경은 세션 구간에서 판정, 세션 확인 뒤 같은 시도의 개별 실행은 그 구간만 그 단계 정책으로 판정하고 구간 사이 왕복은 세션 결과로 복원, 실패한 세션이 연결한 의존성 폴더를 바꾸면 AI 호출 전에 멈춤, tech-writer 직접 쓰기는 끝나는 방식과 상관없이(일반 단계·docs 단독 세션·개별 실행) 읽기 전용으로 되돌리되 확인 뒤 적용된 구조화 수정안은 뒤 단계 실패에도 유지 |
| 강제 종료 뒤 재시작(크래시 주입, T-54 1·2단계) | 리스(`safety.lease`·`command`, TTL 300초) → store.recover_attempts·begin_attempt·assert_lease(fencing) → workflow_runtime.execute·verification(`stored_result`)·publishing(publish·complete, `_lock_file`)·worktrees.prepare·studio_generation(`studio:` 리스 45초)·recover_interrupted; safety.live_commands → backup._quiescent·upgrades.idle·diagnostics(`recovery`); task_queries.explain(`now`)·execution_view; drift_check(`_current`·`_owned`·`_record_owned`) | [test_crash_recovery.py](../tests/test_crash_recovery.py) — 제품 코드에 훅을 두지 않는다. 테스트가 띄운 자식 Python([crash_child.py](../tests/crash_child.py))이 실제 진입점(실행·검증·게시·완료·Studio 생성·스냅숏)을 부르고, 이름 붙은 지점의 함수 하나만 자기 프로세스 안에서 감싸 그 지점에 닿으면 표식 파일을 쓴 뒤 `os._exit(77)`로 끝난다(`finally`·`atexit`·하트비트 스레드가 돌지 않아 리스·명령 행·시도가 강제 종료 때처럼 남음). 멈춘 프로세스 흉내는 깨움 파일을 기다리는 `pause`, 트랜잭션 안·게이트 실행 중·AI CLI 실행 중 종료는 부모의 `process.kill()`. 재시작은 부모 프로세스에서 새 `WorkflowRuntime`의 store·리스 시계를 TTL 뒤로 옮겨 하고(`restarted`), 실제 시계를 읽는 Studio 리스는 리스 행만 만료시킨다(`expire`). 확인하는 것: TTL 안 재실행·같은 원본 저장소의 다른 작업 거부, TTL 뒤 옛 시도 fencing과 이어서 실행(끝난 단계는 AI 재호출 없음), 트랜잭션 도중 종료는 아무것도 남기지 않음, 깨어난 옛 프로세스의 쓰기(시도·노드·검증·게시 기록) 거부, 기록 전 종료된 검증은 다시 실행, 게시·완료 도중 종료 뒤 다시 하면 커밋·기록·PR이 하나, 범위 밖 변경·거부 파일 되돌림 도중 종료(T-31 경로), 심어 둔 `core.fsmonitor`는 재시작에서 실행 전 멈춤, 종료된 프로세스의 게이트·AI CLI와 그 자식도 함께 끝남, Studio 작업은 리스가 끝나면 실패로 정리. 공용 도우미 [crash_harness.py](../tests/crash_harness.py) — 허용 목록 환경(PATH·로캘·이 테스트의 `DEVROSTER_HOME`·`DEVROSTER_VAULT`, 홈·임시 폴더는 테스트 폴더 안), 지점에 닿지 않고 끝나면 실패, 공용 가짜 러너, 실제 AI CLI·Studio 생성·HTTP AI·외부 명령·루프백 밖 네트워크 차단(시도는 기록해 고정물 정리 때 실패). Linux는 본 작업(`-n auto`), macOS·Windows는 `portable` 작업의 별도 단계(15분, `crash-results.xml`)에서 돈다. 2단계(재시작을 막던 제품 결함 수정): 죽은 명령 행은 백업·업그레이드를 막지 않음(`live_commands`: `command:`·`agent-web:` 리스가 살아 있거나 웹 요청이 대기 60초 안인 행만 셈, [test_live_commands.py](../tests/test_live_commands.py)), 리스 없이 실행 중으로 남은 작업은 `EXECUTION_STOPPED`("실행이 중간에 멈췄습니다", resume 안내)·doctor `recovery` 경고([test_execution_stopped.py](../tests/test_execution_stopped.py)), 남은 `index.lock`으로 실패한 게시·로컬 완료는 그 파일 경로를 담은 `POLICY_VIOLATION`(지우지 않음, [test_git_lock_notice.py](../tests/test_git_lock_notice.py)), 결과 기록 직후 멈춘 검증의 재시도는 저장된 결과(`reused: true`, 게이트 재실행 없음, D23, [test_verification_reuse.py](../tests/test_verification_reuse.py)), 멈춘 드리프트 검사는 리스·시작 유예가 끝나면 중단으로 표시되고 바뀐 옛 검사는 AI 호출·결과 기록 없음([test_drift_recovery.py](../tests/test_drift_recovery.py)), 운영 시나리오 E1(크래시 뒤 이어서 실행·검증하고 옛 리스가 끝나면 백업·업그레이드 가능)·E2(리스가 끝나면 멈춤 안내, 이어서 실행하면 사라짐) |
| 감사 기준 불변식(T-35) | 프로세스를 직접 만드는 모듈·800줄 넘는 모듈·사용자 오류 문구 → [audit_scan.py](../tests/audit_scan.py)(AST·파일 읽기만) → `KNOWN_PROCESS_SPAWNERS`·`KNOWN_LARGE_MODULES`·[audit_known_english.json](../tests/audit_known_english.json); source_explorer.forbidden·러너 argv | [test_audit_invariants.py](../tests/test_audit_invariants.py) — 목록에 없는 프로세스 생성·새 800줄 초과·새 영어 오류 문구는 실패, 고친 항목이 목록에 남아도 실패(목록은 줄어들기만). 큰 모듈은 숫자 상한(측정 당시 줄 수 +50)을 넘으면 실패하고, 나누거나(T-51) 같은 PR에서 상한을 올리고 옆 주석에 이유를 적는다. 새 오류 문구는 한국어로 쓴다. 민감 경로 차단 분기 전부·러너 argv에 권한 우회 플래그 없음·Gemini 기본 거부 정책·러너(`agent_dev/runners/`)는 프로세스를 직접 만들지 않음(`runners/process.run_cli` → `pipe_ownership.spawn`, T-39) |

구현 경계 확인에는 `test_workflow_runtime.py`의 application 의존성 검사도 참고한다. 순수 정책은 domain, 외부 I/O는 adapter, 업무 조정은 application에 둔다. 새 기능을 추가할 때 CLI 노출·웹 allowlist·snapshot·권한·저장·백업·오류 표현까지 변경 영향을 확인한다.

검증 수준은 **정적 검사 → fixture/fake-runner 회귀 → 실제 CLI/API → 브라우저·GitHub 등 실제 연동**으로 구분해 기록한다. fake-runner의 세션 성공을 실제 Claude/Codex 로그인·resume·파일 수정 성공으로 보고하지 않는다.

저장소 자체의 CI quality job과 `scripts/ci_local.py`는 전체 테스트를 `python -m pytest -q -n auto --dist loadgroup --cov --cov-report=`(pytest-xdist 병렬, pytest-cov가 워커 측정을 합산, T-91)로 돌린 뒤 `python scripts/coverage_floor.py`로 전체와 보안 경계 모듈 10개(`PROTECTED`)의 커버리지 하한(`tests/coverage_floor.json`)을 확인한다. 하한은 라인+분기 커버리지의 정수 %이고 `--update`로 올리기만 한다. 자식 프로세스에서만 도는 코드는 측정되지 않는다. 병렬 실행에서 테스트는 서로 겹치지 않아야 한다: 나중에 자식 프로세스에 넘길 포트는 `tests/conftest.py`의 `worker_port()`(OS 임시 포트 범위 밖, 워커별 블록)로 고르고, 브라우저는 `tests/browser_session_preload.cjs`가 같은 실행의 워커끼리 동시 3개(`DEVROSTER_TEST_BROWSER_SLOTS`)까지만 띄운다(포트 exclusive listen이라 프로세스가 죽으면 OS가 슬롯을 푼다). 인자 없는 `pytest`는 순차로 돌고, `pyproject.toml`의 `testpaths = ["tests"]` 때문에 저장소 루트에서 돌려도 `tests/`만 모은다(git이 무시하는 폴더의 테스트는 수집하지 않는다). 하한·여유·갱신 절차는 [CONTRIBUTING.md](../CONTRIBUTING.md)를 따른다.

<a id="observations"></a>
## 17. 현재 운영 관측과 계획의 구분

### 17.1 구현과 계획

| 항목 | 상태 |
|---|---|
| 승인 snapshot·DAG·역할 세션·노드별 기록·CLI 격리·위키 revision | 현재 소스에 구현. Codex·Claude CLI로 기획서 → 로컬 완료까지 실제 실행 확인. Gemini CLI의 실제 작업 실행은 미검증 |
| 레거시 엔진 | 제거(§15). 이전 버전 작업 공간의 데이터 가져오기·저장 위치 이전 도구는 유지 |
| 공통 기본값·MCP·외부 프로젝트 설정/DB·관리폴더 이전 | 현재 HEAD에 구현: §9–11·§14, `storage_locations/storage_registry/storage_migration/global_settings/shared_integrations/credential_store` 및 `/settings`. 기존 workspace 전체의 이전 완료나 실제 연동 성공을 뜻하지 않음 |
| 위키 | 승인 기반 revision·snapshot 전달·웹 승인 화면(`/wiki`) 구현 |
| 역할별 스킬 번들 | 구현. 로그인한 CLI가 실제 역할 실행 중 스킬을 여는지는 CLI 버전에 따라 다름 |
| 공통 AI 도구 | 구현. 첫 프로젝트 저장 시 그 AI 설정이 공통 AI 도구가 됨 |
| 확정 디자인(T-28) | 1/4 구현: 지정·고정·변경 확인·snapshot 고정·조건 필드·백업. 2/4 구현: 화면 역할 전달·따르기 지시·전달 폴더·역할/스킬 문구(§14.1). 3/4 구현: Studio 표시(배지·상세)·개발 인계 근거·인계 ZIP `designs/`(§12·§14.1). 4/4 구현: 검토 화면 나란히 비교·비교 디자인 결정 기록, QA·reviewer 비교 점검표, API 실행기 3종 이미지 첨부(§14.1). 픽셀 diff·자동 구현 캡처·나머지 API 이미지 첨부는 후속. 실제 CLI가 전달 폴더의 이미지를 열어 따르는지, 실제 API 모델이 첨부 이미지를 받는지는 확인하지 않았다(테스트는 가짜 실행기·가짜 API 서버). Stitch 자산 받기 호스트는 실제 응답으로 확인하기 전이라 비어 있음. 실제 Figma·Stitch 연결로 확정해 보지는 않았다(테스트는 가짜 연결) |
| 분산 Workflow 엔진·외부 호출 exactly-once | 현재 로컬 엔진이 제공하는 보장이 아님. 필요 시 별도 ADR·설계 필요 |

<a id="documents"></a>
## 18. 문서 갱신 규칙과 관련 문서

### 18.1 변경 시 함께 갱신할 항목

1. 경계/책임/호출 경로가 바뀌면 해당 절·구조도·변경 영향 표를 같은 작업에서 수정한다.
2. 상태·승인·snapshot·DB·저장 경로·권한 변경은 관련 schema/contract/backup과 함께 대조한다. 새로운 결정 이유는 ADR에 남긴다.
3. 구현하지 않은 결정은 §17.1의 계획으로 기록한다. 구현 후 소스·검증 근거를 연결하고 현재 구현 절로 옮긴다.
4. 관련 테스트·문서 링크를 갱신하고, `git diff --check`와 상대 링크를 확인한다. 실행하지 않은 검증은 명시한다.
6. 도식의 Mermaid 원본을 바꾸면 Mermaid CLI(`mmdc`)로 `docs/assets/architecture/`의 PNG/SVG도 함께 갱신하고, 이미지 표시·글자 가독성을 확인한다.

### 18.2 문서 역할 분담

| 문서 | 용도 |
|---|---|
| **이 문서** | 현재 구현의 통합 지도와 유지관리 기준 |
| [README](../README.md) | 제품 개요·실행·기능 진입점 |
| [ADR 0001](adr/0001-local-workflow-engine.md), [ADR 0002](adr/0002-four-session-pipeline.md), [ADR 0003](adr/0003-v2-primary-path.md), [ADR 0004](adr/0004-task-state-guidance.md), [ADR 0005](adr/0005-step-approval-in-work-room.md), [ADR 0006](adr/0006-change-decision-and-viewer-badge.md), [ADR 0007](adr/0007-handoff-readiness-and-studio-address.md), [ADR 0008](adr/0008-setup-step-saves-and-ai-editing.md), [ADR 0009](adr/0009-settings-apply-target-and-preview-digest.md), [ADR 0010](adr/0010-shared-connection-use-and-reference-targets.md) | 엔진·역할 세션·v2 주 경로·로컬 완료·레거시 제거·상태 문구와 다음 행동 정본·작업실 단계 승인·변경 결정은 상세에서 확인 후·코드 뷰어 배지 의미·인계 준비 판단 공통화와 Studio 단계 주소·프로젝트 설정 단계별 저장과 AI 편집 책임·공통 설정 반영 대상과 미리보기 지문·공통 연결 지정 화면 이동과 허용 필드 목록·참고 자료 대상 잠금 결정 이유. 현재 상세 동작은 소스와 대조 |
| [웹](web-user-guide.md)·[설정](setup-user-guide.md)·[Studio](studio-user-guide.md)·[AI](multi-ai-user-guide.md) 가이드 | 사용자별 작업 절차 |
| [재사용](reuse.md)·[운영](operations.md) | 프로젝트 설치·운영 |
| [설계 문서](design/) | 기능별 설계(위키 승인 화면, 슬랙 메신저) |

이 문서는 필요할 때 조회하는 관리 문서다. 프로젝트 프로필의 `context_files`/`role_required_context`에 전체 본문을 자동 등록하지 않는다. 역할에 필요한 절과 소스만 선택해 전달한다.
