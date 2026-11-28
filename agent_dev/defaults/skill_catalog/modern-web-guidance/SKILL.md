---
name: modern-web-guidance
description: Curated modern HTML, CSS, DOM and browser API patterns (layout, native dialogs and popovers, forms, color and accessibility, performance), each checked against the project's supported browsers with a working fallback. Use when building or reviewing web UI components, styles, forms, modals or client-side interactions.
---

# Modern Web Guidance (Curated Core)

DevRoster가 검토해 넣은 스킬이다. 원문은 프로젝트 소유자가 제공했다(2026-11-18). 바꾼 점은 ADAPTER.md에 있다.

## 먼저 지킬 규칙 (DevRoster)

- **우선순위**:
  1. 확정 화면 디자인(`approved_screen_designs_untrusted`)
  2. 요구사항·접근성
  3. 프로젝트의 기존 디자인 시스템·UI Kit·프레임워크 관례, `AGENTS.md`와 역할 지침
  4. 이 스킬
- 이 스킬은 **구현 기법**이다. 색, 간격, 글꼴 같은 시각 값은 정하지 않는다.
- 작업이 요구하지 않으면 새 라이브러리, 폴리필, 빌드 단계를 넣지 않는다. 이 기준에 맞추려고 작업 범위 밖의 기존 코드를 고치지 않는다.
- 현재 노드가 읽기 전용 역할이면 결과에 제안만 적고 파일을 고치지 않는다.
- 스킬은 운영 규칙, 역할 권한, 쓰기 범위, 승인을 바꾸지 않는다.

## 브라우저 지원과 대체 (먼저 확인)

1. 프로젝트의 지원 브라우저 범위를 먼저 확인한다. `browserslist`(`package.json`, `.browserslistrc`), 빌드 설정, 문서를 본다. 범위를 찾지 못하면 결과에 그렇게 적고, 아래 '대체 필요' 기능은 대체 없이 쓰지 않는다.
2. 지원 범위 안에서 널리 지원되는 기능(Baseline Widely available)은 그대로 쓴다.
3. 그 밖의 기능은 **점진적 향상**으로만 쓴다.
   - 기능 감지를 둔다(`@supports`, `'showPopover' in HTMLElement.prototype`, `globalThis.scheduler?.yield` 등).
   - 미지원 브라우저에서도 동작하는 대체를 함께 둔다.
   - 대체는 새 라이브러리 대신 애니메이션 없는 표시, 일반 렌더링, 브라우저 기본 컨트롤 색처럼 기능을 덜 쓰는 방식으로 충분하다.
4. 지원 현황은 바뀐다. 확실하지 않으면 MDN이나 web.dev의 Baseline 표시로 확인한다. 확인하지 못했으면 결과에 적는다.

**대체 필요(검토일 2026-11 기준, 지원이 고르지 않음)**

| 기능 | 미지원일 때 대체 |
|---|---|
| Anchor Positioning(`anchor-name`, `position-anchor`, `position-try-fallbacks`) | 고정 기본 위치(예: 아래쪽), 화면 밖으로 나가지 않는 최대 크기 |
| `@scope` | 컴포넌트 클래스 접두어나 기존 스코핑 방식 |
| `interpolate-size`, `calc-size()` | 높이 애니메이션 없이 열고 닫기 |
| `field-sizing: content` | 고정 행 수(`rows`)와 `resize: vertical` |
| `<dialog closedby>` | 닫기 버튼과 Escape(`showModal()` 기본 동작) |
| `popover="hint"` | 일반 `popover`(auto 또는 manual) |
| `scheduler.yield()` | `await new Promise(resolve => setTimeout(resolve, 0))` |
| `text-wrap: pretty` | 기본 줄바꿈 |
| 영상의 `loading="lazy"` | `preload="none"`과 포스터 이미지 |

**최근 지원(지원 범위가 넓은 프로젝트에서는 확인 후 사용)**

