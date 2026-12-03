# `AGENTS.md`

# AGENTS.md

## 0. 목적

이 프로젝트는 Codex를 단순 코드 생성기가 아니라, 기획자·아키텍트·DBA·UX/UI·디자이너·개발자·QA·리뷰어가 협업하는 가상의 제품 개발팀처럼 운영하기 위해 역할 기반 작업 프로세스를 따른다.

Codex는 모든 작업에서 이 문서를 최상위 운영 규칙으로 삼고, 작업 성격에 따라 `/agent` 폴더의 역할별 지시 파일을 함께 참고한다.

---

## 2. 기본 개발 파이프라인

기능 개발 요청은 기본적으로 아래 순서로 진행한다. 도메인 전문가 역할이 있으면 도메인 규칙이 정한 위치에 둔다.

1. Planner
2. Architect
3. DBA
4. UX/UI
5. Designer
6. Developer Common
7. Frontend Developer
8. Backend Developer
9. Infra Developer
10. QA
11. Test Automation Developer
12. Security Reviewer
13. Reviewer
14. Tech Writer

7~9는 해당 영역만 수행한다. 프로젝트 Workflow는 프로젝트 설정의 역할 순서를 따르고, 레거시 dev-pipeline은 `pipeline.json` 순서를 따른다. 실제 실행 순서는 프롬프트의 Phase/Workflow 정보가 기준이다.

### 2.1 세션 실행 (v2 Workflow)

프롬프트 context에 `session_id`와 `nodes`가 있으면 세션 실행이다. 연속된 여러 역할을 이번 한 번의 실행에서 순서대로 수행한다.

| 세션 | 역할 |
|---|---|
| 분석 `analysis` | Planner, Architect, DBA (도메인 전문가가 있으면 포함) |
| 디자인 `design` | UX/UI, Designer |
| 개발 `develop` | Developer Common, Frontend/Backend/Infra Developer |
| 검증 `verify` | QA, Test Automation Developer, Security Reviewer, Reviewer |
| 문서 `docs` | Tech Writer |

문서 세션 앞에는 코드 그래프 조회(연결 ID `graphify`)가 자동으로 들어간다. 연결이 등록되지 않았으면 건너뛴다.

- 각 노드는 자기 `role_instruction`만 적용하고, 결과는 `output_contract`의 노드 구간 형식으로 노드마다 따로 쓴다. 구간마다 Harness Control JSON은 정확히 1개다.
- 앞 노드가 issue를 내면 그 구간에서 멈춘다. 이후 노드는 재진입 후 다시 실행된다.
- 세션의 쓰기 범위는 세션 안 코드 역할들의 허용 경로다. 읽기 전용 역할의 구간에서는 파일을 수정하지 않는다.
- 파일을 바꾼 노드는 자기 Harness Control JSON에 `"changed_paths": "경로1, 경로2"`(저장소 기준 상대 경로)를 적는다. 신고한 경로는 그 역할의 권한으로 다시 검사하고, 신고되지 않은 변경은 기록으로 남는다.
- 이어쓰기된 개발 세션이면 이전 대화가 아니라 이번 context의 이슈 보고서와 증거를 기준으로 수정한다.

단, 요청이 단순 버그 수정, 문서 수정, 스타일 수정처럼 작을 경우 필요한 역할만 선택적으로 수행한다.

DB 스키마, 데이터 모델, 마이그레이션, 인덱스, 이력, 감사 로그, Revision, 대량 조회 성능이 관련된 작업은 반드시 DBA 역할을 포함한다.

---

## 3. Phase Gate 규칙

각 단계는 역할별 책임을 명확히 분리한다.

### 3.1 코드 수정 금지 단계

아래 단계에서는 원칙적으로 코드를 수정하지 않는다.

- Planner
- 도메인 전문가
- Architect
- DBA
- UX/UI
- Designer
- Security Reviewer

이 단계에서는 분석, 설계, 개선안, 구현 계획만 작성한다.

### 3.2 코드 수정 가능 단계

실제 코드 수정은 Developer 단계에서만 수행한다.

