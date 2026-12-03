"""Why an AI tool's run failed, said in Korean with what to do next (T-33, audit #6).

Pure: callers pass the exit code, the CLI's own error events and the tail of its error output.
The model's answer is never read, so words in an answer cannot be taken for a failure. A cause
is named only on a clear sign; anything else is "unknown" — a wrong next step is worse than an
honest "could not tell". Messages are fixed templates filled with a tool name and numbers only:
raw output never enters them (it stays in the masked live log). Error codes are those the run
already used, because they decide retries, cooldowns and the waiting state.
"""

from __future__ import annotations

import json
import re

from agent_dev.domain.errors import DomainError, ErrorCode

LABELS = {
    "claude_cli": "Claude CLI",  # the names the /ai screen uses
    "codex_cli": "Codex CLI",
    "gemini_cli": "Gemini CLI",
    "anthropic_api": "Anthropic API",
    "openai_api": "OpenAI API",
    "gemini_api": "Gemini API",
    "xai_api": "xAI API",
    "exaone_api": "EXAONE API",
    "compatible_api": "호환 API",
}

# How the live log names a cause.
KIND_NAMES = {"timeout": "시간 초과", "quota": "사용 한도", "killed": "종료 신호", "login": "로그인 필요",
              "model": "모델 사용 불가", "network": "연결 실패", "unknown": "알 수 없음"}  # fmt: skip
# Where models and tools are set: /ai for projects on the shared AI tools, else the project settings.
WHERE = "`/ai`(예전 방식 프로젝트는 프로젝트 설정)"

# Tasks: what to do after a failed step. A setting copied into the approved snapshot (model,
# tool path) takes effect only in a newly approved task; a login or a reset limit does not.
TASK = {
    "timeout": "{name} 실행이 남은 단계 시간 안에 끝나지 않아 멈췄습니다. 이어서 실행하세요. "
               "반복되면 작업 범위를 나누거나 계획의 단계 제한시간을 늘려 새로 승인하세요.",
    "quota": "{name} 사용 한도에 도달했습니다. 한도가 풀린 뒤 이어서 실행하세요. "
             "다른 AI 도구로 바로 진행하려면 `/ai`에서 켠 뒤 작업을 새로 승인하세요.",
    "killed": "{name} 실행이 끝나기 전에 종료 신호로 멈췄습니다(작업 중단, 메모리 부족, 다른 프로그램의 종료 요청 등). "
              "원인을 확인한 뒤 이어서 실행하세요.",
    "login": "{name} 로그인이 필요하거나 만료되었습니다. `/ai` 화면에서 DevRoster 전용 로그인을 다시 한 뒤 "
             "이어서 실행하세요(개인 터미널 로그인과 별개입니다).",
    "login_gemini": "{name} 인증이 거부되었습니다. `/ai`의 Gemini 항목에서 API 키나 로그인 상태를 확인한 뒤 이어서 실행하세요.",
    "model": "{name} 계정에서 설정한 모델을 쓸 수 없습니다. " + WHERE + "에서 지원되는 모델로 바꾼 뒤 작업을 새로 승인하세요.",
    "network": "{name} 실행이 AI 서버에 연결하지 못했습니다. 네트워크·프록시 상태를 확인한 뒤 이어서 실행하세요.",
    "unknown": "{name} 실행이 실패했습니다{code}. 원인을 판단하지 못했습니다. {look}"
               "반복되면 `devroster doctor`로 설치·로그인 상태를 점검하세요.",
}
LOOK = "작업실 실시간 로그의 마지막 줄을 확인하고, "

# Studio has no resume, no approval and no step time limit: the same causes, its own actions.
STUDIO = {
    "quota": "{name} 사용 한도에 도달했습니다. 한도가 풀린 뒤 다시 생성하거나 {settings}에서 다른 AI 도구를 켜세요.",
    "killed": "{name} 실행이 끝나기 전에 종료 신호로 멈췄습니다. 잠시 뒤 다시 생성하세요.",
    "login": "{name} 로그인이 필요하거나 만료되었습니다. {settings}에서 DevRoster 전용 로그인을 다시 한 뒤 다시 생성하세요.",
    "login_gemini": "{name} 인증이 거부되었습니다. {settings}의 Gemini 항목에서 API 키나 로그인 상태를 확인한 뒤 다시 생성하세요.",
    "model": "{name} 계정에서 설정한 모델을 쓸 수 없습니다. {settings}에서 지원되는 모델로 바꾼 뒤 다시 생성하세요.",
    "network": "{name} 실행이 AI 서버에 연결하지 못했습니다. 네트워크·프록시 상태를 확인한 뒤 다시 생성하세요.",
}

