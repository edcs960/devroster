"""T-38 (audit #4): an API call sends a request the server refused as temporary again, within
the call's deadline; a request that may have been billed is never sent again."""

import email.message
import http.client
import io
import json
import socket
import threading
import time
import urllib.error

import pytest

from agent_dev.adapters import api_runner
from agent_dev.adapters.api_runner import ApiRunnerAdapter
from agent_dev.domain import api_retry as R
from agent_dev.domain.errors import DomainError, ErrorCode

OK = json.dumps({"choices": [{"message": {"content": "답"}, "finish_reason": "stop"}], "model": "m",
                 "usage": {"prompt_tokens": 3, "completion_tokens": 2}}).encode()  # fmt: skip


# ---- the rules -------------------------------------------------------------------------------


def test_which_statuses_are_sent_again():
    for status in (408, 409, 425, 429, 500, 502, 503, 504, 529, 520, R.CONNECTION):
        assert R.retryable_status(status), status
    for status in (400, 401, 403, 404, 413, 422, 302, 501, 505, 511, True, "429", None):
        assert not R.retryable_status(status), status


def headers(**values):
    message = email.message.Message()
    for name, value in values.items():
        message[name.replace("_", "-")] = value
    return message


def test_the_wait_a_provider_asks_for():
    now = 1_800_000_000.0
    assert R.hint_seconds(503, headers(Retry_After="3"), None, now) == 3
    assert R.hint_seconds(503, headers(Retry_After="1.5"), None, now) == 1.5
    for bad in ("-1", "abc", "nan", "inf", "1" * 70):
        assert R.hint_seconds(503, headers(Retry_After=bad), None, now) is None, bad
    assert R.hint_seconds(503, headers(Retry_After="Thu, 01 Jan 1970 00:00:00 GMT"), None, now) == 0
    soon = headers(Retry_After="Wed, 15 Jan 2027 08:00:30 GMT", Date="Wed, 15 Jan 2027 08:00:00 GMT")
    assert R.hint_seconds(503, soon, None, now) == 30  # the server's own clock, not ours
    assert R.hint_seconds(429, headers(retry_after_ms="1500", Retry_After="9"), None, now) == 1.5
    anthropic = headers(**{"anthropic-ratelimit-tokens-remaining": "0", "anthropic-ratelimit-tokens-reset": "2027-01-15T08:00:12Z",
                           "anthropic-ratelimit-requests-remaining": "5", "anthropic-ratelimit-requests-reset": "2027-01-15T09:00:00Z",
                           "Date": "Wed, 15 Jan 2027 08:00:00 GMT"})  # fmt: skip
    assert R.hint_seconds(429, anthropic, None, now) == 12  # only the exhausted limit counts
    assert R.hint_seconds(503, anthropic, None, now) is None  # reset headers only explain a 429
    openai = headers(**{"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "6m0s"})
    assert R.hint_seconds(429, openai, None, now) == 360
    assert R.hint_seconds(429, headers(**{"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "20ms"}), None, now) == 0.02
    gemini = {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}]}}
    assert R.hint_seconds(429, headers(), gemini, now) == 37
    assert R.quota_spent(429, {"error": {"code": "insufficient_quota"}}) and not R.quota_spent(503, {"error": {"code": "insufficient_quota"}})


def test_backoff_and_the_plan():
    assert [R.backoff(n, 0) for n in (1, 2, 3)] == [1, 2, 4]
    assert [R.backoff(n, 1) for n in (1, 2, 3)] == [2, 4, 8]
    assert R.plan(503, 1, None, 0, 100, unit=0) == (1, "")
    assert R.plan(503, 1, 3.0, 0, 100, unit=0) == (3.0, "")  # the provider's wait when longer
    assert R.plan(503, 4, None, 0, 100) == (None, "tries")
    assert R.plan(400, 1, None, 0, 100) == (None, "status")
    assert R.plan(503, 1, 61, 0, 100) == (None, "hint")
    assert R.plan(503, 1, None, 0, 6, unit=1) == (None, "time")
    assert R.plan(503, 1, None, 0, 100, should_retry="false") == (None, "provider")
    assert R.plan(400, 1, None, 0, 100, should_retry="true") == (None, "status")
    assert R.plan(429, 1, None, 0, 100, quota=True) == (None, "quota")


# ---- the adapter -----------------------------------------------------------------------------


class Opener:
    """Answers each send with the next item: bytes (200), an int status, or an exception."""

    def __init__(self, answers, clock=None, spend=0.0):
        self.answers, self.timeouts, self.clock, self.spend = list(answers), [], clock, spend

    def open(self, request, timeout):
        self.timeouts.append(timeout)
        if self.clock is not None:
            self.clock.now += self.spend
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, tuple):
            status, extra = answer
            raise urllib.error.HTTPError(request.full_url, status, "x", headers(**extra), io.BytesIO(b"{}"))
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "x", headers(), io.BytesIO(b'{"error":"server-private-detail"}'))
        response = io.BufferedReader(io.BytesIO(answer))
        response.__enter__ = lambda: response  # type: ignore[method-assign]
        return _Response(answer)


