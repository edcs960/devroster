"""Bounded provider HTTP contracts (text, plus approved design images for three providers);
no model-generated tools are executed."""

import base64
import http.client
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

from agent_dev.adapters import honeytokens, live_log, skill_references
from agent_dev.adapters.ai_calls import call_record, check_gate, deliver
from agent_dev.adapters.ai_providers import API_PROVIDERS, endpoint, normalize
from agent_dev.domain import api_retry, design_criteria, runner_failure
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.honeytoken import OUTBOUND, HoneytokenTripped, chosen, seen
from agent_dev.domain.model_routing import select_model
from agent_dev.domain.prompt_cache import cacheable, stable_length

LIMIT = 2_000_000
ERROR_BODY = 65_536  # read of a refused response's body: only for the provider's retry hints
# A refused send: the request did not fully reach the server, so sending it again cannot bill twice.
UNSENT = (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)


def _detail(usage, key):
    """``cached_tokens`` of an OpenAI-style usage detail object; None when not reported."""
    detail = usage.get(key)
    return detail.get("cached_tokens") if isinstance(detail, dict) else None


def _error_body(exc, clock, deadline):
    """A 429 body, bounded in size and by the call's deadline (a server trickling it cannot hold
    the call), for retry hints only (never shown or logged)."""
    try:
        read = getattr(exc, "read1", None) or exc.read
        parts, size = [], 0
        while size < ERROR_BODY:
            if clock() > deadline:
                return None
            part = read(ERROR_BODY - size)
            if not part:
                break
            parts.append(part)
            size += len(part)
        return json.loads(b"".join(parts) or b"null")
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        return None


_STOPS = {"status": "다시 보낼 수 있는 오류가 아님", "provider": "제공자가 다시 보내지 말라고 함",
          "quota": "크레딧이 남아 있지 않음", "hint": "제공자 대기 시간이 상한(60초)보다 김",
          "time": "남은 시간 부족"}  # fmt: skip


def _note(log, text):
    if log is not None:
        log.note(text)


class _Heartbeat:
    """While one send waits for its answer, a line every ``seconds`` in the live log."""

    def __init__(self, log, seconds, clock, started, deadline):
        self.log, self.seconds, self.clock, self.started, self.deadline = log, seconds, clock, started, deadline
        self.stop = threading.Event()
        self.thread = None

    def __enter__(self):
        if self.log is not None:
            self.thread = threading.Thread(target=self._beat, name="devroster-api-heartbeat", daemon=True)
            self.thread.start()
        return self

    def _beat(self):
        while not self.stop.wait(self.seconds):
            now = self.clock()
            _note(self.log, f"AI API 응답 기다리는 중 ({now - self.started:.0f}초 경과, 남은 시간 {max(0.0, self.deadline - now):.0f}초)")

    def __exit__(self, *exc):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=1)
        return False