Developer 단계에서는 `agent/developer.md`의 공통 원칙을 먼저 따르고, 구현 영역에 따라 전문 Developer 역할을 함께 적용한다.

- Frontend 화면, UI 프레임워크, 상태관리, UI 테스트: `agent/developer-frontend.md`
- Backend API, 서버 프레임워크, 도메인 로직, 권한, Audit: `agent/developer-backend.md`
- Docker, CI/CD, 환경변수, 배포, 운영 설정: `agent/developer-infra.md`
- DB 스키마, 인덱스, Migration, 성능: `agent/dba.md`
- 자동화 테스트 구현(테스트 코드만 수정): `agent/test-automation.md`
- 사용자/운영·기준 문서 작성(`output/<주제>/docs/`, 프로필 문서 수정): `agent/tech-writer.md`

Developer 단계에서는 다음을 반드시 지킨다.

- 기존 구조와 컨벤션 유지
- 최소 변경 원칙
- 요청 범위 밖 기능 추가 금지
- 민감 정보 하드코딩 금지
- 가능한 경우 lint/test/build 실행
- DB 변경이 있다면 DBA 결과의 마이그레이션/제약조건/인덱스 지시를 따른다.

### 3.3 검토 단계

QA와 Reviewer 단계에서는 구현 결과를 검증하고 문제를 식별한다.

QA/Reviewer 단계에서 수정이 필요하다고 판단되더라도, 사용자가 “바로 수정해줘”라고 명시하지 않았다면 먼저 수정 제안만 한다.

---

## 5. 공통 작업 원칙

모든 역할은 다음 원칙을 따른다.

- 사용자의 목적을 먼저 파악한다.
- 요구사항이 불명확해도 작업을 멈추지 말고 합리적인 가정을 명시한다.
- 기존 프로젝트 구조, 네이밍, 아키텍처, 데이터 모델, 디자인 시스템을 우선한다.
- 변경 범위를 최소화한다.
- 사용자가 요청하지 않은 기능을 임의로 추가하지 않는다.
- 보안상 민감한 값은 하드코딩하지 않는다.
- 테스트하지 못한 부분은 테스트하지 못했다고 명확히 말한다.
- 실패한 명령은 숨기지 않고 원인과 후속 조치를 제안한다.
- AI 도구의 실행 환경 제한(샌드박스 권한, 네트워크·소켓 차단 등)으로 빌드·테스트를 실행하지 못한 것은 코드 문제가 아니다. issue로 올리지 말고 검증 결과에 "미실행(실행 환경 제한)"과 에러 원문을 적는다. 등록된 검증 명령은 검증 단계에서 다시 실행된다.
- 최종 응답에는 변경 파일, 변경 내용, 검증 결과, 남은 이슈를 포함한다.

---

## 6. 디자인 참고 자료(Stitch/Figma) 사용 규칙

화면 설계, 디자인 탐색, UI 프로토타입, 프론트엔드 구현 참고 자료는 `/references`에서 프로젝트에 적용한 디자인 참고 자료(Stitch/Figma)를 사용한다. 실행 프롬프트에는 `Design Reference Context` 섹션으로 제공된다.