class _Response(io.BytesIO):
    def read1(self, n=-1):
        return self.read(n)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def adapter(monkeypatch):
    clock, waits = Clock(), []
    runner = ApiRunnerAdapter("compatible_api", {"model": "m", "base_url": "http://127.0.0.1:9/v1",
                                                 "process_env": {"COMPATIBLE_API_KEY": "k"}})  # fmt: skip
    runner.clock = clock  # type: ignore[assignment]
    runner.pause = lambda seconds: (waits.append(seconds), setattr(clock, "now", clock.now + seconds))  # type: ignore[assignment]
    runner.jitter = lambda: 0.0  # type: ignore[assignment]
    records = []
    runner.usage_sink = records.append

    def use(answers, spend=0.0):
        opener = Opener(answers, clock, spend)
        monkeypatch.setattr(api_runner.urllib.request, "build_opener", lambda *a: opener)
        return opener

    return runner, use, waits, records


def run(runner, tries=R.MAX_TRIES, timeout=120):
    return runner.generate("질문", {}, "developer", timeout, attempt_id="A1", tries=tries)


def test_a_refused_request_is_sent_again_after_the_asked_wait(adapter):
    runner, use, waits, records = adapter
    opener = use([(429, {"Retry-After": "1"}), OK])
    assert run(runner).output == "답"
    assert len(opener.timeouts) == 2 and waits == [1.0]
    assert [r["failed"] for r in records] == [True, False] and records[0]["call_id"] != records[1]["call_id"]
    assert records[0]["usage"] == {} and records[1]["attempt_id"] == records[0]["attempt_id"] == "A1"


def test_four_sends_at_most_then_a_clear_failure(adapter):
    runner, use, waits, records = adapter
    opener = use([503] * 4)
    with pytest.raises(DomainError) as caught:
        run(runner)
    assert caught.value.code == ErrorCode.EXTERNAL_TRANSIENT and "4회" in str(caught.value)
    assert "private" not in str(caught.value) and len(opener.timeouts) == 4 and waits == [1, 2, 4]
    assert len(records) == 4 and all(r["failed"] for r in records)


def test_a_long_wait_after_a_server_error_stops_as_a_server_error(adapter):
    runner, use, waits, _ = adapter
    for answers in ([(503, {"Retry-After": "120"})], [503, (503, {"Retry-After": "120"})],
                    [(503, {"Retry-After": "12345678901"})]):  # fmt: skip
        waits.clear()
        opener = use(answers)
        with pytest.raises(DomainError) as caught:
            run(runner)
        assert caught.value.code == ErrorCode.EXTERNAL_TRANSIENT and len(opener.timeouts) == len(answers)
    assert R.hint_seconds(503, headers(Retry_After="12345678901"), None, 0) > R.MAX_HINT


def test_a_long_asked_wait_is_not_waited_for(adapter):
    runner, use, waits, _ = adapter
    opener = use([(429, {"Retry-After": "120"})])
    with pytest.raises(DomainError) as caught:
        run(runner)
    assert caught.value.code == ErrorCode.CAPACITY_EXHAUSTED and len(opener.timeouts) == 1 and waits == []


def test_every_send_gets_only_the_time_left(adapter):
    runner, use, _waits, _ = adapter
    opener = use([503, 503, 503, OK], spend=4.0)
    with pytest.raises(DomainError):
        run(runner, timeout=20)  # 4s per send + waits 1, 2: the third retry would not fit
    assert opener.timeouts[0] == 20 and opener.timeouts[1] <= 20 - 4 - 1 and len(opener.timeouts) == 3
    assert opener.timeouts == sorted(opener.timeouts, reverse=True)


