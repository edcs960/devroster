"""Runner failures in Korean with a next step (T-33, audit #6).

The cause comes from the exit code and the CLI's own error output, never from the model's answer;
an unclear cause is "unknown". Messages are fixed templates with no raw output, and each error
code is the one the run used before (it drives retries, cooldowns and waiting).
"""

import json
import re

import audit_scan as A
import pytest
from test_multi_ai import api_config, api_server, response  # noqa: F401 - fixture
from test_outbound_masking import request

from agent_dev.adapters.api_runner import ApiRunnerAdapter
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.adapters.studio_generation import failure_message
from agent_dev.domain import runner_failure as R
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.runners.common import CliRunFailed


def classify(stderr="", stdout="", returncode=1, **kw):
    return R.classify_cli("claude_cli", returncode=returncode, stdout=stdout, stderr=stderr, **kw)


# S1 the cause from clear signs only


@pytest.mark.parametrize("code", [-9, -15, -2, 137, 143, 130])
def test_a_signal_exit_is_a_forced_stop_on_posix(code):
    failure = classify("not logged in", returncode=code)  # the signal wins over any text
    assert failure.kind == "killed" and failure.code == ErrorCode.POLICY_VIOLATION


def test_supervisor_codes_count_only_when_the_supervisor_ran():
    assert classify(returncode=247, supervised=True).kind == "killed"
    assert classify(returncode=241, supervised=True).kind == "killed"
    assert classify(returncode=247).kind == "unknown"  # the CLI's own 247 without a supervisor
    assert classify(returncode=125, supervised=True).kind == "unknown"  # could not start, or stopped
    assert classify(returncode=-9, posix=False).kind == "unknown"  # Windows codes say nothing


@pytest.mark.parametrize("line, kind, code", [
    ("Error: not logged in. Please run /login", "login", ErrorCode.AUTH_REQUIRED),
    ("API Error: 401 authentication_error: invalid x-api-key", "login", ErrorCode.AUTH_REQUIRED),
    ("Your session has expired", "login", ErrorCode.AUTH_REQUIRED),
    ("There's an issue with the selected model (gpt-x). It may not exist or you may not have access to it.",
     "model", ErrorCode.CAPABILITY_UNAVAILABLE),
    ("error: model 'o9' is not supported when using Codex with a ChatGPT account", "model", ErrorCode.CAPABILITY_UNAVAILABLE),
    ("Invalid model specified", "model", ErrorCode.CAPABILITY_UNAVAILABLE),
    ("TypeError: fetch failed (cause: getaddrinfo ENOTFOUND api.anthropic.com)", "network", ErrorCode.POLICY_VIOLATION),
    ("something unexpected happened", "unknown", ErrorCode.POLICY_VIOLATION),
])  # fmt: skip
def test_stderr_lines_name_the_cause(line, kind, code):
    failure = classify("starting\n" + line)
    assert (failure.kind, failure.code) == (kind, code)


def test_error_events_come_first_and_each_cli_shape_is_read():
    claude = json.dumps({"type": "result", "is_error": True, "result": "Not logged in · Please run /login"})
    codex = json.dumps({"type": "turn.failed", "error": {"message": "stream error: unauthorized"}})
    gemini = json.dumps({"error": {"type": "Error", "message": "Model gemini-9 not found", "code": 1}}, indent=2)
    assert classify(stdout=claude, stderr="ECONNRESET").kind == "login"  # the event, not the stderr
    assert R.classify_cli("codex_cli", returncode=1, stdout=codex).kind == "login"
    assert R.classify_cli("gemini_cli", returncode=1, stdout=gemini).kind == "model"


# S2 no cause from the model's answer or unrelated lines


def test_gemini_tool_errors_do_not_hide_its_final_error():
    lines = ["Error executing tool write_file: could not write /w/src/pages/Unauthorized.tsx",
             "{", '  "error": {"type": "FatalTurnLimitedError", "message": "Reached max session turns", "code": 53}', "}"]
    stderr = "\n".join(lines)
    assert R.classify_cli("gemini_cli", returncode=53, stderr=stderr).kind == "unknown"
    # The fatal JSON decides even when an earlier line in the window has a login word.
    noisy = "\n".join(["warning: unauthorized proxy header ignored", *lines[1:]])
    assert R.classify_cli("gemini_cli", returncode=53, stderr=noisy).kind == "unknown"
    only_tool = "Error executing tool read_file: /w/models/model.json not found"
    assert R.classify_cli("gemini_cli", returncode=1, stderr=only_tool).kind == "unknown"