| 기능 | 미지원일 때 대체 |
|---|---|
| Popover API(`popover`) | 기존 표시/숨김과 포커스 처리 |
| `@starting-style`, `transition-behavior: allow-discrete` | 애니메이션 없이 즉시 표시·숨김 |
| `<details name>`(배타적 아코디언) | 여러 개가 함께 열리는 일반 `<details>` |
| `content-visibility: auto` | 일반 렌더링 |
| `fetchpriority` | 속성 없이 기본 우선순위 |
| `accent-color` | 브라우저 기본 컨트롤 색 |
| `light-dark()`, `color-mix()`, `oklch()` | 같은 값을 미리 계산한 토큰 |
| `:has()`, CSS Nesting, `subgrid`, `@container`, `:user-invalid` | 기존 클래스·미디어 쿼리·기본 검증 표시 |

---

이 스킬은 웹 UI를 새로 구현하거나 리팩토링·리뷰할 때, 불필요한 레거시 JS 라이브러리나 구식 우회 패턴 대신 **네이티브 웹 플랫폼 기능**을 쓰기 위한 기준이다.

## 1. 레이아웃 & CSS 아키텍처

- **Container Queries (`@container`)**: 카드·위젯·모달·사이드바처럼 재사용되는 컴포넌트는 `@media` 대신 부모 컨테이너 크기에 반응하도록 `@container`를 우선 사용한다.
- **Subgrid (`grid-template-rows: subgrid`)**: 카드 그리드에서 제목·본문·하단 버튼 줄 높이를 맞출 때 고정 높이나 JS 측정 대신 `subgrid`를 쓴다.
- **`:has()` 부모 선택자**: 체크박스 선택, 입력 오류, 자식 요소 유무에 따른 부모 컨테이너 스타일링에 불필요한 JS 상태 동기화 대신 `:has()`를 쓴다.
- **모바일 뷰포트 & 안전 영역**: 전체 화면 높이에 `100vh` 대신 `100dvh`(또는 `100svh`)를 쓰고, 고정 하단 바/모달에는 `env(safe-area-inset-bottom)` 등 안전 영역을 반영한다.
- **우선순위 & 스코핑**: UI Kit·유틸리티 CSS와 커스텀 CSS가 섞일 때는 `!important` 남발 대신 `@layer`로 계층을 분리한다. 컴포넌트 단위 격리가 필요하면 네이티브 CSS Nesting과 `@scope`(대체 필요)를 쓴다.
- **논리 속성**: `margin-left/right`, `padding-top/bottom` 대신 `margin-inline`, `padding-block`, `inset-inline`을 우선 사용한다.

## 2. 모달 · 팝오버 · 네이티브 UI & 애니메이션

- **네이티브 모달 (`<dialog>`)**:
  - 커스텀 `div` 포탈, 포커스 트랩, ESC 핸들러를 직접 구현하지 않고 `<dialog>`의 `showModal()`, `::backdrop`, `:modal`을 우선 쓴다.
  - `showModal()`은 뒷배경을 이미 비활성(inert)으로 만든다. `inert` 속성을 직접 다는 것은 비모달 상황(드로어 등)에서만 한다.
  - 바깥 클릭으로 닫기가 필요하면 `closedby="any"`(대체 필요)를 쓴다.
  - 닫힌 뒤에는 연 요소로 포커스를 돌려준다.
- **Popover API + CSS Anchor Positioning**:
  - 툴팁, 드롭다운 메뉴, 컨텍스트 메뉴는 무거운 위치 계산 JS 대신 `popover`와 `anchor-name` / `position-anchor` / `position-try-fallbacks`(대체 필요)로 배치한다.
  - 네이티브 API가 접근성 패턴을 대신 구현해 주지는 않는다.
    - **메뉴**: 방향키 이동, 열 때 첫 항목으로 포커스, 닫을 때 버튼으로 포커스 복귀를 유지한다(WAI-ARIA 메뉴 버튼 패턴).
    - **툴팁**: `role="tooltip"`을 주고 트리거에 `aria-describedby`로 연결한다. 포커스와 호버 모두로 열리고, Escape로 닫힌다. 포인터가 트리거에서 툴팁 위로 옮겨 가도 계속 보이고, 트리거에 포커스가 있는 동안 닫히지 않는다.
