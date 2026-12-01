"""One client for every provider: the official openai SDK pointed at each route's base URL.

The SDK's own retries are off (max_retries=0) so the router owns every retry
decision. Per-route quirks are handled by capability flags on the route, not by
provider-specific classes.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Mapping, Sequence
from typing import Any

import openai

from repro.llm.errors import ErrorClass, LLMError, classify, retry_after_seconds
from repro.llm.registry import Registry, Route
from repro.llm.secrets import read_key, redact
from repro.llm.types import LLMResponse, Message

log = logging.getLogger(__name__)


def action_from_tool_call(call: Any) -> str:
    """Turn a native tool call back into our text action."""
    fn = getattr(call, "function", None)
    name = str(getattr(fn, "name", "") or "")
    raw = getattr(fn, "arguments", "") or ""
    try:
        args = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError):
        args = {"raw": str(raw)}
    if isinstance(args, dict) and set(args) == {"args"} and isinstance(args["args"], dict):
        args = args["args"]  # the model nested our text format inside the call
    if isinstance(args, dict) and "tool" in args:
        obj = {"tool": args["tool"], "args": args.get("args", {})}
    else:
        obj = {"tool": name, "args": args if isinstance(args, dict) else {"value": args}}
    return "```action\n" + json.dumps(obj) + "\n```"


def reasoning_text(message: Any) -> str:
    """The provider's separate reasoning field, under whichever name it uses."""
    extra = getattr(message, "model_extra", None) or {}
    for name in ("reasoning_content", "reasoning"):
        value = getattr(message, name, None) or extra.get(name)
        if isinstance(value, str) and value:
            return value
    return ""


def _is_network_error(exc: BaseException) -> bool:
    """A dropped or stalled connection while reading a stream. The HTTP library raises its
    own types here (httpx, or a fork of it), so they are recognised by module, not imported."""
    if isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError, OSError)):
        return True
    return type(exc).__module__.split(".")[0].startswith(("httpx", "httpcore", "h11"))