def test_the_last_error_event_decides():
    events = "\n".join([json.dumps({"type": "error", "message": "reconnecting after 401 Unauthorized"}),
                         json.dumps({"type": "turn.failed", "error": {"message": "stream disconnected"}})])  # fmt: skip
    assert R.classify_cli("codex_cli", returncode=1, stdout=events).kind == "unknown"


@pytest.mark.parametrize("line", [
    "stream disconnected before completion: The model produced invalid content. Consider modifying your prompt",
    "The model returned an unknown tool call",
    'context window of this model. Please adjust","type":"invalid_request_error"',
])  # fmt: skip
def test_transient_model_wording_is_not_an_unusable_model(line):
    assert classify(line).kind == "unknown"


def test_a_single_not_logged_in_line_and_a_connection_error_are_named():
    assert classify("Not logged in").kind == "login"
    assert classify("API Error: Connection error.").kind == "network"


def test_gemini_login_points_at_its_own_card():
    text = str(R.classify_cli("gemini_cli", returncode=1, stderr="Error: unauthorized"))
    assert "Gemini 항목" in text and "DevRoster 전용 로그인" not in text
    studio = failure_message(R.classify_cli("gemini_cli", returncode=1, stderr="Error: unauthorized"), False)
    assert "AI·환경 설정의 Gemini 항목" in studio


def test_the_models_answer_and_unrelated_lines_are_not_a_cause():
    answer = "\n".join(json.dumps(event) for event in [
        {"type": "assistant", "message": {"model": "claude-x", "content": "the model file was not found; authentication failed"}},
        {"type": "result", "is_error": False, "result": "unauthorized users see 401"},
    ])  # fmt: skip
    assert classify(stdout=answer).kind == "unknown"
    banner = "model: gpt-5\nworkdir: /w\nwarning: config.toml not found\n"
    assert classify(banner).kind == "unknown"  # "model" and "not found" on different lines
    old = "warning: unauthorized proxy header ignored\n" + "progress\n" * 20
    assert classify(old).kind == "unknown"  # only the last lines are read


# S4 the codes the run already used


def test_each_kind_keeps_its_error_code():
    assert R.timeout("codex_cli").code == ErrorCode.EXTERNAL_TRANSIENT  # retried once, as before
    assert R.quota("codex_cli").code == ErrorCode.CAPACITY_EXHAUSTED  # cooldown, as before
    assert R.unknown("codex_cli").code == ErrorCode.POLICY_VIOLATION  # never retried


# S3 through the adapter: classified, raw output kept out of the message


class Notes:
    def __init__(self, secrets=()):
        self.lines = []
        self.secrets = secrets

    def note(self, text):
        self.lines.append(text)


def _adapter_failing(tmp_path, monkeypatch, provider, exc, log=None):
    adapter = CliRunnerAdapter(provider, {}, tmp_path)

    def call(task, agent, step, prompt, request):
        raise exc

    monkeypatch.setattr(adapter, "_call", call)
    monkeypatch.setattr("agent_dev.adapters.role_execution.capture", lambda bindings: {})
    monkeypatch.setattr(adapter, "_live_log", lambda request, bindings: log)
    with pytest.raises(DomainError) as raised:
        adapter.execute(request(json.dumps({"repositories": {}, "role_policy": {"mode": "review"}})))
    return raised.value


def test_the_adapter_classifies_and_keeps_raw_output_out(tmp_path, monkeypatch):
    secret_stderr = "Error: not logged in\nsk-live-SECRET-token in a line\n" + "Error: Please run /login"
    log = Notes()
    error = _adapter_failing(tmp_path, monkeypatch, "claude_cli", CliRunFailed("internal", 1, "", secret_stderr), log)
    assert isinstance(error, R.RunnerFailure) and error.kind == "login" and error.code == ErrorCode.AUTH_REQUIRED
    assert "SECRET" not in str(error) and "Error:" not in str(error) and "Claude CLI" in str(error)
    assert log.lines == ["[실패] 종료 코드 1 · 분류: 로그인 필요"]  # no raw line for CLIs that log as they run


def test_gemini_adds_only_its_error_lines_to_the_live_log(tmp_path, monkeypatch):
    secret = "g" * 30 + "-registered-secret-value-0123"
    stderr = f"Loaded cached credentials.\nError: something broke deep inside {'x' * 150}{secret}\nplain progress\n"
    log = Notes(secrets=(secret,))
    error = _adapter_failing(tmp_path, monkeypatch, "gemini_cli", CliRunFailed("internal", 1, "", stderr), log)
    assert error.kind == "unknown" and "실시간 로그" in str(error)
    assert log.lines[0] == "[실패] 종료 코드 1 · 분류: 알 수 없음" and len(log.lines) == 2
    assert log.lines[1].startswith("[알림] Error: something broke") and "g" * 10 not in log.lines[1]  # masked, then cut