@pytest.mark.parametrize("answer", [400, 401, 403, 404, 302, b"not json", RuntimeError("blocked by the crash harness")])
def test_answers_that_are_not_temporary_are_sent_once(adapter, answer):
    runner, use, waits, _ = adapter
    opener = use([answer, OK])
    with pytest.raises((DomainError, RuntimeError)):
        run(runner)
    assert len(opener.timeouts) == 1 and waits == []


def test_a_request_that_may_be_billed_is_never_sent_again(adapter):
    runner, use, waits, records = adapter
    for after_sending in (http.client.RemoteDisconnected("closed"), ConnectionResetError(), TimeoutError(),
                          http.client.IncompleteRead(b"")):  # fmt: skip
        records.clear()
        opener = use([after_sending, OK])
        with pytest.raises(DomainError):
            run(runner)
        assert len(opener.timeouts) == 1 and len(records) == 1  # sent and recorded, once
    assert waits == []


def test_a_refused_connection_is_retried_and_not_counted_as_a_call(adapter):
    runner, use, _waits, records = adapter
    refused = urllib.error.URLError(ConnectionRefusedError())
    opener = use([refused, urllib.error.URLError(BrokenPipeError()), OK])
    assert run(runner).output == "답" and len(opener.timeouts) == 3 and len(records) == 1
    import ssl

    for never in (urllib.error.URLError(ssl.SSLCertVerificationError()), urllib.error.URLError(socket.gaierror()),
                  urllib.error.URLError("no host given")):  # fmt: skip
        records.clear()
        opener = use([never, OK])
        with pytest.raises(DomainError):
            run(runner)
        assert len(opener.timeouts) == 1 and records == []


def test_the_budget_pause_is_asked_before_sending_again_and_quota_ends_at_once(adapter):
    runner, use, _, records = adapter
    asked = []

    def gate(request):
        asked.append(request.purpose)
        raise DomainError(ErrorCode.POLICY_VIOLATION, "BUDGET_PAUSE")

    runner.call_gate = gate
    opener = use([503, OK])
    with pytest.raises(DomainError) as caught:
        run(runner)
    assert str(caught.value) == "BUDGET_PAUSE" and asked == ["phase"] and len(opener.timeouts) == 1 and len(records) == 1
    assert adapter[2] == [1]  # asked after the wait, right before the second send
    opener = use([503, OK])
    assert runner.generate("q", {}, "x", 120, purpose="cross_check", tries=4).output == "답"  # not a fresh call
    runner.call_gate = None
    opener = use([http_error_with(429, {"error": {"code": "insufficient_quota"}}), OK])
    with pytest.raises(DomainError):
        run(runner)
    assert len(opener.timeouts) == 1


def http_error_with(status, body):
    return urllib.error.HTTPError("http://x", status, "x", headers(), io.BytesIO(json.dumps(body).encode()))


def test_direct_callers_that_cannot_stop_a_wait_send_once(adapter):
    runner, use, waits, _ = adapter
    opener = use([503, OK])
    with pytest.raises(DomainError):
        runner.generate("질문", {}, "studio-review", 120)  # Studio, drafts, drift checks: tries=1
    assert len(opener.timeouts) == 1 and waits == []


# ---- real sockets: urllib tells "never reached the server" from "sent, then dropped" ----------


def serve(handler):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = server.getsockname()[1]

    def loop():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            handler(connection)

    threading.Thread(target=loop, daemon=True).start()
    return server, port


def real(port):
    runner = ApiRunnerAdapter("compatible_api", {"model": "m", "base_url": f"http://127.0.0.1:{port}/v1",
                                                 "process_env": {"COMPATIBLE_API_KEY": "k"}})  # fmt: skip
    runner.pause = lambda seconds: None  # type: ignore[assignment]
    records = []
    runner.usage_sink = records.append
    return runner, records


def test_a_closed_port_is_retried_and_a_dropped_answer_is_not():
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    runner, records = real(port)
    with pytest.raises(DomainError) as caught:
        run(runner, timeout=60)
    assert "4회" in str(caught.value) and records == []
    seen = []

    def read_then_close(connection):
        seen.append(connection.recv(65536))
        connection.close()

    server, port = serve(read_then_close)
    try:
        runner, records = real(port)
        with pytest.raises(DomainError):
            run(runner, timeout=60)
        assert len(seen) == 1 and len(records) == 1  # it reached the server: one send, one record
    finally:
        server.close()