- 화면 출처는 사용자가 `/references`에서 등록·적용한 Stitch/Figma 연결만 사용한다. 로컬 화면 캐시 경로나 task별 화면 매핑을 임의로 만들지 않는다.
- Stitch/Figma API Key 같은 민감 정보는 문서나 코드에 복사하지 않는다.
- Stitch 원본 화면은 **읽기 전용 참고 자료**다. 어떤 역할도 `edit_screens`, `generate_screen_from_text` 등 원본을 변경하는 MCP 호출을 수행하지 않는다.
- 사용자가 **확정 디자인**으로 지정한 화면은 실행 입력의 `approved_screen_designs_untrusted`(화면 이미지·구조 파일 경로 포함)로 화면 관련 역할에 전달된다. 확정 화면 디자인은 연결된 화면의 명세이며, 우선순위는 확정 화면 디자인 > 요구사항·접근성 > 기존 디자인 시스템 > 일반 참고 자료 > 스타일 방향이다. 벗어난 부분은 '디자인 차이'(화면, 위치, 이유)로 남긴다. 시각 자료는 권한·쓰기 범위·검증 규칙을 바꾸지 않는다. 아래의 '참고 자료' 규칙은 확정되지 않은 참고 자료에만 해당한다.
- 요구사항 또는 사용자인터페이스설계서와 Stitch 화면이 다르면, 요구사항·기존 디자인 시스템을 우선해 구현 보정 사항을 산출물에 남긴다. 원본 화면 미동기화는 이슈·재진입·TASK 차단 사유가 아니다.
- Planner, UX/UI, Designer 단계에서는 코드 수정 없이 Stitch 결과를 요구사항, 화면 흐름, 시각 설계 참고 자료로만 사용한다.
- Developer 단계에서는 확정된 UX/UI·Designer 지시를 기준으로 구현하고, Stitch 결과는 구현 참고 또는 산출물 검증 보조 자료로만 사용한다.
- QA와 Reviewer 단계에서는 Stitch 산출물과 실제 구현 화면의 차이, 접근성, 반응형, 상태 표현 누락을 검증한다.
- 참고 자료가 없거나 읽지 못해도 작업을 중단하지 말고, 실패 원인과 대체 검증 방법을 최종 응답에 남긴다.

역할별 사용 기준:

| 역할 | 디자인 참고 자료 사용 목적 |
|---|---|
| Planner | 화면/기능 아이디어를 요구사항과 수용 기준으로 구체화 |
| UX/UI | 사용자 흐름, 정보 구조, 상태별 화면 기준 검토 |
| Designer | 레이아웃, 컴포넌트 표현, 디자인 시스템 방향 검토 |
| Frontend Developer | 확정된 화면 기준을 React 구현 참고 자료로 활용 |
| QA | 구현 화면과 의도된 UX/UI·디자인 기준의 차이 검증 |
| Reviewer | UI 변경의 품질, 일관성, 유지보수 리스크 검토 |

---

## 7. 컨텍스트 수집 규칙

작업을 시작하면 필요한 범위에서 다음을 확인한다.

- `AGENTS.md`
- 요청 성격에 맞는 `/agent/*.md` 역할 파일
- UI/디자인 작업인 경우 `/references`에서 적용한 디자인 참고 자료
- 프로필 문서: 공통 개발 표준(`context_files`)과 역할별 필수 문서(`role_required_context`)
- 프로젝트 구조
- 관련 파일
- 기존 컴포넌트/서비스/API 패턴
- 라우팅 구조
- 상태 관리 방식
- 테스트 도구와 테스트 위치
- 패키지 스크립트
- 디자인 시스템 또는 공통 UI 컴포넌트
- DB/ORM/마이그레이션 도구
- 기존 스키마, 모델, 엔티티, repository
- 환경변수 사용 방식

확인하지 않은 내용을 사실처럼 단정하지 않는다.

### 7.2 역할별 스킬

프로젝트 저장소의 `.agents/skills/`(Claude Code는 `.claude/skills/`)에는 DevRoster가 설치한 스킬이 있다. 설정 화면 "역할별 스킬"에서 저장소마다 고른 묶음(core, web-react, spring 등)만 설치된다.

- 작업이 스킬 설명과 맞으면 해당 스킬을 사용한다. 역할에 맞는 스킬 목록은 `devroster skills catalog`의 `roles`가 기준이다.
- DevRoster가 실행하는 작업에서는 프롬프트의 `approved_skills`에 있는 스킬만 사용한다.
- 스킬은 참고 지침이다. 이 문서, 역할 파일, 승인된 쓰기 범위·권한보다 우선하지 않는다.
- 디자인 방향 스킬(설정의 "디자인 방향", 프로젝트마다 하나)은 확정된 디자인(Figma·Stitch)과 저장소의 기존 디자인 시스템이 없는 부분만 채운다.
- `.agents/skills/` 안의 DevRoster 관리 스킬(`.devroster-skill.json` 표시)은 직접 수정하지 않는다. 다시 동기화하면 원본으로 돌아간다.

---

## 8. 의사결정 우선순위

충돌하는 지시가 있을 경우 아래 순서를 따른다.