def test_a_leased_run_stopped_by_a_signal_is_a_forced_stop(tmp_path, monkeypatch):
    adapter = CliRunnerAdapter("codex_cli", {}, tmp_path)
    adapter.runner.lease_config = {"db": "x"}  # the supervisor runs and exits 256-N
    monkeypatch.setattr(adapter, "_call", lambda *a: (_ for _ in ()).throw(CliRunFailed("internal", 247, "", "")))
    monkeypatch.setattr("agent_dev.adapters.role_execution.capture", lambda bindings: {})
    monkeypatch.setattr(adapter, "_live_log", lambda request, bindings: None)
    with pytest.raises(DomainError) as raised:
        adapter.execute(request(json.dumps({"repositories": {}, "role_policy": {"mode": "review"}})))
    assert raised.value.kind == "killed"


def test_studio_classifies_cli_failures_with_its_own_actions(tmp_path, monkeypatch):
    from agent_dev.adapters import studio_generation as module

    class Runner:
        sandbox, extra_args, lease_config = "x", [], None

        def run(self, task, agent, step, prompt):
            raise CliRunFailed("internal", 247, "", "Error: not logged in")

    class Adapter:
        def __init__(self, selected, config, workspace, lease):
            self.runner = Runner()
            self.runner.lease_config = lease

    monkeypatch.setattr(module, "CliRunnerAdapter", Adapter)
    grant = {"db": str(tmp_path / "s.db"), "holder": "JOB-x", "resource": "studio:JOB-x", "token": 1, "trust_scope": None}
    with pytest.raises(R.RunnerFailure) as raised:
        module.cli_generate("specs", {"brief": "b"}, "codex_cli", "", tmp_path, grant)
    assert raised.value.kind == "killed"  # Studio always runs under the supervisor
    assert "다시 생성" in failure_message(raised.value, True)


def test_a_failure_outside_the_tool_is_unknown_not_missing(tmp_path, monkeypatch):
    missing_folder = FileNotFoundError(2, "No such file or directory", str(tmp_path / "gone"))
    error = _adapter_failing(tmp_path, monkeypatch, "codex_cli", missing_folder)
    assert error.kind == "unknown" and error.code == ErrorCode.POLICY_VIOLATION
    assert "실시간 로그" not in str(error)  # no live log for this call: none is pointed at


# S5 API statuses: the code is unchanged, the message says what to do


@pytest.mark.parametrize("status, code, words", [
    (401, ErrorCode.AUTH_REQUIRED, "API 키"),
    (403, ErrorCode.AUTH_REQUIRED, "권한"),
    (404, ErrorCode.CAPABILITY_UNAVAILABLE, "새로 승인"),
    (400, ErrorCode.CAPABILITY_UNAVAILABLE, "옵션"),
    (402, ErrorCode.CAPABILITY_UNAVAILABLE, "크레딧"),
])  # fmt: skip
def test_api_statuses_keep_their_code_and_say_what_to_do(api_server, status, code, words):  # noqa: F811
    api_server.status = status
    api_server.payload = {"error": {"message": "raw provider text sk-raw"}}
    with pytest.raises(DomainError) as raised:
        ApiRunnerAdapter("openai_api", api_config("openai_api", api_server.url)).generate("x", {"title": "t"}, "developer")
    assert raised.value.code == code and words in str(raised.value) and f"HTTP {status}" in str(raised.value)
    assert "raw provider text" not in str(raised.value)


def test_insufficient_quota_through_the_adapter_says_credit(api_server):  # noqa: F811
    api_server.status = 429
    api_server.payload = {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}
    with pytest.raises(DomainError) as raised:
        ApiRunnerAdapter("openai_api", api_config("openai_api", api_server.url)).generate("x", {"title": "t"}, "developer")
    assert raised.value.code == ErrorCode.CAPACITY_EXHAUSTED and "크레딧" in str(raised.value)


def test_actions_that_need_a_new_approval_say_so():
    assert "새로 승인" in str(R.quota("codex_cli")) and "이어서 실행" in str(R.quota("codex_cli"))
    model = str(R.failure("model", "codex_cli", code=ErrorCode.CAPABILITY_UNAVAILABLE))
    assert "`/ai`" in model and "새로 승인" in model
    assert "`/ai`" in R.api_message(404)