def _given_up(status, tries):
    if status == 429:
        return f"AI API 사용 한도에 걸렸습니다(HTTP 429, {tries}회 시도). 사용 한도를 확인하거나 잠시 뒤 다시 시도해주세요."
    if status == api_retry.CONNECTION:
        return f"AI API 연결에 실패했습니다({tries}회 시도). 네트워크와 주소를 확인해주세요."
    return f"AI API가 일시 오류를 계속 돌려주었습니다(HTTP {status}, {tries}회 시도). 잠시 뒤 다시 시도해주세요."


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ApiRunnerAdapter:
    # The API retries inside one call (T-38): the runner registry does not call it again.
    retries_itself = True
    call_gate: Callable[[object], object] | None = None  # set by the run: the budget pause check
    heartbeat_seconds = 15  # a waiting line in the live log this often (T-38b)
    clock = staticmethod(time.monotonic)
    pause = staticmethod(time.sleep)
    jitter = staticmethod(random.random)

    def __init__(self, provider, config):
        if provider not in API_PROVIDERS:
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "지원하지 않는 AI API 제공자입니다. 프로젝트 설정에서 제공자를 다시 고른 뒤 새로 승인하세요.")
        self.provider = provider
        self.environment = dict(config.get("process_env", os.environ))
        # The run's boundary list (T-27 2/2): masks the prompt right before it is sent; the task
        # definition is only used here to choose the model and stays as approved.
        self._masks = config.get("mask_secrets", ())
        self.skill_gate = config.get("skill_gate")  # the skill lock, before every call (T-113)
        # Where approved design images are read from (T-28 4/4); set only when the run delivers
        # approved designs. Kept out of the provider settings, which accept known keys only.
        self._design_cache = config.get("design_cache_root") or None
        # The run's checked mask list for the live log (D-20); never sent anywhere.
        self.log_secrets = tuple(config.get("log_secrets", ())) or None
        public = {
            k: v for k, v in config.items()
            if k not in {"process_env", "mask_secrets", "design_cache_root", "log_secrets", "skill_gate"}
        }  # fmt: skip
        self.config = normalize(provider, dict(public, enabled=True))

    @property
    def mask_secrets(self):
        """The boundary list, read again for every call when the run passed a reader: a value
        registered while the run goes on is masked in the next request (T-27 2/2)."""
        masks: Any = self._masks() if callable(self._masks) else self._masks
        return tuple(str(mask) for mask in masks or ())

    def generate(self, prompt, task, phase, timeout=900, *, purpose="phase", attempt_id="", images=None, tries=1,
                 log=None, snapshot=None):
        """The call with every decoy value masked in what is sent (the prompt and the image note)
        and the answer checked before it is returned (T-143 ⑥(b)); see ``_generate``. ``snapshot``:
        the decoys read once for this call (``honeytokens.snapshot``), read here when not given."""
        scanner = honeytokens.scanner() if snapshot is None else snapshot[1]  # this call cannot read files
        prompt, images = _decoys_masked(scanner, prompt, images, log)
        return self._generate(prompt, task, phase, timeout, purpose=purpose, attempt_id=attempt_id,
                              images=images, tries=tries, log=log, scanner=scanner)  # fmt: skip

    def _generate(self, prompt, task, phase, timeout=900, *, purpose="phase", attempt_id="", images=None, tries=1,
                  log=None, scanner=None):
        """``images``: ``{"note": text, "items": [(media type, bytes)]}`` when approved designs
        go with this call (T-28 4/4); None keeps the request exactly as before. ``tries``: sends
        allowed for a request the server refused as temporary (T-38); 1 for callers that cannot
        stop a wait when the user cancels (Studio, drafts, drift checks), so they never pay for a
        request sent after a cancel."""
        if getattr(self, "skill_gate", None):
            self.skill_gate()  # the skill lock, before every call (T-113)
        selection = dict(select_model(self.config, task, phase), provider=self.provider)
        model, effort = selection["model"], selection["effort"]
        key_name = self.config["credential_ref"]
        key = self.environment.get(key_name, "") if key_name else ""
        if key_name and not key:
            raise DomainError(ErrorCode.AUTH_REQUIRED, "설정한 API 인증 환경변수 값이 필요합니다.")
        if any(ord(c) < 32 or ord(c) == 127 for c in key):
            raise DomainError(ErrorCode.INVALID_INPUT, "API 인증 값 형식을 확인해주세요.")
        base = endpoint(self.config["base_url"])
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        tokens = self.config["max_output_tokens"]
        if self.provider == "openai_api":
            url, body = (
                base + "/responses",
                {"model": model, "input": prompt, "max_output_tokens": tokens, "store": False},
            )
            if images is not None:
                body["input"] = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": prompt},
                            {"type": "input_text", "text": images["note"]},
                            *(
                                {"type": "input_image", "image_url": f"data:{media};base64,{_b64(data)}"}
                                for media, data in images["items"]
                            ),
                        ],
                    }
                ]
            if effort:
                body["reasoning"] = {"effort": effort}
        elif self.provider == "anthropic_api":
            url = base + "/messages"
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
            # Anthropic reuses a prompt prefix only up to a marked block; the other providers
            # find the shared prefix themselves. A part below the model's minimum cacheable
            # size is processed as usual, so the marker is safe on short prompts.
            split = stable_length(prompt)
            content = (
                [
                    {"type": "text", "text": prompt[:split], "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": prompt[split:]},
                ]
                if split
                else prompt
            )
            if images is not None:
                # Images go after the cached prefix, so the cache marker stays where it was.
                content = [
                    *(content if split else [{"type": "text", "text": prompt}]),
                    {"type": "text", "text": images["note"]},
                    *(
                        {"type": "image", "source": {"type": "base64", "media_type": media, "data": _b64(data)}}
                        for media, data in images["items"]
                    ),
                ]
            body = {
                "model": model,
                "max_tokens": tokens,
                "messages": [{"role": "user", "content": content}],
            }
            if effort:
                body["output_config"] = {"effort": effort}
        elif self.provider == "gemini_api":
            url = (
                base
                + "/models/"
                + quote(model.removeprefix("models/"), safe="")
                + ":generateContent"
            )
            headers["x-goog-api-key"] = key
            body = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": tokens},
            }
            if images is not None:
                body["contents"][0]["parts"] += [
                    {"text": images["note"]},
                    *({"inlineData": {"mimeType": media, "data": _b64(data)}} for media, data in images["items"]),
                ]
            if effort:
                body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": effort.upper()}
        else:
            url = base + "/chat/completions"
            body = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": tokens,
                "stream": False,
            }
            if effort:
                body["reasoning_effort"] = effort
        # xAI (Grok) and LG K-EXAONE serve the OpenAI chat-completions contract.
        if self.provider in {"openai_api", "xai_api", "exaone_api", "compatible_api"} and key:
            headers["Authorization"] = "Bearer " + key
        raw = json.dumps(body, ensure_ascii=False).encode()
        if len(raw) > LIMIT and images is not None and images["items"]:
            # Too large with the images: leave them out from the end, saying so in the note.
            return self._generate(
                prompt, task, phase, timeout, purpose=purpose, attempt_id=attempt_id, images=images["fewer"](),
                tries=tries, log=log, scanner=scanner,
            )
        if len(raw) > LIMIT:
            raise DomainError(ErrorCode.INVALID_INPUT, "AI 요청 크기를 줄여주세요.")
        request = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        deadline = self.clock() + max(1, min(timeout, 900))  # the whole call, retries included
        for number in range(1, max(1, min(tries, api_retry.MAX_TRIES)) + 1):
            if number > 1:  # a paused budget stops a fresh send, like a call made again (D-16)
                check_gate(self.call_gate, SimpleNamespace(purpose=purpose))
                if getattr(self, "skill_gate", None):
                    self.skill_gate()  # every send, reviews and repairs included (T-113)
            # Per-call state, never on the adapter: one adapter may serve calls at the same time
            # (a cross-check beside the main call).
            started = self.clock()
            state = {"payload": None, "failed": True, "retry": None, "sent": True, "scanner": scanner}
            _note(log, f"AI API 요청 보냄 ({self.provider}, 모델 {selection.get('model', '')}, {number}/{tries}회)")
            try:
                with _Heartbeat(log, self.heartbeat_seconds, self.clock, started, deadline):
                    result = self._send(request, selection, max(1.0, deadline - started), state, deadline)
                _note(log, "AI API 응답 받음")
                return result
            except DomainError as exc:
                retry = state["retry"]
                if retry is None:
                    _note(log, "AI API 요청 실패: 다시 보내지 않음")
                    raise
                delay, why = api_retry.plan(
                    retry["status"], number, retry["hint"], self.clock(), deadline, unit=self.jitter(),
                    should_retry=retry["should_retry"], quota=retry["quota"],
                )  # fmt: skip
                if delay is None or number >= tries:
                    _note(log, "다시 보내지 않음: " + (_STOPS.get(why) or f"{number}회 모두 실패"))
                    if number == 1:
                        raise
                    raise DomainError(exc.code, _given_up(retry["status"], number)) from None
            finally:
                if state["sent"]:  # one record per request that reached the server (D-16)
                    self._record(state["payload"], selection, state["failed"], self.clock() - started,
                                 phase, purpose, attempt_id)  # fmt: skip
            told = "제공자가 알려준 대기 시간" if retry["hint"] else "대기"
            status = "연결 실패" if retry["status"] == api_retry.CONNECTION else f"HTTP {retry['status']}"
            _note(log, f"AI API 일시 오류({status}) — {told} {delay:.1f}초 뒤 다시 시도 ({number + 1}/{tries})")
            self.pause(delay)
        raise AssertionError("unreachable: the last try returns or raises")  # pragma: no cover

    def _send(self, request, selection, timeout, state, deadline=None):
        try:
            # No ambient proxy or redirects may receive project credentials.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(request, timeout=max(1, min(timeout, 900))) as response:
                result = self._read(response, deadline)
            if len(result) > LIMIT:
                raise DomainError(ErrorCode.INVALID_INPUT, "AI 응답 크기가 제한을 초과했습니다.")
            payload = json.loads(result)
            state["payload"] = payload
        except urllib.error.HTTPError as exc:
            # Only a 429 body carries hints (Gemini RetryInfo, OpenAI insufficient_quota); any
            # other refused answer is closed unread, as before.
            hint_body = _error_body(exc, self.clock, deadline if deadline is not None else self.clock() + timeout) if exc.code == 429 else None
            if api_retry.retryable_status(exc.code):
                state["retry"] = {
                    "status": exc.code, "should_retry": api_retry.header(exc.headers, "x-should-retry"),
                    "hint": api_retry.hint_seconds(exc.code, exc.headers, hint_body, time.time()),
                    "quota": api_retry.quota_spent(exc.code, hint_body),
                }  # fmt: skip
            code = {
                401: ErrorCode.AUTH_REQUIRED,
                403: ErrorCode.AUTH_REQUIRED,
                429: ErrorCode.CAPACITY_EXHAUSTED,
            }.get(exc.code)
            code = code or (
                ErrorCode.EXTERNAL_TRANSIENT
                if exc.code >= 500 or api_retry.retryable_status(exc.code)
                else ErrorCode.CAPABILITY_UNAVAILABLE
            )
            quota = bool((state["retry"] or {}).get("quota"))
            exc.close()
            raise DomainError(code, runner_failure.api_message(exc.code, quota_spent=quota)) from None
        except urllib.error.URLError as exc:
            # urllib wraps only errors of connecting and sending: the server never got the whole
            # request, so it is not a call (D-16) and may be sent again when it was refused.
            state["sent"] = False
            if isinstance(exc.reason, UNSENT):
                state["retry"] = {"status": api_retry.CONNECTION, "should_retry": None, "hint": None, "quota": False}
            raise DomainError(
                ErrorCode.EXTERNAL_TRANSIENT,
                "AI API 서버에 연결하지 못했습니다. 네트워크와 API 주소를 확인한 뒤 이어서 실행하세요.",
            ) from None
        except (TimeoutError, OSError, http.client.HTTPException):
            # After sending (no answer, a dropped connection): it may be billed, never sent again.
            raise DomainError(
                ErrorCode.EXTERNAL_TRANSIENT,
                "AI API 응답을 받지 못했습니다(연결이 끊기거나 제한시간을 넘김). 네트워크를 확인한 뒤 이어서 실행하세요.",
            ) from None
        except (ValueError, UnicodeError):
            raise DomainError(
                ErrorCode.INVALID_INPUT, "AI API가 올바른 JSON을 반환하지 않았습니다."
            ) from None
        _answer_checked(state.get("scanner"), payload, self.provider)  # before a cut or refused answer is judged
        text, usage = self.decode(payload)
        state["failed"] = False
        return PhaseResult(text, self.provider, usage, selection, usage_detail=self.detail(payload, selection))

    # Set by the owner (workflow runtime, Studio): receives one record per request sent.
    usage_sink: Callable[[dict], object] | None = None

    def _read(self, response, deadline):
        """The body, one system call at a time, checking the call's deadline between them (a
        server trickling bytes cannot stretch one read past it)."""
        read = getattr(response, "read1", None) or response.read
        parts, size = [], 0
        while size <= LIMIT:
            if deadline is not None and self.clock() > deadline:
                raise TimeoutError
            part = read(65_536)
            if not part:
                break
            parts.append(part)
            size += len(part)
        return b"".join(parts)

    def _record(self, payload, selection, failed, seconds, phase, purpose, attempt_id):
        try:
            usage = self.reported_usage(payload)
            detail = self.detail(payload, selection) if isinstance(payload, dict) else {}
        except (AttributeError, KeyError, TypeError, ValueError):
            usage, detail = {}, {}
        model = payload.get("modelVersion" if self.provider == "gemini_api" else "model") if isinstance(payload, dict) else None
        deliver(self.usage_sink, call_record(
            self.provider, model if isinstance(model, str) and model else selection.get("model", ""), usage, detail,
            failed=failed, purpose=purpose, attempt_id=attempt_id, phase_id=str(phase or ""), seconds=seconds,
        ))  # fmt: skip

    def reported_usage(self, data):
        """The legacy counters a response reported, also when its answer was rejected.

        Same rules as ``decode`` without the checks on the answer; a counter that is absent or
        not a sane number is left out, never set to 0.
        """
        from agent_dev.domain.usage_record import count

        if not isinstance(data, dict):
            return {}

        def field(container, *path):
            for key in path:
                container = container.get(key) if isinstance(container, dict) else None
            return count(container)

        result = {}
        if self.provider == "gemini_api":
            usage = data.get("usageMetadata")
            prompt, candidates, thoughts = field(usage, "promptTokenCount"), field(usage, "candidatesTokenCount"), field(usage, "thoughtsTokenCount")
            if prompt is not None:
                result["input_tokens"] = prompt
            if candidates is not None:
                result["output_tokens"] = candidates + (thoughts or 0)
            cached = field(usage, "cachedContentTokenCount")
        else:
            usage = data.get("usage")
            if self.provider == "openai_api":
                prompt, output, cached = field(usage, "input_tokens"), field(usage, "output_tokens"), field(usage, "input_tokens_details", "cached_tokens")
            elif self.provider == "anthropic_api":
                prompt, output, cached = field(usage, "input_tokens"), field(usage, "output_tokens"), field(usage, "cache_read_input_tokens")
                written = field(usage, "cache_creation_input_tokens")
                if prompt is not None and written is not None:
                    prompt += written  # As decode: cache writes join the input.
            else:
                prompt, output, cached = field(usage, "prompt_tokens"), field(usage, "completion_tokens"), field(usage, "prompt_tokens_details", "cached_tokens")
            if prompt is not None:
                result["input_tokens"] = prompt
            if output is not None:
                result["output_tokens"] = output
        if cached is not None and (self.provider == "anthropic_api" or cached <= result.get("input_tokens", -1)):
            result["cached_input_tokens"] = cached
        return result

    def detail(self, data, selection):
        """The response's usage as a detailed record (domain/usage_record.py); {} when absent.

        Read only after ``decode`` accepted the response. The model is the one the response
        names (observed), else the selected one.
        """
        from agent_dev.domain import usage_record as record

        def number(container, *path):
            for key in path:
                container = container.get(key) if isinstance(container, dict) else None
            return container

        if not isinstance(data, dict):
            return {}
        model = data.get("modelVersion") if self.provider == "gemini_api" else data.get("model")
        observed = isinstance(model, str) and bool(model)
        model = model if observed else selection.get("model", "")
        if self.provider == "openai_api":
            usage = data.get("usage") or {}
            values = (usage.get("input_tokens"), usage.get("output_tokens"),
                      number(usage, "input_tokens_details", "cached_tokens"),
                      number(usage, "input_tokens_details", "cache_write_tokens"), None)  # fmt: skip
        elif self.provider == "anthropic_api":
            usage = data.get("usage") or {}
            creation = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else None
            ttl = {"5m": creation.get("ephemeral_5m_input_tokens"), "1h": creation.get("ephemeral_1h_input_tokens")} if creation else None
            values = (usage.get("input_tokens"), usage.get("output_tokens"),
                      usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"), ttl)  # fmt: skip
        elif self.provider == "gemini_api":
            usage = data.get("usageMetadata") or {}
            candidates, thoughts = record.count(usage.get("candidatesTokenCount")), record.count(usage.get("thoughtsTokenCount", 0))
            output = candidates + thoughts if candidates is not None and thoughts is not None else None
            values = (usage.get("promptTokenCount"), output, usage.get("cachedContentTokenCount"), None, None)
        else:
            usage = data.get("usage") or {}
            values = (usage.get("prompt_tokens"), usage.get("completion_tokens"),
                      number(usage, "prompt_tokens_details", "cached_tokens"),
                      number(usage, "prompt_tokens_details", "cache_write_tokens"), None)  # fmt: skip
        if not isinstance(usage, dict) or not usage:
            return {}
        reported, output, read, written, ttl = values
        part = record.part(self.provider, model, observed=observed, input_reported=reported,
                           output=output, cache_read=read, cache_write=written, ttl=ttl)  # fmt: skip
        return record.detail(record.call(self.provider, "response", [part]))

    def decode(self, data):
        try:
            if self.provider == "openai_api":
                if data.get("status") != "completed" or data.get("error"):
                    raise ValueError("Incomplete response")
                parts = [
                    part["text"]
                    for item in data["output"]
                    if item.get("type") == "message"
                    for part in item["content"]
                    if part.get("type") == "output_text"
                ]
                usage = data.get("usage", {})
                counters = (usage.get("input_tokens", 0), usage.get("output_tokens", 0))
                cached = _detail(usage, "input_tokens_details")
            elif self.provider == "anthropic_api":
                if data.get("stop_reason") not in {"end_turn", "stop_sequence"}:
                    raise ValueError("Incomplete response")
                parts = [part["text"] for part in data["content"] if part["type"] == "text"]
                usage = data.get("usage", {})
                # Same mapping as the Claude CLI (runners/usage.py): cache writes are input the
                # model processed, cache reads are counted beside input and priced at the cached rate.
                counters = (
                    usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0),
                    usage.get("output_tokens", 0),
                )
                cached = usage.get("cache_read_input_tokens")
            elif self.provider == "gemini_api":
                candidate = data["candidates"][0]
                if candidate.get("finishReason") != "STOP":
                    raise ValueError("Incomplete response")
                parts = [
                    part["text"]
                    for part in candidate["content"]["parts"]
                    if "text" in part and not part.get("thought")
                ]
                usage = data.get("usageMetadata", {})
                counters = (
                    usage.get("promptTokenCount", 0),
                    usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
                )
                cached = usage.get("cachedContentTokenCount")
            else:
                choice = data["choices"][0]
                if choice.get("finish_reason") != "stop" or choice["message"].get("tool_calls"):
                    raise ValueError("Incomplete response")
                parts = [choice["message"]["content"]]
                usage = data.get("usage", {})
                counters = (usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
                cached = _detail(usage, "prompt_tokens_details")
            text = "\n".join(parts).strip()
            if not text or len(text) > LIMIT or any(type(n) is not int or n < 0 for n in counters):
                raise ValueError("Invalid content")
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                "AI 응답이 비어 있거나 잘림·차단·미지원 형식입니다. 모델과 출력 토큰 상한을 확인해주세요.",
            ) from None
        result = {
            "input_tokens": counters[0],
            "output_tokens": counters[1],
            "total_tokens": sum(counters),
        }
        # Input the provider read from its prompt cache. Kept only when reported: an absent
        # count stays unknown. Anthropic counts it beside input_tokens, the others inside
        # (domain/usage_policy.py prices each accordingly).
        if type(cached) is int and cached >= 0:
            if self.provider == "anthropic_api":
                result.update(cached_input_tokens=cached, total_tokens=sum(counters) + cached)
            elif cached <= counters[0]:
                result["cached_input_tokens"] = cached
        return text, result

    def execute(self, request):
        if not request.capabilities <= {"text.generate"}:
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "API 모델은 text.generate 단계만 실행합니다. 파일 읽기·수정에는 개발 CLI가 필요합니다.",
            )
        from agent_dev.domain.content import OutboundCollision, outbound_text

        try:
            # Split first so Anthropic can cache the repeated part (T-32); masking stays the last
            # step before sending, on the final text, so the cached part is masked too.
            # Project skills' reference files go inline: this runner cannot open files (T-75).
            context = skill_references.inline_for_api(request.context, skill_references.cache())
            # The list is read once, after the references are read in: what is withheld and what
            # is masked agree, and a value registered meanwhile is masked too (T-173). The decoys
            # too, with the scanner of this call from the same read (T-193).
            masks, snap = self.mask_secrets, honeytokens.snapshot()
            prompt = outbound_text(cacheable(design_criteria.withheld_in(context, (*masks, *snap[0]), masks)), masks)
        except OutboundCollision:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "비밀값을 가리면 보낼 내용의 항목 이름이 겹쳐 AI에 보내지 않았습니다."
            ) from None
        return self.generate(
            prompt, request.task.definition, request.phase_id, request.timeout_seconds,
            purpose=getattr(request, "purpose", "phase"), attempt_id=getattr(request, "attempt_id", ""),
            images=self.design_images(request.context), tries=api_retry.MAX_TRIES, log=self._live_log(request),
            snapshot=snap,
        )

    def _live_log(self, request):
        """The attempt's live log when the request belongs to a task's work folders (T-38b); a
        cross-check or a Studio call has none. One per call: an adapter may serve two at once."""
        try:
            bindings = json.loads(request.context).get("repositories")
        except (TypeError, ValueError, AttributeError):
            return None
        attempt = getattr(request, "attempt_id", "")
        return live_log.for_attempt(self.provider, bindings, attempt, self.log_secrets) if bindings and attempt else None

    def design_images(self, context):
        """Approved design images for this call (T-28 4/4), or None when it carries no approved
        design or the provider takes text only. Bytes come from the verified asset cache by
        name, never from the per-node copies; a changed or missing asset stops the call."""
        from agent_dev.domain.design_reference import (
            ATTACH_BYTES,
            ATTACH_MAX,
            ATTACH_PROVIDERS,
            IMAGE_NAME,
            attachment_note,
        )

        if self.provider not in ATTACH_PROVIDERS or "approved_screen_designs_untrusted" not in context:
            return None
        try:
            payload = json.loads(context)
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        groups = [payload, *(n for n in payload.get("nodes", []) if isinstance(n, dict))]
        wanted = []
        for group in groups:
            for item in group.get("approved_screen_designs_untrusted") or []:
                if not isinstance(item, dict):
                    continue
                for name in item.get("images") or []:
                    pair = (str(item.get("id", "")), name)
                    if isinstance(name, str) and IMAGE_NAME.fullmatch(name) and pair not in wanted:
                        wanted.append(pair)
        if not wanted:
            return None
        if self._design_cache is None:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "확정 디자인 이미지를 읽을 위치가 없습니다.")
        from agent_dev.adapters import design_assets
        from agent_dev.adapters.design_delivery import RECOVERY

        chosen, skipped, total = [], [], 0
        for key, name in wanted:
            try:
                data, media = design_assets.read(self._design_cache, name)
            except (DomainError, OSError):
                raise DomainError(ErrorCode.POLICY_VIOLATION, RECOVERY) from None
            if len(chosen) < ATTACH_MAX and total + len(data) <= ATTACH_BYTES:
                chosen.append((key, name, media, data))
                total += len(data)
            else:
                skipped.append((key, name))

        from agent_dev.domain.content import outbound_text

        masks = self.mask_secrets

        def build(chosen, skipped):
            return {
                "note": outbound_text(attachment_note([(k, n) for k, n, _m, _d in chosen], skipped), masks),
                "items": [(media, data) for _k, _n, media, data in chosen],
                "fewer": lambda: build(chosen[:-1], [(chosen[-1][0], chosen[-1][1]), *skipped]),
            }

        return build(chosen, skipped)


