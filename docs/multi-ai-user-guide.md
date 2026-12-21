# 다중 AI 연결·사용 가이드

> **이 문서로 할 수 있는 것**
>
> - AI 도구(CLI·API·로컬 모델)를 고르고 연결합니다.
> - 작업 크기에 따라 모델·추론 강도를 자동으로 고르게 합니다.
> - AI 도구별로 막는 비밀 파일과, 외부 코드에서 Codex를 빼는 방법을 압니다.
> - AI 호출이 실패했을 때 할 일을 찾습니다.

**목차**: [도구 선택](#도구-선택) · [설정 순서](#설정-순서) · [비밀 파일 차단](#비밀-파일-차단) · [신뢰하지 않는 저장소](#신뢰하지-않는-저장소codex-제외) · [Gemini CLI 로그인](#gemini-cli-로그인-종류2026-06-18-변경) · [자동 선택](#작업별-모델effort-자동-선택) · [확정 디자인 이미지](#확정-디자인-이미지-첨부) · [저장·실패·복구](#저장실패복구)

## 도구 선택

파일을 읽고 고치는 개발 역할에는 CLI 도구가 하나 이상 필요합니다. API 도구는 파일을 읽거나 고치지 않고 Studio 생성과 명시적인 `text.generate` 단계에만 씁니다.

| 설정 ID | 연결 방식 | 실행 범위 |
|---|---|---|
| `codex_cli`·`claude_cli` | CLI 로그인/키 | 승인된 파일 읽기·수정, Studio |
| `gemini_cli` | API 키·Google Cloud(Enterprise) 로그인 | 위와 같음. shell·MCP·확장·hooks 미연결 |
| `openai_api`·`anthropic_api`·`gemini_api` | OpenAI Responses·Claude Messages·Gemini generateContent | Studio, `text.generate` |
| `xai_api`·`exaone_api` | Grok(`XAI_API_KEY`)·LG K-EXAONE(`EXAONE_API_KEY`) Chat Completions | Studio, `text.generate` |
| `compatible_api` | OpenAI 호환 Chat Completions·Ollama | Studio, `text.generate` |

기존 프로젝트의 Codex/Claude 설정은 유지되고 새 제공자는 꺼진 채로 추가됩니다.

<a id="웹터미널-설정"></a>
## 설정 순서

`devroster setup --web --root PROJECT`(터미널 입력은 `--web` 없이)로 엽니다.

1. **AI 도구**(`/ai`)에서 도구의 **이 도구 사용**을 켭니다.
2. **CLI**: 실행파일 이름/절대 경로와 모델을 넣고 **DevRoster 전용 로그인**을 합니다. 개인 터미널 로그인과 별개입니다(`/ai` 머리에 로그인이 필요한 CLI가 보입니다). Gemini CLI는 **API 키**에 `GEMINI_API_KEY`를 저장합니다.
3. **API**: 주소·모델(계정이 지원하는 이름)·인증 환경변수 이름·출력 토큰 상한을 넣고, 키는 `/ai`의 **API 키**에 넣습니다. 인증 없는 로컬 서버는 환경변수 이름을 비웁니다.
4. (선택) [작업별 자동 선택](#작업별-모델effort-자동-선택)을 설정하고 **저장**합니다.
5. 프로젝트 설정 2단계에서 쓸 도구·순서를 고르고 **환경 진단** 후 Studio를 새로고침합니다.

<a id="어디서-편집하나"></a>

<a id="기본-주소"></a>

<a id="k-exaone"></a>

<a id="ollama와-호환-api"></a>

<a id="진단의-한계"></a>

<details>
<summary>어디서 편집하나(공통 AI 도구와 전환 전 프로젝트), 키 전달, 기본 주소, 도구별 메모, 진단의 한계</summary>

- **공통 AI 도구 프로젝트**: 도구·모델·강도·자동 선택은 `/ai`(모든 공통 AI 프로젝트에 적용). 프로젝트 설정 2단계 **사용할 AI**는 체크·순서만 바꾸고 현재 값과 출처(AI 도구 설정 revision)를 읽기 전용으로 보여 줍니다. **프로젝트의 선택 정책 적용**을 켜면 저장된 고정/자동 정책을 따릅니다.
- **전환 전(legacy) 프로젝트**: 2단계(**전환 전 설정** 표시)에서 편집하고 **이 단계 저장**(처음이면 **설정 저장**)을 누릅니다. API 키는 **인증 키 입력란 추가** 뒤 **환경변수·연동**의 숨겨진 값에 넣습니다.
- 이 컴퓨터의 첫 프로젝트를 저장하면 그 AI 설정이 공통 AI 도구가 되고, 기존 프로젝트는 2단계 **공통 AI 도구로 전환**으로 옮깁니다([설정 가이드 §9](setup-user-guide.md#9-ai-도구-공통)). 저장소와 함께 받은 설정은 [설정 신뢰](setup-user-guide.md#1-1-저장소-설정-신뢰-workspace-trust) 뒤에만 공통이 됩니다(첫 저장 자동 전환도 신뢰 전이면 건너뜀). 프로젝트 폴더 안 CLI 실행파일은 옮기지 않고 기본 이름으로 바꿉니다.
- 키는 그 키를 쓰는 도구에만 전달합니다(API 도구는 자기 키, Gemini CLI는 `GEMINI_API_KEY`, Codex·Claude CLI에는 넘기지 않음). API 인증을 쓰는 CLI는 `OPENAI_API_KEY`·`ANTHROPIC_API_KEY` 등을 설정할 수 있습니다. 로그인 상태 검사와 API 키 사용 가능 여부는 다를 수 있고, 로컬 모델 목록은 참고 정보일 뿐 계정 권한 확인이 아닙니다.


| API | 기본 주소 | 인증 환경변수 |
|---|---|---|
| OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Claude | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |
| Gemini | `https://generativelanguage.googleapis.com/v1beta` | `GEMINI_API_KEY` |
| K-EXAONE (LG) | `https://api.exaone.ai/v1` | `EXAONE_API_KEY` |
| Ollama | `http://127.0.0.1:11434/v1` | 기본 없음 |

- **K-EXAONE**: 키는 [EXAONE API 플랫폼](https://docs.exaone.ai)에서 발급, 모델 기본값 `k-exaone_v2.5`. 항상 추론한 뒤 답하고 추론 토큰도 `max_tokens`에 들어가 기본 상한이 32768입니다(잘렸다는 오류면 올립니다). 강도는 `low`·`high`·`max`만(`medium`·`xhigh`는 저장 거부, 비우면 `max`). `reasoning_content`는 결과에 넣지 않습니다.
- **Ollama·호환 API**: Ollama는 따로 설치·서버 실행·모델 내려받기 뒤 설치한 모델 이름을 넣습니다. 원격 호환 API는 HTTPS base URL과 인증 환경변수 이름을 씁니다. URL에 키·계정·쿼리를 넣지 않습니다. HTTP는 loopback만, 리다이렉트는 따라가지 않습니다.
- **진단의 한계**: API 진단은 설정·키 존재만 보며 유료 생성 없이 실제 인증·모델 접근·서버 상태를 보장하지 않습니다. Gemini CLI는 `--admin-policy` 지원 버전이 필요하고, 중앙 정책이 있으면 도구 제한을 보장할 수 없어 실행을 거부합니다. Gemini 로그인 점검은 앱 전용 Gemini 홈의 설정·`.env`·로그인 기록과 실행 환경만 봅니다(작업 폴더의 `.gemini/settings.json`은 CLI가 여전히 읽으므로 결과가 다를 수 있음, DevRoster가 정하는 키는 실행별 시스템 설정이 이김). Codex CLI는 "신뢰한 프로젝트"에서만 저장소 `.codex/config.toml`을 적용합니다. 앱 전용 Codex 설정에 그런 항목이 있으면 진단이 `codex_project_trust` 경고를 내니, 직접 넣은 것이 아니면 앱 전용 Codex 홈 `config.toml`의 `[projects.…]`를 지웁니다.

</details>

## 비밀 파일 차단

Claude·Gemini CLI는 아래 파일을 읽거나 고치지 못합니다. **Codex CLI에는 이 차단 규칙이 없어 작업 폴더 안의 이 파일도 읽을 수 있습니다.** 어느 도구든 코드 역할이 이 파일을 바꾸면 실행 뒤 검사에서 멈춥니다. 소스 탐색·변경 검토·AI 규칙도 같은 목록을 씁니다(대소문자 무시).

- `.env`로 시작하는 파일, `*.pem`·`*.key`·`*.p12`·`*.pfx`, `id_rsa`·`id_ed25519` 등 SSH 개인 키, `credentials.json`·`service-account.json`
- `.netrc`·`.npmrc`·`.pypirc`·`.git-credentials`·`.pgpass`·`.dockercfg`
- 어느 깊이든 `.ssh`·`.aws`·`.gnupg`·`credentials`·`secrets` 폴더

Codex CLI는 작업 폴더 밖 읽기를 막지 않으므로 외부 코드는 [신뢰하지 않는 저장소](#신뢰하지-않는-저장소codex-제외)로 표시합니다. [출력 미끼 값](operations.md#출력-미끼-값)은 관리 폴더에 둔 가짜 키가 출력에 나타날 때만 멈추는 감지 장치입니다. 읽기를 막지 않고, 홈이나 다른 프로젝트의 실제 비밀 파일을 읽거나 내보낸 것은 잡지 못합니다.

<details>
<summary>도구별 막는 방식, 등록할 수 없는 폴더, Gemini의 한계</summary>

- **Claude CLI**: 작업 폴더(와 추가 폴더) 안의 위 파일, 홈의 로그인 폴더(`~/.ssh`·`~/.aws`·`~/.config/gh`, 개인 `~/.claude`·`~/.codex`·`~/.gemini` 등), 앱의 CLI 로그인·`credentials` 폴더, 이 프로젝트의 환경변수 파일·OAuth 토큰·DB를 막습니다. 작업 폴더 밖 읽기·쓰기도 막고(Claude Code 2.1.314 이상, 낮으면 `--check-auth`가 경고) 권한 우회 모드는 쓸 수 없습니다. 커밋된 비밀 파일의 검색 차단은 최선 노력이니 커밋하지 않습니다.
- **Gemini CLI**(0.71.1 확인): 읽기·편집은 작업 폴더(와 추가 폴더) 아래 **절대 경로**만, 위 파일과 비밀 폴더는 거부합니다. 내용 검색·여러 파일 읽기 도구와 무시 규칙을 끄는 목록 옵션은 쓸 수 없어 목록·찾기 뒤 하나씩 읽습니다. 다른 이름의 링크로 비밀 폴더를 가리키면 막지 못하고(편집은 사후 검사가 멈추지만 되돌리는 것은 Git이 추적하는 파일뿐), 목록에 비밀 파일 이름이 보일 수 있습니다. 상대 경로 시도는 거부 뒤 절대 경로로 다시 해 호출이 늘 수 있습니다. 작업 폴더 경로가 400자를 넘으면(Windows는 아주 깊은 경로도) 규칙이 빠질 수 있어 실행하지 않으니 짧은 경로로 옮깁니다.
- **모든 도구의 코드 역할**: 수정 허용 경로 안이라도 위 파일·폴더를 바꾸면 멈추고, 이어서 실행하면 되돌립니다. Git이 무시하는 새 파일은 이 검사에 보이지 않습니다.
- 홈 폴더(또는 그 위), DevRoster 관리 폴더, 홈의 로그인 폴더(그 안·위 포함)는 프로젝트·모듈 폴더로 등록할 수 없습니다. 이미 등록됐으면 열기는 `INVALID_INPUT`, 소스 탐색·승인·실행·검증은 `POLICY_VIOLATION`으로 거부하고 git·검증·AI를 시작하지 않습니다([설정 가이드 1단계](setup-user-guide.md#1단계--프로젝트)).

</details>

### 신뢰하지 않는 저장소(Codex 제외)

외부 코드·처음 받은 오픈소스는 프로젝트 설정 5단계의 **신뢰하지 않는 저장소**를 켭니다([설정 가이드 5단계](setup-user-guide.md#5단계--검증과-작업-언어)). 그 프로젝트의 작업용 Codex CLI 호출이 모두 빠집니다(로그인·진단은 그대로). [설정 신뢰](setup-user-guide.md#1-1-저장소-설정-신뢰-workspace-trust)와는 다른 설정입니다.

<details>
<summary>빠지는 호출, 판정 시점, 거부되는 입력, 경고</summary>

- **빠지는 호출**: Workflow 역할 단계, 재시도·다른 도구로 전환·세션 재시작, 교차 검토, 드리프트 검사, Studio 생성(기본이 Codex면 다음 도구, 직접 고르면 거부), Studio 독립 검토(검토단에서 제외, 대기 중 켜졌으면 "Codex 검토자는 신뢰하지 않는 저장소라 건너뛰었습니다." 또는 남은 검토자가 없으면 거부 이유), 납품 문서 초안.
- **판정 시점**: 호출 직전마다 승인 snapshot **또는** 최신 설정 중 하나라도 표시돼 있으면 뺍니다. 켜면 승인한 작업의 다음 단계에도 바로 적용되고, 표시된 채 승인한 작업은 나중에 꺼도 계속 빠집니다. 설정을 읽지 못하면 표시된 것으로 봅니다.
- **거부되는 입력**: 작업별 override로 이 표시를 바꾸는 것, `{"untrusted": true}`가 아닌 프로필 값.
- **경고**: 켜 둔 도구가 Codex뿐이면 저장 때 다른 도구를 켜라고 경고합니다(Claude·Gemini에는 비밀 파일 차단이 늘 적용). 계획 승인·빠른 수정 미리보기, 터미널·메신저 승인 결과에 `trust_warning`과 실행할 수 없는 단계 이름이 나옵니다. 승인은 막지 않습니다.

</details>

## Gemini CLI 로그인 종류(2026-06-18 변경)

2026-06-18부터 Gemini CLI는 개인 Google 로그인(AI Pro·Ultra, 무료 Code Assist) 요청을 처리하지 않습니다([Google 공지](https://developers.googleblog.com/en/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)). `/ai` Gemini 카드와 환경 진단에 지금 로그인 종류가 보입니다.

1. 유료 Gemini API 키를 발급합니다.
2. `/ai`의 **API 키**에 `GEMINI_API_KEY`를 저장합니다(카드의 **API 키 저장**이 그 칸으로 옮겨 줌, 저장·삭제하면 바로 다시 판정).
3. 카드에 "CLI 설정이 Google 로그인이라 GEMINI_API_KEY를 쓰지 않습니다"가 보이면 아래 명령으로 앱 전용 홈에서 Gemini CLI를 열고 `/auth` → "Use Gemini API Key"를 고릅니다(명령은 `/ai` 배너에서 복사).

```sh
GEMINI_CLI_HOME="<앱 홈>/cli/gemini" gemini          # macOS·Linux
$env:GEMINI_CLI_HOME="<앱 홈>/cli/gemini"; gemini    # Windows PowerShell
```

파일 수정 단계는 Codex·Claude CLI를, 텍스트 단계·Studio는 `gemini_api`를 쓰는 방법도 있습니다. Antigravity CLI는 아직 지원하지 않습니다.

<details>
<summary>로그인 종류별 상태, 판정 방법, Enterprise·Vertex AI</summary>

판정은 앱 전용 Gemini 홈(`<앱 홈>/cli/gemini/.gemini`)의 `settings.json`·`.env`·로그인 기록 존재와 실행 환경만 봅니다(프로세스·네트워크 없음, 값은 결과에 넣지 않음, 실제 생성 검증 아님).

| 로그인 종류 | 상태 |
|---|---|
| 유료 API 키(`GEMINI_API_KEY`) | 됨 |
| Vertex AI: `GOOGLE_CLOUD_PROJECT`+`GOOGLE_CLOUD_LOCATION` 또는 `GOOGLE_API_KEY` | 됨 |
| Google 로그인 + Google Cloud 프로젝트(Code Assist Standard·Enterprise, 조직 계정) | 됨 |
| Google Cloud 기본 자격 증명, CLI 설정의 외부 인증 | 됨(확인할 수 없어 진단 경고) |
| 개인 Google 로그인(프로젝트 없음) | **안 됨** — 후보에 남지만 CLI가 거부, `/ai` 배너·진단 경고 |
| API 키 방식인데 키 없음 | 준비 안 됨(경고). CLI 보안 저장소에 키가 있으면 실행될 수 있음 |
| 사용자 지정 주소(`GOOGLE_GEMINI_BASE_URL`) | 안 됨 — 비대화형 실행 미지원 |
| 로그인 기록 없음, Vertex 설정 부족, 관리 설정(`enforcedType`)과 다름, 설정 파일을 못 읽음 | 안 됨 — 실행 전에 멈추고 해결 방법 안내 |

- Enterprise·Code Assist: 앱 전용 홈에서 Google 로그인(위 명령 → `/auth`) 뒤 `GOOGLE_CLOUD_PROJECT`(또는 `GOOGLE_CLOUD_PROJECT_ID`)를 앱 실행 환경이나 `<앱 홈>/cli/gemini/.gemini/.env`에 둡니다.
- Vertex AI: `GOOGLE_GENAI_USE_VERTEXAI=true`와 `GOOGLE_CLOUD_PROJECT`·`GOOGLE_CLOUD_LOCATION`(또는 `GOOGLE_API_KEY`)을 같은 곳에 둡니다. `.env` 값은 실행 환경에 같은 이름이 없을 때만, 스위치는 `true`일 때만 켜집니다.

</details>

### 작업 폴더의 `.env`는 쓰지 않는다

Gemini에 줄 값은 **앱 실행 환경**이나 **`<앱 홈>/cli/gemini/.gemini/.env`** 두 곳에만 둡니다. 작업 폴더와 그 위 폴더의 `.gemini/.env`·`.env`, `<앱 홈>/cli/gemini/.env`, 사용자 홈의 `.env`·`.gemini/.env` 값은 실행에 들어가지 않습니다(이름은 빈 값으로 넘어감). 예전에 작업·소스 폴더 `.env`에 둔 Gemini 설정은 옮깁니다.

<details>
<summary>들어가는 이름, 해석 방식, 실행하지 않는 경우, Cloud Shell</summary>

- 이유: DevRoster는 Gemini CLI를 작업 폴더를 신뢰한 상태로 실행하므로, 그대로 두면 CLI가 위로 올라가며 찾은 `.env`(커밋된 `.gemini/.env`, 앱용 `.env` 등)를 넣습니다. 그래서 로그인 판정이 읽는 파일 하나만 실행에 반영합니다.
- 앱 홈 `.gemini/.env`에서도 로그인 이름(`GEMINI_API_KEY`·`GOOGLE_API_KEY`·`GOOGLE_CLOUD_PROJECT`·`GOOGLE_CLOUD_PROJECT_ID`·`GOOGLE_CLOUD_LOCATION`·`GOOGLE_APPLICATION_CREDENTIALS`·`GOOGLE_GENAI_USE_GCA`·`GOOGLE_GENAI_USE_VERTEXAI`·`GEMINI_CLI_USE_COMPUTE_ADC`·`GEMINI_FORCE_ENCRYPTED_FILE_STORAGE`·`CLOUD_SHELL`)과 프록시(`HTTP_PROXY`·`HTTPS_PROXY`·`NO_PROXY`·`ALL_PROXY`, 소문자 포함)만 들어갑니다. 그 밖(`NODE_OPTIONS` 등)은 앱 실행 환경에 둡니다.
- 그 파일의 `GOOGLE_GEMINI_BASE_URL`도 빈 값이 되므로 같은 파일의 `GEMINI_API_KEY`로 기본 주소에 연결될 수 있습니다. 앱 실행 환경에 두면 지금처럼 실행 전에 거부됩니다.
- 해석은 Gemini CLI 0.71.1과 같습니다(`KEY: value`, 여러 줄 따옴표 값 등). Windows는 이름 대소문자를 구분하지 않습니다(`gemini_api_key`도 판정·실행·로그 가림에 쓰임).
- 작업 폴더 위 `.env`가 일반 파일이 아니거나(FIFO·장치) 너무 크거나 읽기에 실패하면 실행하지 않고 폴더 이름을 알립니다. `.env`라는 폴더(가상환경 등)는 건너뜁니다.
- **Cloud Shell**(`CLOUD_SHELL=true`): 판정은 Gemini가 실제로 넣는 `GOOGLE_CLOUD_PROJECT`(없으면 `cloudshell-gca`)로 합니다. CLI가 고른 `.env`가 앱 홈 `.gemini/.env`가 아니면(작업 폴더·위 폴더의 `.gemini/.env`·`.env`, 앱 홈 바로 아래 `.env`) 실행하지 않습니다. 마지막에 보는 홈은 앱 전용 홈입니다(0.71.1 실측). 사용자 홈 `.env`는 작업 폴더가 그 아래면 "위 폴더"로 골라져 실행하지 않고, 아니면 이름만 가립니다. 값을 앱 홈 `.gemini/.env`로 옮기고 위 `.env`를 치웁니다.

</details>

<a id="모델추론-강도"></a>
## 작업별 모델·effort 자동 선택

단순 작업은 low, 일반은 medium, 설계·보안·DB·명세 종합은 high를 목표로 등록한 모델·강도 안에서 고릅니다.

1. `/ai` 도구 카드의 **작업별 자동 선택**에서 **모델 선택 방식**을 **작업 크기별 자동 선택**으로 바꿉니다(**고정 모델 사용**이면 카드 위의 고정 모델·강도를 씀).
2. **추론 강도 상한**(`low`·`medium`·`high`)을 고릅니다.
3. 단순·일반·복잡 작업의 **모델**(세 칸 필수)과 **지원 추론 강도**(쉼표 구분, 비우면 도구 기본)를 넣습니다.
4. **저장**합니다. 다음 승인 작업과 Studio 생성부터 적용됩니다. 미리보기는 `devroster setup --preview-task "README 문구 수정" --root PROJECT`(`--preview-phase security`로 단계 지정).

<a id="자동-선택-규칙"></a>

<a id="도구별-추론-옵션"></a>

<details>
<summary>작업 등급 기준, 저장 오류, 전환 전 프로젝트, 강도 규칙·제한, 기록</summary>

- 등급: 문서·표현·이름 변경 중심 low, 일반 구현·테스트·미분류 medium, 설계·명세 종합·보안/권한/데이터 위험·여러 영역/큰 범위 high. 위험 신호와 단계 역할을 우선하고 제목·범위·작업 영역으로 판단합니다. 같은 입력·정책이면 결과가 같습니다(예: README도 고치는 기능 구현은 문서 작업으로 낮추지 않음). 자동 선택은 그 도구의 등록 모델 안에서만 하고, 도구 간 fallback은 기존 실행 정책을 따릅니다.
- 저장하지 않는 경우: 세 모델 중 빈칸, 도구가 받지 않는 강도(추론 옵션 **전달하지 않음**이면 강도를 비워야 함), 같은 강도 중복. 해당 칸 아래 오류가 나옵니다. 저장 중에는 입력이 잠깁니다. 고정으로 바꿔도 적어 둔 작업별 값은 지우지 않습니다(검사하지 않음).
- `/ai`에는 로컬 모델 후보 채우기와 작업별 선택 미리보기가 없습니다. 미리보기 명령은 저장·AI 호출을 하지 않고, 실제 실행은 범위를 더 보므로 분류가 달라질 수 있습니다. `devroster setup --show`·`--check`도 씁니다.
- **전환 전 프로젝트**: 2단계 도구 카드에서 **작업에 따라 자동 선택 (균형형)** → 세 등급의 **사용할 모델**·**모델 지원 강도**(같은 모델에 강도만 달리 해도 됨) → Codex는 **로컬 CLI 모델 후보로 채우기**(공개 모델 캐시, 이름으로만 분류해 가격·사용 가능 여부는 보장 안 함, Claude는 직접 입력) → 최대 강도와 **작업별 선택 미리보기** 확인 → 2단계 저장. 터미널 `devroster setup`도 `fixed/auto`·강도·상한을 묻고, JSON 내보내기/가져오기/복사에 정책이 들어갑니다.
- 강도 규칙: 목표·상한 이하에서 지원하는 가장 높은 강도를 고르고, 고를 수 없으면 저장을 거부합니다. 목록을 비우면 CLI 기본 강도를 쓰며 **상한을 강제할 수 없습니다**(상한이 필요하면 지원 강도를 등록). 계정·조직 제한이 더해질 수 있습니다.
- 제한: `xhigh`·`max`는 지원 도구·모델의 고정 모드에서만. Claude API는 `xhigh`, Gemini·Grok API는 `xhigh`·`max`, K-EXAONE은 `medium`·`xhigh`를 거부합니다. Gemini CLI는 강도를 비우고 모델만 자동 선택합니다. 호환 API는 지원을 확인하고 `native`를 고릅니다. 균형형은 최대 `high`이고 `ultra`·`ultracode`는 지원하지 않습니다. 시간·시도 예산은 그대로이고 실패만으로 더 높은 모델로 재시도하지 않습니다.
- 도구별 추론 옵션: Codex·Claude CLI는 버전·모델이 지원하는 effort, Gemini CLI는 기본값만, OpenAI API `reasoning.effort`, Claude API `output_config.effort`(low/medium/high/max), Gemini API `thinkingLevel`(low/medium/high, thinkingBudget 자동 변환 없음), 호환 API는 기본 미전달이고 `native`일 때 `reasoning_effort`. 추론을 지원하지 않는 모델은 **추론 옵션 전달하지 않음**을 고르고 강도를 비웁니다. 같은 강도 이름이 같은 계산량·가격을 뜻하지 않습니다([Codex](https://learn.chatgpt.com/docs/config-file/config-reference), [Claude](https://code.claude.com/docs/en/model-config)).
- 기록: Studio는 생성 시작 때 선택을 확정해 **최근 생성·변경 이력**에 모델·강도·이유를 남기고(**프로젝트의 선택 정책 적용**을 끄면 이번 생성 값을 고정), 도중의 설정 변경은 반영하지 않습니다. 승인 workflow는 snapshot 정책으로 `RunnerUsage.selection`에, legacy 실행은 `pipeline-state.json`의 `model_selections`에 남깁니다.

</details>

## 확정 디자인 이미지 첨부

확정 디자인을 받는 단계에서([웹 가이드 §9](web-user-guide.md#9-도구-연결디자인-참고)) `anthropic_api`·`openai_api`·`gemini_api`는 이미지를 첨부받고(최대 4장), `xai_api`·`exaone_api`·`compatible_api`는 구조 요약만 받습니다. 이미지 입력을 지원하는 모델을 고릅니다.

<details>
<summary>한도, 읽는 곳, 멈추는 경우, Windows</summary>

- 한 장과 합계 모두 원본 1,200,000바이트 이하, 요청 전체가 2,000,000바이트를 넘으면 뒤 이미지부터 뺍니다. 한 장도 못 넣으면 안내만 보내고 구조 요약을 따릅니다. 이미지마다 승인 ID·파일 이름과 빠진 이미지를 적은 고정 안내가 붙습니다. 지원하지 않는 모델이면 제공자 오류가 일반 오류로 나옵니다.
- 이미지는 보관 위치(`cache/design-assets`)에서 다시 읽습니다. 승인 뒤 확정 기록·이미지가 바뀌었거나 못 읽으면 호출 전에 멈추고(`POLICY_VIOLATION`) 다시 확정 뒤 새 작업 승인을 안내합니다. 확정 디자인이 없는 요청은 이전과 바이트 단위로 같습니다. 이미지 안 글자는 비밀값을 가릴 수 없어 사용자가 확정하고 digest로 고정한 이미지만 보냅니다.
- Windows에서도 API 도구는 이미지를 받고, CLI 도구는 구조 요약만 받습니다.

</details>

## 저장·실패·복구

API 키 값은 macOS 로그인 키체인, 그 밖에는 `.agent-dev/environment.json`에 비공개로 저장되고([설정 가이드 §9](setup-user-guide.md#9-ai-도구-공통)), 프로필·snapshot·내보내기·백업에는 이름만 들어갑니다. 복원·복사 뒤 값을 다시 넣습니다. 승인했거나 생성 중인 작업은 설정 변경 영향을 받지 않습니다.

| 증상·분류 | 할 일 |
|---|---|
| 401/403, 로그인 필요·만료 | 키·권한 확인, `/ai`에서 전용 로그인을 다시 한 뒤 이어서 실행(Gemini는 API 키·로그인 확인) |
| 429, 사용 한도 | 한도가 풀린 뒤 이어서 실행. 다른 도구로 가려면 `/ai`에서 켜고 새로 승인 |
| 5xx | 제공자 상태 확인 뒤 다시 실행 |
| 모델을 쓸 수 없음, 모델/옵션 오류 | 지원 모델·추론 옵션으로 바꾸고 새로 승인(승인한 작업은 그대로) |
| 빈 응답·잘림 | 모델과 출력 토큰 상한 확인 |
| 남은 단계 시간 초과 | 이어서 실행, 반복되면 범위를 나누거나 제한시간을 늘려 새로 승인 |
| 종료 신호(macOS·Linux)·서버 연결 실패 | 중단·메모리 부족·네트워크·프록시 확인 뒤 이어서 실행 |
| 원인을 판단하지 못함 | 실시간 로그 마지막 줄, 반복되면 `devroster doctor` |

<details>
<summary>자동 재전송, 실패 문구를 정하는 방법, 결과 처리</summary>

- 429·5xx(500·502·503·504·529 등)는 작업 단계 안에서 제공자가 알려 준 시간과 기본 대기(1~2·2~4·4~8초) 중 긴 쪽을 기다려 첫 요청을 포함해 최대 4번까지 보냅니다. 60초 넘게 기다리라고 하거나 크레딧이 없으면 바로 멈추고 그 도구를 쿨다운한 뒤 다음 도구로(없으면 AI 사용량 대기) 넘어갑니다.
- 실패 문구는 한국어 두 문장(원인, 할 일)입니다. 종료 코드와 도구가 낸 마지막 오류(오류 이벤트, 없으면 오류 출력 마지막 10줄 중 끝에 가까운 줄, 도구 호출 실패 줄 제외)로만 판단하고 모델의 답은 보지 않습니다. 불확실하면 '원인을 판단하지 못했습니다'로 둡니다. 원문 출력은 문구·메신저·CLI에 넣지 않고 비밀값을 가린 실시간 로그에만 남습니다.
- 정상 JSON이어도 명세·목업 검증을 통과해야 저장됩니다. 실패·중단 때 이전 명세서·목업을 유지합니다. Studio·납품 초안·드리프트 검사는 429·5xx에도 다시 보내지 않습니다(취소 뒤 과금 방지). 중단·버전 변경 뒤 늦게 온 응답은 반영하지 않으며 원격 중단·과금 취소는 제공자가 정합니다.
- `text.generate` 단계는 일시 거절(429·5xx 등)과 연결 실패만 같은 호출 안에서 첫 요청을 포함해 최대 4번까지, 단계 제한시간 안에서만 보냅니다(아주 느리게 흘리는 서버 앞에서는 넘을 수 있음). 다른 응답을 받았거나 보낸 뒤 끊긴 요청(과금됐을 수 있음)은 다시 보내지 않습니다. 사용량 cooldown·capability 선택을 적용하고, API를 파일 수정 단계의 fallback으로 쓰지 않습니다.

</details>

공식 계약: [OpenAI reasoning](https://developers.openai.com/api/docs/guides/reasoning), [Claude Messages](https://platform.claude.com/docs/en/api/messages/create), [Gemini thinking](https://ai.google.dev/gemini-api/docs/thinking), [Gemini CLI policy](https://geminicli.com/docs/reference/policy-engine/), [Ollama 호환 API](https://docs.ollama.com/api/openai-compatibility).
