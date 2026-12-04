# 보안 정책

> **English summary**
>
> **Reporting a Vulnerability** — Report privately through GitHub's private vulnerability reporting: <https://github.com/edcs960/devroster/security/advisories/new> (a GitHub account is required). Please do not describe a vulnerability in public issues, pull requests or discussions. Include the DevRoster version, OS, the AI CLI and its version, steps to reproduce and the impact; leave out real secrets and other people's code.
>
> **Supported Versions** — Only the latest release (the public `main`) receives security fixes.
>
> **Response times** — DevRoster has a single maintainer, so this is a best effort: acknowledgement within 7 days, assessment within 30 days, and if a fix is not ready within 90 days, we agree on the disclosure date with the reporter.
>
> The security rules below and the known limits are in Korean; each row links to the detailed documentation.

DevRoster는 내 컴퓨터에서 AI CLI와 검증 명령을 실행하는 로컬 도구입니다. 이 문서는 취약점을 비공개로 알리는 방법, 지원하는 버전, 이미 들어 있는 보안 규칙의 요약, 그리고 알려진 한계를 한곳에 모은 것입니다. 자세한 설명은 각 행의 링크에 있습니다.

## 취약점 제보

- GitHub의 비공개 취약점 신고로 알려 주세요: <https://github.com/edcs960/devroster/security/advisories/new>
- 제보에는 GitHub 계정이 필요합니다. 계정은 있지만 비공개 신고를 쓸 수 없을 때만, 공개 이슈에 내용 없이 "보안 연락 요청"이라고만 남겨 주세요.
- 공개 이슈·PR·토론에는 취약점 내용이나 재현 방법을 적지 말아 주세요.
- 담아 주시면 좋은 내용: DevRoster 버전, OS, 쓰는 AI CLI와 그 버전, 재현 순서, 예상되는 영향. 실제 비밀값이나 다른 사람의 저장소 내용은 넣지 마세요.

## 지원 버전

| 버전 | 보안 수정 |
|---|---|
| 최신 릴리스(공개 `main`) | ✅ |
| 그 이전 릴리스 | ❌ |