def _decoys_masked(scanner, prompt, images, log):
    """What is sent with every decoy value masked, the detection recorded and the rotation booked
    (sent masked, never refused: T-143 D11). The image note of every smaller retry too."""
    if scanner is None:
        return prompt, images
    prompt, hit = scanner.mask(prompt)
    hits = [hit]
    if images is not None:
        note, found = scanner.mask(images["note"])
        hits.append(found)
        fewer = images["fewer"]
        images = dict(images, note=note, fewer=lambda: _decoys_masked(scanner, "", fewer(), None)[1])
    first = chosen(hits)  # a current value books the rotation, whichever matched first
    if first is not None:
        honeytokens.record_trip("outbound", first.place, first.generation)
        seen(first, "outbound")
        _note(log, OUTBOUND)
    return prompt, images


def _answer_checked(scanner, payload, tool):
    """Every text the server returned, also of an answer cut short or refused: a decoy value
    there stops the call before anything else is judged (T-143 ⑥(b))."""
    if scanner is None:
        return
    hit = chosen(scanner.check(text) for text in _texts(payload))
    if hit is not None:
        honeytokens.record_trip("answer", hit.place, hit.generation)
        raise HoneytokenTripped(hit, stream="answer", tool=tool)


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _b64(data):
    return base64.b64encode(data).decode("ascii")