class OpenAICompatClient:
    def __init__(
        self,
        route: Route,
        base_url: str,
        api_key: str,
        timeout_s: float = 300.0,
        http_client: Any = None,
    ):
        self.route = route
        self.timeout_s = route.timeout_s or timeout_s
        api_key = api_key.strip()
        self._secrets = (api_key,)
        kwargs: dict[str, Any] = {
            "base_url": base_url,
            "api_key": api_key,
            "max_retries": 0,
            "timeout": self.timeout_s,
        }
        if http_client is not None:
            kwargs["http_client"] = http_client
        self._sdk = openai.OpenAI(**kwargs)

    @property
    def max_retries(self) -> int:
        return int(self._sdk.max_retries)

    def build_request(
        self,
        messages: Sequence[Message],
        *,
        max_tokens: int,
        temperature: float = 0.0,
        stop: Sequence[str] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        r = self.route
        msgs = [{"role": m["role"], "content": m["content"]} for m in messages]
        if not r.system_role:
            system = "\n\n".join(m["content"] for m in msgs if m["role"] == "system")
            msgs = [m for m in msgs if m["role"] != "system"]
            if system:
                first_user = next((m for m in msgs if m["role"] == "user"), None)
                if first_user is None:
                    msgs.insert(0, {"role": "user", "content": system})
                else:
                    first_user["content"] = system + "\n\n" + first_user["content"]
        req: dict[str, Any] = {
            "model": r.model,
            "messages": msgs,
            "max_tokens": min(max_tokens, r.max_output_tokens),
            "temperature": temperature,
        }
        if stop and r.stop_sequences:
            req["stop"] = list(stop)
        if r.reasoning_effort:
            req["extra_body"] = {"reasoning_effort": r.reasoning_effort}
        if tools and r.native_tools:
            req["tools"] = [dict(t) for t in tools]
            req["tool_choice"] = "auto"
        return req

    def _create_streamed(self, req: dict[str, Any], messages: Sequence[Message],
                         start: float) -> Any:
        """Send the request streamed and reassemble the chunks into the ChatCompletion a plain
        request would have returned: content, reasoning, tool calls, finish reason, usage."""
        from openai.types.chat import ChatCompletion

        stream = self._sdk.chat.completions.create(
            **req, stream=True, stream_options={"include_usage": True})
        content: list[str] = []
        reasoning: dict[str, list[str]] = {}
        calls: dict[int, dict[str, Any]] = {}
        finish: str | None = None
        usage: Any = None
        rid, model = "stream", self.route.model
        try:
            for ch in stream:
                rid, model = ch.id or rid, ch.model or model
                if ch.usage is not None:
                    usage = ch.usage
                for c in ch.choices:
                    d = c.delta
                    if d.content:
                        content.append(d.content)
                    extra = d.model_extra or {}
                    for name in ("reasoning_content", "reasoning"):
                        value = getattr(d, name, None) or extra.get(name)
                        if isinstance(value, str) and value:
                            reasoning.setdefault(name, []).append(value)
                    for tc in d.tool_calls or []:
                        slot = calls.setdefault(tc.index, {
                            "id": "", "type": "function",
                            "function": {"name": "", "arguments": ""}})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function is not None:
                            if tc.function.name and not slot["function"]["name"]:
                                slot["function"]["name"] = tc.function.name
                            if tc.function.arguments:
                                slot["function"]["arguments"] += tc.function.arguments
                    if c.finish_reason:
                        finish = c.finish_reason
        except Exception as exc:
            if not _is_network_error(exc):
                raise
            detail = redact(f"stream broke after {time.monotonic() - start:.0f} s: "
                            f"{type(exc).__name__}: {exc}", self._secrets)
            raise LLMError(ErrorClass.TRANSIENT, detail, provider=self.route.provider,
                           elapsed_s=time.monotonic() - start) from None
        msg: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
        for name, parts in reasoning.items():
            msg[name] = "".join(parts)
        if calls:
            msg["tool_calls"] = [calls[i] for i in sorted(calls)]
        if usage is not None:
            usage_d = usage.model_dump(exclude_none=True)
        else:
            # Without usage the ledger and budget would count this call as free; estimate.
            prompt = sum(len(m.get("content", "")) for m in messages) // 4
            done = (len(msg["content"]) + sum(len(v) for k, v in msg.items()
                                              if k in ("reasoning_content", "reasoning"))) // 4
            usage_d = {"prompt_tokens": prompt, "completion_tokens": done,
                       "total_tokens": prompt + done}
            log.warning("%s: stream had no usage chunk; tokens estimated (%d + %d)",
                        self.route.id, prompt, done)
        return ChatCompletion.model_validate({
            "id": rid, "object": "chat.completion", "created": 0, "model": model,
            "choices": [{"index": 0, "message": msg, "finish_reason": finish or "stop"}],
            "usage": usage_d})

    def complete(
        self,
        messages: Sequence[Message],
        *,
        max_tokens: int,
        temperature: float = 0.0,
        stop: Sequence[str] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> LLMResponse:
        req = self.build_request(
            messages, max_tokens=max_tokens, temperature=temperature, stop=stop, tools=tools
        )
        start = time.monotonic()
        provider = self.route.provider
        try:
            if self.route.stream:
                resp = self._create_streamed(req, messages, start)
            else:
                raw = self._sdk.chat.completions.with_raw_response.create(**req)
                resp = raw.parse()
        except openai.APIStatusError as exc:
            body = exc.response.text if exc.response is not None else str(exc.body)
            body = redact(body, self._secrets)
            headers = dict(exc.response.headers) if exc.response is not None else {}
            raise LLMError(
                classify(provider, exc.status_code, body),
                body,
                status=exc.status_code,
                provider=provider,
                retry_after=retry_after_seconds(headers, body),
                headers=headers,
            ) from None
        except (openai.APITimeoutError, openai.APIConnectionError) as exc:
            detail = redact(f"{type(exc).__name__}: {exc}", self._secrets)
            raise LLMError(ErrorClass.TRANSIENT, detail, provider=provider,
                           elapsed_s=time.monotonic() - start) from None
        latency = time.monotonic() - start
        choice = resp.choices[0] if resp.choices else None
        text = (choice.message.content or "") if choice is not None else ""
        source = "content"
        raw_note = ""
        msg_calls = (getattr(choice.message, "tool_calls", None) or []) if choice else []
        if choice is not None and msg_calls and "```action" not in text:
            # Prose in content next to a real tool call: the call is the action (D-M7-8).
            raw_note = json.dumps(choice.message.model_dump(exclude_none=True),
                                  default=str)[:2000]
            call_text = action_from_tool_call(msg_calls[0])
            text, source = (f"{text.strip()}\n{call_text}" if text.strip() else call_text,
                            "tool_call")
        elif choice is not None and not text.strip():
            msg = choice.message
            raw_note = json.dumps(msg.model_dump(exclude_none=True), default=str)[:2000]
            calls = getattr(msg, "tool_calls", None) or []
            reasoning = reasoning_text(msg)
            if calls:
                # The provider's tool-call parser took the reply out of content (D-M5-12).
                text, source = action_from_tool_call(calls[0]), "tool_call"
            elif reasoning.strip() and str(choice.finish_reason or "") == "stop":
                # Some providers' reasoning parsers put the whole reply in a separate field
                # (seen on NVIDIA's Mistral Large 4, D-M5-11).
                text, source = reasoning, "reasoning"
        usage = resp.usage
        details = getattr(usage, "completion_tokens_details", None) if usage else None
        out = LLMResponse(
            text=text,
            prompt_tokens=int(usage.prompt_tokens) if usage else 0,
            completion_tokens=int(usage.completion_tokens) if usage else 0,
            reasoning_tokens=int(getattr(details, "reasoning_tokens", 0) or 0),
            finish_reason=str(choice.finish_reason or "") if choice is not None else "",
            route_id=self.route.id,
            model=self.route.model,
            latency_s=latency,
            text_source=source,
            raw_note=raw_note,
        )
        if choice is None or not text.strip():
            raise LLMError(
                ErrorClass.EMPTY_OUTPUT,
                f"response had no content (finish_reason={out.finish_reason or 'none'}, "
                f"completion_tokens={out.completion_tokens}, "
                f"reasoning_tokens={out.reasoning_tokens})",
                provider=provider, response=out,
            )
        return out


def make_client_factory(
    registry: Registry, env: Mapping[str, str] | None = None, timeout_s: float = 300.0
) -> Any:
    """Route -> client, reading each provider's key from the environment."""
    env = env if env is not None else os.environ
    cache: dict[str, OpenAICompatClient] = {}

    def factory(route: Route) -> OpenAICompatClient:
        if route.id not in cache:
            prov = registry.provider(route)
            key = read_key(env, prov.api_key_env)
            if not key:
                raise LLMError(
                    ErrorClass.AUTH, f"{prov.api_key_env} is not set", provider=route.provider
                )
            cache[route.id] = OpenAICompatClient(route, prov.base_url, key, timeout_s)
        return cache[route.id]

    return factory