# The CLI's own wording, one line at a time: two unrelated lines never add up to a cause.
LOGIN = re.compile(
    r"not logged in|unauthori[sz]ed|login required|authentication[_ ](?:error|failed|required)|"
    r"please run /login|invalid (?:x-)?api[ -]key|(?:token|session|credentials?) (?:has |have )?expired",
    re.IGNORECASE,
)
MODEL = re.compile(
    r"\bmodel\b.{0,80}?(?:not supported|is not available|does not exist|not found|may not exist)|"
    r"(?:invalid|unknown|unsupported) model\b",
    re.IGNORECASE,
)
NETWORK = re.compile(
    r"ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|getaddrinfo|fetch failed|"
    r"network (?:error|is unreachable)|could not resolve host|\bconnection error\b",
    re.IGNORECASE,
)
TAIL_LINES = 10  # stderr lines read when the CLI wrote no error event of its own
TOOL_ERROR = "Error executing tool"  # Gemini's line for a failed tool call (its names are the model's)

# Exit codes that mean a signal stopped the tool (POSIX): the signal itself (-N), a shell's
# 128+N, and the lease supervisor's (T-39) exit with the negative code, which wraps to 256-N.
RULES = (
    ("login", LOGIN, ErrorCode.AUTH_REQUIRED),
    ("model", MODEL, ErrorCode.CAPABILITY_UNAVAILABLE),
    ("network", NETWORK, ErrorCode.POLICY_VIOLATION),
)
SIGNALLED = {-9, -15, -2, 137, 143, 130}
SUPERVISOR_SIGNALLED = {247, 241}


class RunnerFailure(DomainError):
    """A runner failure with its cause (``kind``); the message is a fixed Korean template."""

    def __init__(self, code: ErrorCode, message: str, kind: str, name: str):
        super().__init__(code, message)
        self.kind = kind
        self.name = name


def label(provider: str) -> str:
    return LABELS.get(provider, "AI 도구")


def failure(kind: str, provider: str, *, code: ErrorCode, returncode: int | None = None, log: bool = True) -> RunnerFailure:
    name = label(provider)
    text = TASK[_template(kind, provider)].format(
        name=name, code=f"(종료 코드 {returncode})" if returncode is not None else "", look=LOOK if log else ""
    )
    return RunnerFailure(code, text, kind, name)


def _template(kind, provider):
    # Gemini has no DevRoster login button: its key or Google login is checked on its own card.
    return "login_gemini" if kind == "login" and provider == "gemini_cli" else kind


def timeout(provider: str) -> RunnerFailure:
    return failure("timeout", provider, code=ErrorCode.EXTERNAL_TRANSIENT)


def quota(provider: str) -> RunnerFailure:
    return failure("quota", provider, code=ErrorCode.CAPACITY_EXHAUSTED)


def unknown(provider: str, returncode: int | None = None, *, log: bool = True) -> RunnerFailure:
    return failure("unknown", provider, code=ErrorCode.POLICY_VIOLATION, returncode=returncode, log=log)


def error_events(stdout: str) -> list[str]:
    """Error texts the CLI reported as such in its JSON output, never its answer: Claude's
    ``result`` with ``is_error``, Codex's ``error``/``turn.failed`` events, Gemini's ``error``."""
    found: list[str] = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result" and event.get("is_error") is True:
            found.append(str(event.get("result") or ""))
        elif event.get("type") in ("error", "turn.failed"):
            error = event.get("error")
            detail = error if isinstance(error, dict) else event
            found.append(str(detail.get("message") or ""))
        elif isinstance(event.get("error"), dict):  # Gemini --output-format json
            found.append(str(event["error"].get("message") or ""))
    if not found:  # Gemini prints one JSON object over several lines
        try:
            whole = json.loads(stdout or "")
        except ValueError:
            whole = None
        if isinstance(whole, dict) and isinstance(whole.get("error"), dict):
            found.append(str(whole["error"].get("message") or ""))
    return [text for text in found if text]


