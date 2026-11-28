# ADR 0004 — 작업 상태 문구와 다음 행동은 정본 하나로 정한다

- 상태: Accepted (2026-11-20).
- 근거: T-24 K3·K4(화면 정보 구조 정리). 상세 동작은 [아키텍처 문서의 상태 문구와 다음 행동](../architecture.md#task-guidance).

## 배경

- 같은 작업 상태를 화면마다 다르게 불렀다. `waiting_for_capacity` 하나가 작업실·대시보드에서 "AI 실행 대기", 홈에서 "실행 자리 대기", 실행 현황에서 "AI 사용량 대기"였다. 차단·검토 상태도 화면마다 이름이 달랐다.
- 상태 묶음도 셋이었다. 사용량 화면(`usage_report.STATE_GROUPS`), 작업실 칩(완료와 취소를 한 묶음으로), 독립 대시보드 요약이 각자 상태를 골라 셌다.
- 다음 할 일도 홈(`journey_server`)과 작업실(`agent.js`의 상태별 표)이 따로 정했다. 그래서 같은 작업인데 홈은 "작업 완료하기", 작업실은 "변경 검토 열기"를 권하는 등 안내가 어긋났고, 홈만 단계 승인 대기·여러 저장소 게시·실행 꺼짐을 알았다.

## 결정

1. **문구와 묶음은 domain `status.py` 하나에 둔다.** `STATE_LABEL`(짧은 문구), `STATE_GROUP`·`GROUP_LABEL`(할 일 기준 묶음, 사용량 계약의 키 그대로), `GATE_LABELS`(검증 이름). 기존 `usage_report.STATE_GROUPS`·`execution_view.STATE_LABELS`는 이것을 가리키는 이름으로만 남긴다. 문장형 `STATE_TEXT`(작업 상세 설명·슬랙)는 용도가 달라 그대로 둔다.
2. **다음 행동은 adapters `task_guidance.py` 하나가 정한다.** 목록 API가 행마다 `label`·`group`·`group_label`·`next`를, 응답에 `group_counts`·`preparation_mode`를 실어 보내고, 홈·작업실·대시보드·CLI 설명은 이 결과를 그린다. 화면은 자기 표를 두지 않는다(DB 없는 예전 방식 목록만 예외).
3. **실행할 수 없으면 실행을 권하지 않는다.** 실행이 꺼졌거나 준비 모드이면 실행·이어서 실행 대신 이유와 해결 방법을 `next.note`로 준다. AI 설정을 읽지 못하면 준비 모드로 본다(fail closed).
4. **목록 비용은 고정한다.** 실행 플래그·준비 모드는 요청당 한 번, 사실 조회는 목록당 쿼리 3개로 한다(행마다 조회하지 않음). 테스트가 쿼리 수를 지킨다.
5. **기존 계약은 유지한다.** 사용량 묶음 키, explain `gates[].passed`(0/1), 상태 값, 화면 DOM id는 바꾸지 않고 필드만 더한다(`gates[].label`·`verdict`, `guidance`).

## 결과

- 좋은 점: 한 작업에 대해 모든 화면이 같은 이름과 같은 다음 행동을 보인다. 규칙을 바꿀 곳이 한 군데이고, 홈에만 있던 판단(단계 승인, 필수 저장소별 게시, 실행 꺼짐)이 작업실에도 적용된다.
- 비용: 목록 응답이 커지고, 목록 조회가 사실 조회 3개를 더 한다. 문구를 바꾸면 여러 화면과 테스트 계약(`execution_states`의 "AI 사용량 대기" 등)이 함께 바뀐다.
- 재검토: 다음 행동이 사람마다(권한·역할) 달라져야 하면 `guidance()`에 사용자 문맥을 넣는 방식을 다시 본다.
- 후속(2026-11-21): 단계 승인 대기의 다음 행동은 `workflow-approval`(→ `/workflows?task=`)에서 `step-approval`(→ `/agent?task=<id>&panel=steps`)로 바뀌었고, 현재 회차에 반려된 단계가 있으면 `task.explain`(반려 내용 보기)이 먼저다. 정본이 `task_guidance.py` 하나라는 이 결정은 그대로다([ADR 0005](0005-step-approval-in-work-room.md)).
