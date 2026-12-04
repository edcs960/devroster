# ADR 0016 — MCP 실행 확인은 측정할 수 있는 좁은 실행 문법만 허용한다

- 상태: Accepted (2026-12-04).
- 근거: T-118(MCP 실행 확인의 허용 문법 좁히기), 사용자 결정 U1(uv는 `--no-sync` 형태만), 위임 결정 U2~U4, 계획 검토 반영. 앞선 결정은 [ADR 0015](0015-mcp-launch-approval-by-content.md)(실행 확인을 내용까지 묶음). 명령 표는 [MCP 카탈로그 설계](../mcp-integration-catalog-design.md), 구조는 [아키텍처 문서의 MCP 실행 확인](../architecture.md#storage), 업그레이드 안내는 [운영 가이드의 MCP 실행 확인](../operations.md#mcp-실행-확인).

## 배경

- ADR 0015로 실행 확인은 실행 파일과 명령에 적은 스크립트·런타임 시작 파일의 내용까지 묶였다. 하지만 실행기가 프로젝트에서 스스로 고르는 코드는 측정 밖이었다: `uv run`(실행 때 설치·동기화·빌드, 고르는 Python·환경), `go run`(실행 때 빌드), 표에 없는 호스트(`java -jar`·`ruby`·`dotnet x.dll`·Windows `py`·`cscript`)의 진입 파일, 테스트 자동 탐색(`node --test`·`deno test`·`bun test`), 확장자 없는 `deno` 진입.
- 명령 표는 표에 없는 옵션을 값 없는 플래그로 읽고, 표에 없는 프로그램은 "실행 파일 직접"으로 통과시켰다. 그래서 측정이 진입 스크립트로 본 인수와 런타임이 실제로 여는 파일이 어긋날 수 있었다(`node -r./x`, 모르는 값 옵션).
- `--watch`·`--hot`은 확인한 뒤 바뀐 파일을 다시 측정하지 않고 서버를 재시작한다.
- `python -m 이름`은 작업 폴더(프로젝트)를 `sys.path` 앞에 두므로 프로젝트의 같은 이름 파일·폴더가 설치된 모듈 대신 실행된다.

## 결정

1. **uv는 `uv run --no-sync [--directory 폴더] 경로.py [서버 인수]`만 허용한다(사용자 결정 U1).** `--directory`는 `run` 앞에도 둘 수 있다. `--no-sync`는 실행 때 설치·동기화·빌드를 하지 않고 이미 만든 `.venv`로 실행하므로 확인 범위가 `.venv/bin/python 경로.py`와 같다. uv는 스크립트 폴더에서 위로 가장 가까운 `pyproject.toml`의 프로젝트로 실행하므로, 그 폴더가 실행 폴더(`--directory` 또는 프로젝트 루트)와 같아야 한다(다르면 그 프로젝트의 `.venv`가 실행되어 확인 불가). 그 밖의 uv 옵션(`--python`·`--with`·`--frozen`·`--locked`·`--project` 등)과 하위 명령, 이름 대상, 주소, `--`는 거부한다. 연결 환경변수 이름에 `UV_*`·`VIRTUAL_ENV`가 있으면 확인한 것과 다른 환경으로 실행될 수 있어 거부한다. 측정은 스크립트, 프로젝트 `.venv`에서 uv가 실행하는 python(`bin/python`, Windows는 `Scripts\python.exe`)과 `.venv/pyvenv.cfg`, `pyproject.toml`, 있으면 `.python-version`·`uv.toml`이다. `.venv`나 `pyproject.toml`이 없으면 "먼저 `uv sync`"로 확인 불가, PEP 723 인라인 의존성(`# /// script`, 실행 때 따로 설치)과 uv 작업공간 구성원(위 폴더의 `pyproject.toml`에 `[tool.uv.workspace]`, 루트의 `.venv`가 실행됨)도 확인 불가다. 처음 계획(uv.lock 측정)은 Codex 검토에서 실행 때 빌드·설치와 Python 선택을 묶지 못한다고 지적돼 바꿨다.
2. **측정할 수 없는 호스트는 거부하고 고칠 방법을 안내한다.** `go`(`go build -o`로 만든 실행 파일), `java`·`javaw`, `dotnet`(publish한 실행 파일), `py`·`pyw`(python 실행 파일 경로), `pypy*`(CPython), `ruby`·`perl`·`php`·`cscript`·`wscript`·`tsx`·`ts-node`(설치된 MCP 실행 파일이나 node·python 스크립트). 같은 이유로 `mshta`·`osascript`·`nodemon`·`make`·`ninja`·`cmake`·`msbuild`·`cargo`·`awk`·`swift`·`lua`·`R`·`Rscript`·`julia`·`tclsh`·`jbang`·`rake`·`irb`·`pipenv`도 거부하고, 셸 표에 `mksh`·`ash`·`busybox`, 패키지 관리자 표에 `yarnpkg`, 감싸는 명령 표에 macOS 기본 `arch`·`caffeinate`·`xcrun`·`sandbox-exec`와 `script`·`unbuffer`·`chrt`·`taskset`·`ionice`를 더한다.
3. **이름은 시스템이 찾는 방식대로 정규화한다.** 소문자로 보고 Windows 기본 PATHEXT(`.exe`·`.com`·`.bat`·`.cmd`)와 `.ps1`을 뗀다. `python3`·`python3.13t`·`pythonw`·`python3.12w`와 디버그 빌드(`python3.14d`·`python_d`·`python3.12-dbg`)는 `python`, `nodejs`는 `node`, `pypy*`는 거부 호스트다. 등록한 이름과 해석한 실제 경로의 이름을 모두 본다.
4. **node·python 옵션은 표에 있는 것만 허용한다(위임 결정 U3).** 진입 스크립트 앞의 옵션이 표에 없으면 플래그로 짐작하지 않고 거부한다. 판정과 측정이 같은 표로 읽으므로 어느 인수가 진입 스크립트인지에 대해 어긋나지 않는다. 진입 스크립트 뒤의 서버 인수는 판정하지 않는다(`node server.js --watch`는 서버 인수).
   - node: `NODE_OPTIONS` 표(값 없음·다음 인수를 값으로·`--이름=값`으로만 받음, 값을 받는 옵션은 모두 측정 표에 있음). `--test*`·`--experimental-test*`(테스트 실행기), `--watch*`·`--hot`(재시작), 표에 없는 옵션(`--inspect`·`--experimental-sea-config` 등), 붙여 쓴 짧은 옵션(`-r./x`), 표준 입력 `-`는 거부한다.
   - python: 묶을 수 있는 짧은 플래그 `BbEIOPqRsSuv`, `-W`(경고 종류는 모듈을 불러오지 않는 내장 이름만), `-X`(표에 있는 값만, `presite`·`pycache_prefix` 등은 거부), `-m`, `-c`, `--check-hash-based-pycs`. 그 밖(`-i`·`-x`·`-d`, 다른 긴 옵션, `-`)은 거부한다.
5. **bun·deno는 테스트와 감시 모드를 거부한다.** `bun test`, `deno test`·`bench`(실행할 파일을 스스로 찾음), `--watch*`·`--hot`을 거부한다. deno는 `run`·`serve`와 스크립트 경로만, 진입에는 확장자(`.ts`·`.js` 등)가 있어야 한다. 진입 앞 옵션도 표로 좁힌다: bun은 몇 가지 플래그(`--smol`·`--no-install` 등)와 측정 표의 값 옵션(`--filter`·`--shell` 제외), deno는 권한·잠금·캐시 플래그(`-A`·deno 2의 `-R`·`-W`·`-N`·`-E`·`-S`·`-I`·`-P`·`--allow-*`·`--no-remote`·`--lock` 등)와 측정 표의 값 옵션만 허용한다(측정하지 않는 `--env-file`은 거부). deno 진입도 URL로 읽히므로 같은 허용 글자만 받는다(`data:` 같은 다른 scheme 거부). node `--import`·`--loader`·`--experimental-loader`와 bun의 미리 불러오기(`-r`·`--require`·`--import`·`--preload`)·deno `--preload` 값은 작업 폴더 기준 URL로 읽히므로(`./x.mjs?v`·`x%2Emjs`·`x.mjs#f`가 x.mjs를 불러옴) 영문·숫자와 `. _ / @ + ~ -` 밖의 글자(공백·탭·줄바꿈·`?`·`#`·`%`·`\`)가 있으면 거부한다(URL 파서가 지우거나 바꿔 다른 파일을 불러옴, `file:` URL도 같은 글자만). bun·deno의 진입·미리 불러오기·설정 파일·bun `--cwd` 경로에 `..` 구간이 있으면 확인 불가다(두 런타임은 `링크/..`를 글자 그대로 지우지만 파일 시스템은 링크를 먼저 따라가 다른 파일이 됨).
6. **`python -m 이름`이 프로젝트 파일에 가려지면 거부한다(위임 결정 U2).** 점 앞 최상위 이름으로 프로젝트 폴더의 `이름.py`·`.pyw`·`.pyc`, 확장 모듈(`.so`·`.pyd`·`.dylib` 접미 포함), `이름/` 폴더를 찾고 있으면 확인 불가다. `-m`을 시작하며 불러오는 표준 라이브러리(`runpy`·`pkgutil` 등, 표준 라이브러리 모듈 이름 전체로 검사)를 가리는 파일이나 `__init__`가 있는 폴더도 같다. 시작 모듈을 파일로 읽게 하는 `-X frozen_modules=off`는 거부한다. `-I`·`-P`가 있으면 작업 폴더를 `sys.path`에 넣지 않으므로 검사하지 않는다.
7. **새로 거부하는 형태는 옛 확인 인정·자동 이전 전에 거부한다.** 판정이 저장·`launch`·확인·실행 모두에서 같은 `blocked`를 쓰고, 걸린 행은 T-114 전 확인(`legacy`)으로도 인정하지 않고 원장을 옮기지 않는다. 기존 `uv run server.py` 연결도 상태가 `error`가 되고, `uv sync` 뒤 `--no-sync`를 붙여 다시 등록·확인해야 한다. 새 상태값은 만들지 않는다(ADR 0015 결정 12).
8. **순수 문법과 파일 검사를 나눈다.** `domain/launch_grammar.py`는 파일을 읽지 않는 문법(호스트·이름·옵션 표·uv 형태·환경변수 이름)이고, `launch_policy.blocked`가 앞쪽에서 호스트·환경변수를, 끝에서 옵션 문법을 부른다. 설정 탐색·파일 측정·모듈 가림 검사는 adapter `launch_identity`가 한다. 공통 연결 정의 저장(프로젝트 루트 없음)은 문법만, 프로젝트 연결 뒤에 파일을 검사한다.

## 검토한 대안

- **uv.lock을 측정해 `uv run 경로.py` 허용(처음 계획).** 잠금 파일이 같아도 `uv run`은 실행 때 로컬 build backend·작업공간·경로·git 의존성을 설치·빌드하고, 실행 Python과 `UV_*` 설정이 확인 밖이다.
- **표에 없는 옵션을 값 없는 플래그로 읽기(기존).** 사용자가 쓰던 옵션은 계속 되지만, 값을 받는 옵션을 잘못 읽으면 측정한 진입과 실제 진입이 달라진다. 거부하고 표를 넓히는 쪽이 안전하다.
- **`python -m` 전체 거부.** 설치된 MCP 패키지를 `python -m 패키지`로 실행하는 흔한 형태가 막힌다. 가림 검사와 `-P`·`-I` 안내로 충분하다.
- **해석 설정(package.json `type`·`imports`, tsconfig `paths`)까지 측정(위임 결정 U4).** 런타임·버전마다 해석 규칙이 달라 정확히 따라가기 어렵다. 한계로 문서화한다.
- **옛 연결 자동 이전.** 거부 형태를 이전하면 측정하지 못하는 실행을 확인된 것으로 남긴다.

## 결과

- 좋은 점: 허용하는 명령은 실행되는 코드가 측정한 파일과 같은 형태로 좁혀졌다. uv 서버도 이미 만든 환경 그대로 실행돼 확인 뒤 설치·빌드가 끼어들지 않는다. 거부 이유마다 고칠 명령을 안내한다.
- 비용: 기존 `uv run server.py`·`go run`·`java -jar`·`node --inspect` 같은 연결은 업그레이드 뒤 `error`가 되어 다시 등록해야 한다. uv 의존성을 바꾸면 `uv sync`를 직접 하고, `.venv`·`pyproject.toml`이 바뀌어 다시 확인한다. 표에 없는 정상 옵션도 표를 넓히기 전까지 쓸 수 없다.
- 남은 한계: `.pth`·editable 설치·`site-packages`의 패키지 코드, package.json `type`·`imports`와 tsconfig `paths` 같은 해석 설정은 측정하지 않는다. uv가 쓸 수 없는 `.venv`를 다시 만드는 경우는 덮지 않는다. 프로젝트 package.json의 `name`·`exports`로 풀리는 패키지 자기 참조(`--import 프로젝트이름`)도 패키지 이름이라 측정하지 않는다. 불러오기 값의 허용 글자(영문·숫자·`. _ / @ + ~ -`) 밖인 한글·공백 경로는 거부된다(후속에서 넓힘). 이름 기반 판정이라 인터프리터를 다른 이름으로 복사한 실행 파일(`./tools/srv`가 node 사본)이나 표에 없는 다른 실행 호스트는 알아보지 못한다(확인 창의 실행 파일 해시가 경계). bun은 `node_modules`가 없으면 실행할 때 패키지를 자동 설치할 수 있다(후속 항목). 실행 폴더보다 위 폴더의 uv 설정(`uv.toml`·`[tool.uv]`)은 측정하지 않는다(`--no-sync`에서 코드 실행으로 이어지는 설정은 찾지 못함). `python -m` 가림 검사의 표준 라이브러리 이름은 DevRoster를 실행하는 Python 버전의 목록이라, 다른 버전에만 있는 표준 모듈(`imp`·`distutils` 등) 가림은 놓칠 수 있다. `python -c`·`node -e`의 임의 코드는 여전히 확인 창에 보일 뿐 판정하지 않고, 측정과 실행 사이의 파일 교체(로컬 쓰기 권한 전제)도 ADR 0015와 같이 남는다.
- 재검토: 실제 사용에서 막히는 옵션이 나오면 표를 넓힌다(측정 표와 함께). 패키지 폴더 해시(ADR 0015 재검토)와 함께 `.pth`·editable 설치를 다시 본다.