def classify_cli(provider: str, *, returncode: int | None, stdout: str = "", stderr: str = "",
                 supervised: bool = False, posix: bool = True, log: bool = True) -> RunnerFailure:  # fmt: skip
    """The cause of a CLI run that exited with ``returncode``: a signal first (POSIX only; the
    supervisor's codes only when it ran), then login, model and network from the CLI's own
    error events — or, when it wrote none, the last lines of its error output. Unknown otherwise."""
    if posix and returncode is not None and (
        returncode in SIGNALLED or (supervised and returncode in SUPERVISOR_SIGNALLED)
    ):
        return failure("killed", provider, code=ErrorCode.POLICY_VIOLATION)
    rest = (stderr or "").splitlines()
    tools = [i for i, line in enumerate(rest) if line.lstrip().startswith(TOOL_ERROR)]
    if tools:
        # A failed tool call's report may run on over lines and is the model's work: after it,
        # only the CLI's own fatal error object (with its "type") says why the run ended.
        found = _trailing_json("\n".join(rest[tools[-1] + 1:]))
        error = json.loads(found).get("error") if found else None
        events = error_events(stdout)
        if not events and isinstance(error, dict) and isinstance(error.get("type"), str):
            events = [str(error.get("message") or "")]
        lines = [text for text in events[-1:] if text]
    else:
        events = error_events(stdout) or error_events(_trailing_json("\n".join(rest)))
        # The error that ended the run, not a retried one before it; else nearest to the end.
        lines = events[-1:] if events else list(reversed(rest[-TAIL_LINES:]))
    for line in lines:
        for kind, pattern, code in RULES:
            if pattern.search(line):
                return failure(kind, provider, code=code)
    return unknown(provider, returncode, log=log)


def _trailing_json(text):
    """The JSON object a CLI wrote last, over several lines (Gemini's fatal error), or ""."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("{")][-5:]
    for start in reversed(starts):
        candidate = "\n".join(lines[start:])
        try:
            if isinstance(json.loads(candidate), dict):
                return candidate
        except ValueError:
            continue
    return ""


def studio_message(error: RunnerFailure, settings: str) -> str | None:
    """The Studio wording for a classified failure, or None for the generic Studio message."""
    template = STUDIO.get("login_gemini" if error.kind == "login" and error.name == LABELS["gemini_cli"] else error.kind)
    return template.format(name=error.name, settings=settings) if template else None


def api_message(status: int, *, quota_spent: bool = False) -> str:
    """What an HTTP status from an AI API means and what to do (the code stays the run's own)."""
    if status == 401:
        return "API 키가 거부되었습니다(HTTP 401). `/ai`에서 API 키를 확인한 뒤 이어서 실행하세요."
    if status == 403:
        return "API가 요청을 허용하지 않았습니다(HTTP 403). 키 권한·결제·지역 제한을 확인한 뒤 이어서 실행하세요."
    if status == 404:
        return "모델 이름이나 API 주소를 찾지 못했습니다(HTTP 404). " + WHERE + "에서 모델과 주소를 고친 뒤 작업을 새로 승인하세요."
    if status == 402 or (status == 429 and quota_spent):
        return f"API 크레딧이나 결제 한도가 남아 있지 않습니다(HTTP {status}). 결제·크레딧 상태를 확인한 뒤 이어서 실행하세요."
    if status == 429:
        return ("API 사용 한도에 도달했습니다(HTTP 429). 한도가 풀린 뒤 이어서 실행하세요. "
                "다른 AI 도구로 바로 진행하려면 `/ai`에서 켠 뒤 작업을 새로 승인하세요.")
    if status in (400, 413, 422):
        return (f"API가 요청을 거부했습니다(HTTP {status}). 모델이 지원하는 옵션(추론 강도·출력 상한)과 요청 크기를 "
                "확인하고, 설정을 고쳤다면 작업을 새로 승인하세요.")  # fmt: skip
    if status >= 500:
        return f"API 서버가 일시적으로 응답하지 못했습니다(HTTP {status}). 잠시 뒤 이어서 실행하세요."
    return f"API 요청이 실패했습니다(HTTP {status}). 인증·모델·지원 옵션을 확인하세요."