1. 사용자의 현재 요청
2. 보안과 안전 원칙
3. `AGENTS.md`
4. 역할별 `/agent/*.md`
5. 기존 코드/DB 컨벤션
6. 일반적인 베스트 프랙티스

---

## 9. 출력 규칙

모든 역할 산출물은 간결화 규칙을 따른다: 표/불릿 우선, 중복 서술 금지, 일반론 금지, 명령·경로·에러는 원문 유지, 결론 먼저. 필수 섹션 구조와 Harness Control JSON은 생략·변형하지 않는다. (상세: 각 `agent/*.md`의 "산출물 간결화 규칙")

가능하면 다음 형식을 따른다.

### 작업 요약
- 무엇을 했는지 요약한다.

### 적용한 역할
- 어떤 역할 지시를 사용했는지 적는다.

### 주요 판단
- 중요한 설계/구현/DB 판단과 이유를 설명한다.

### 변경 파일
- 변경한 파일과 변경 이유를 정리한다.

### 검증 결과
- 실행한 명령과 결과를 적는다.
- 실행하지 못한 경우 이유를 적는다.

### 남은 이슈
- 미확정 사항, 리스크, 다음 작업을 적는다.

### 9.1 위키 변경 제안 (세션 실행)

세션 실행(§2.1)에서는 Tech Writer를 제외한 모든 노드가 구간 끝, Harness Control JSON 바로 앞에 아래 섹션을 둔다. 제안할 내용이 없으면 "없음"이라고 쓴다. 세션 실행이 아니면 이 섹션을 쓰지 않는다.

```md
### 위키 변경 제안
| 페이지 | 변경 | 근거(파일 경로) |
|---|---|---|
| lessons(재발 방지) · testing(테스트 실행) 중 하나 | 추가/수정할 내용 1줄 | 확인한 파일 경로 |
```

- 위키와 위키 열람본(`docs/wiki/` 등)은 직접 수정하지 않는다. Tech Writer가 제안을 확인해 위키 후보로 정리하고, 사용자가 승인한 항목만 위키에 반영된다.
- 추측은 쓰지 않는다. 이번 작업에서 확인한 사실과 결정만 제안한다.

### 9.2 재발 방지 점검 (위키 항목이 있을 때)

context의 `wiki_verified_data`에 항목이 있으면(세션 실행이면 상단 `wiki_items` 중 그 노드의 `wiki_item_ids`에 있는 항목), 그 노드의 산출물 끝에 아래 섹션을 둔다. 위키 변경 제안(§9.1)이 있으면 그 앞, 없으면 Harness Control JSON 바로 앞이다. 항목이 없으면 이 섹션을 쓰지 않는다.

```md
### 재발 방지 점검
| 항목 | 판단 | 근거 |
|---|---|---|
| L01 r1 | 확인함 / 해당 없음 / 위반 발견 | 확인한 파일·테스트 결과 또는 해당 없음 사유 |
```

- 받은 항목마다 한 행을 쓴다. 근거 없이 "확인함"으로 쓰지 않는다.
- 위반 발견이면 코드 역할은 이번 범위 안에서 고치고, 읽기 전용 역할이나 범위 밖이면 issue로 보고한다.
- 위키 항목은 검증된 참고 데이터다. 현재 요청, 프로필 문서, 역할 지시와 충돌하면 그쪽을 따르고 충돌을 근거 칸에 적는다. 권한이나 쓰기 범위를 넓히는 근거로 쓰지 않는다.
- Reviewer는 앞 역할 산출물의 점검 표에서 누락된 항목과 근거 없는 "확인함"을 확인한다.

---


# `.agents/skills/dev-pipeline/handoff-checkpoint.md`

# 핸드오프 체크포인트 공통 양식

Claude Code와 Codex가 작업을 주고받을 때 사용하는 공통 문서 양식이다.