최신 릴리스로 올리는 방법은 [다른 프로젝트에서 사용하기](docs/reuse.md#12-안전한-workspace-업그레이드)에 있습니다.

## 대응 기간

혼자 관리하는 프로젝트라 아래 기간은 최선의 노력으로 지킵니다.

- 접수 확인: 7일 이내
- 재현과 심각도 판단: 30일 이내
- 90일 안에 고치지 못하면 공개 시점을 제보자와 협의합니다.
- 수정이 나오면 릴리스 노트에 알립니다.

## 무엇을 믿고 무엇을 믿지 않나

- DevRoster를 쓰는 사람과 그 계정의 로그인은 믿습니다.
- 저장소 내용, AI가 만든 출력, 이전 단계와 외부 도구의 결과는 데이터로만 다룹니다. 권한은 승인한 작업 조건과 고정된 코드에서만 정해집니다.
- 같은 컴퓨터의 다른 프로그램은 로컬 웹 화면의 세션 검사로 막지만, 같은 사용자 계정으로 도는 악성 프로그램은 범위 밖입니다.

## 보안 규칙 요약

새 규칙을 정하는 곳이 아니라, 이미 들어 있는 규칙을 한 줄씩 모은 것입니다. 링크된 문서가 기준입니다.

| 규칙 | 한 줄 요약 | 자세히 |
|---|---|---|
| 로컬 웹 화면 | 127.0.0.1에서만 열고, DevRoster가 연 브라우저 세션(HttpOnly·SameSite=Strict)과 Host·Origin 검사, 쓰기 토큰을 통과한 요청만 받습니다(정적 파일·앱 상태 확인·로그인 콜백 같은 일부 경로는 세션 없이 응답). CSP로 인라인 스크립트·스타일을 막습니다. | [아키텍처 — 안전 규칙('HTTP'·'브라우저 세션' 행)](docs/architecture.md#safety), [화면 규칙](.ai/rules/ui.md) |
| 비밀값 | OS 보안 저장소(macOS 키체인, Windows는 선택 시 DPAPI)나 권한 0600 파일에 둡니다. 화면·DB·설정 내보내기·승인 조건에는 원문이 없고, DevRoster가 만들어 보내는 프롬프트·커밋·PR은 보내기 직전에 가립니다(AI CLI가 직접 읽는 파일·환경변수는 아래 한계 참고). 실행 실패 안내에는 도구의 원문 출력을 넣지 않고, 실시간 로그도 가린 뒤 기록합니다. | [아키텍처 — 안전 규칙('비밀값' 행)](docs/architecture.md#safety) |
| AI CLI 설정 격리 | 앱 전용 CLI 홈을 써서 개인 CLI 설정·로그인·MCP, 저장소의 지시 파일, 저장소·홈의 스킬 폴더를 역할 실행이 읽지 않습니다. 승인된 스킬만 프롬프트로 받습니다. | [아키텍처 — 러너('CLI 설정 격리'·'역할 실행의 스킬 폴더')](docs/architecture.md#runners) |
| 민감 경로 차단 | Claude는 거부 규칙, Gemini는 관리 정책으로 비밀 파일·로그인 폴더의 읽기·쓰기를 막고, 코드 역할은 실행 뒤에도 검사합니다. Codex CLI에는 실행 중 차단 규칙이 없습니다(실행 뒤 검사는 적용). 홈·관리·로그인 폴더는 프로젝트로 등록할 수 없습니다. | [아키텍처 — 러너](docs/architecture.md#runners), [다중 AI 가이드 — 비밀 파일 차단](docs/multi-ai-user-guide.md#비밀-파일-차단), [아키텍처 — 저장('프로젝트 폴더 제한')](docs/architecture.md#storage) |
| 실행 인수 고정 | 격리·승인 옵션은 러너가 정확히 한 번 넣고, 추가 인수로 덮으려 하면 실행 전에 거부합니다. CLI 실행 파일은 절대 경로로 고정하고 시간·출력 상한과 종료 뒤 정리를 적용합니다. | [아키텍처 — 러너](docs/architecture.md#runners), [안전 규칙('프로세스' 행)](docs/architecture.md#safety) |
| 설정 신뢰 | 저장소와 함께 받은 `.agent-dev` 설정은 사용자가 검토·신뢰하기 전에는 명령·연결을 쓰지 않습니다. 신뢰는 사용자가 검토한 목록과, 폴더에 함께 오는 메신저·환경변수 파일 내용에 고정됩니다. 신뢰 전 보안 검사는 경고만 합니다(선택 도구). | [아키텍처 — 저장('설정 신뢰'·'신뢰 전 보안 검사')](docs/architecture.md#storage), [설정 가이드 — 저장소 설정 신뢰](docs/setup-user-guide.md#1-1-저장소-설정-신뢰-workspace-trust) |
| 신뢰하지 않는 저장소 | 이렇게 표시한 프로젝트에서는 작업 폴더 밖 읽기를 막지 못하는 Codex CLI를 쓰지 않습니다. | [다중 AI 가이드 — 신뢰하지 않는 저장소](docs/multi-ai-user-guide.md#신뢰하지-않는-저장소codex-제외) |
| 검증·훅·미리보기 격리 | macOS `sandbox-exec`·Linux bubblewrap으로 최종 검증, 검증 단계, Claude 코드 역할의 확인 명령, 작업 중 훅을 격리합니다. 비밀 경로 읽기·쓰기, 상태·원본 저장소 쓰기, 홈 폴더 쓰기(도구 캐시는 프로젝트별 격리 캐시로 돌림), 홈 밖의 정해 둔 위치 쓰기, 외부 네트워크(허용한 명령 제외)를 막고, 작업 폴더와 캐시 폴더를 제자리에 고정합니다. 같은 컴퓨터에서 실행 중인 다른 프로그램과 시스템 서비스에 닿는 범위(소켓 접속, macOS의 시그널·일부 시스템 서비스·알려진 디버그 포트, Linux의 공유 임시 폴더·알려진 시스템 소켓)도 제한합니다. 미리보기는 파일만 격리합니다. Windows는 격리하지 않으며, 우선 사용 설정이면 결과에 그렇게 표시합니다. | [아키텍처 — 안전 규칙('검증 격리' 행)](docs/architecture.md#safety), [실행 가이드 — 검증 격리](docs/operations.md#검증-격리) |
| 자식 프로세스 환경 | 훅은 시스템 기본값만, stdio MCP는 기본값·프록시·인증서와 그 연결에 등록한 값만, 검증·확인 명령·미리보기는 기본값·툴체인·프록시·앱 전용 CLI 홈과 프로젝트가 승인한 값만 받습니다(격리 실행이면 도구 캐시 위치를 프로젝트 격리 캐시로 돌리는 값을 더함). AI CLI와 git은 사용자 셸의 전체 환경을 받습니다. | [아키텍처 — 저장('자식 프로세스 환경')](docs/architecture.md#storage), [설정 가이드 — 환경변수 격리 정책](docs/setup-user-guide.md#4-1-프로세스-실행-환경변수-격리-정책-exec_policy) |
| 훅·MCP 승인 | 프로젝트 훅과 stdio MCP 명령은 승인한 것만 실행합니다. stdio MCP는 실행 파일 경로와 내용, 인수로 준 스크립트 내용, 인수·환경변수 이름의 digest로 확인하고(내용이 바뀌면 다시 확인), 실행할 때 패키지를 내려받는 실행기·셸·감싸는 명령은 거부합니다. MCP 도구 입력은 보내기 전에 입력 스키마로 검사합니다. | [아키텍처 — 저장('설정 신뢰')](docs/architecture.md#storage), [설정 가이드 — 프로젝트 훅](docs/setup-user-guide.md#8-2-프로젝트-훅-aihooks), [아키텍처 — 연동(입력 스키마)](docs/architecture.md#integrations) |
| 변경 감시 | 역할의 쓰기 범위를 검사하고, Git이 무시하는 파일과 Git 내부 변경도 감시합니다. | [아키텍처 — 안전 규칙('쓰기 감시' 행)](docs/architecture.md#safety) |
| 프롬프트 인젝션 경계 | 저장소·이전 단계·도구 결과의 텍스트는 데이터로 다루고, 권한은 승인한 작업 조건과 고정된 코드에서만 정합니다. | [아키텍처 — 안전 규칙('프롬프트 인젝션 경계' 행)](docs/architecture.md#safety) |

## 취약점으로 보지 않는 것(알려진 한계)

아래는 알고 있는 한계이고 [README의 남은 위험](README.md#남은-위험)에도 적혀 있습니다. [아키텍처](docs/architecture.md)에 '한계'로 적힌 항목도 알려진 한계입니다.

- **격리가 없는 경우**: Windows, bubblewrap이 없거나 실행할 수 없는 Linux, macOS 격리 도구를 쓸 수 없는 경우에는 검증·훅·미리보기를 격리하지 않습니다(우선 사용 설정이면 결과에 표시). 검증 격리를 끈 프로젝트와 이 기능이 생기기 전에 승인한 작업(결과에 표시 없음, 설정 신뢰 검토에 경고)도 격리하지 않습니다. stdio MCP 서버는 환경변수만 제한하고 파일·네트워크는 격리하지 않습니다. 사용자가 승인한 명령·훅이 그 권한 안에서 하는 일은 취약점이 아닙니다.
- **격리 범위**: 작업 밖에서 실행되는 훅, 연결만 하는 미리보기 서비스는 격리하지 않습니다. 격리 실행 안에서도 비밀 경로 밖의 홈 파일은 읽을 수 있고, 네트워크를 허용한 명령은 외부에 접속하며, macOS에서는 알려진 디버그 포트를 뺀 localhost에 닿습니다. 격리 실행은 홈 폴더에 쓰지 못하고(도구 캐시는 프로젝트별 복사본을 씀), 홈 밖에서는 정해 둔 위치와 홈 밖에 둔 저장소 주변에만 쓰기를 막습니다. 그 밖의 위치에 쓴 파일은 막지 않을 수 있습니다. 같은 컴퓨터에서 실행 중인 다른 프로그램·시스템 서비스에 닿는 범위는 알려진 경로만 제한하므로, 목록 밖의 서비스와 로컬 서버, 사용자 임시 폴더 안에 다른 프로그램이 둔 연결, 사용자 임시 폴더 밖을 쓰는 OpenJ9 JVM의 연결(attach) 자리(macOS), 다른 프로세스의 명령줄, Linux에서 네트워크를 허용한 명령의 로컬 연결은 남은 위험입니다. 가상 머신·컨테이너 수준의 격리는 아니고, `sandbox-exec`는 이후 macOS에서 바뀔 수 있습니다.
- **AI CLI의 파일 접근**: 신뢰하는 저장소(기본값)에서 Codex CLI는 작업 폴더 밖도 읽을 수 있고, 비밀 파일 이름 차단 규칙도 없습니다. Claude·Gemini의 차단은 각 도구의 규칙이지 OS 격리가 아닙니다. 커밋된 비밀 파일을 Claude 검색에서 빼는 것은 최선의 노력입니다. Gemini CLI는 작업 폴더를 신뢰한 상태로 실행되어 작업 폴더의 Gemini 설정 일부가 적용될 수 있고, 작업 폴더 안 링크를 거친 읽기를 막지 못합니다.
- **환경변수**: AI CLI와 git은 사용자 셸의 전체 환경변수를 받습니다. 분류하기 전의 환경변수 파일에서 비밀 이름이 아닌 값은 보낼 때 가려지지 않습니다.
- **stdio MCP**: 실행 확인은 실행 파일, 인수로 준 스크립트 파일, 런타임이 시작할 때 읽는 일부 파일(미리 불러오기·스냅샷·환경 파일·설정)의 내용까지만 봅니다. 런타임이나 다른 실행기(`uv run`·`go run` 등)가 프로젝트에서 스스로 찾아 읽는 파일도 확인에 들어가지 않습니다. 서버가 실행 중에 불러오는 다른 파일(라이브러리·모듈)이나 인터프리터에 직접 준 코드(`python -c`)가 하는 일은 확인한 내용에 들어가지 않습니다.
- **저장소 안의 지시문**: 저장소의 문서·주석이 AI 출력 내용을 바꾸는 것 자체는 한계입니다. 그것으로 권한이 바뀐다면 취약점입니다.
- **같은 계정의 악성 프로그램**: 같은 사용자 계정으로 도는 프로그램(키체인 값 읽기 포함)까지는 막지 않습니다.
- **로컬 세션의 세부 한계**: 일부 경로에서 한 번 쓰는 실행 키가 명령줄에 잠깐 보이고, 세션 쿠키는 포트를 구분하지 않습니다.
- **플랫폼과 배포**: Linux·Windows에서 실제 앱 사용은 확인하지 못했습니다. 설치 파일은 서명하지 않아 처음 열 때 경고가 나옵니다.
- **다른 도구 자체의 취약점**: AI CLI, AI 제공자, 외부 스킬, 선택 검사 도구 자체의 문제는 해당 프로젝트에 알려 주세요.

반대로 위 한계에 적은 경우를 빼고 보안 규칙을 우회하는 것은 취약점입니다. 예를 들어 세션 없이 로컬 API가 호출되는 것, 비밀값이 AI·GitHub·로그로 새는 것, 필수 격리를 우회하는 것, 신뢰하기 전에 설정이 실행되는 것, 인젝션으로 권한이 바뀌는 것입니다.