def test_the_workflow_path_retries_and_a_late_body_is_not_waited_for(adapter):
    from agent_dev.domain.contracts import PhaseRequest, TaskRecord
    from agent_dev.domain.status import TaskStatus

    runner, use, waits, records = adapter
    request = PhaseRequest(TaskRecord("T", "P", TaskStatus.RUNNING, 1, {}, "s", "plan"), "developer", "A1", "d", 0,
                           frozenset({"text.generate"}), "질문", timeout_seconds=120)  # fmt: skip
    use([503, OK])
    assert runner.execute(request).output == "답" and waits == [1]
    records.clear()
    opener = use([OK, OK], spend=30)  # the answer starts after the call's deadline
    with pytest.raises(DomainError) as caught:
        run(runner, timeout=20)
    assert caught.value.code == ErrorCode.EXTERNAL_TRANSIENT and len(opener.timeouts) == 1 and len(records) == 1


def trickle(status, extra=b""):
    """Reads the request, answers ``status`` with a long body sent one byte every 0.3 seconds."""

    def handle(connection):
        connection.settimeout(5)
        try:
            connection.recv(65536)
            connection.sendall(f"HTTP/1.1 {status} x\r\nContent-Length: 60000\r\n".encode() + extra + b"\r\n")
            for _ in range(40):
                connection.sendall(b" ")
                time.sleep(0.3)
        except OSError:
            pass
        finally:
            connection.close()

    return handle


def test_a_trickled_error_body_never_holds_the_call():
    for status in (429, 503, 401):
        server, port = serve(trickle(status))
        try:
            runner, _ = real(port)
            started = time.monotonic()
            with pytest.raises(DomainError):
                runner.generate("질문", {}, "developer", 3, tries=1)
            took = time.monotonic() - started
            assert took < (6 if status == 429 else 1), (status, took)  # only a 429 body is read, within the deadline
        finally:
            server.close()


# ---- T-38b: what the API call is doing shows in the attempt's live log ------------------------


def test_the_live_log_tells_sends_waits_retries_and_the_answer(adapter, tmp_path, monkeypatch):
    from agent_dev.adapters import live_log
    from agent_dev.domain.contracts import PhaseRequest, TaskRecord
    from agent_dev.domain.status import TaskStatus

    runner, _use, _, _ = adapter
    runner.log_secrets = ("k-private-key",)
    worktree = tmp_path / "task" / "repo"
    worktree.mkdir(parents=True)
    context = json.dumps({"repositories": {"source": {"worktree": str(worktree)}}, "task": "질문"})
    request = PhaseRequest(TaskRecord("T", "P", TaskStatus.RUNNING, 1, {}, "s", "plan"), "developer", "A9", "d", 0,
                           frozenset({"text.generate"}), context, timeout_seconds=120)  # fmt: skip
    gate = threading.Event()

    class Slow(Opener):
        def open(self, request, timeout):
            if len(self.timeouts) == 1:
                gate.wait(5)  # the second send waits: heartbeat lines appear meanwhile
            return super().open(request, timeout)

    runner.heartbeat_seconds = 0.02
    runner.clock = time.monotonic  # type: ignore[assignment]
    opener = Slow([(503, {}), OK])
    monkeypatch.setattr(api_runner.urllib.request, "build_opener", lambda *a: opener)
    log_file = live_log.log_path({"source": {"worktree": str(worktree)}}, "A9")
    threading.Timer(0.3, gate.set).start()
    assert runner.execute(request).output == "답"
    text = log_file.read_text(encoding="utf-8")
    assert "AI API 요청 보냄" in text and "1/4회" in text and "2/4회" in text
    assert "AI API 일시 오류(HTTP 503)" in text and "다시 시도 (2/4)" in text
    assert "AI API 응답 기다리는 중" in text and "AI API 응답 받음" in text
    assert "127.0.0.1" not in text and "k-private-key" not in text and "Bearer" not in text
    assert not [t for t in threading.enumerate() if t.name == "devroster-api-heartbeat"]


def test_no_log_without_a_task_folder_and_a_note_never_raises(adapter, tmp_path):
    from agent_dev.adapters.live_log import LiveLog

    runner, use, _, _ = adapter
    use([OK])
    assert runner.generate("질문", {}, "studio-review", 60).output == "답"  # Studio: no log anywhere
    log = LiveLog(tmp_path / "logs" / "a.log", "compatible_api", ("secret-value",))
    log.note("값 secret-value 숨김")
    assert "secret-value" not in (tmp_path / "logs" / "a.log").read_text(encoding="utf-8")
    log.path = tmp_path / "missing" / "dir" / "x.log"
    log.note("쓰지 못해도 예외 없음")