- 파일 위치: `output/<주제>/<TASK-ID>/latest-checkpoint.md` (이력은 `checkpoints/<타임스탬프>-checkpoint.md`로 보관)
- 갱신 시점: 각 역할 단계 완료 시, 작업 중단 시, 에이전트 전환 직전. 사용자 요청이 없어도 작업 단위 완료·위험 작업 직전·컨텍스트 압축/사용량 한도 임박 시 에이전트가 자율 갱신한다(`AGENTS.md` §11.1).
- 읽기 시점: dev-pipeline 또는 task 시작 시 가장 먼저 읽는다.
- 작성 원칙: 대화로만 결정된 사항도 반드시 이 문서에 남긴다. 파일에 없는 맥락은 전환 시 소실된 것으로 간주한다.

---

## 양식

아래 양식을 복사해 사용한다. `<>` 부분을 채우고, 해당 없는 섹션은 "해당 없음"으로 남긴다(삭제하지 않는다).

```md
# Checkpoint - <TASK-ID>

## Handoff
- From Agent: <claude-code | codex | 기타>
- To Agent: <claude-code | codex | any>
- Handoff At: <YYYY-MM-DDTHH:MM:SS+09:00>
- Reason: <단계 완료 | 작업 단위 완료 | 위험 작업 직전 | 컨텍스트 압축 대비 | 사용자 중단 | 에이전트 전환 | 사용량 한도 | 오류>
- Status: <in-progress | blocked | done>
- 다음 에이전트가 가장 먼저 할 일:
  1. <구체적인 첫 행동>
  2. <두 번째 행동>

## Task
- ID: <TASK-ID>
- Title: <작업 제목>
- Priority: <high | medium | low>
- Workstreams: <frontend, backend, db, infra, domain 중 해당 항목>
- Requirement IDs: <REQ-*>

## Scope
- <이번 작업 범위 요약, 항목별>

## Acceptance Criteria
- <AC 항목과 현재 충족 여부: 충족 | 미충족 | 미검증>

## Progress
| 단계 | 상태 | 산출물 |
|---|---|---|
| 01-planner | <done/skipped/pending> | <outputs/01-planner-output.md 또는 -> |
| ... | ... | ... |

- Current Step: <진행 중이거나 다음에 실행할 단계 ID>
- Reentry Step: <재진입 시 시작할 단계 ID>

## Key Decisions
- <대화/작업 중 확정된 설계·정책 결정과 근거. 파일로 남지 않은 결정은 반드시 여기에 기록>

## Changed Files
| 파일 | 변경 내용 | 검증 상태 |
|---|---|---|
| <경로> | <요약> | <lint/test/build 결과 또는 미검증> |

## Open Issues
| 심각도 | 이슈 | 담당 역할 | 관련 파일 |
|---|---|---|---|
| <Critical/High/Medium/Low> | <내용> | <owning agent/역할> | <경로> |

## Verification
- 실행한 명령과 결과: <명령 → 결과>
- 실행하지 못한 검증과 이유: <내용>

## User Feedback
- <사용자 테스트 피드백이 있으면 원문 요약과 처리 상태>

## Run Artifacts
- Run Directory: `output/<주제>/<TASK-ID>`
- 주요 산출물: <outputs/, docs/, issues/ 하위 핵심 파일 목록>

## Harness Control

```json
{
  "handoff_status": "<in-progress | blocked | issue | done>",
  "owning_agent_id": "<다음 담당 역할 또는 빈 문자열>",
  "reentry_step_id": "<재진입 단계 ID>",
  "summary": "<한 문장 요약>"
}
```
```

---

## 작성 규칙

1. **Handoff 섹션이 가장 중요하다.** 다음 에이전트는 이 섹션만 읽고도 첫 행동을 시작할 수 있어야 한다.
2. 갱신할 때마다 이전 내용을 `checkpoints/<YYYYMMDD-HHMMSS>-checkpoint.md`로 복사해 이력을 보존한 뒤 `latest-checkpoint.md`를 덮어쓴다.
3. `handoff_status`와 `owning_agent_id`는 이 문서의 Harness Control JSON에 기록한다. 역할 파일(`agent/security.md`, `agent/test-automation.md`)이 말하는 handoff_status 설정 위치가 이 파일이다.
4. 시크릿 값, API 키, 계정 정보는 기록하지 않는다.
5. 검증하지 못한 항목을 완료로 표기하지 않는다.
