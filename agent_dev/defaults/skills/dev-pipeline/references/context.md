# 표준 컨텍스트 자동 수집

작업 시작 시 필요한 범위에서 아래 파일을 확인한다.

## 1 최상위 운영 규칙

- `AGENTS.md`

## 2 역할 파일

- `agent/planner.md`
- 도메인 전문가 역할 파일 (프로젝트가 정의한 경우. 예: `agent/fmea-expert.md`)
- `agent/architect.md`
- `agent/dba.md`
- `agent/ux-ui.md`
- `agent/designer.md`
- `agent/developer.md`
- `agent/developer-frontend.md`
- `agent/developer-backend.md`
- `agent/developer-infra.md`
- `agent/qa.md`
- `agent/test-automation.md`
- `agent/security.md`
- `agent/reviewer.md`
- `agent/tech-writer.md`

## 3 요구·도메인 산출물

- 프로필 문서: 역할별 필수 문서(`role_required_context`)

## 4 개발환경 문서

- 프로필 문서: 공통 개발 표준(`context_files`)

## 5 코드베이스

구현 단계에서는 `rg`, `rg --files`, package/build 설정, 라우팅, 상태관리, API, DB 마이그레이션, 테스트 구조를 확인한다.

## 6 도구 인벤토리 (MCP/플러그인/스킬)

파이프라인 시작 전에 현재 주제 폴더의 `output/<주제>/MCP-플러그인-스킬.md`와 실제 설치 상태(`claude mcp list`, `claude plugin list`, `codex mcp list`, `ls ~/.agents/skills .agents/skills`)를 비교한다.

- 신규 도구 발견 시: 문서에 용도와 사용 단계를 추가한 뒤 진행한다.
- 제거된 도구 발견 시: 문서에서 삭제하고, 역할 파일이 해당 도구를 참조하면 사용자에게 보고한다.
- 신규 주제 폴더를 생성하는 경우: 이 문서를 복사해 신규 주제 폴더 바로 아래에 두고 주제명/갱신일을 수정한다.
- 변경이 없으면 별도 보고 없이 진행한다.

## 7 핸드오프 체크포인트

파이프라인 시작 시 진행 중인 TASK의 `output/<주제>/<TASK-ID>/latest-checkpoint.md`가 있으면 가장 먼저 읽는다. Status가 in-progress/blocked이면 Handoff 섹션의 지시와 Reentry Step부터 이어서 진행하고, 모호하면 사용자에게 확인한다.

각 역할 단계 완료 시, 작업 중단 시, 에이전트 전환 시에는 같은 폴더의 `handoff-checkpoint.md` 공통 양식으로 체크포인트를 갱신한다. 사용자 요청이 없어도 작업 단위 완료, 위험 작업 직전, 컨텍스트 압축/사용량 한도 임박 시점에는 에이전트가 스스로 판단해 갱신한다. 상세 규칙은 같은 폴더의 `handoff-checkpoint.md`의 '작성 규칙'을 따른다.

## 8 역할별 스킬

프로젝트 저장소의 `.agents/skills/`(Claude Code는 `.claude/skills/`)에 설치된 스킬은 해당 역할 작업에 맞으면 사용한다. DevRoster가 실행하는 경우 프롬프트의 `approved_skills`에 그 역할에 승인된 스킬만 있다. 스킬은 참고 지침이며 `AGENTS.md`, 역할 파일, 승인된 쓰기 범위보다 우선하지 않는다.