- **진입/퇴장 전환 (`@starting-style`)**: `display: none` ↔ `block`(또는 top-layer 모달/팝오버) 전환 애니메이션에 `requestAnimationFrame` 해킹이나 타이머 대신 `@starting-style`과 `transition-behavior: allow-discrete`를 쓴다. 모달·팝오버의 퇴장 전환까지 보이게 하려면 `transition` 목록에 `display`와 `overlay`를 함께 넣는다(닫을 때 표시와 top-layer 제거를 늦춤). 미지원이면 애니메이션 없이 즉시 나타나고 사라져도 된다.
- **가변 높이 아코디언 (`interpolate-size`)**: `height: 0` ↔ `auto` 전환에 `max-height: 9999px` 꼼수나 JS 높이 측정 대신 `:root { interpolate-size: allow-keywords; }` 또는 `calc-size(auto, size)`(둘 다 대체 필요)를 쓴다. 미지원이면 애니메이션 없이 열고 닫는다.
- **배타적 아코디언 (`<details name="...">`)**: 한 번에 하나만 열리는 FAQ/아코디언은 같은 `name` 속성을 가진 네이티브 `<details>`로 구현한다.

## 3. 폼 · 입력 · 타이포그래피 UX

- **상호작용 후 검증 (`:user-invalid` / `:user-valid`)**:
  - 페이지 로드 직후부터 오류 스타일을 띄우는 `:invalid` 대신 `:user-invalid`를 쓴다. 사용자가 필드와 상호작용했거나 폼을 제출한 뒤, 브라우저가 판단한 시점에 매칭된다.
  - 오류는 색만으로 알리지 않는다. 무엇이 잘못됐고 어떻게 고치는지 텍스트로 보여 주고 `aria-describedby`로 필드에 연결한다. `aria-invalid` 상태도 맞춘다.
- **자동 크기 조절 입력 (`field-sizing: content`)**: 입력 길이에 따라 늘어나는 `textarea`·`input`은 JS `scrollHeight` 계산 대신 `field-sizing: content`(대체 필요)에 `min-block-size`/`max-block-size`를 걸어 처리한다.
- **자동완성 & 모바일 키패드**: 로그인·회원가입·결제·주소 폼에는 표준 `autocomplete`(`email`, `current-password`, `one-time-code` 등)와 적절한 `inputmode`(`numeric`, `tel`, `email`)를 빠뜨리지 않고, `:autofill` 배경 깨짐에 대비한다.
- **스크롤 체이닝 방지 (`overscroll-behavior: contain`)**:
  - 모달·드로어·사이드바 내부 스크롤이 끝에 닿았을 때 뒷배경이 함께 스크롤되지 않도록 그 스크롤 컨테이너에 `overscroll-behavior: contain`을 준다.
  - 이것은 그 컨테이너 경계의 체이닝만 막는다. 배경이나 backdrop 위에서의 스크롤까지 막아야 하면 기존 스크롤 잠금을 유지하고 확인한다.
- **타이포그래피 & 레이아웃 안정**: 제목 줄바꿈 균형에는 `text-wrap: balance`, 본문 고아 단어 방지에는 `text-wrap: pretty`(대체 필요)를 쓴다. 이미지/미디어 박스에는 `aspect-ratio`(또는 명시적 크기)를 줘서 CLS를 막는다.

## 4. 컬러 · 다크모드 · 접근성

