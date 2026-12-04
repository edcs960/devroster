# 다중 AI 연결·사용 가이드

DevRoster는 CLI 도구와 API 도구를 함께 쓸 수 있다. 이 문서는 어떤 도구를 고르고, 어떻게 연결하며, 모델과 추론 강도를 어떻게 정하는지 다룬다.

## 도구 선택

| 설정 ID | 연결 방식 | 실행 범위 |
|---|---|---|
| `codex_cli` | Codex CLI 로그인/키 | 승인된 파일 읽기·수정, Studio |
| `claude_cli` | Claude CLI 로그인/키 | 승인된 파일 읽기·수정, Studio |
| `gemini_cli` | Gemini CLI API 키·Google Cloud(Enterprise) 로그인 | 승인된 파일 읽기·수정, Studio; shell·MCP·확장·hooks 미연결 |
| `openai_api` | OpenAI Responses API | Studio, 명시적인 `text.generate` 단계 |
| `anthropic_api` | Claude Messages API | Studio, 명시적인 `text.generate` 단계 |
| `gemini_api` | Gemini generateContent API | Studio, 명시적인 `text.generate` 단계 |
| `xai_api` | Grok(xAI) Chat Completions, `XAI_API_KEY` | Studio, 명시적인 `text.generate` 단계 |
| `exaone_api` | LG K-EXAONE Chat Completions, `EXAONE_API_KEY` | Studio, 명시적인 `text.generate` 단계 |
| `compatible_api` | OpenAI 호환 Chat Completions·Ollama | Studio, 명시적인 `text.generate` 단계 |

> **주의**: API 연결은 파일을 직접 읽거나 수정하지 않는다. 실제 개발을 이어가려면 개발 CLI도 활성화한다.

- 기존 프로젝트의 Codex/Claude 설정은 유지하며 새 제공자는 비활성화 상태로 추가된다.
- 자동 모델 선택은 선택한 도구의 등록 모델 안에서 수행한다.

## 웹·터미널 설정

```sh
devroster setup --web --root /path/to/my-project
# 또는 같은 설정을 터미널에서 입력
devroster setup --root /path/to/my-project
```

### 어디서 편집하나

| 프로젝트 | 도구·모델·강도·작업별 자동 선택 | 이 프로젝트가 쓸 도구 |
|---|---|---|
| **공통 AI 도구를 쓰는 프로젝트** | 메뉴 **모든 프로젝트 공통 → AI 도구**(`/ai`). 모든 공통 AI 프로젝트에 같이 적용 | 프로젝트 설정 2단계 **사용할 AI**에서 체크·순서만. 도구별 현재 값과 출처(AI 도구 설정 revision)는 읽기 전용 |
| **전환 전(legacy) 프로젝트** | 프로젝트 설정 2단계(**전환 전 설정** 표시)에서 지금처럼 편집 | 같은 단계 |

