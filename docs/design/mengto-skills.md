# MengTo/Skills 선별 통합 (T-23)

화면 품질 스킬(`ui-quality`)과 디자인 방향(`ui-style`)을 DevRoster 스킬 카탈로그에 넣은 기록이다. 후보 판단, 통합 설계, 검증 증거, 체크포인트를 담는다. 사용법은 [설정 가이드 §8](../setup-user-guide.md#8-역할별-스킬)에 있다.

## 1. 원본 고정

| 항목 | 값 |
|---|---|
| 저장소 | https://github.com/MengTo/Skills |
| 검토·도입 commit | `3cc93458c4949c39a04e938ea7892a1d6d3d40bf` (검토 시점 `main` HEAD와 같음, 사전 조사 commit 이후 새 commit 0개) |
| 스킬 수 | `SKILL.md` 183개 (README 안내 183개와 같음): 3d 16, codex 20, game-combat 6, game-development 21, illustration 14, media 7, ui 3, web-design 92, workflow 4 |
| 라이선스 | 저장소 루트 MIT, Copyright (c) 2026 Meng To. 후보 폴더에 별도 라이선스 파일 없음 |
| 실행 중 `main` 추종 | 없음. 설치는 고정 commit과 `tree_digest`로만 한다 |

## 2. 후보 판단표

| 스킬 (`agent-skills/…`) | 판단 | 역할 | 발동 조건 | 의존성·위험 | 검증 |
|---|---|---|---|---|---|
| ui/no-ai-design-slop | 원본 고정 (`exclude: agents`) | designer, developer-frontend | 화면을 만들거나 고칠 때 | 없음. ARTICLE.md는 같은 폴더. 첫 설치에 원본 전체(약 77MB) 받기 | digest·링크 검사 |
| codex/audit-verify-explain-grade-5 | 원본 고정 (`exclude: demo, agents`) | qa, reviewer | 검토·검증·설명 | 없음 (demo HTML 제외) | digest·링크 검사 |
| ui/audit-ai-design-slop | 로컬 어댑터 | ux-ui, qa, reviewer | 화면 감사(보고만) | 원본이 옆 폴더 문서(`../no-ai-design-slop/ARTICLE.md`)를 참조, 그 문서에 출처 불명 제3자 목록 포함 → 복사하지 않고 직접 쓴 점검 목록 | 링크 검사, 보고만 문구 |
| workflow/workflow-progress-screenshots | 로컬 어댑터 (절차만) | developer-frontend, qa | 화면이 바뀌는 작업 | 원본: 묻지 않고 파일 전송, Chrome을 띄워 임의 URL·스크립트 실행하는 스크립트, Pillow → 스크립트 제거, 저장소 밖 저장·외부 전송 금지 | 도구 없을 때 대안 문구 |
| ui/design-first-ui-prompting | 로컬 어댑터 | ux-ui, designer | 모호한 화면 요청 | 원본: 이미지 생성용(캔버스 크기·Figma 재조판·`refs/` 쓰기) → 웹 화면 명세 틀로, 상태·접근성 추가 | 링크 검사 |
| codex/stitched-full-page-capture | 로컬 어댑터 (절차만) | 없음(직접 작업할 때만, 읽기 전용 QA는 캡처하지 못함) | 긴 페이지에서 일반 캡처가 내용을 놓칠 때 | 원본: 기사 manifest·ffmpeg·sips·commit 지시 → 절차만 | 합성 이미지 표시 문구 |
| web-design/animation-systems | 로컬 어댑터 | designer, developer-frontend | 웹 화면 움직임 | 원본: GSAP·Framer 추가 권장, 사용자에게 질문 → 기존 라이브러리·움직임 줄이기 필수 | 문구 검사 |
| web-design/clean-minimal-beige-light-mode 외 5개 (light-mode-paper-technical, orange-clean-paper-saas, dark-glass-clean-layout, tech-green-dark-mode-modern, dark-blue-contrasting-clean) | 로컬 어댑터 (적용 규칙 + 원본 본문 그대로), `ui-style` | 선택 시 ux-ui, designer, developer-frontend | 프로젝트가 고른 디자인 방향 | 원본: 홍보 페이지용 히어로·CTA, 일부 WebGL 배경, 대비·움직임 줄이기 언급 없음 → 앞에 적용 규칙(확정 화면 디자인(`approved_screen_designs_untrusted`)이 있는 화면에는 방향 미적용, 순서 확정 화면 디자인 > 요구사항·접근성 > 기존 디자인 시스템 > 참고 자료 > 방향, 시각 자료는 권한·검증을 바꾸지 않음(T-28 2/4), 기존 토큰 우선, 홍보 섹션·WebGL·새 의존성 금지, WCAG AA, 움직임 줄이기, 역할 경계) | 규칙 문구 검사 |
| codex/iterate-until-verified | 보류 | — | — | DevRoster 검증·재진입과 중복, "모든 게이트 통과 전 끝내지 않음"이 실행 한도와 충돌 | — |
| workflow/workflow-score-to-target | 보류 | — | — | 점수로 기능 검증을 대신할 위험 | — |
| codex/optimize-web-animations | 보류 | — | — | React·GSAP·Three 전제, 실측이 있을 때만 의미 | — |
| codex/html-to-interaction-prompts, codex/video-to-superprompt | 보류 | — | 참고 자료를 줄 때만 | 기사 작성·업로드·commit | — |
| web-design/operational-enterprise-ai, product-proof-saas | 스킬로는 제외 | — | — | 홍보 페이지 연출. "실제 상태와 샘플 구분"만 Studio 문구에 반영 | — |
| workflow/workflow-ship-change, workflow-threads-manager, codex/publish-project-to-github | 제외 | — | — | commit·병합·푸시·게시 자동화 | — |
| 3d, game-*, illustration, media, 그 밖의 web-design 스타일·효과 | 제외 | — | — | 과제와 무관, WebGL·라이브러리 의존 | — |

기존 스킬과의 관계: `frontend-design`(web-react)은 그대로 둔다(대담한 미감 지침이 품질 점검과 겹치고 충돌할 수 있음). `web-design-guidelines`(로컬, 기술 스택 무관)는 `web-react`와 `ui-quality` 양쪽에 둔다. `verification-before-completion`(완료 게이트)과 `audit-verify-explain-grade-5`(설명)는 역할이 달라 둘 다 둔다. 이 저장소의 `.ai/skills/screen-check`는 캡처·감사 절차를 카탈로그 원본 경로로 가리키고, DevRoster 자체 선택은 바꾸지 않는다.

## 3. 통합 설계

- **묶음**: `ui-quality`(일반 선택 묶음), `ui-style`(`"selectable": false`, 묶음째 고를 수 없음). 둘 다 기존 묶음 뒤에 두어, 역할당 한도(당시 10개, T-29부터 12개·설명 4,000자)에 걸리면 새 스킬부터 빠지고 기존 스킬은 밀려나지 않는다. 디자인 방향은 `ui-quality`보다 앞선다.
- **선택**: 새 설정 키 없음. 디자인 방향은 기존 `skills.roles` 추가 선택에 ux-ui·designer·developer-frontend로 저장한다. `validate`는 `ui-style` 묶음 선택, 방향 두 개, 고르면서 제외한 방향을 거부하고 빈 역할 목록을 저장하지 않는다. `sanitize`는 저장된 방향이 둘이면 카탈로그 순서로 첫 번째만 쓴다. 스택 감지 제안은 바꾸지 않았다(수동 선택).
- **카탈로그 메타데이터**: 항목 키 허용 목록. 선택 키 `note`(200자, 화면 안내), `needs`(`browser`), `adapted_from`(로컬 어댑터만, 알려진 원본 저장소·commit·안전한 경로), `studio_brief`·`studio_tone`(디자인 방향만). DBA 검토 대상 아님(프로필 스키마 변경 없음, 카탈로그는 내장 데이터).
- **어댑터 형식**: `skill_catalog/<이름>/SKILL.md`, `ADAPTER.md`(원본·commit·고친 이유·유지 파일·검증), `LICENSE`(MIT 원문). 스크립트 없음. 기존 package-data(`*/*.md`, `*/LICENSE`)로 배포된다.
- **설치·캐시**: `SkillStore` 그대로, 추가한 것은 (1) 캐시 전 링크 검사 — 코드 블록 밖의 인라인·참조 정의·`href`/`src` 링크를 보고, 폴더 밖 링크(상대·절대·`file:`)는 거부하되 옆 스킬 폴더의 Markdown 상호 참조는 허용(고정 Android 스킬끼리 참조, 카탈로그에 없는 원본 스킬을 가리키면 죽은 링크일 뿐), `SKILL.md`가 가리키는 파일이 없으면 거부, 보조 문서 안의 깨진 링크는 허용(기존 vercel-react-best-practices). 카탈로그 고정 스킬 71개를 고정 commit에서 모두 받아 통과를 확인했다. 원본에 고정 commit이 없으면 `POLICY_VIOLATION`("고정 버전이 원본에 없음"), (2) 결과에 `origin`(cache·fetched·local)과 실패 `codes`. 검증 캐시는 오프라인 재사용, 캐시가 없고 받지 못하면 `CAPABILITY_UNAVAILABLE`, digest·링크 불일치는 `POLICY_VIOLATION`이고 설치하지 않는다. 업데이트는 새 검토 → 카탈로그 commit·digest 갱신 → 명시적 설치.
- **역할 전달**: 기존 승인 스냅샷 `approved_skills`(이름·설명·검증 경로, 본문은 필요할 때 읽음). 스킬 문구는 도구·권한을 늘리지 않는다. 읽기 전용 역할은 그대로다.
- **Studio**: 스킬 파일을 읽지 않는다. 프로필 선택에서 `design` 값(`ui_quality`, `direction{name, brief, tone}`, 참고 자료가 있으면 `references_attached`)을 만들어 "PROJECT RULES"와 따로 붙인다. 사용자인터페이스설계서를 쓰는 호출에만 UI 품질 항목과 "시각 방향" 절 지시를, 목업에는 강조색 tone과 샘플 표시 지시를 넣는다. 선택이 없으면 프롬프트가 지금과 같다. 목업 JSON·검증·렌더러는 바꾸지 않았다(로딩·비활성·반응형은 목업이 표현하지 못한다고 명시). 2/2에서 목업이 방향 테마로 그려지게 바뀌었다(§6).

## 4. 증거 (모두 이 저장소의 테스트, AI 호출 없음)

| 층 | 증거 | 종류 |
|---|---|---|
| 제품 스킬 배포 | `tests/test_ui_skills.py::test_product_flow_select_save_sync_and_role_context`: 격리 프로젝트에서 설정 저장 → 설치(로컬 어댑터 설치, 원본 고정 2개는 네트워크 차단으로 "네트워크 필요") → 상태(설치됨, 한도 초과 없음) → 역할 노드별 `approved_skills` → 디자이너 프롬프트에 든 디자인 방향 경로와 적용 규칙 | 실제 코드 경로, 네트워크만 모의 |
| 선택·한도 | 기존 선택 불변, Vanilla JS, 방향 하나, 저장된 두 방향, 10개 한도(T-29부터 12개)와 모바일 생략 경고 | 단위 |
| 설치 | 링크 이탈·의존 문서 누락·제외 폴더, 캐시·받음·내장·네트워크·무결성 구분, 사용자 스킬 보존, 해제 시 정리 | 단위(로컬 git 원본) |
| 설정 화면 | `tests/ui_skills_browser.cjs`: `ui-style` 체크박스 없음, 방향 선택·저장·선택 안 함, 출처 표시, 저장 전 설치 차단, 설치 결과(내장·네트워크 필요), 1440/1024/768/390 가로 넘침 없음, 콘솔 오류 없음 | 실제 브라우저 |
| Studio | 선택 없을 때 프롬프트 동일, "PROJECT RULES" 아님, 설계서 호출에만, 목업 tone, 참고 자료 우선 문구, 도구 금지 문구 유지 | 단위 |
| 기존 동작 | QA·Reviewer 서브에이전트: 기존 묶음 1~3개의 231개 조합(제외·역할 추가 포함)에서 역할별 후보·저장소 설치 목록이 main과 같음, 선택이 없을 때 Studio 프롬프트가 모든 종류에서 main과 바이트 단위로 같음 | main 대조 |
| 고정 스킬 전체 | 카탈로그 71개(기존 58 + 새 13)를 임시 캐시에 고정 commit으로 받아 digest·링크 검사 통과 | 실제 네트워크 받기 |
| 실제 AI 생성 품질 | **확인하지 않음** (명세에 따라 실제 AI CLI·유료 API를 실행하지 않음) | — |

DevRoster 자체 개발 적용: 설정 화면 변경에 화면 설계 틀(변경 범위 정리), 품질 점검(새 요소는 기존 표·토큰 안에, 스킬 목록은 펼침으로), 감사 관점의 직접 확인, 4개 폭 캡처를 적용했다. 변경 후 캡처는 저장소 밖(작업 임시 폴더)에 남겼다. 변경 전 캡처는 main 작업 트리로 띄운 임시 서버가 설정 API에 403을 돌려줘 얻지 못했다. 변경 전에는 표에 묶음 11개만 있고 디자인 방향 선택·스킬 출처·설치 결과의 캐시/네트워크 구분이 없었다(코드 기준).

## 5. 체크포인트

- 브랜치 `feat/mengto-skills`, 기준 main `642d89e`, **커밋·푸시하지 않음**(명세).
- 변경: `agent_dev/adapters/skill_store.py`, `skill_cli.py`, `studio_generation.py`, `agent_dev/domain/skill_selection.py`, `agent_dev/defaults/skill_catalog/catalog.json`과 어댑터 11개 폴더, `agent_dev/defaults/AGENTS.md` §7.2 한 줄, `agent_dev/ui/assets/setup.{html,js,css}`, `.ai/skills/screen-check/SKILL.md`, `docs/setup-user-guide.md`, 이 문서, `tests/test_ui_skills.py`, `tests/ui_skills_browser.cjs`.
- 미검증·후속:
  - 실제 AI 생성 품질(스킬을 받은 역할·Studio의 실제 산출물)
  - 실행 화면(작업 로그)에 스킬 한도 경고 표시 — 지금은 설정 화면에만. 명세 §5 "실행·설정 화면에서 확인"의 실행 화면 부분은 **미충족**
  - 원본 고정 스킬의 부분 받기(원본 전체 대신 필요한 폴더만)
  - Studio 목업에 디자인 방향 테마 렌더링(T-23 2/2) → 반영함(§6)
  - Figma·Stitch 디자인 충실 구현(T-28) → 1/4(확정 디자인 지정·고정)·2/4(역할 전달, 스타일 스킬 1번 규칙을 확정 화면 디자인 우선으로 정리)·3/4(Studio 표시·인계 전달)·4/4(QA 나란히 비교·API 이미지 첨부) 반영함([확정 디자인 설계](approved-designs.md))
  - `frontmatter()`가 여러 줄 일반 스칼라 설명을 빈 값으로 읽는 기존 문제(한도 계산이 적게 잡힘)
- 원본 재검토: 위 commit에서 판단표의 경로를 다시 읽고, 고정 스킬은 `tree_digest`(제외 목록 포함)를 다시 계산해 카탈로그와 비교한다. 어댑터는 `ADAPTER.md`의 변경 목록과 원본 차이를 확인한다.
- 다음 첫 행동: QA·Reviewer 검증 결과 반영 → 전체 테스트 → 사용자 보고(커밋 여부는 사용자 결정).

## 6. 목업 스타일 (T-23 2/2, 결정 D-25)

1/2에서는 디자인 방향이 목업에 강조색(tone) 하나로만 나타났다. 2/2는 고른 방향을 목업 전체 모양(색·표면·모서리·그림자)으로 그린다. 현재 동작의 정본은 [아키텍처 §12 목업 스타일](../architecture.md#studio), 사용법은 [Studio 가이드 §3 목업 스타일](../studio-user-guide.md#목업-스타일)이다.

- **데이터**: 목업 payload의 선택 키 `style` = 방향 이름(`domain.studio.MOCK_STYLES`, 카탈로그 `ui-style` 6개). 모르는 값과 `null`은 거부한다. `style`이 없는 목업은 payload·digest·모양이 이전과 같다. 새 DB 표·열은 없다.
- **누가 정하나**: DevRoster. 모델이 낸 `style`은 버리고 생성 입력의 방향을 넣는다. 이어 쓰기는 그때의 방향을 넣는다. 방향을 바꿔도 이미 만든 목업은 바뀌지 않고, 화면이 다르다고 안내한다. 목업 저장(`mock-save`)으로는 스타일을 바꿀 수 없다.
- **바꾸기**: `mock-style`이 같은 명세 버전으로 새 목업 버전을 만든다. 모양만 바뀌므로 의견을 모두 옮기고, 유효한 확정 중 미해결 수정 요청이 없는 화면은 다시 확정한다(문구 빠른 수정과 같은 `restamp_plan`/`restamp`). 인계 뒤에는 개발 쪽이 가져간 목업과 달라지므로 거부한다.
- **인계**: 스타일은 검토용 미리보기 모양이지 추가 범위가 아니라는 문구를 `development-handoff.md`와 설계 초안의 목업 스냅샷에 넣는다. 인계 ZIP의 `mockup/index.html`은 저장된 스타일로 그린다.
- **화면**: `mock.css`의 값은 모두 캔버스 `--mock-*` 변수이고, `tone-*`는 강조색만, `style-*`가 모든 값을 정한다. 어두운 스타일은 `color-scheme: dark`. 캔버스에 글자 간격·줄바꿈·대소문자 변환을 직접 정해 Studio·ZIP 페이지 스타일이 새지 않게 했다. DevRoster 자체 화면·글꼴은 바꾸지 않는다. 원본 스킬의 WebGL 배경·홍보 섹션·새 글꼴은 가져오지 않았다.
- **증거**: `tests/test_mock_styles.py`(테마마다 모든 색 값과 대비, 기본값 = 이전 모양, 렌더러 목록 = `MOCK_STYLES` = 카탈로그, 검증, 생성·이어 쓰기, 변경·다시 확정·거부, 인계 문구, HTTP), `tests/mock_styles_browser.cjs`(미리보기·취소·적용, 4개 폭, 캔버스 격리, ZIP 미리보기).

## 7. 최신 웹 플랫폼 기능 스킬 (T-29, 결정 D-27)

- **스킬**: `modern-web-guidance`(source `devroster`, `ui-quality` 묶음 맨 뒤). 소유자가 준 원문을 고친 것이라 `adapted_from`·LICENSE가 없고, 고친 내용은 `ADAPTER.md`에 있다. 대상 역할은 ux-ui·designer·developer-frontend·qa·reviewer.
- **규칙**: 프로젝트 지원 브라우저를 먼저 확인한다. 널리 지원되지 않는 기능은 기능 감지와 대체 동작을 갖춘 점진적 향상으로만 쓴다(표는 `SKILL.md`). 확정 화면 디자인 > 요구사항·접근성 > 프로젝트 디자인 시스템 > 이 스킬. 새 라이브러리·폴리필·빌드 단계 없음, 읽기 전용 노드는 제안만.
- **한도**: 노드당 10개 → 12개. 설명 4,000자는 그대로라, 설명이 긴 스택(core + mobile-expo + ui-quality + 디자인 방향)의 developer-frontend는 11개가 남고 ui-quality 스킬은 경고와 함께 빠진다. 다음 작업 승인부터 적용되며, 승인된 snapshot은 그대로다. 설정 화면 경고 문구도 12개로 바꿨다.
- **증거**: `tests/test_ui_skills.py`(카탈로그 항목·가드 문구·역할 후보·12개 한도·모바일 생략 경고), `tests/ui_skills_browser.cjs`(한도 경고 문구).