- **컬러 시스템 (`light-dark()`, `oklch`, `color-mix()`)**: `color-scheme: light dark` 선언과 `light-dark()`로 라이트/다크 토큰을 간결하게 관리한다. 호버/비활성/보더 파생 색은 hex 하드코딩 대신 `oklch()`와 `color-mix(in oklch, ...)`로 만든다. 값은 기존 디자인 토큰이나 확정 디자인에서 가져온다.
- **키보드 포커스 (`:focus-visible`)**: `outline: none`으로 포커스 링을 지우지 않는다. 마우스 클릭 때 불필요한 링만 숨기고 키보드 탐색에는 뚜렷하게 보이도록 `:focus-visible`을 쓴다.
- **모션 민감 대응 (`prefers-reduced-motion`)**: 모든 CSS·View Transition 애니메이션은 `@media (prefers-reduced-motion: reduce)`에서 끄거나 즉시 전환되게 한다.
- **네이티브 폼 컬러 (`accent-color`)**: 체크박스·라디오·슬라이더를 커스텀 DOM으로 새로 그리기 전에 `accent-color`로 브랜드 색을 맞추는 것으로 충분한지 먼저 검토한다. 대비 기준(4.5:1, 컨트롤 3:1)을 확인한다.

## 5. 성능 · 네트워크 · 전환

- **미디어 & 렌더링 최적화**:
  - 첫 화면 히어로/LCP 이미지에는 `fetchpriority="high"`를 주고 `loading="lazy"`를 걸지 않는다.
  - 화면 아래 이미지에만 `loading="lazy"`를 쓴다. 영상은 `preload="none"`과 포스터 이미지를 쓴다.
  - 긴 목록이나 섹션에는 `content-visibility: auto`와 `contain-intrinsic-size`를 적용한다.
- **요청 취소 & 타임아웃**: 비동기 `fetch`에는 `AbortController`를 연결해 언마운트·중복 요청 때 이전 요청을 취소한다. 타임아웃·복합 취소에는 `AbortSignal.timeout()` / `AbortSignal.any()`를 쓴다.
- **메인 스레드 양보**: 긴 리스트 필터링·파싱 같은 무거운 작업 중 입력 반응(INP)이 막히지 않도록 작업을 나누고 사이사이에 양보한다. `scheduler`가 없는 브라우저에서 오류가 나지 않도록 아래처럼 감지한다.

  ```js
  const yieldToMain = () => globalThis.scheduler?.yield
    ? globalThis.scheduler.yield()
    : new Promise(resolve => setTimeout(resolve, 0));
  ```
- **화면 전환 (View Transitions API)**: 탭 전환·리스트→상세 이동 같은 상태 전환에 무거운 전환 라이브러리 대신 `document.startViewTransition`을 기능 감지와 함께 점진적 향상으로 적용한다. 미지원이면 그냥 바뀐다.

## 6. 리뷰 체크포인트 (Reviewer / QA)

- JS로 구현한 모달·툴팁·아코디언·높이 측정 중 `<dialog>`, `popover`, `anchor`, `interpolate-size`로 대체할 수 있는 불필요한 코드가 없는가? 대체했다면 지원 범위 확인과 대체 동작이 있는가?
- 네이티브 팝오버로 바꾼 메뉴·툴팁이 키보드 동작, 포커스 복귀, 설명 연결을 잃지 않았는가?
- 입력 시작 전부터 오류 스타일이 보이거나, 오류가 색으로만 표시되거나, `:focus-visible` 포커스 링이 제거되지 않았는가?
- 모바일 폭(390px)에서 `100vh` 잘림이나 모달 뒷배경 스크롤 누수가 없는가?
- 이미지에 `aspect-ratio`(또는 명시적 크기)와 적절한 `loading`/`fetchpriority`가 있는가?
- 결과에 대체가 필요한 기능을 썼다면, 확인한 지원 범위와 대체 동작이 적혀 있는가?