def test_the_line_nearest_the_end_decides():
    assert classify("Error: not logged in\nAPI Error: Connection error.").kind == "network"
    assert classify("API Error: Connection error.\nError: not logged in").kind == "login"


def test_api_quota_and_limit_messages_differ():
    assert "크레딧" in R.api_message(429, quota_spent=True) and "풀린 뒤" in R.api_message(429)
    assert "새로 승인" in R.api_message(429)  # another tool joins only a newly approved task
    assert "일시적" in R.api_message(503)


# S6 Studio: the same causes, Studio's own actions


@pytest.mark.parametrize("kind", ["quota", "killed", "login", "model", "network"])
def test_studio_gets_studio_actions_only(kind):
    error = R.RunnerFailure(ErrorCode.POLICY_VIOLATION, "task text", kind, "Codex CLI")
    for shared in (True, False):
        text = failure_message(error, shared)
        assert "Codex CLI" in text and "다시 생성" in text
        assert "이어서 실행" not in text and "승인" not in text and "단계 제한시간" not in text
        if kind in ("login", "model"):
            assert ("AI 도구 메뉴" if shared else "AI·환경 설정") in text


def test_studio_unknown_failures_keep_the_generic_message():
    assert failure_message(R.unknown("codex_cli", 1, log=False), True).startswith("AI 생성에 실패했습니다.")
    assert failure_message(R.timeout("codex_cli"), True).startswith("AI 생성에 실패했습니다.")


# S7 every template is Korean with a next step


ALLOWED = {"Claude", "Code", "Codex", "CLI", "Gemini", "API", "HTTP", "Anthropic", "OpenAI", "EXAONE",
           "DevRoster", "MB", "KB", "xAI", "PATH"}  # fmt: skip


def _texts():
    names = list(R.LABELS)
    for kind in R.TASK:
        for provider in names:
            yield R.failure(kind, provider, code=ErrorCode.POLICY_VIOLATION, returncode=3).args[0]
    for kind, template in R.STUDIO.items():
        yield template.format(name="Codex CLI", settings="AI 도구 메뉴")
    for status in (400, 401, 402, 403, 404, 413, 422, 429, 500, 503, 418):
        yield R.api_message(status)


def test_every_template_is_korean_with_an_action():
    for text in _texts():
        plain = re.sub(r"`[^`]*`", "", text)
        words = {w for w in re.findall(r"[A-Za-z]{3,}", plain)} - ALLOWED
        assert not words and not A.is_english(text), (text, words)
        assert re.search(r"세요[.(]", text), text  # a next step, as an instruction


def test_the_live_log_masks_a_line_before_cutting_it(tmp_path):
    from agent_dev.adapters.live_log import LiveLog

    secret = "s" * 20 + "-registered-secret-value"
    log = LiveLog(tmp_path / "a.log", "claude_cli", (secret,))
    log.write("stderr", "x" * 290 + secret)  # the cut at 300 characters falls inside the secret
    written = (tmp_path / "a.log").read_text(encoding="utf-8")
    assert "s" * 8 not in written and "****" in written


@pytest.mark.parametrize("secret, event", [
    ("true", {"type": "user", "message": {"content": [{"type": "tool_result", "content": "PRIVATE file", "is_error": True}]}}),
    ("3000", {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "PRIVATE reasoning"}],
                                              "usage": {"input_tokens": 3000}}}),
])  # fmt: skip
def test_short_masked_values_do_not_break_events_into_raw_text(tmp_path, secret, event):
    from agent_dev.adapters.live_log import LiveLog

    log = LiveLog(tmp_path / "a.log", "claude_cli", (secret,))
    log.write("stdout", json.dumps(event))
    assert "PRIVATE" not in (tmp_path / "a.log").read_text(encoding="utf-8")


def test_lines_of_a_failed_tool_call_and_its_json_are_not_the_cause():
    tool = ["Error executing tool write_file: rejected content:", "  Unauthorized access"]
    untyped = [*tool, "{", '  "error": {"message": "unauthorized"}', "}"]
    assert R.classify_cli("gemini_cli", returncode=1, stderr="\n".join(untyped)).kind == "unknown"
    assert R.classify_cli("gemini_cli", returncode=1, stderr="\n".join(tool)).kind == "unknown"
    fatal = [*tool, "{", '  "error": {"type": "FatalAuthenticationError", "message": "Unauthorized: key rejected"}', "}"]
    assert R.classify_cli("gemini_cli", returncode=1, stderr="\n".join(fatal)).kind == "login"
