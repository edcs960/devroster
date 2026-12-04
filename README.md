# DevRoster

**기획서 한 장에서 검증된 코드까지 — 내 컴퓨터에서, 이미 쓰고 있는 AI 도구로.**

> **English summary** — DevRoster is a local development workbench. You write a plan document; it drafts specifications and clickable mockups, and after you approve them it runs a roster of AI roles (planner, architect, developer, QA, reviewer, …) through the AI CLIs you already use — Codex, Claude Code, Gemini — in isolated Git worktrees. Every task runs from an approved snapshot, must pass your own test and build commands, and finishes with a local fast-forward merge or a GitHub pull request. Everything stays on your machine. The UI and docs are in Korean. Use it only on repositories you trust. On macOS and Linux (with bubblewrap), verification commands run in a sandbox that blocks home-folder secrets and DevRoster's own secrets, keeps DevRoster's state and the source repository read-only, does not write to the home folder (tool caches go to a per-project copy), and cuts off the outside network unless a command is allowed it. Project hooks that run during a task use the same sandbox, and preview services DevRoster starts get the same file restrictions but keep network access. Where no sandbox is available (Windows, or Linux without bubblewrap) they run without one by default and verification and hook results say so. Hooks run outside a task (such as after a Studio confirmation) are not sandboxed, and in trusted repositories Codex CLI file reads are not restricted. Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).

| 한눈에 | 내용 |
|---|---|
| 무엇 | 기획서 → 명세서·목업 → 승인 → AI 역할 개발 → 내 검증 → 병합/PR |
| 어디서 | 내 컴퓨터에서만 실행 (서버·계정 불필요) |
| 무엇으로 | 이미 쓰는 AI CLI(Codex·Claude Code·Gemini) 또는 API 키 |
| 저장 위치 | 프로젝트의 `.agent-dev/`, 작업 산출물은 `output/` |

