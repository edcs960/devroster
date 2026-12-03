---
name: context-gathering
description: 설계·구현·검증을 시작할 때 무엇을 먼저 확인할지
roles: [architect, dba, developer, developer-frontend, developer-backend, developer-infra, test-automation, security]
---

# 컨텍스트 수집

필요한 범위에서 먼저 확인한다. 확인하지 않은 내용은 단정하지 않는다.

- 프로필 문서: 프로젝트 프로필의 `context_files`(공통 개발 표준)와 `role_required_context`(역할별 필수 문서)가 지정한 문서
- 프로젝트 구조, 관련 파일, 기존 컴포넌트·서비스·API 패턴
- 라우팅 구조, 상태 관리 방식, 디자인 시스템·공통 UI 컴포넌트
- 테스트 도구와 테스트 위치, 패키지 스크립트
- DB·ORM·마이그레이션 도구, 기존 스키마·모델·엔티티·repository
- 환경변수 사용 방식