이 컴퓨터의 첫 프로젝트를 저장하면 그 AI 설정이 공통 AI 도구가 된다. 기존 프로젝트는 2단계의 **공통 AI 도구로 전환**으로 옮긴다([설정 가이드 §9](setup-user-guide.md#9-ai-도구-공통)). 저장소와 함께 받은 설정은 [설정 신뢰](setup-user-guide.md#1-1-저장소-설정-신뢰-workspace-trust) 뒤에만 공통 AI 도구가 되고(첫 저장 자동 전환도 신뢰 전이면 건너뜀), 프로젝트 폴더 안의 CLI 실행파일은 공통 설정에 옮기지 않고 기본 이름으로 바꾼다.

### 설정 순서

1. **AI 도구**(`/ai`, 전환 전 프로젝트는 프로젝트 설정 2단계)에서 도구의 **이 도구 사용**을 켠다.
2. **CLI**: 실행파일 이름/절대 경로와 선택 모델을 입력한다. 로그인은 `/ai`의 **DevRoster 전용 로그인**으로 진행한다. 개인 터미널의 로그인과 별개라 터미널에서 로그인했어도 여기서 한 번 더 해야 한다(`/ai` 머리에 로그인이 필요한 CLI 목록이 보인다). Gemini CLI는 `/ai`의 **API 키**에 `GEMINI_API_KEY`를 저장한다(아래 [Gemini CLI 로그인 종류](#gemini-cli-로그인-종류2026-06-18-변경)).
3. **API**: API 주소·모델·인증 환경변수 이름·출력 토큰 상한을 입력한다. 모델은 실제 계정이 지원하는 이름을 사용한다. 공통 AI 도구의 API 키는 `/ai`의 **API 키**에(그 키를 쓰는 도구에만 전달: API 도구는 자기 인증 키, Gemini CLI는 `GEMINI_API_KEY`, Codex·Claude CLI에는 넘기지 않음), 전환 전 프로젝트는 **인증 키 입력란 추가**를 누른 뒤 **환경변수·연동**의 숨겨진 값에 입력한다. 인증 없는 로컬 서버는 환경변수 이름을 비운다.
4. 작업 크기에 따라 모델·강도를 바꾸려면 도구 카드의 **작업별 자동 선택**을 설정한다(아래 "자동 선택 규칙").
5. `/ai`에서 **저장**(전환 전 프로젝트는 2단계의 **이 단계 저장**, 처음 등록이면 **설정 저장**)한 뒤 프로젝트 설정 2단계에서 쓸 도구·순서를 고르고, **환경 진단** 후 Studio를 새로고침한다. **프로젝트의 선택 정책 적용**을 켜면 저장된 고정/자동 정책을 따른다.

### 기본 주소

| API | 기본 주소 | 인증 환경변수 이름 |
|---|---|---|
| **OpenAI** | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| **Claude** | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |
| **Gemini** | `https://generativelanguage.googleapis.com/v1beta` | `GEMINI_API_KEY` |
| **K-EXAONE (LG)** | `https://api.exaone.ai/v1` | `EXAONE_API_KEY` |
| **Ollama** | `http://127.0.0.1:11434/v1` | 기본적으로 없음 |

### K-EXAONE

- API 키는 [EXAONE API 플랫폼](https://docs.exaone.ai)에서 발급한다.
- 모델은 `k-exaone_v2.5`가 기본으로 들어 있다.
- 이 모델은 항상 추론한 뒤 답하고, 추론 토큰도 출력 토큰 상한(`max_tokens`)에 포함되므로 기본 상한을 32768로 둔다. 응답이 잘렸다는 오류가 나면 상한을 올린다.
- 추론 강도는 `low`·`high`·`max`만 지원하고(`medium`·`xhigh`는 저장을 거부), 비우면 서비스 기본값 `max`를 쓴다.
- 추론 과정(`reasoning_content`)은 결과에 넣지 않는다.

### Ollama와 호환 API

- Ollama는 먼저 별도 설치하고 서버를 실행한 뒤 모델을 내려받는다. 모델 입력란에는 설치한 모델 이름을 지정한다.
- 원격 호환 API는 서비스가 제공하는 HTTPS base URL과 인증 환경변수 이름을 사용한다.
- URL에는 API 키·계정 정보·쿼리를 넣지 않는다.
- HTTP는 loopback 주소만 허용하며 리다이렉트는 따라가지 않는다.

### 진단의 한계

- API 진단은 설정·키 존재를 확인한다. 유료 생성 없이 실제 인증·모델 접근·서버 상태를 보장할 수는 없다.
- Gemini CLI 로그인 점검은 앱 전용 Gemini 홈의 설정·`.env`·로그인 기록 존재와 실행 환경만 보고 종류별로 통과·경고·실패를 낸다. 실제 생성 검증은 아니다. 작업 폴더(와 상위 폴더)의 `.env`는 DevRoster가 실행 때 막으므로 판정과 실행이 같은 파일을 본다([아래](#작업-폴더의-env는-쓰지-않는다)). 작업 폴더의 `.gemini/settings.json`은 Gemini CLI가 여전히 읽으므로(DevRoster가 정하는 키는 실행별 시스템 설정이 이긴다), 그런 파일이 있으면 실제 실행 결과가 판정과 다를 수 있다.
- Gemini CLI는 `--admin-policy` 지원 버전을 요구하며 중앙 정책이 있으면 작업별 도구 제한을 보장할 수 없어 실행을 거부한다.
- Codex CLI는 "신뢰한 프로젝트"에서만 저장소의 `.codex/config.toml`을 적용한다. DevRoster는 앱 전용 Codex 설정에 그런 항목을 쓰지 않으며, 누군가 넣어 두었으면 환경 진단이 `codex_project_trust` 경고로 개수를 알려 준다. 직접 넣은 것이 아니면 앱 전용 Codex 홈의 `config.toml`에서 `[projects.…]` 항목을 지운다.

## 비밀 파일 차단

- **비밀 파일 목록**(소스 탐색·변경 검토·AI 규칙이 같은 목록, 대소문자 무시): `.env`로 시작하는 파일, `*.pem`·`*.key`·`*.p12`·`*.pfx`, `id_rsa`·`id_ed25519` 등 SSH 개인 키, `credentials.json`·`service-account.json`, `.netrc`·`.npmrc`·`.pypirc`·`.git-credentials`·`.pgpass`·`.dockercfg`, 어느 깊이든 `.ssh`·`.aws`·`.gnupg`·`credentials`·`secrets` 폴더.
- **Claude CLI**는 작업 폴더(와 추가 폴더) 안의 위 파일, 홈의 로그인 폴더(`~/.ssh`·`~/.aws`·`~/.config/gh`, 개인 `~/.claude`·`~/.codex`·`~/.gemini` 등), 앱의 CLI 로그인·`credentials` 폴더, 이 프로젝트의 환경변수 파일·OAuth 토큰·DB를 읽거나 고치지 못한다. 작업 폴더 밖 읽기·쓰기도 막고(Claude Code 2.1.314 이상, 낮으면 `--check-auth` 진단이 경고), 권한 우회 모드는 쓸 수 없다.
- **모든 AI 도구의 코드 역할**은 수정 허용 경로 안이라도 위 파일·폴더를 바꾸면 단계가 멈추고, 이어서 실행하면 되돌린다. Git이 무시하는 새 파일은 이 검사에 보이지 않는다.
- **Gemini CLI**는 읽기와 편집 모두 작업 폴더(와 추가 폴더) 아래 **절대 경로**일 때만 되고, 위 이름의 파일과 작업 폴더 아래 비밀 폴더는 거부한다. 파일 내용 검색·여러 파일 한꺼번에 읽기 도구는 쓸 수 없어서, Gemini는 폴더 목록·파일 찾기로 위치를 찾은 뒤 파일을 하나씩 읽는다. 무시 규칙을 끄는 목록 옵션도 거부한다. Gemini CLI 0.71.1에서 확인했다.
- Gemini의 한계: 작업 폴더 안에 다른 이름으로 비밀 폴더를 가리키는 링크가 있으면 그 링크를 거친 읽기·편집은 정책이 막지 못한다. 편집은 코드 역할 사후 검사가 단계를 멈추지만 되돌리는 것은 Git이 추적하는 파일뿐이다. 목록에는 비밀 파일 이름이 보일 수 있다(내용은 읽지 못한다). 모델이 상대 경로로 읽거나 편집하면 거부된 뒤 절대 경로로 다시 시도하므로 도구 호출·재시도가 늘 수 있다. 작업 폴더(나 추가 폴더) 경로가 400자를 넘으면(Windows는 폴더가 아주 많이 겹친 경로도) 차단 규칙이 빠질 수 있어 Gemini를 실행하지 않는다. 더 짧은 경로로 옮겨 실행한다.
- 홈 폴더(또는 그 상위), DevRoster 관리 폴더, 홈의 로그인 폴더(`~/.ssh`·`~/.aws`·`~/.claude` 등, 그 안·위 포함)는 프로젝트나 모듈 폴더로 등록할 수 없다. 이미 등록된 경우 열기는 `INVALID_INPUT`, 소스 탐색·승인·실행·검증은 `POLICY_VIOLATION`으로 거부하고 git·검증 명령·AI 도구를 시작하지 않는다([설정 가이드 1단계](setup-user-guide.md#1단계--프로젝트)).
- DevRoster가 Codex CLI를 실행하는 방식으로는 작업 폴더 밖 파일 읽기를 제한하지 않으므로, 외부 코드를 다룰 때는 프로젝트를 **신뢰하지 않는 저장소**로 표시해 Codex를 빼는 것이 안전하다(아래). 저장소에 커밋된 비밀 파일은 Claude의 검색 차단이 최선 노력이라 커밋하지 않는 것이 안전하다.

### 신뢰하지 않는 저장소(Codex 제외)

외부 코드·처음 받은 오픈소스처럼 믿기 어려운 저장소는 프로젝트 설정 5단계(개발·검증)의 **신뢰하지 않는 저장소** 체크박스를 켠다([설정 가이드 5단계](setup-user-guide.md#5단계--검증과-작업-언어)). 켜면 그 프로젝트의 작업용 Codex CLI 호출을 모두 뺀다.

- **빠지는 호출**: Workflow 역할 단계, 재시도·다른 후보 도구로 전환·세션 재시작, 교차 검토, 드리프트 검사, Studio 생성(기본 도구가 Codex면 다음으로 켜진 도구를 쓰고, Codex를 직접 고르면 거부), Studio 독립 검토(검토단에서 Codex 제외, 대기 중에 켜졌으면 "Codex 검토자는 신뢰하지 않는 저장소라 건너뛰었습니다." 메모를 남기거나 남은 검토자가 없으면 거부 이유를 그대로 보여 줌), 납품 문서 초안. Codex 로그인·진단은 그대로 된다.
- **판정 시점**: 호출 직전마다 승인 때 고정한 snapshot **또는** 최신 프로젝트 설정 중 하나라도 표시돼 있으면 뺀다. 그래서 켜면 이미 승인한 작업의 다음 단계에도 바로 적용되고, 표시된 상태로 승인한 작업은 나중에 꺼도 계속 빠진다. 설정을 읽지 못하면 표시된 것으로 본다.
- **거부되는 입력**: 작업별 설정(override)으로 이 표시를 바꾸는 것, 형식이 `{"untrusted": true}`가 아닌 프로필 값.
- **승인 때 경고**: 계획 승인·빠른 수정 미리보기(웹), 터미널·메신저 승인 결과에 경고(`trust_warning`)와 이대로 승인하면 실행할 수 없는 단계 이름이 나온다. 경고일 뿐 승인은 막지 않는다.
- 켜 둔 AI 도구가 Codex CLI뿐이면 저장할 때 다른 도구(Claude Code CLI·Gemini CLI·API 도구)를 켜라는 경고가 나온다. Claude·Gemini에는 이 표시와 관계없이 비밀 파일 차단 규칙이 적용된다.
- 저장소에서 받은 설정을 검토하는 **설정 신뢰**([설정 가이드 1-1](setup-user-guide.md#1-1-저장소-설정-신뢰-workspace-trust))와는 다른 설정이다.

## Gemini CLI 로그인 종류(2026-06-18 변경)

2026-06-18부터 Gemini CLI는 개인 Google 로그인(Google AI Pro·Ultra 구독, 무료 Code Assist) 요청을 처리하지 않는다([Google 공지](https://developers.googleblog.com/en/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)). DevRoster는 앱 전용 Gemini 홈(`<앱 홈>/cli/gemini/.gemini`)의 `settings.json`·`.env`·로그인 기록 존재와 실행 환경만 보고(프로세스·네트워크 없음, 값은 결과에 넣지 않음) 어떤 로그인으로 실행될지 판정해 `/ai` Gemini 카드와 환경 진단에 보여 준다.

| 로그인 종류 | 상태 |
|---|---|
| 유료 Gemini API 키(`GEMINI_API_KEY`) | 됨 |
| Vertex AI(Gemini Enterprise Agent Platform): `GOOGLE_CLOUD_PROJECT`+`GOOGLE_CLOUD_LOCATION` 또는 `GOOGLE_API_KEY` | 됨 |
| Google 로그인 + Google Cloud 프로젝트(Code Assist Standard·Enterprise, 조직 계정) | 됨 |
| Google Cloud 기본 자격 증명, CLI 설정의 외부 인증 | 됨(DevRoster가 확인할 수 없어 진단 경고) |
| 개인 Google 로그인(AI Pro·Ultra·무료, 프로젝트 없음) | **안 됨** — 실행 후보에는 남지만 CLI가 요청을 거부한다. `/ai` 배너·진단 경고 |
| API 키 방식인데 키를 찾지 못함 | 준비 안 됨(진단 경고). CLI 보안 저장소에 키가 있으면 실행은 될 수 있다 |
| 사용자 지정 주소(`GOOGLE_GEMINI_BASE_URL`) | 안 됨 — 비대화형 실행에서 지원되지 않는다 |
| 로그인 기록 없음, Vertex AI 설정 부족, 관리 설정(`enforcedType`)과 다른 종류, 설정 파일을 읽지 못함 | 안 됨 — 실행 전에 멈추고 해결 방법을 보여 준다 |

**API 키로 바꾸기**

1. 유료 Gemini API 키를 발급한다.
2. `/ai`의 **API 키**에 `GEMINI_API_KEY`를 저장한다. Gemini 카드의 **API 키 저장**이 그 입력란으로 옮겨 준다. 저장·삭제하면 바로 다시 판정한다.
3. 앱 전용 Gemini 홈 설정이 Google 로그인으로 정해져 있으면 키를 쓰지 않는다(카드에 "CLI 설정이 Google 로그인이라 GEMINI_API_KEY를 쓰지 않습니다"). 앱 전용 홈을 지정해 Gemini CLI를 한 번 실행하고 `/auth` → "Use Gemini API Key"를 고른다. 명령은 `/ai` 배너의 접힌 안내에서 복사할 수 있다.

```sh
GEMINI_CLI_HOME="<앱 홈>/cli/gemini" gemini          # macOS·Linux
$env:GEMINI_CLI_HOME="<앱 홈>/cli/gemini"; gemini    # Windows PowerShell
```

**Enterprise·Code Assist Standard/Enterprise**

- Google 로그인을 앱 전용 홈에서 한 뒤(위 명령 → `/auth`), `GOOGLE_CLOUD_PROJECT`(또는 `GOOGLE_CLOUD_PROJECT_ID`)를 앱 실행 환경이나 `<앱 홈>/cli/gemini/.gemini/.env`에 둔다.
- Vertex AI는 `GOOGLE_GENAI_USE_VERTEXAI=true`와 `GOOGLE_CLOUD_PROJECT`·`GOOGLE_CLOUD_LOCATION`(또는 `GOOGLE_API_KEY`)을 같은 곳에 둔다.
- `.env` 값은 실행 환경에 같은 이름이 없을 때만 쓴다. 스위치 값은 `true`일 때만 켜진다.

**대안**

- 파일 수정 단계는 Codex·Claude CLI를, 텍스트 단계·Studio는 Gemini API(`gemini_api`)를 쓴다.
- Google이 안내하는 Antigravity CLI는 아직 DevRoster 도구로 지원하지 않는다.

### 작업 폴더의 `.env`는 쓰지 않는다

DevRoster는 Gemini CLI를 작업 폴더를 신뢰한 상태로 실행한다. 그대로 두면 Gemini CLI가 작업 폴더에서 위로 올라가며 찾은 `.env`(저장소가 커밋한 `.gemini/.env`나 소스 폴더의 앱용 `.env` 등)를 실행 환경에 넣는다. 그래서 실행 전에 다음처럼 맞춘다.

- 작업 폴더와 그 위 폴더의 `.gemini/.env`·`.env`, 앱 전용 Gemini 홈 바로 아래 `.env`(`<앱 홈>/cli/gemini/.env`), 사용자 홈의 `.env`·`.gemini/.env`에 있는 값은 Gemini 실행에 들어가지 않는다. 그 파일에 적힌 이름은 빈 값으로 넘어간다.
- Gemini에 줄 값은 **앱 실행 환경**이나 **앱 전용 Gemini 홈의 `<앱 홈>/cli/gemini/.gemini/.env`**에 둔다. 로그인 판정이 읽는 파일과 같은 파일 하나만 실행에 반영된다. 이전에 작업 폴더나 소스 폴더의 `.env`에 `GOOGLE_CLOUD_PROJECT` 같은 Gemini 설정을 두었다면 이 파일로 옮긴다.
- 앱 전용 Gemini 홈의 `.gemini/.env`에서도 **로그인에 쓰는 이름**(`GEMINI_API_KEY`·`GOOGLE_API_KEY`·`GOOGLE_CLOUD_PROJECT`·`GOOGLE_CLOUD_PROJECT_ID`·`GOOGLE_CLOUD_LOCATION`·`GOOGLE_APPLICATION_CREDENTIALS`·`GOOGLE_GENAI_USE_GCA`·`GOOGLE_GENAI_USE_VERTEXAI`·`GEMINI_CLI_USE_COMPUTE_ADC`·`GEMINI_FORCE_ENCRYPTED_FILE_STORAGE`·`CLOUD_SHELL`)과 프록시(`HTTP_PROXY`·`HTTPS_PROXY`·`NO_PROXY`·`ALL_PROXY`, 소문자 포함)만 실행에 들어간다(T-73 1c-2a). 그 밖의 이름(`NODE_OPTIONS` 등)은 빈 값으로 넘어가니, 꼭 필요하면 앱 실행 환경에 둔다. 앱 홈 `.env`의 `GOOGLE_GEMINI_BASE_URL`(사용자 지정 주소)도 빈 값으로 넘어가므로, 이전에는 사용자 지정 주소 방식으로 거부되던 설정이 이제 같은 파일의 `GEMINI_API_KEY`로 기본 Gemini 주소에 연결될 수 있다. 사용자 지정 주소는 비대화형 실행에서 지원되지 않으며, 앱 실행 환경에 두면 지금처럼 실행 전에 거부된다. Cloud Shell의 로그인 판정은 Gemini가 실제로 넣는 `GOOGLE_CLOUD_PROJECT`(그 파일의 값, 없으면 `cloudshell-gca`)로 한다.
- `.env` 해석은 Gemini CLI 0.71.1이 쓰는 방식(`KEY: value`, 여러 줄 따옴표 값 등)과 같다. Windows에서는 이름의 대소문자를 구분하지 않는다(`gemini_api_key`도 `GEMINI_API_KEY`로 판정·실행·로그 가림에 쓰인다).
- 작업 폴더 위의 `.env`가 일반 파일이 아니거나(FIFO·장치 등) 너무 크거나 읽다 실패하면 실행하지 않고 그 폴더 이름을 알려 준다. `.env`라는 이름의 폴더(파이썬 가상환경 등)는 Gemini CLI도 아무것도 읽지 않으므로 건너뛴다.
- **Cloud Shell**(`CLOUD_SHELL=true`)에서는 Gemini CLI가 고른 `.env`의 `GOOGLE_CLOUD_PROJECT`를 이미 있는 값과 상관없이 쓰므로, 고를 `.env`가 있는데 앱 전용 홈의 `.gemini/.env`가 아니면(작업 폴더와 그 위 폴더의 `.gemini/.env`·`.env`, 앱 전용 홈 바로 아래 `.env`) 실행하지 않는다. Gemini CLI가 마지막에 보는 홈은 앱 전용 홈이다(0.71.1 실측). 사용자 홈의 `.env`는 작업 폴더가 그 아래에 있으면 "위 폴더"로 골라져 실행하지 않고, 그렇지 않으면 고르지 않으므로 이름만 가린다. 필요한 값을 `<앱 홈>/cli/gemini/.gemini/.env`로 옮기고 작업 폴더 위 `.env`를 치운다.

## 모델·추론 강도

### 자동 선택 규칙

균형형 자동 선택은 단순 작업 low, 일반 medium, 설계·보안·DB·명세 종합 high를 목표로 한다. 세 작업 등급의 모델과 **모델이 실제 지원하는 강도**를 등록하면 등록 목록과 상한 안에서 선택한다. 지원 목록을 비우면 제공자 기본 강도를 사용하므로 상한을 강제하지 않는다.

**/ai에서 편집하기**(공통 AI 도구)

| 칸 | 값 |
|---|---|
| 모델 선택 방식 | **고정 모델 사용** 또는 **작업 크기별 자동 선택** |
| 추론 강도 상한 | `low`·`medium`·`high` (자동일 때만 사용) |
| 단순·일반·복잡 작업 모델 | 자동이면 세 칸 모두 필수 |
| 지원 추론 강도 | 쉼표로 구분, 비우면 도구 기본 강도 |

- 그 도구가 받지 않는 강도(추론 옵션 **전달하지 않음**이면 비워야 함)나 같은 강도를 두 번 적으면 저장하지 않고 칸 아래에 오류를 보인다.
- 고정으로 바꿔도 적어 둔 작업별 모델·강도는 지우지 않는다. 저장하는 동안 입력과 버튼이 잠긴다. 저장하면 다음에 승인하는 작업부터 적용된다.
- 전환 전 프로젝트의 편집 방법과 로컬 모델 후보 채우기·미리보기는 [설정 가이드 §3](setup-user-guide.md#작업별-모델effort-자동-선택)을 따른다.

### 도구별 추론 옵션

| 도구 | 추론 옵션 |
|---|---|
| **Codex / Claude CLI** | 설치 버전·모델이 지원하는 effort |
| **Gemini CLI** | 도구 기본값만; 고정 강도·지원 강도 목록을 비우고 모델만 선택 |
| **OpenAI API** | 지원 모델의 `reasoning.effort` |
| **Claude API** | 지원 모델의 `output_config.effort`: low/medium/high/max |
| **Gemini API** | 지원 모델의 `thinkingLevel`: low/medium/high; 모델마다 지원 수준이 다름 |
| **호환 API** | 기본 미전달; 지원 서버에서만 `native`로 `reasoning_effort` 전달 |

- 추론을 지원하지 않는 API 모델은 **추론 옵션 전달하지 않음**을 선택하고 강도/지원 목록을 비운다.
- 모든 모델이 같은 옵션을 지원하지 않는다.
- Gemini thinkingLevel은 해당 기능을 지원하는 모델에서 사용하며 예전 모델의 thinkingBudget 자동 변환은 하지 않는다.
- 자동 선택 이유는 Studio 최근 생성·변경 이력과 workflow의 `RunnerUsage.selection`에 기록된다.

```sh
devroster setup --preview-task "권한 설계" --preview-phase security --root /path/to/my-project
devroster setup --show --root /path/to/my-project
devroster setup --check --root /path/to/my-project
```

## 확정 디자인 이미지 첨부

작업에 확정 디자인이 고정되어 있고 그 단계가 확정 디자인을 받으면([웹 가이드 §9](web-user-guide.md#9-도구-연결디자인-참고)), API 도구도 디자인 이미지를 받는다.

| 도구 | 확정 디자인 전달 |
|---|---|
| `anthropic_api`, `openai_api`, `gemini_api` | 프롬프트 뒤에 이미지를 첨부하고, 이미지마다 어느 디자인(승인 ID / 파일 이름)인지와 빠진 이미지를 적은 고정 안내를 붙인다 |
| `xai_api`, `exaone_api`, `compatible_api` | 지금처럼 텍스트(구조 요약)만 받는다 |

- 이미지는 단계별 복사본이 아니라 검증된 보관 위치(`cache/design-assets`)에서 다시 읽는다. 승인 뒤에 확정 기록이나 이미지가 바뀌었거나 읽을 수 없으면 호출 전에 멈추고(`POLICY_VIOLATION`), 다시 확정한 뒤 새 작업을 승인하라고 안내한다.
- 한도: 최대 4장, 한 장과 전체 합계 모두 원본 1,200,000바이트 이하. 이미지를 넣은 요청 전체가 2,000,000바이트를 넘으면 뒤의 이미지부터 뺀다. 한 장도 들어가지 않으면 안내만 보내고, 그 디자인은 구조 요약을 따른다.
- 확정 디자인이 없는 작업의 요청은 이전과 바이트 단위로 같다.
- 이미지 안의 글자는 비밀값 가림을 적용할 수 없다. 사용자가 확정하고 digest로 고정한 이미지만 보낸다.
- 이미지를 지원하지 않는 모델이면 제공자의 오류가 일반 오류 처리로 나온다. 확정 디자인을 받는 단계에는 이미지 입력을 지원하는 모델을 고른다.
- Windows에서도 API 도구는 이미지를 첨부받는다(보관 위치를 직접 읽음). CLI 도구는 Windows에서 구조 요약만 받는다.

## 저장·실패·복구

**키와 설정의 저장**

- API 키 값은 macOS에서는 로그인 키체인에, 그 밖에는 프로젝트의 `.agent-dev/environment.json`에 비공개 저장한다.
- 프로필/snapshot/내보내기/백업에는 키 이름만 포함된다.
- 복원·다른 프로젝트 복사 후 키 값을 다시 입력한다.
- 이미 승인한 작업과 생성 중인 작업은 설정 변경 영향을 받지 않는다. 새 설정은 다음 승인·생성부터 적용한다.

**오류별 확인**

| 증상 | 확인 |
|---|---|
| 401/403 | 인증 키·권한 확인 |
| 429 | 작업 단계에서는 같은 단계 안에서 제공자가 알려 준 시간과 기본 대기(1~2·2~4·4~8초) 중 긴 쪽을 기다렸다 최대 4회까지 자동으로 다시 보낸다. 60초 넘게 기다리라고 하거나 크레딧이 없으면 바로 멈추고 그 도구를 쿨다운한 뒤 다음 도구로 넘어간다(없으면 AI 사용량 대기). 계속되면 사용 한도 확인 |
| 5xx(500·502·503·504·529 등) | 429처럼 같은 단계 안에서 최대 4회 자동으로 다시 보낸다(60초 넘게 기다리라고 하면 바로 멈춤). 계속되면 제공자 상태를 확인하고 잠시 뒤 다시 실행 |
| 모델/옵션 오류 | 계정 모델 이름·추론 지원 확인 |
| 빈 응답/잘림 | 모델 및 출력 토큰 상한 확인 |

**CLI 실행 실패 문구(T-33)**

AI 도구 실행이 실패하면 원인과 다음에 할 일을 한국어 두 문장으로 보여 준다. 원인은 종료 코드와 도구가 스스로 낸 마지막 오류(오류 이벤트, 없으면 오류 출력의 마지막 10줄 중 끝에서 가까운 줄, 도구 호출 실패 줄은 제외)로만 판단하고, 모델의 답은 보지 않는다. 확실하지 않으면 '원인을 판단하지 못했습니다'로 두고 작업실 실시간 로그를 안내한다. 도구의 원문 출력은 문구·메신저·CLI에 넣지 않고, 비밀값을 가린 실시간 로그에만 남는다.

| 분류 | 할 일 |
|---|---|
| 로그인 필요·만료 | `/ai`에서 DevRoster 전용 로그인을 다시 한 뒤 이어서 실행(Gemini CLI는 `/ai`의 Gemini 항목에서 API 키·로그인 확인) |
| 모델을 쓸 수 없음 | `/ai`(예전 방식 프로젝트는 프로젝트 설정)에서 지원되는 모델로 바꾼 뒤 작업을 새로 승인(승인한 작업은 설정 변경 영향을 받지 않음) |
| 사용 한도 | 한도가 풀린 뒤 이어서 실행. 다른 AI 도구로 바로 진행하려면 `/ai`에서 켠 뒤 작업을 새로 승인(승인한 작업의 도구 목록은 바뀌지 않음) |
| 남은 단계 시간 초과 | 이어서 실행, 반복되면 범위를 나누거나 단계 제한시간을 늘려 새로 승인 |
| 종료 신호로 멈춤(macOS·Linux) | 작업 중단·메모리 부족 등을 확인한 뒤 이어서 실행 |
| AI 서버 연결 실패 | 네트워크·프록시 확인 뒤 이어서 실행 |
| 원인을 판단하지 못함 | 실시간 로그의 마지막 줄 확인, 반복되면 `devroster doctor` |

**결과 처리**

- 응답이 정상 JSON이어도 명세·목업 검증을 통과해야 저장된다.
- 실패·중단 시 이전 명세서와 목업을 유지한다. Studio·납품 초안·드리프트 검사는 429·5xx에도 요청을 자동으로 다시 보내지 않는다(취소한 뒤 새 요청이 나가 과금되지 않게).
- 중단·프로젝트 버전 변경 뒤 늦게 도착한 API 응답은 결과에 반영하지 않는다. 원격 요청의 실제 중단/과금 취소는 제공자가 결정한다.
- 공통 `text.generate` workflow 단계는 서버가 일시적으로 거절한 요청(429·5xx 등)과 연결 자체가 안 된 요청만 같은 호출 안에서 최대 4회 다시 보낸다. 다시 보낼지는 단계 제한시간 안에서만 정한다(응답을 아주 느리게 흘려 보내는 서버 앞에서는 넘을 수 있음). 그 밖의 응답을 받았거나 보낸 뒤 연결이 끊긴 요청(과금됐을 수 있음)은 다시 보내지 않는다. 그 밖에 사용량 cooldown·capability 선택을 적용한다.
- API를 파일 수정 단계의 fallback으로 사용하지 않는다.

공식 계약: [OpenAI reasoning](https://developers.openai.com/api/docs/guides/reasoning), [Claude Messages](https://platform.claude.com/docs/en/api/messages/create), [Gemini thinking](https://ai.google.dev/gemini-api/docs/thinking), [Gemini CLI policy](https://geminicli.com/docs/reference/policy-engine/), [Ollama 호환 API](https://docs.ollama.com/api/openai-compatibility).