> **⚠️ 신뢰하는 저장소에서만 쓰세요.** 검증 명령(테스트·빌드)은 macOS·Linux에서 격리 실행됩니다(홈 폴더 비밀·DevRoster 상태 보호, 홈 폴더 쓰기 차단, 외부 네트워크 차단, Linux는 bubblewrap 필요). 작업 중에 실행되는 프로젝트 훅도 같은 방식으로 격리하고, DevRoster가 띄우는 미리보기 서비스는 파일만 격리합니다(네트워크 허용). Windows에서는 격리 없이 내 계정으로 실행되고 검증·훅 결과에 그렇게 표시됩니다. 기본 설정에서 Codex CLI는 작업 폴더 밖 파일도 읽을 수 있습니다. 자세한 내용은 [남은 위험](#남은-위험).

**목차**

- [무엇을 하나요](#무엇을-하나요)
- [주요 기능](#주요-기능)
- [요구 사항](#요구-사항)
- [설치](#설치)
- [빠른 시작](#빠른-시작)
- [화면](#화면)
- [명령어](#명령어)
- [지원 AI 도구](#지원-ai-도구)
- [데이터와 보안](#데이터와-보안)
- [문서](#문서)
- [개발에 참여하기](#개발에-참여하기)
- [설치 파일 만들기](#설치-파일-만들기)
- [라이선스](#라이선스)

## 무엇을 하나요

```text
기획서 ─▶ 명세서·목업 ─▶ 화면 검토·확정 ─▶ 설계·계획 승인 ─▶ 역할별 AI 개발 ─▶ 검증 ─▶ 완료
 (작성)     (AI 생성)        (사람)            (사람)         (AI CLI)       (내 테스트)  (로컬 병합/PR)
```

| 단계 | 누가 | 결과 |
|---|---|---|
| 기획서 작성 | 사람 | 요구사항이 담긴 기획서 |
| 명세서·목업 생성 | AI | 요구사항·수용 기준이 연결된 명세서, 검토용 목업 |
| 화면 검토·확정 | 사람 | 요소별 의견이 반영된 확정 화면 |
| 설계·계획 승인 | 사람 | 설정·역할·규칙이 고정된 snapshot |
| 역할별 개발 | AI CLI | 역할 순서대로 만든 변경 |
| 검증 | 내 테스트·빌드 명령 | 통과 또는 실패 로그와 함께 개발 역할로 되돌아감 |
| 완료 | 사람 + DevRoster | 기본 브랜치 빠른 병합(fast-forward) 또는 GitHub PR |

**다섯 가지 원칙**

- **기획부터 시작합니다.** 기획서를 쓰면 AI가 요구사항·수용 기준이 연결된 명세서와 검토용 목업을 만듭니다. 화면 요소마다 의견을 남기고 확정합니다.
- **사람이 승인한 범위만 실행합니다.** 설계와 계획을 승인하면 그 시점의 설정·역할·규칙이 고정(snapshot)되고, AI는 그 범위 안에서만 작업합니다.
- **역할을 나눠 일합니다.** Planner, Architect, DBA, UX/UI, Developer, QA, Security, Reviewer, Tech Writer 같은 역할이 순서대로 실행됩니다. 연속된 역할은 한 번의 AI 호출로 묶어 비용을 줄입니다.
- **내 검증 명령으로 확인합니다.** 테스트·빌드 명령이 실패하면 실패 로그와 함께 개발 역할로 되돌아가 고칩니다.
- **원본 저장소를 건드리지 않습니다.** 작업마다 전용 Git worktree에서 진행하고, 완료할 때 기본 브랜치에 빠른 병합(fast-forward)하거나 GitHub PR로 냅니다.

## 주요 기능

| 영역 | 기능 |
|---|---|
| **기획** | 기획서 템플릿 · SI 표준 명세 문서 자동 생성(필수 13종 + 선택 9종) · 목업 생성 · 요소별 코멘트·화면 확정 · **명세 독립 검토(무맥락 AI 리뷰어·지적 관리·확정 관문·검토 AI 성적표)** · 개발 인계 |
| **실행** | 승인 snapshot · 역할 기반 Workflow(편집 가능한 DAG) · 세션 묶음 실행 · 작업 전용 worktree · 다중 저장소(프론트·백엔드) 분할 |
| **검증** | 모듈별 검증 명령 · 실패 시 자동 재진입 · 변경 검토 화면(코드·화면 캡처) · **요구사항 드리프트 검사(코드 diff 대조, 검증 관문 연결)** · 요구사항↔테스트 추적 · 요구사항 변경 영향 분석 · **납품 문서(시험 실행·수용 기준 근거 결과서, AI 초안 4종 확정, 인계 기준 ZIP)** |
| **AI 도구** | Codex·Claude·Gemini CLI(앱 전용 로그인, Gemini는 API 키·Google Cloud) · OpenAI·Claude·Gemini·Grok·K-EXAONE API · OpenAI 호환·로컬 모델(Ollama) · 작업 난이도별 모델·추론 강도 자동 선택 |
| **지식·연동** | 승인 기반 프로젝트 위키 · 역할별 스킬 묶음 · MCP 도구 연결 카탈로그(stdio 실행 승인) · Stitch·Figma 디자인 참고 · 슬랙 연동(봇 명령 격리) |
| **프로젝트 AI 규칙** | `.ai/`의 규칙·스킬·훅을 모든 AI 도구(CLI·API)와 Studio에 같게 적용 · CLAUDE.md·AGENTS.md·GEMINI.md 자동 동기화 · 승인한 훅만 실행 |
| **보안·격리** | **저장소 설정 신뢰(외부 설정 자동 실행 차단)** · **프로세스 실행 격리(환경변수 화이트리스트)** · **검증 명령·프로젝트 훅 격리 실행(macOS·Linux, 외부 네트워크 차단)·미리보기 파일 격리** · **로컬 세션 쿠키 보호** · **Linux 설정 DB 교체 감지(생성 시각 대조)** · **공통 인증 값·프로젝트 환경변수 OS 저장소 보관(macOS 키체인)** · **AI CLI 민감 경로 차단(Claude·Gemini)** · **Git 무시 파일 변경 감시** · **신뢰하지 않는 저장소(Codex 제외)** |
| **운영** | 사용량·진행 현황 대시보드(`/usage`, 토큰·예상 비용·캐시 적중률·완료율 자동 갱신) · 공개 가격표 기반 토큰별(입력·출력·캐시 읽기·캐시 생성) 비용 추정·구독형·종량제 구분(구분 이후 승인한 작업의 예산은 종량제만)·프로젝트 환율 · 작업 폴더 정리 화면 · 백업·복원 · 저장 위치 이전 · 데스크톱 앱 빌드 |

## 요구 사항

| 항목 | 필요한 것 |
|---|---|
| **실행 환경** | Python 3.11 이상, Git |
| **AI 도구** | 아래 [지원 AI 도구](#지원-ai-도구) 중 하나 이상 |
| **운영체제** | macOS(전체 테스트), Linux·Windows(자동 테스트만, 실제 사용 미확인) |
| **개발 대상** | Git 저장소이고 첫 커밋이 있어야 하는 프로젝트 |

- **AI 도구 하나 이상**: [Codex CLI](https://github.com/openai/codex), [Claude Code](https://docs.anthropic.com/en/docs/claude-code), [Gemini CLI](https://github.com/google-gemini/gemini-cli) 중 하나(파일 수정이 가능한 개발 역할에 필요), 또는 API 키(명세·목업 생성과 텍스트 단계에 사용)
- **Linux**: 검증 명령 격리 실행에 bubblewrap(`bwrap`)이 필요합니다. 배포판 패키지 관리자로 설치하세요. 없으면 격리 없이 실행하고 검증 결과에 표시합니다(검증 격리를 **필수**로 정한 프로젝트는 검증을 멈춤).
- **Windows**: 검증 명령 격리 실행을 지원하지 않습니다(격리 없이 실행하고 결과에 표시, **필수**로 정한 프로젝트는 검증을 멈춤). 소스 탐색·검색이 폴더 단계마다 링크·정션을 막고 연 파일을 다시 대조하는 방식으로 동작합니다.

> **팁**: 명세서·목업만 만들고 싶다면 API 키만 있어도 됩니다. 파일을 고치는 개발 역할까지 쓰려면 CLI 도구가 하나 이상 필요합니다.

## 설치

세 가지 방법 중 하나를 고릅니다.

| 방법 | 이런 경우 | 명령·파일 |
|---|---|---|
| **앱으로 설치(권장)** | 데스크톱 앱으로 쓰고 싶다 | 저장소를 받아 `scripts/build_macos.command` · `scripts\build_windows.bat` 실행 |
| **명령어로 설치** | 클론 없이 빠르게 설치 | `uv tool install` 또는 `pipx install` |
| **소스로 설치** | 개발에 참여한다 | `git clone` 후 `pip install -e .` |

### 앱으로 설치 (권장)

저장소를 받아 내 컴퓨터에서 앱을 만듭니다. Python 3.11 이상이 필요하고, 처음 한 번은 몇 분 걸립니다.

```sh
git clone https://github.com/edcs960/devroster.git    # 또는 GitHub에서 Code → Download ZIP
```

| OS | 실행할 파일 | 결과 |
|---|---|---|
| **macOS** | Finder에서 `scripts/build_macos.command`를 더블클릭 | `DevRoster.app`을 만들고, 원하면 Applications 폴더에 설치합니다. 내 Mac에서 만든 앱이라 "확인되지 않은 개발자" 경고 없이 열립니다 |
| **Windows** | 탐색기에서 `scripts\build_windows.bat`를 더블클릭 | `dist-app\DevRoster.exe`를 만듭니다. 바탕 화면 등 원하는 곳에 옮겨 더블클릭합니다 |

- ZIP으로 받았거나 macOS에서 더블클릭이 막히면 터미널에서 `bash scripts/build_macos.command`로 실행합니다.
- 새 버전은 저장소를 갱신(`git pull`)한 뒤 같은 파일을 다시 실행하면 됩니다.
- 앱을 실행하면 브라우저에 DevRoster 화면이 열립니다. 이미 실행 중이면 그 화면을 다시 엽니다. 끌 때는 화면 왼쪽 메뉴 맨 아래의 **앱 종료**를 누릅니다.
- AI CLI(Claude Code·Codex 등)는 따로 설치하고 설정 화면에서 로그인합니다.

### 명령어로 설치

클론 없이 설치합니다([uv](https://docs.astral.sh/uv/) 또는 pipx).

```sh
uv tool install git+https://github.com/edcs960/devroster    # 또는: pipx install git+https://github.com/edcs960/devroster
devroster app
```

### 소스로 설치

개발에 참여할 때 사용합니다.

```sh
git clone https://github.com/edcs960/devroster.git
cd devroster
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/devroster --help
```

어디서나 `devroster`로 쓰려면 PATH에 추가합니다.

```sh
ln -s "$PWD/.venv/bin/devroster" ~/.local/bin/devroster   # 예시
```

> **참고**: 런타임 의존성은 없습니다(표준 라이브러리만 사용). AI CLI는 각 도구의 안내대로 따로 설치합니다.

## 빠른 시작

```sh
devroster app --root /path/to/my-project
```

`--root`에는 프로젝트 저장소 폴더를 지정합니다. 홈 폴더, DevRoster 관리 폴더, 로그인 폴더(`.ssh`·`.aws` 등)는 프로젝트로 쓸 수 없습니다([설정 가이드 1단계](docs/setup-user-guide.md#1단계--프로젝트)).

브라우저가 열리면 순서대로 진행합니다.

| # | 화면 | 할 일 |
|---|---|---|
| 1 | **프로젝트 설정** | 폴더와 모듈(프론트·백엔드 등)을 확인합니다. React·Python·Spring Boot 프로젝트는 빌드 파일을 보고 검증 명령을 미리 채웁니다. 저장 후 **환경 진단**을 실행합니다. |
| 2 | **AI 도구** | 사용할 도구를 켜고 **앱 전용 로그인**을 합니다. DevRoster는 개인 터미널의 로그인·설정과 분리된 전용 폴더로 AI CLI를 실행합니다. |
| 3 | **Studio** | 기획서를 쓰거나 Markdown 파일을 가져와 명세서와 목업을 만들고, 화면을 검토해 확정합니다. |
| 4 | **개발 인계** | 확정한 내용으로 설계·계획을 만들고 각각 승인합니다. |
| 5 | **실행 → 검토 → 완료** | 작업을 실행하고, 변경 검토 화면에서 코드와 화면을 확인한 뒤 완료합니다. |

> **주의**: 작업을 등록했다고 개발이 바로 시작되지는 않습니다. 4단계의 설계·계획 승인이 있어야 실행됩니다.

자세한 순서는 [웹 사용 가이드](docs/web-user-guide.md)에 있습니다.

## 화면

`devroster app` 하나로 모든 화면을 씁니다. 왼쪽 **☰ 전체 메뉴**에서 이동합니다. 메뉴는 화면이 영향을 주는 범위로 묶여 있습니다.

| 묶음 | 화면 | 하는 일 |
|---|---|---|
| 홈 | 프로젝트 홈 `/home` | 다음 할 일과 준비 상태 |
| 기획 | Studio `/studio` | 기획서 → 명세서 → 목업 → 화면 확정 → 개발 인계 |
| 개발 | 작업실 `/agent` | 작업 상태·검증 결과 확인, 실행·재개·검증·게시·완료, 개발 흐름 단계 승인, 실행 기록 (이전 개발 현황 `/dashboard` 주소는 이 화면으로 이동). `?task=작업ID`로 작업을 바로 엽니다 |
| 개발 | 변경 검토 `/review` | 파일별 변경, 화면 캡처, 코드·화면 검토 결정 |
| 개발 | 요구사항 `/traceability` `/changes` | 화면 위 **근거 / 변경** 탭: 요구사항과 테스트 연결, 변경 영향과 후속 작업 |
| 개발 | 납품 문서 `/deliverables` | 데이터 전환·총괄시험 계획·사용자·운영자 지침서 초안 만들기·확정, 시험 결과서와 함께 ZIP으로 내려받기 |
| 개발 | 위키 승인 `/wiki` | 재발 방지·테스트 지식 검토 |
| 개발 | 소스 탐색 `/source` | 코드 검색, 관계 그래프(Graphify 선택) |
| 개발 | 사용량·진행 `/usage` | 작업 진행 상태와 완료율, 기간별 AI 호출·토큰·예상 비용(도구·모델·역할·작업·일별), Studio 기획 생성과 그 기획으로 만든 작업을 합친 기획별 사용량 |
| 이 프로젝트 설정 | 프로젝트 설정 `/setup`, 개발 흐름 정의 `/workflows`, 외부 도구 연결 `/integrations`, 화면 참고 자료 `/references` | 폴더·사용할 AI·AI 지침(스킬·규칙)·개발 환경을 단계별 저장, 역할 순서·단계 편집과 프리셋(정의 탭)·작업별 실행 상태(실행 탭), MCP 연결과 공통 연결 사용(버전·자료 범위·도구·인증 선택), Stitch·Figma 참고(Studio 기획 버전·개발 흐름에 따로 적용)와 확정 디자인 |
| 모든 프로젝트 공통 | AI 도구 `/ai`, 공통 설정 `/settings`, 메신저 연결 `/messengers` | AI 도구 로그인·모델·추론 강도·작업별 자동 선택·API 키, 공통 기본값·API 가격 목록 자동 갱신·프로젝트 반영(미리보기 후 확인)·공통 연결 정의·새 버전·비활성화와 유지관리(저장 위치 이전·작업 폴더 정리) 탭, 슬랙 연동(봇 토큰은 공통, 채널·명령·리스너는 프로젝트별) |

**어디서 시작할까**

- 처음 설정 → `/setup` → `/ai`
- 기획부터 → `/studio`
- 작업 상태·실행 → `/agent`
- 결과 확인 → `/review`

## 명령어

웹에서 할 수 있는 일은 터미널에서도 할 수 있습니다. `devroster`만 입력하면 전체 목록이, `devroster <명령> --help`로 세부 옵션이 나옵니다.

**실행·설정**

| 명령 | 설명 |
|---|---|
| `devroster app` | 웹 화면 실행 (`--root`, `--port`) |
| `devroster setup` | 프로젝트 설정 (`--web`, `--check --check-auth`, `--show`) |
| `devroster doctor` | 설치·로그인·저장소 진단 |

**작업·승인**

| 명령 | 설명 |
|---|---|
| `devroster task list` · `run` · `verify` · `resume` · `complete` | 작업 조회·실행·검증·재개·완료 |
| `devroster design` · `plan` | 설계·계획 등록과 승인 |

**규칙·연동·운영**

| 명령 | 설명 |
|---|---|
| `devroster rules show` · `sync` · `check` · `hooks` | 프로젝트 AI 규칙·스킬·훅(`.ai/`) 확인, CLAUDE.md·AGENTS.md·GEMINI.md 동기화, 훅 승인 |
| `devroster messenger listen` | 슬랙 리스너 실행 |
| `devroster backup` | 작업 공간 백업·복원 |

## 지원 AI 도구

| 도구 | 준비할 것 | 쓰이는 곳 |
|---|---|---|
| **Codex / Claude / Gemini CLI** | 설치, 앱 전용 로그인(Gemini는 API 키·Google Cloud) | 개발 역할(파일 읽기·수정), Studio 생성 |
| **OpenAI / Claude / Gemini / Grok API** | 모델 이름, API 키 | Studio 생성, 텍스트 단계 |
| **K-EXAONE API (LG)** | `EXAONE_API_KEY` (모델 `k-exaone_v2.5` 기본 입력) | Studio 생성, 텍스트 단계 |
| **OpenAI 호환 API · Ollama** | 주소, 모델 이름 | Studio 생성, 텍스트 단계 |

> **주의**: API는 파일을 직접 수정하지 않습니다. 실제 개발에는 CLI 도구가 하나 이상 필요합니다.

자세한 연결 방법은 [다중 AI 가이드](docs/multi-ai-user-guide.md)를 참고하세요.

## 데이터와 보안

취약점은 공개 이슈 대신 [보안 정책](SECURITY.md)의 비공개 신고로 알려 주세요. 보안 규칙 요약과 알려진 한계도 그 문서에 있습니다.

| 항목 | 내용 |
|---|---|
| **저장 위치** | 모든 데이터는 내 컴퓨터에 저장됩니다. 설정·DB는 프로젝트의 `.agent-dev/`(또는 관리 폴더), 작업 산출물은 `output/`에 저장됩니다. 서버나 계정이 필요 없습니다. |
| **접속 범위 & 세션 보호** | 웹 화면은 127.0.0.1에서만 열리고, DevRoster가 연 브라우저 세션(HttpOnly, SameSite=Strict 쿠키)에만 응답합니다. 세션 쿠키가 없는 로컬 프로세스나 외부 스크립트의 API 호출을 차단합니다. 같은 컴퓨터에서 실행되는 악성 프로그램까지 완전히 격리하지는 않습니다. |
| **저장소 설정 신뢰** | 외부에서 클론한 프로젝트의 `.agent-dev/` 설정은 사용자가 검토하고 직접 신뢰하기 전까지 AI 실행·검증·로그인이 차단됩니다(`workspace_trust`). Linux에서 파일시스템이 생성 시각(`btime`)을 주면 이를 함께 비교해, inode 번호가 다시 쓰여도 바뀐 DB 파일을 알아챕니다. 신뢰는 사용자가 본 목록과 폴더에 함께 오는 메신저·환경변수 파일 내용에 고정되어, 그 파일이 DevRoster 밖에서 바뀌면 다시 확인을 받습니다. 슬랙 리스너와 공통 AI 도구 전환도 신뢰한 설정에서만 동작합니다. safe-anything 1.1이 설치되어 있으면 신뢰 전에 MCP 연결과 역할 지시 재정의를 오프라인으로 검사해 경고를 보여 줍니다(경고만, 결과는 원문 없이 관리 폴더에만 저장). 신뢰 목록에는 저장소 안의 다른 AI 도구 설정(`.claude/`·`.codex/`·`.cursor/`·`.gemini/`·`.mcp.json`·`.vscode/mcp.json`)도 요청 주소 변경·MCP 서버 정의·훅 표시와 함께 나옵니다. |
| **실행 환경변수 격리** | 검증 명령과 AI 코드 점검 프로세스는 시스템 기본값과 프로젝트가 승인한 환경변수(`environment_keys`)만 받습니다. 사용자 셸의 클라우드 키 같은 **환경변수**는 넘어가지 않습니다. |
| **검증 명령·훅 격리 실행** | 최종 검증, 개발 흐름 중간의 검증 단계, Claude 코드 역할이 단계 도중에 돌리는 확인 명령은 macOS(`sandbox-exec`)·Linux(bubblewrap)에서 격리되어 실행됩니다. 홈 폴더의 비밀 경로(`~/.ssh`·`~/.aws`·클라우드 CLI 설정·개인 AI CLI 로그인 등)와 DevRoster의 비밀(앱 전용 AI CLI 로그인·인증 값 파일)은 읽지도 쓰지도 못하고, DevRoster 상태·설정, 원본 저장소와 Git 폴더, 다른 작업 폴더, 셸 시작 파일·자동 실행 위치는 바꾸지 못합니다. 홈 폴더에도 쓰지 않습니다. 도구 캐시(npm·uv·cargo·Gradle 등)는 DevRoster가 프로젝트별 격리 캐시 폴더로 돌리고, 처음에 내 컴퓨터의 도구 캐시를 복사해 채웁니다. 홈 밖에서도 나중에 실행될 파일이 놓이는 정해 둔 위치(패키지 관리자·응용 프로그램 설치 위치 등)와 홈 밖에 둔 저장소 옆 폴더에는 쓰지 않습니다. 쓸 수 있는 곳은 이 작업의 작업 폴더, 프로젝트 격리 캐시, 임시 폴더이고, 작업 폴더와 캐시 폴더는 격리 안에서 옮기거나 바꿔 놓지 못합니다. 두 OS가 같습니다. 외부 네트워크는 막히고, 설정에서 **네트워크 허용**을 켠 명령만 접속할 수 있습니다. macOS 키체인 서비스와 Docker 소켓에도 닿지 않습니다. 이 컴퓨터에서 실행 중인 다른 프로그램과 시스템 서비스에 닿는 범위도 제한합니다(소켓 접속은 작업 폴더·캐시·프로젝트 전용 임시 폴더 안으로, macOS는 시그널을 같은 격리 안으로 좁히고 앱 열기·클립보드 등 일부 시스템 서비스와 알려진 디버그 포트를 거부, Linux는 전용 임시 폴더·공유 메모리를 쓰고 알려진 시스템 소켓을 가림). 설정 **검증 격리**는 우선 사용(기본: 격리할 수 없으면 격리 없이 실행하고 결과에 표시)·필수(격리할 수 없으면 검증을 멈춤)·끔 중에서 고르며, 저장한 뒤 승인하는 작업부터 적용됩니다. 작업 중에 실행되는 프로젝트 훅(`.ai/hooks`의 코드 수정 직후·검증 전·게시 전 등)도 그 작업의 설정대로 같은 격리를 받고, `hooks.json`에서 `"network": true`를 적은 훅만 외부에 접속합니다(훅 승인 내용에 포함). **필수**인데 격리할 수 없으면 훅을 하나도 실행하지 않습니다(코드 수정 직후·검증 전·게시 전 훅이면 작업이 멈춤). DevRoster가 띄우는 미리보기 서비스도 같은 파일 격리를 받지만, 브라우저가 접속해야 하므로 네트워크는 막지 않습니다(**필수**인데 격리할 수 없으면 미리보기를 시작하지 않음). 계획 승인·빠른 수정 확인 화면에 이 컴퓨터에서 격리할 수 있는지 한 줄로 보여 주고, **필수**인데 격리할 수 없거나 **끔**이면 경고합니다(승인은 막지 않음). |
| **stdio MCP 실행 승인** | stdio MCP 서버는 실행 파일 경로·인수·넘길 환경변수 이름과 실행 파일·스크립트 인수 파일의 **내용**까지 사용자가 확인한 명령만, 확인할 때 잰 그 파일로 시작합니다. 같은 경로의 파일이 바뀌면(업데이트 포함) 다시 확인합니다. 실행할 때 패키지를 내려받는 명령(`npx`·`uvx` 등, 버전 고정 포함)·셸·감싸는 명령·고정하지 않은 컨테이너 이미지는 등록할 수 없습니다. 실행될 코드를 잴 수 있는 형태만 허용해, uv는 `uv run --no-sync 경로.py`만 되고 `go run`·`java` 같은 호스트·테스트 실행·`--watch`·표에 없는 node·python 옵션은 거부합니다([ADR 0016](docs/adr/0016-mcp-launch-grammar.md)). 직접 등록한 연결은 서버가 쓰기 도구로 표시한 도구를 쓰지 않습니다. |
| **AI CLI 격리** | AI CLI는 격리된 설정으로 실행됩니다. 개인 `~/.claude`·`~/.codex`·`~/.gemini`의 로그인·플러그인·MCP를 쓰지 않고, 개발 대상 저장소의 `CLAUDE.md`·`AGENTS.md`를 지시로 읽지 않습니다. 저장소나 개인 홈의 스킬 폴더도 스스로 읽지 않고, 승인된 스킬만 프롬프트와 승인 때 고정한 읽기 전용 사본으로 받습니다. 작업 도중 작업 폴더의 스킬이 바뀌거나 승인한 스킬을 쓸 수 없게 되면 다음 AI 호출 전에 멈춥니다. 스킬의 `scripts/`는 DevRoster가 실행하지 않고 역할에도 실행하지 말라고 지시합니다(지시일 뿐이라 셸이 있는 역할은 저장소 파일로서 실행할 수 있습니다). |
| **신뢰하지 않는 저장소** | 외부 코드·처음 받은 오픈소스 프로젝트는 설정의 개발·검증 단계에서 **신뢰하지 않는 저장소**로 표시할 수 있습니다. 켜면 DevRoster가 실행하는 방식으로는 작업 폴더 밖 파일 읽기가 제한되지 않는 Codex CLI를 그 프로젝트의 작업·검토·Studio·납품 문서 초안에서 쓰지 않습니다([AI 도구 가이드](docs/multi-ai-user-guide.md#신뢰하지-않는-저장소codex-제외)). 끄면(기본값) Codex CLI의 작업 폴더 밖 읽기는 제한되지 않습니다. |
| **비밀값 관리** | 공통 API 키·토큰은 macOS에서 새로 저장할 때 로그인 키체인에 보관하고(실패하거나 `DEVROSTER_VAULT=file`이면 권한 0600 파일), 프로젝트 환경변수 값과 OAuth 액세스 토큰도 같습니다. 그 밖의 OS(Windows는 `DEVROSTER_VAULT=os`일 때 계정 보호 DPAPI)는 권한 0600 파일에 저장합니다. 비밀값은 화면·DB·설정 내보내기·승인 snapshot에 들어가지 않습니다. 공통 API 키·토큰은 `env:KEY` 형식으로 환경변수를 참조할 수 있습니다. |
| **AI 제공자로 가는 내용** | 기획서, 명세, 역할 지시, 작업에 필요한 코드가 선택한 AI 도구로 전송됩니다. 각 제공자의 데이터 정책을 확인하세요. |

### 남은 위험

DevRoster는 아래를 아직 막지 못합니다. **내가 신뢰하는 저장소에서만 쓰세요.**

| 위험 | 내용 |
|---|---|
| **검증 격리가 없는 경우** | Windows에서는 검증 명령을 격리하지 않습니다. Linux에서 bubblewrap이 없거나 실행할 수 없으면, 또는 macOS 격리 도구를 쓸 수 없으면 **우선 사용**(기본) 설정은 격리 없이 실행하고 검증 결과 첫 줄에 "격리 없이 실행"과 이유를 남깁니다. 이때는 테스트·빌드 명령, 프로젝트 훅, 미리보기 서비스와 그것이 실행하는 AI 작성 코드가 내 계정으로 홈 폴더 파일과 네트워크에 접근할 수 있습니다(훅 결과에도 "격리 없이 실행"이 남습니다). 격리가 꼭 필요하면 **필수**로 바꾸세요(격리할 수 없으면 검증을 멈춤). 검증 격리를 **끔**으로 둔 프로젝트와 이 기능이 생기기 전에 승인된 작업도 격리 없이 실행됩니다(설정 신뢰 검토에 경고로 표시). |
| **격리 범위의 한계** | 작업 밖에서 실행되는 프로젝트 훅(Studio 명세서·화면 확정과 개발 인계 때의 훅)과 DevRoster가 띄우지 않고 연결만 하는 미리보기 서비스는 격리하지 않습니다(훅은 환경변수만 제한). stdio MCP 서버는 환경변수만 제한하고 파일·네트워크는 격리하지 않습니다. 격리된 미리보기 서비스도 네트워크에는 접속합니다. 격리 실행에서도 읽기를 막는 곳은 비밀 경로(macOS는 DevRoster 상태 폴더 포함)뿐이라, 그 밖의 홈 폴더 파일(다른 저장소, 도구 설정 등)은 읽을 수 있습니다. 격리 실행은 홈 폴더에 쓰지 못하고(도구 캐시는 프로젝트별 복사본을 씀), 홈 밖에서는 정해 둔 위치와 홈 밖에 둔 저장소 주변에만 쓰기를 막습니다. 그 밖의 위치에 쓴 파일은 막지 않을 수 있습니다. 같은 컴퓨터에서 실행 중인 다른 프로그램·시스템 서비스에 닿는 범위는 알려진 경로만 제한하므로, 목록 밖의 서비스, 사용자 임시 폴더 안에 다른 프로그램이 둔 연결, 다른 프로세스의 명령줄에는 닿을 수 있습니다(macOS에서 격리 밖 Java 프로그램의 연결(attach) 자리는 0.6.1부터 막습니다. 단 HotSpot과 사용자 임시 폴더를 쓰는 OpenJ9에 한하며, 다른 임시 폴더를 쓰는 OpenJ9 JVM은 `-Dcom.ibm.tools.attach.enable=no`로 시작하세요). 네트워크를 막은 검증 명령은 프로젝트 격리 캐시에 없는 패키지를 받지 못해 실패할 수 있습니다(처음 한 번 그 명령의 **네트워크 허용**을 켜서 채움, [운영 가이드](docs/operations.md#격리-때문에-실패할-때)). **네트워크 허용**을 켠 명령과 `"network": true`인 훅은 외부에 접속합니다. macOS에서는 외부 네트워크만 막아, 알려진 디버그 포트를 뺀 이 컴퓨터의 로컬 서비스(localhost의 DB·개발 서버 등)에는 닿습니다. Linux에서 **네트워크 허용**을 켠 명령은 호스트 네트워크를 그대로 써서 이 컴퓨터의 로컬 서비스, 디버그 포트(Node·Chrome·Java·Python 디버거), 추상 유닉스 소켓(X11 등)에도 닿고, 이는 격리 밖에서 코드를 실행하는 길이 될 수 있습니다(제한은 후속 작업). macOS 격리 도구(`sandbox-exec`)는 Apple이 더 이상 권장하지 않는 도구라 이후 macOS에서 바뀌거나 사라질 수 있습니다. 가상 머신·컨테이너 수준의 격리는 아닙니다. |
| **Codex CLI 파일 읽기** | 신뢰하는 저장소(기본값)에서는 DevRoster가 Codex CLI를 실행하는 방식으로 작업 폴더 밖 읽기를 막지 못합니다. 외부·처음 받은 코드는 **신뢰하지 않는 저장소**로 표시하세요(Codex를 쓰지 않음). Claude·Gemini의 민감 경로 차단도 각 도구의 규칙이지 OS 수준 격리는 아닙니다. |
| **MCP 서버 내용 확인의 범위** | stdio MCP 실행 확인은 실행 파일과 인수로 준 스크립트 파일의 내용만 확인합니다. `python -m 모듈`이나 전역 설치 명령이 불러오는 패키지 코드는 확인하지 않고, 확인과 실행 사이에 파일을 바꾸는 것까지는 막지 못합니다. |
| **저장소 안의 지시문** | 저장소의 문서·설정·코드 주석이 AI를 속이려 할 수 있습니다. 출처를 모르는 저장소에서는 쓰지 마세요. |
| **플랫폼** | macOS에서 전체 테스트(브라우저 포함)를 통과했고, Linux·Windows는 자동 테스트(이식 테스트 묶음)만 통과했습니다. Linux·Windows에서 실제 앱 사용은 확인하지 못했습니다. |
| **AI CLI 환경변수** | AI CLI와 git은 사용자 셸의 전체 환경변수를 받습니다(검증·확인 명령, 훅, stdio MCP, 미리보기는 정해진 환경변수만 받음). |
| **같은 컴퓨터의 악성 프로그램** | 같은 사용자 계정으로 도는 악성 프로그램까지 막지는 않습니다. |
| **비용 상한은 추정치이고 새 호출만 막음** | 예산과 하루 상한은 보고된 사용량과 가격표로 계산한 **추정 비용**이며 실제 청구액이 아닙니다(구독형·비용을 모르는 호출은 들어가지 않음). 하루 상한은 새 AI 호출을 시작하기 전에 막는 선이라, 진행 중이던 호출은 끝까지 실행되고 여러 작업·Studio가 동시에 시작한 호출만큼 상한을 넘을 수 있습니다. 실제 지출 한도는 각 AI 제공자의 결제 설정에서도 걸어 두세요. |

## 문서

| 문서 | 내용 |
|---|---|
| [웹 사용 가이드](docs/web-user-guide.md) | 화면별 사용 순서, 세션 실행, 위키 승인, 슬랙 연동 |
| [설정 가이드](docs/setup-user-guide.md) | 프로젝트·AI·검증·환경변수 설정 |
| [Studio 가이드](docs/studio-user-guide.md) | 기획서 → 명세서 → 목업 → 인계 |
| [다중 AI 가이드](docs/multi-ai-user-guide.md) | CLI·API·로컬 모델 연결 |
| [다른 프로젝트에서 사용하기](docs/reuse.md) | 설치, 초기화, 백업·복원, 프리셋 |
| [실행·이관·복원 가이드](docs/operations.md) | CLI 중심 운영 절차 |
| [REA 가이드](docs/rea-guide.md) | 앱·바이너리 분석 도구 연결 |
| [아키텍처](docs/architecture.md) | 모듈 구조, 실행 흐름, 데이터 모델, 변경 영향 |
| [보안 정책](SECURITY.md) | 취약점 비공개 제보, 지원 버전, 보안 규칙 요약, 알려진 한계 |
| [ADR](docs/adr/) · [설계](docs/design/) | 주요 결정과 기능 설계 |

**처음이라면 이 순서로**

1. [설치](#설치) → [빠른 시작](#빠른-시작)
2. [웹 사용 가이드](docs/web-user-guide.md)로 화면별 순서 익히기
3. [Studio 가이드](docs/studio-user-guide.md)로 기획 → 명세 → 목업
4. [다중 AI 가이드](docs/multi-ai-user-guide.md)로 CLI·API 연결과 모델 선택

## 개발에 참여하기

```sh
.venv/bin/python -m pip install -e ".[dev,ci]"
.venv/bin/python -m pytest -q                 # 전체 테스트
.venv/bin/python scripts/ci_local.py          # CI와 같은 검사(ruff·pyright·테스트·wheel)
```

- **코드 구조**: `agent_dev/domain`(순수 규칙) · `application`(흐름 조정) · `ports`(계약) · `adapters`(파일·DB·프로세스·외부 연동) · `ui`(웹 서버와 화면). 자세한 내용은 [아키텍처](docs/architecture.md)를 참고하세요.
- **실제 AI 호출 확인**: `scripts/smoke_live.py --run --provider codex_cli`(또는 `claude_cli`)로 임시 저장소에서 따로 실행합니다.
- **더 읽을 것**: 개발 환경, 코드 구조, 처음 읽을 파일, PR 규칙은 [기여 안내](CONTRIBUTING.md)에 있습니다.
- **버그 제보와 제안**: GitHub Issues로 부탁드립니다. 보안 문제는 공개 이슈 대신 [보안 정책](SECURITY.md)의 비공개 신고로 알려 주세요.

## 설치 파일 만들기

PyInstaller는 다른 OS용 파일을 만들지 못하므로 각 OS에서 만듭니다. 보통은 위의 `scripts/build_macos.command`·`scripts\build_windows.bat`이면 충분하고, 다른 사람에게 줄 macOS 디스크 이미지(.dmg)는 직접 만듭니다.

```sh
python3 -m venv .build-venv && .build-venv/bin/pip install -e ".[app]"
.build-venv/bin/python scripts/build_app.py --dmg --smoke     # dist-app/DevRoster-<버전>-macos-<arch>.dmg
```

- 아이콘은 `packaging/DevRoster.png`이고 `python packaging/make_icon.py`로 다시 만들 수 있습니다.

> **주의**: 서명하지 않은 앱이라 다른 컴퓨터에서 받은 파일은 처음 열 때 경고가 나옵니다(macOS: 앱을 **오른쪽 클릭 → 열기**, Windows: **추가 정보 → 실행**).

## 라이선스

[Apache License 2.0](LICENSE)
