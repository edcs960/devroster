"""Bounded provider HTTP contracts (text, plus approved design images for three providers);
no model-generated tools are executed."""

import base64
import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from agent_dev.adapters.ai_providers import API_PROVIDERS, endpoint, normalize
from agent_dev.domain.contracts import PhaseResult
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.model_routing import select_model
from agent_dev.domain.prompt_cache import stable_length

LIMIT = 2_000_000


def _detail(usage, key):
    """``cached_tokens`` of an OpenAI-style usage detail object; None when not reported."""
    detail = usage.get(key)
    return detail.get("cached_tokens") if isinstance(detail, dict) else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ApiRunnerAdapter:
    def __init__(self, provider, config):
        if provider not in API_PROVIDERS:
            raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "Unsupported API provider.")
        self.provider = provider
        self.environment = dict(config.get("process_env", os.environ))
        # The run's boundary list (T-27 2/2): masks the prompt right before it is sent; the task
        # definition is only used here to choose the model and stays as approved.
        self._masks = config.get("mask_secrets", ())
        # Where approved design images are read from (T-28 4/4); set only when the run delivers
        # approved designs. Kept out of the provider settings, which accept known keys only.
        self._design_cache = config.get("design_cache_root") or None
        public = {
            k: v for k, v in config.items() if k not in {"process_env", "mask_secrets", "design_cache_root"}
        }
        self.config = normalize(provider, dict(public, enabled=True))

    @property
    def mask_secrets(self):
        """The boundary list, read again for every call when the run passed a reader: a value
        registered while the run goes on is masked in the next request (T-27 2/2)."""
        masks: Any = self._masks() if callable(self._masks) else self._masks
        return tuple(str(mask) for mask in masks or ())

    def generate(self, prompt, task, phase, timeout=900, *, purpose="phase", attempt_id="", images=None):
        """``images``: ``{"note": text, "items": [(media type, bytes)]}`` when approved designs
        go with this call (T-28 4/4); None keeps the request exactly as before."""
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
            return self.generate(
                prompt, task, phase, timeout, purpose=purpose, attempt_id=attempt_id, images=images["fewer"]()
            )
        if len(raw) > LIMIT:
            raise DomainError(ErrorCode.INVALID_INPUT, "AI 요청 크기를 줄여주세요.")
        request = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        import time as clock

        # Per-call state, never on the adapter: one adapter may serve calls at the same time
        # (a cross-check beside the main call).
        started, state = clock.monotonic(), {"payload": None, "failed": True}
        try:
            return self._send(request, selection, timeout, state)
        finally:
            # The request went out (every failure below this point happens after sending).
            self._record(state["payload"], selection, state["failed"], clock.monotonic() - started, phase, purpose, attempt_id)

    def _send(self, request, selection, timeout, state):
        try:
            # No ambient proxy or redirects may receive project credentials.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(request, timeout=max(1, min(timeout, 900))) as response:
                result = response.read(LIMIT + 1)
            if len(result) > LIMIT:
                raise DomainError(ErrorCode.INVALID_INPUT, "AI 응답 크기가 제한을 초과했습니다.")
            payload = json.loads(result)
            state["payload"] = payload
        except urllib.error.HTTPError as exc:
            code = {
                401: ErrorCode.AUTH_REQUIRED,
                403: ErrorCode.AUTH_REQUIRED,
                429: ErrorCode.CAPACITY_EXHAUSTED,
            }.get(exc.code)
            code = code or (
                ErrorCode.EXTERNAL_TRANSIENT
                if exc.code >= 500
                else ErrorCode.CAPABILITY_UNAVAILABLE
            )
            exc.close()
            raise DomainError(
                code, "AI API 요청에 실패했습니다. 인증·모델·지원 옵션·사용 한도를 확인해주세요."
            ) from None
        except (TimeoutError, OSError, urllib.error.URLError, http.client.HTTPException):
            raise DomainError(
                ErrorCode.EXTERNAL_TRANSIENT, "AI API 연결에 실패하거나 제한시간을 초과했습니다."
            ) from None
        except (ValueError, UnicodeError):
            raise DomainError(
                ErrorCode.INVALID_INPUT, "AI API가 올바른 JSON을 반환하지 않았습니다."
            ) from None
        text, usage = self.decode(payload)
        state["failed"] = False
        return PhaseResult(text, self.provider, usage, selection, usage_detail=self.detail(payload, selection))

    # Set by the owner (workflow runtime, Studio): receives one record per request sent.
    usage_sink: Callable[[dict], object] | None = None

    def _record(self, payload, selection, failed, seconds, phase, purpose, attempt_id):
        from agent_dev.adapters.ai_calls import call_record, deliver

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
            prompt = outbound_text(request.context, self.mask_secrets)
        except OutboundCollision:
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "비밀값을 가리면 보낼 내용의 항목 이름이 겹쳐 AI에 보내지 않았습니다."
            ) from None
        return self.generate(
            prompt, request.task.definition, request.phase_id, request.timeout_seconds,
            purpose=getattr(request, "purpose", "phase"), attempt_id=getattr(request, "attempt_id", ""),
            images=self.design_images(request.context),
        )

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


def _b64(data):
    return base64.b64encode(data).decode("ascii")


