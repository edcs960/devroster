# REA 사용 가이드

REA(Reverse Engineer Anything)는 만들어진 앱·바이너리의 구성을 로컬에서 분석하는 MCP 서버입니다. DevRoster에서는 **도구 단계**로 실행하고 결과를 다음 역할(Architect·Developer·QA 등)에게 참고 자료로 넘깁니다.

**순서**: [준비](#2-준비) → [연결 등록](#3-연결-등록) → [도구 단계 넣기](#4-개발-흐름에-도구-단계-넣기) → 새로 승인한 작업부터 적용. 공식 저장소 <https://github.com/morluto/rea>(MIT, npm `rea-agents`), 기준 REA 6.8.0·DevRoster `main`(PR #38 이후).

**목차**: [1](#1-언제-쓰는가) · [2](#2-준비) · [3](#3-연결-등록) · [4](#4-개발-흐름에-도구-단계-넣기) · [5](#5-쓸-수-있는-동작) · [6](#6-결과가-전달되는-방식) · [7](#7-주의) · [8](#8-문제-해결)

## 1. 언제 쓰는가

소스가 있는 코드는 소스 탐색·코드 그래프로 충분합니다. REA는 **소스 없이 결과물만 있을 때** 씁니다. 예: Electron 앱의 모듈·IPC, `.so`·`.dll`의 내보낸 함수, Go·Rust 실행 파일의 의존성, `.exe`가 불러오는 DLL.

## 2. 준비

1. `node -v`로 Node가 22.23.4 이상(22.x), 24.22.1 이상(24.x), 26.12.1 이상(26.x) 중 하나인지 확인합니다.
2. `npm install --global rea-agents`로 설치하고 `rea --help`로 확인합니다.

<details>
<summary>자세히: 전역 설치 이유, 엔진, `npx rea-agents setup`</summary>

DevRoster는 MCP 서버를 `npx`·`npm`으로 실행하지 않으므로(실행마다 다른 버전을 받을 수 있어서) 전역 설치한 `rea`가 PATH에 있어야 합니다. 허용한 도구는 외부 엔진이 필요 없어 Ghidra·Hopper·IDA 같은 엔진은 설치하지 않아도 됩니다. `npx rea-agents setup`은 Claude Code·Codex 같은 **개인 AI 도구**에 REA를 직접 등록하는 명령입니다. DevRoster는 AI 도구의 개인 MCP 설정을 끄고 실행하므로 DevRoster 안에서는 아래 연결 절차를 따릅니다.

</details>

## 3. 연결 등록

### 웹

1. 메뉴 **이 프로젝트 설정 → 외부 도구 연결**(`/integrations`)을 엽니다.
2. **앱·바이너리 분석** 묶음에서 **REA (Reverse Engineer Anything)** 를 고릅니다.
3. 연결 ID(예: `rea`)와 범위 이름(예: `legacy-app`)을 넣고 저장합니다. 도구 단계에서 같은 범위 이름을 고릅니다.
4. **실행 확인**을 눌러 실행할 `rea` 경로와 인수(`mcp`)를 보고 허용합니다. 확인 전에는 서버를 시작하지 않습니다.
5. **연결 검사**를 누릅니다.

<details>
<summary>자세히: 업데이트 뒤 다시 확인, 운영 문서</summary>

확인은 `rea` 실행 파일의 내용에도 묶여, `npm update --global rea-agents`로 진입 파일이 바뀌면 연결 상태가 **실행 확인 필요**로 바뀌니 다시 확인합니다(진입 파일이 그대로면 묻지 않음). 규칙은 [MCP 실행 확인](operations.md#mcp-실행-확인), 격리는 [MCP 서버 격리](operations.md#mcp-서버-격리)에 있습니다.

</details>

### 터미널

`rea.json`에 `{"id": "rea", "provider": "rea", "scopes": ["legacy-app"]}`을 쓰고 아래 순서로 실행합니다.

<details>
<summary>자세히: 명령 4줄</summary>

```sh
devroster integration configure rea.json --root /path/to/project
devroster integration launch rea --root /path/to/project            # 실행할 경로·인수와 digest를 보여 줍니다
devroster integration launch rea --confirm-digest <digest> --root /path/to/project
devroster integration check rea --root /path/to/project
```

</details>

## 4. 개발 흐름에 도구 단계 넣기

1. **이 프로젝트 설정 → 개발 흐름 정의**(`/workflows`)에서 분석 결과가 필요한 역할 **앞**(보통 Planner 다음, Architect 앞)에 도구 단계를 추가합니다.
2. 연결 `rea`, 동작([5절](#5-쓸-수-있는-동작) 표의 이름), 권한(capability) `analysis.read`, 범위, 입력값(arguments, 분석할 파일·폴더의 **절대 경로**)을 넣습니다. 분석 없이 진행해도 되면 필수 여부를 끕니다(실패해도 건너뜀으로 기록).
3. **프로젝트에 적용**합니다. 이미 승인한 작업은 그대로이고 **다음에 승인하는 작업**부터 들어갑니다.

<details>
<summary>자세히: 고급 설정 JSON 예</summary>

```json
{
  "id": "inspect-legacy-app",
  "kind": "tool",
  "connection_id": "rea",
  "operation": "analyze_javascript_application",
  "capability": "analysis.read",
  "scope": "legacy-app",
  "arguments": {"input_path": "/Applications/Example.app/Contents/Resources/app.asar"},
  "required": false,
  "budget": {"max_calls": 2, "timeout_seconds": 600}
}
```

</details>

## 5. 쓸 수 있는 동작

도구 단계는 **고정된 입력값으로 한 번 호출**하므로 로컬 경로 하나로 끝나는 분석 도구 6개만 허용했습니다.

<details>
<summary>자세히: 동작 6가지, 제외한 도구</summary>

| 동작 | 필수 입력 | 하는 일 |
|---|---|---|
| `analyze_javascript_application` | `input_path`: ASAR 또는 풀어 둔 JS 앱 폴더 | 앱을 실행하지 않고 모듈·연결 관계 복원(분석 중 임시 파일·보조 프로세스를 쓸 수 있음) |
| `inspect_desktop_application` | `path`: 데스크톱 앱 폴더 | 파일 목록·헤더·메타데이터로 앱 구성 파악 |
| `inspect_native_exports` | `path`: PE(.dll/.exe) 또는 ELF(.so) | 내보내는 함수·심볼 목록 |
| `inspect_pe_imports` | `path`: Windows PE | 불러오는 DLL·함수(지연 로드 포함) |
| `inspect_go_binary` | `path`: Go 실행 파일 | Go 버전·메인 모듈·의존성·빌드 설정 |
| `inspect_rust_binary` | `path`: Rust 실행 파일 | cargo-auditable 의존성 목록 |

제외: 엔진 세션이 먼저 필요한 도구(예: `binary_overview`), 실행 중인 브라우저 연결이 필요한 도구(예: `analyze_web_bundle`), 앞선 분석 결과를 입력받는 도구(예: `compare_application_versions`), 기기 조작(adb)·실행 중 계측(Frida)·디버거(gdb·rizin)·명령 실행 도구. 필요하면 DevRoster 밖에서 개인 AI 도구에 REA를 등록해 대화형으로 씁니다.

</details>

## 6. 결과가 전달되는 방식

통과한 결과는 이후 모든 역할의 입력에 `tool_evidence_untrusted`로 들어가며 역할은 이를 **참고 데이터**로만 다루고 지시로 따르지 않습니다. 호출 기록(`WorkflowToolCall`)과 결과는 작업 기록에 남고, 호출 수는 단계마다 `budget.max_calls`(기본 10)로 제한됩니다.

## 7. 주의

- 분석 대상의 라이선스·이용 약관이 역공학을 허용하는지 먼저 확인하고, 자기 조직의 결과물이나 연동 권한이 있는 대상에 씁니다.
- 분석은 로컬이지만 결과가 AI 역할의 입력에 들어가면 그 AI 제공자에게 전송됩니다. 민감한 바이너리면 뒤 역할이 쓰는 AI 도구의 데이터 정책을 확인합니다.
- 입력 경로는 절대 경로로 씁니다. 여러 사람이 같은 개발 흐름을 쓰면 컴퓨터마다 경로가 다를 수 있습니다.

## 8. 문제 해결

- 연결 검사에 "MCP 실행 파일을 먼저 설치해주세요"(`rea`를 못 찾음): `which rea`, 없으면 `npm install --global rea-agents`.
- "Workflow tool exceeds snapshot … grant"로 멈춤: 도구 단계의 연결·동작·범위·권한이 연결 설정과 같은지, 연결 등록 뒤 작업을 **새로 승인**했는지.

<details>
<summary>자세히: 나머지 증상</summary>

- 설치는 됐는데 실행 실패: `node -v`가 [2절](#2-준비) 버전 조건을 만족하는지.
- "TOOL_CALL_LIMIT_REACHED": 단계의 `budget.max_calls`를 늘리거나 재시도를 줄입니다.
- 결과가 비어 있음: 입력 경로가 그 도구의 형식(ASAR, PE, ELF, Go/Rust 실행 파일)인지.
- 서버가 격리 때문에 실패하는 것 같음: [MCP 서버가 격리 때문에 실패할 때](operations.md#mcp-서버가-격리-때문에-실패할-때).

</details>
