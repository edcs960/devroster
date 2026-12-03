# 역할별 수행 기준

기본 순서(도메인 전문가는 프로젝트가 정의한 경우에만 Planner 다음):

1. Planner
2. 도메인 전문가 (프로젝트에 정의된 경우)
3. Architect
4. DBA
5. UX/UI
6. Designer
7. Developer Common
8. Frontend Developer / Backend Developer / Infra Developer 중 해당 영역
9. QA
10. Test Automation Developer
11. Security Reviewer
12. Reviewer
13. Tech Writer

## 1 Planner

참고: `agent/planner.md`

출력:
- 요구사항 요약
- 사용자 목적
- 기능 범위
- 제외 범위
- 수용 기준
- 가정과 확인 필요 사항

## 2 도메인 전문가 (프로젝트에 정의된 경우)

참고: 프로젝트가 정의한 도메인 전문가 역할 파일

출력:
- 도메인 방법론·표준 기준 적합성 검토
- 도메인 모델과 업무 흐름 검증
- 기존 산출물과 구현 요청 간 불일치 사항

역할이 정의되지 않은 프로젝트에서는 이 단계를 건너뛴다.

## 3 Architect

참고: `agent/architect.md`

출력:
- 현재 구조 분석
- 제안 아키텍처
- 수정 대상 파일
- 데이터/API/상태 흐름
- 구현 순서
- 리스크

## 4 DBA

참고: `agent/dba.md`

DB 변경이 없으면 “DB 변경 없음”과 이유를 명시한다.

출력:
- 데이터 도메인 요약
- 엔티티/테이블/관계 설계
- 제약조건과 인덱스
- 트랜잭션/동시성 전략
- Revision/Audit/History 전략
- 마이그레이션 계획
- 성능/보안 리스크

## 5 UX/UI

참고: `agent/ux-ui.md`

출력:
- 사용자 시나리오
- 화면 흐름
- 정보 구조
- 상태별 UX
- 접근성 고려사항
- Developer에게 전달할 UI 동작 기준

## 6 Designer

참고: `agent/designer.md`

출력:
- 시각적 계층
- 레이아웃/여백/타이포/컬러 기준
- 컴포넌트 스타일 가이드
- 반응형 고려사항

## 7 Developer Common

참고: `agent/developer.md`

수행:
- 구현 계획 작성
- 기존 패턴 확인
- 코드 수정
- 가능한 경우 lint/test/build 실행
- 변경 파일과 검증 결과 정리

## 8 전문 Developer 선택

작업 영역에 따라 아래 역할을 함께 적용한다.

| 영역 | 역할 파일 | 주요 참조 |
|---|---|---|
| Frontend | `agent/developer-frontend.md` | 사용자인터페이스설계서, 프론트엔드 개발표준, 프레임워크·상태관리 구조 |
| Backend | `agent/developer-backend.md` | 인터페이스설계서, 엔티티관계모형기술서, 권한정의서, 백엔드 개발표준 |
| Infra | `agent/developer-infra.md` | 로컬개발/CI/CD/운영 문서 |
| DB/Migration | `agent/dba.md` | 엔티티관계모형기술서, 데이터베이스설계서, 정책정의서 |

복합 기능은 필요한 전문 Developer를 모두 적용한다.

## 9 QA

참고: `agent/qa.md`

출력:
- 테스트 케이스
- 예외/경계값
- 회귀 위험
- DB 무결성/마이그레이션 검증 항목
- 자동화 테스트 후보
- QA 판단

## 10 Test Automation Developer

참고: `agent/test-automation.md`

QA 산출물의 자동화 후보를 실제 테스트 코드로 구현한다. 테스트 코드와 테스트 설정 파일만 수정한다.

출력:
- 추가/변경한 테스트 파일
- 수용 기준별 테스트 매핑
- 실행 결과
- 자동화하지 못한 항목과 이유

## 11 Security Reviewer

참고: `agent/security.md`

코드를 수정하지 않는다.

출력:
- 인증/인가/입력검증/민감정보 관점 발견 사항 (심각도)
- 수정 지시
- 동적 점검(브라우저·API) 결과

## 12 Reviewer

참고: `agent/reviewer.md`

출력:
- 최종 코드 리뷰
- 심각도별 발견 사항
- 보안/성능/유지보수성/DB 무결성 검토
- 승인 가능 여부

## 13 Tech Writer

참고: `agent/tech-writer.md`

`output/<주제>/docs/`와 프로필 문서만 작성·수정한다. 코드 수정 금지.

출력:
- 사용자가이드 갱신 내용
- 운영가이드 갱신 내용
- CHANGELOG 항목
- API 사용 예시 (해당 시)
