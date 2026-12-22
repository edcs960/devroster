# DevRoster

**기획서 한 장에서 검증된 코드까지 — 내 컴퓨터에서, 이미 쓰고 있는 AI 도구로.**

> **신뢰하는 저장소에서만 쓰세요.** AI가 쓴 코드와 테스트·빌드 명령을 내 컴퓨터에서 실행하며, 격리할 수 없으면(Windows, bubblewrap이 없는 Linux 등) 기본 설정에서 격리 없이 내 계정 권한으로 실행되어 홈 폴더 파일과 네트워크에 접근할 수 있습니다([알려진 한계](SECURITY.md#취약점으로-보지-않는-것알려진-한계)).

> **English summary** — DevRoster is a local development workbench. You write a plan document; it drafts specifications and clickable mockups, and after you approve them it runs a roster of AI roles through the AI CLIs you already use (Codex, Claude Code, Gemini) in isolated Git worktrees. Every task runs from an approved snapshot, must pass your own test and build commands, and finishes with a local fast-forward merge or a GitHub pull request. DevRoster stores its data on your machine; plans and the code a task needs are sent to the AI tools you choose. The UI and docs are in Korean. Use it only on repositories you trust: verification commands and task hooks run in an OS sandbox on macOS and Linux (with bubblewrap); where there is none (such as Windows), by default they run with your account's access to your home folder and network. See [SECURITY.md](SECURITY.md) for the limits and for reporting vulnerabilities privately.

**목차**: [무엇을 하나요](#무엇을-하나요) · [설치](#설치) · [빠른 시작](#빠른-시작) · [핵심 기능](#핵심-기능) · [지원 환경](#지원-환경) · [보안](#보안) · [더 읽을거리](#더-읽을거리)

## 무엇을 하나요

```text
기획서 ─▶ 명세서·목업 ─▶ 화면 확정 ─▶ 설계·계획 승인 ─▶ 역할별 AI 개발 ─▶ 내 검증 ─▶ 병합/PR
 (사람)      (AI)          (사람)          (사람)          (AI CLI)        (테스트·빌드)
```

- 기획서를 쓰면 AI가 요구사항·수용 기준이 연결된 명세서와 검토용 목업을 만듭니다.
- 사람이 설계·계획을 승인한 범위 안에서만 Planner·Architect·Developer·QA·Reviewer 같은 역할이 순서대로 일합니다.
- 내 테스트·빌드 명령이 통과해야 끝나고, 실패하면 로그와 함께 개발 역할로 되돌아가 고칩니다.
- 작업마다 전용 Git worktree를 쓰고, 완료할 때 기본 브랜치에 빠른 병합(fast-forward)하거나 GitHub PR로 냅니다.

## 설치

Python 3.11 이상과 Git이 필요합니다(Git 2.54는 지원하지 않습니다. 2.55 이상을 권합니다). 런타임 의존성은 없습니다(표준 라이브러리만 사용). 클론 없이 [uv](https://docs.astral.sh/uv/)나 pipx로 설치합니다.

```sh
uv tool install git+https://github.com/edcs960/devroster    # 또는: pipx install git+https://github.com/edcs960/devroster
```

AI 도구도 하나 이상 따로 설치합니다. 파일을 고치는 개발 역할에는 [Codex CLI](https://github.com/openai/codex)·[Claude Code](https://docs.anthropic.com/en/docs/claude-code)·[Gemini CLI](https://github.com/google-gemini/gemini-cli) 중 하나가 필요하고, 명세서·목업만 만들 때는 API 키만 있어도 됩니다.

<a id="설치-파일-만들기"></a>

<details>
<summary>데스크톱 앱으로 설치하기(macOS·Windows)</summary>

저장소를 받아(`git clone https://github.com/edcs960/devroster.git` 또는 GitHub에서 Code → Download ZIP) 내 컴퓨터에서 앱을 만듭니다. 처음 한 번은 몇 분 걸립니다.

- **macOS**: Finder에서 `scripts/build_macos.command`를 더블클릭하면 `DevRoster.app`을 만들고, 원하면 Applications 폴더에 설치합니다. 내 Mac에서 만든 앱이라 "확인되지 않은 개발자" 경고 없이 열립니다. ZIP으로 받았거나 더블클릭이 막히면 터미널에서 `bash scripts/build_macos.command`로 실행합니다.
- **Windows**: 탐색기에서 `scripts\build_windows.bat`를 더블클릭하면 `dist-app\DevRoster.exe`를 만듭니다. 원하는 곳에 옮겨 더블클릭합니다.
- **새 버전**: 저장소를 갱신(`git pull`)한 뒤 같은 파일을 다시 실행합니다.
- **켜고 끄기**: 앱을 실행하면 브라우저에 화면이 열리고, 이미 실행 중이면 그 화면을 다시 엽니다. 끌 때는 화면 왼쪽 메뉴 맨 아래의 **앱 종료**를 누릅니다. 종료하지 못하면 화면에 이유가 나옵니다(화면을 다시 열라는 안내가 나오면 앱에서 화면을 다시 연 뒤 종료).
- 다른 사람에게 줄 디스크 이미지(.dmg)는 [기여 안내](CONTRIBUTING.md#앱과-아이콘-만들기)를 보세요.

</details>

<details>
<summary>소스로 설치하기(개발 참여)</summary>

```sh
git clone https://github.com/edcs960/devroster.git
cd devroster
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/devroster --help
ln -s "$PWD/.venv/bin/devroster" ~/.local/bin/devroster   # 어디서나 devroster로 쓰려면(예시)
```

</details>

## 빠른 시작

```sh
devroster app --root /path/to/my-project    # 첫 커밋이 있는 Git 저장소
```

브라우저가 열리면 이 순서로 진행합니다.

1. **프로젝트 설정** — 폴더와 모듈을 확인하고 저장한 뒤 **환경 진단**을 실행합니다. React·Python·Spring Boot 프로젝트는 검증 명령을 미리 채웁니다.
2. **AI 도구** — 쓸 도구를 켜고 **앱 전용 로그인**을 합니다(개인 터미널의 로그인·설정과 분리. Gemini는 API 키·Google Cloud).
3. **Studio** — 기획서를 쓰거나 Markdown 파일을 가져와 명세서와 목업을 만들고, 화면을 검토해 확정합니다.
4. **개발 인계** — 설계와 계획을 만들고 각각 승인합니다. 승인하기 전에는 작업이 실행되지 않습니다.
5. **실행 → 검토 → 완료** — 작업을 실행하고, 변경 검토 화면에서 코드와 화면을 확인한 뒤 완료합니다.

홈 폴더와 로그인 폴더 등은 `--root`로 쓸 수 없습니다([설정 가이드 1단계](docs/setup-user-guide.md#1단계--프로젝트)).

<a id="화면"></a>
<a id="명령어"></a>

화면별 순서와 메뉴 구성은 [웹 사용 가이드](docs/web-user-guide.md)에 있습니다. 작업 실행·승인 같은 주요 기능은 터미널에서도 할 수 있습니다. `devroster`만 입력하면 전체 명령이, `devroster <명령> --help`로 세부 옵션이 나옵니다.

<a id="주요-기능"></a>
<a id="지원-ai-도구"></a>

## 핵심 기능

- **기획 Studio** — SI 표준 명세 문서(필수 13종 + 선택 9종) 자동 생성, 목업과 요소별 코멘트, 무맥락 AI 리뷰어의 명세 독립 검토. → [Studio 가이드](docs/studio-user-guide.md)
- **승인 기반 실행** — 승인 시점의 설정·역할·규칙을 snapshot으로 고정하고, 편집 가능한 역할 Workflow와 다중 저장소(프론트·백엔드) 분할을 지원합니다. 승인된 계획의 준비된 작업은 확인 한 번으로 차례 실행합니다. → [웹 사용 가이드](docs/web-user-guide.md)
- **검증과 추적** — 모듈별 검증 명령, 실패 시 자동 재진입, 요구사항↔테스트 추적, 요구사항 드리프트 검사, 변경 영향 분석, 시험 결과서와 납품 문서 ZIP.
- **여러 AI 도구** — Codex·Claude·Gemini CLI, OpenAI·Claude·Gemini·Grok·K-EXAONE API, OpenAI 호환 API·Ollama. 작업 난이도별 모델·추론 강도 자동 선택. API는 파일을 직접 수정하지 않습니다. → [다중 AI 가이드](docs/multi-ai-user-guide.md)
- **프로젝트 AI 규칙** — `.ai/`의 규칙·스킬·훅을 모든 AI 도구에 같게 적용하고 CLAUDE.md·AGENTS.md·GEMINI.md를 동기화합니다. → [설정 가이드](docs/setup-user-guide.md)
- **지식·연동** — 승인 기반 프로젝트 위키, 역할별 스킬 묶음, MCP 도구 연결, Stitch·Figma 디자인 참고, 슬랙 연동. → [웹 사용 가이드](docs/web-user-guide.md)
- **운영** — 토큰·예상 비용·완료율 대시보드(`/usage`), 하루 비용 상한, 백업·복원, 작업 폴더 정리. → [운영 가이드](docs/operations.md)

<a id="요구-사항"></a>

## 지원 환경

| OS | 확인한 범위 | 검증 명령 격리 |
|---|---|---|
| macOS | 전체 테스트(브라우저 포함) | `sandbox-exec` |
| Linux | 자동 테스트만(브라우저는 격리 안 실행 표본만), 실제 앱 사용 미확인 | bubblewrap(`bwrap`) [설치](docs/operations.md#linux에-bubblewrap-설치) 필요 |
| Windows | 자동 테스트 일부만, 실제 앱 사용 미확인 | 지원하지 않음 |

버전마다 통과한 자동 테스트의 범위는 [릴리스 노트](https://github.com/edcs960/devroster/releases)에 있습니다. 격리할 수 없으면 기본 설정은 격리 없이 실행하고 검증·훅 결과에 표시합니다. 검증 격리를 **필수**로 바꾸면 그 뒤 새로 승인한 작업부터 격리할 수 없을 때 검증을 멈춥니다.

<a id="데이터와-보안"></a>

## 보안

DevRoster는 AI가 쓴 코드를 내 컴퓨터에서 실행하고, 격리할 수 없으면 기본 설정에서 내 계정 권한 그대로 실행합니다. **신뢰하는 저장소에서만 쓰세요.**

- 데이터는 내 컴퓨터에 저장되고(`.agent-dev/`, 산출물은 `output/`) 서버나 계정이 필요 없습니다. 기획서·명세와 작업에 필요한 코드는 선택한 AI 도구로 전송됩니다.
- 외부에서 받은 코드는 **신뢰하지 않는 저장소**로 표시하세요. 표시하면 작업 폴더 밖 읽기를 막지 못하는 Codex CLI를 그 프로젝트의 작업에 쓰지 않습니다([자세히](docs/multi-ai-user-guide.md#신뢰하지-않는-저장소codex-제외)). 그 밖의 위험은 남으므로 출처를 모르는 저장소에서는 쓰지 마세요.
- 취약점은 공개 이슈 대신 [보안 정책](SECURITY.md)의 비공개 신고로 알려 주세요.

<a id="남은-위험"></a>

아직 막지 못하는 것(남은 위험)은 [보안 정책 — 알려진 한계](SECURITY.md#취약점으로-보지-않는-것알려진-한계)에 있습니다.

<a id="문서"></a>

## 더 읽을거리

처음이라면 웹 사용 가이드 → Studio 가이드 → 다중 AI 가이드 순서로 읽습니다.

| 문서 | 내용 |
|---|---|
| [웹 사용 가이드](docs/web-user-guide.md) | 화면별 사용 순서, 세션 실행, 위키 승인, 슬랙 연동 |
| [Studio 가이드](docs/studio-user-guide.md) | 기획서 → 명세서 → 목업 → 인계 |
| [다중 AI 가이드](docs/multi-ai-user-guide.md) | CLI·API·로컬 모델 연결 |
| [설정 가이드](docs/setup-user-guide.md) | 프로젝트·AI·검증·환경변수 설정 |
| [다른 프로젝트에서 사용하기](docs/reuse.md) | 설치, 초기화, 백업·복원, 프리셋, 버전 올리기 |
| [실행·이관·복원 가이드](docs/operations.md) | CLI 중심 운영 절차 |
| [REA 가이드](docs/rea-guide.md) | 앱·바이너리 분석 도구 연결 |
| [아키텍처](docs/architecture.md) · [ADR](docs/adr/) · [설계](docs/design/) | 모듈 구조, 실행 흐름, 주요 결정 |
| [보안 정책](SECURITY.md) | 취약점 비공개 제보, 지원 버전, 보안 규칙 요약, 알려진 한계 |

## 개발에 참여하기

버그 제보와 제안은 GitHub Issues로 부탁드립니다. 개발 환경, 테스트, 코드 구조, PR 규칙은 [기여 안내](CONTRIBUTING.md)에 있습니다.

## 라이선스

[Apache License 2.0](LICENSE)
