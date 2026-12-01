"""Streaming replies (D-M7-17): NVIDIA drops a connection that stays silent for about
340 s, so long non-streamed replies died. Streamed tokens keep the connection busy."""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from repro.llm.client import OpenAICompatClient
from repro.llm.errors import ErrorClass, LLMError
from repro.llm.fake import FakeProvider, Reply, ok
from repro.llm.registry import Registry, Route
from repro.llm.router import RouterConfig, RouterError
from tests.llm_helpers import MSGS, TEST_KEY, registry, route, router


def _route(**kw: Any) -> Route:
    return Route.model_validate(route("p/m", "p", "m", **kw))


def _reply(content: str = "", reasoning: str = "", tool: dict[str, Any] | None = None,
           finish: str = "stop", delay_s: float = 0.0) -> Reply:
    r = ok(content, prompt_tokens=120, completion_tokens=40, reasoning_tokens=25)
    body = copy.deepcopy(r.body)
    msg = body["choices"][0]["message"]
    if reasoning:
        msg["reasoning_content"] = reasoning
    if tool is not None:
        msg["tool_calls"] = [{"id": "call_1", "type": "function",
                              "function": {"name": tool["name"],
                                           "arguments": json.dumps(tool["args"])}}]
        body["choices"][0]["finish_reason"] = "tool_calls"
    else:
        body["choices"][0]["finish_reason"] = finish
    return Reply(200, body, delay_s=delay_s)


CASES = {
    "plain": dict(content="```python\ndef test_x():\n    assert 1\n```"),
    "reasoning only": dict(content="", reasoning="I think the answer is ```action\n{}\n```"),
    "tool call": dict(content="Let me look.", tool={"name": "bash", "args": {"cmd": "ls -la"}}),
    "cut off": dict(content="partial", finish="length"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_streamed_reply_matches_the_plain_reply(case: str) -> None:
    """Every reply shape comes back the same whether streamed or not."""
    kw = CASES[case]
    native = case == "tool call"
    got = {}
    for stream in (False, True):
        with FakeProvider() as fp:
            fp.push(_reply(**kw))
            c = OpenAICompatClient(_route(stream=stream, native_tools=native), fp.base_url,
                                   TEST_KEY)
            got[stream] = c.complete(MSGS, max_tokens=50)
            if stream:
                sent = fp.requests[0]["json"]
                assert sent["stream"] is True
                assert sent["stream_options"] == {"include_usage": True}
            else:
                assert "stream" not in fp.requests[0]["json"]
    a, b = got[False], got[True]
    for field in ("text", "text_source", "finish_reason", "prompt_tokens",
                  "completion_tokens", "reasoning_tokens"):
        assert getattr(a, field) == getattr(b, field), field


def test_silent_connection_is_dropped_but_a_stream_survives() -> None:
    """The bug and the fix: a reply that takes longer than the provider's idle cutoff dies
    when sent in one piece, and arrives when streamed."""
    slow = dict(content="def test_x():\n    assert True\n" * 4, delay_s=1.2)
    with FakeProvider(idle_cutoff_s=0.5) as fp:
        fp.push(_reply(**slow))
        plain = OpenAICompatClient(_route(), fp.base_url, TEST_KEY, timeout_s=5)
        with pytest.raises(LLMError) as info:
            plain.complete(MSGS, max_tokens=50)
        assert info.value.cls is ErrorClass.TRANSIENT
        assert info.value.elapsed_s >= 0.4
        fp.push(_reply(**slow))
        streamed = OpenAICompatClient(_route(stream=True), fp.base_url, TEST_KEY, timeout_s=5)
        resp = streamed.complete(MSGS, max_tokens=50)
    assert resp.text == slow["content"] and resp.latency_s >= 1.0


def test_stream_without_usage_estimates_tokens(caplog: pytest.LogCaptureFixture) -> None:
    """A provider that ignores include_usage: tokens are estimated, never left at 0."""
    caplog.set_level(logging.WARNING)
    with FakeProvider(stream_usage=False) as fp:
        fp.push(_reply(content="x" * 400))
        c = OpenAICompatClient(_route(stream=True), fp.base_url, TEST_KEY)
        resp = c.complete(MSGS, max_tokens=500)
    assert resp.prompt_tokens > 0 and resp.completion_tokens >= 100
    assert "no usage" in caplog.text


def test_stream_error_status_is_classified_like_a_plain_one() -> None:
    with FakeProvider() as fp:
        fp.push(Reply(429, {"error": "slow down"}, {"Retry-After": "3"}))
        c = OpenAICompatClient(_route(stream=True), fp.base_url, TEST_KEY)
        with pytest.raises(LLMError) as info:
            c.complete(MSGS, max_tokens=5)
    assert info.value.cls is ErrorClass.RATE_LIMIT and info.value.retry_after == 3


def test_primary_route_streams() -> None:
    reg = Registry.from_yaml(Path("config/routes.yaml"))
    assert reg.routes["nvidia/mistral-large-4"].stream is True


def test_a_call_that_dies_after_running_long_is_retried_once(tmp_path: Path) -> None:
    """The same prompt makes the model think just as long, so it hits the same cutoff:
    after a long failed call the router retries once, not five times."""
    with FakeProvider(idle_cutoff_s=0.3, default=_reply(content="x", delay_s=0.8)) as a:
        reg = registry({"p": a.base_url}, [route("p/m", "p", "m")], {"primary": ["p/m"]})
        r = router(reg, tmp_path, timeout_s=5,
                   config=RouterConfig(backoff_s=(0.01,) * 5, long_call_s=0.2))
        with pytest.raises(RouterError):
            r.complete("primary", MSGS, max_tokens=10)
        assert len(a.requests) == 2


def test_short_transient_failures_still_get_every_retry(tmp_path: Path) -> None:
    with FakeProvider(default=Reply(503, "busy")) as a:
        reg = registry({"p": a.base_url}, [route("p/m", "p", "m")], {"primary": ["p/m"]})
        r = router(reg, tmp_path, config=RouterConfig(backoff_s=(0.01,) * 5, long_call_s=0.2))
        with pytest.raises(RouterError):
            r.complete("primary", MSGS, max_tokens=10)
        assert len(a.requests) == 6


def test_speed_check_alternates_plain_and_streamed_and_reports_rates() -> None:
    """D-M7-18: the same prompt, plain and streamed in turn, to compare generation speed."""
    from repro.llm.speed import speed_check, speed_markdown

    with FakeProvider() as fp:
        for _ in range(4):
            fp.push(_reply(content="x" * 80, delay_s=0.1))
        rows = speed_check(_route(), fp.base_url, TEST_KEY, MSGS, max_tokens=50, rounds=2)
    assert [r.mode for r in rows] == ["plain", "streamed", "plain", "streamed"]
    assert all(r.ok and r.tokens_per_s is not None for r in rows)
    sent = [req["json"].get("stream", False) for req in fp.requests]
    assert sent == [False, True, False, True]
    md = speed_markdown(rows, "2026-12-02")
    assert "| plain |" in md and "| streamed |" in md and "Median tokens/s" in md


def test_speed_check_records_a_failed_call() -> None:
    from repro.llm.speed import speed_check

    with FakeProvider(idle_cutoff_s=0.2) as fp:
        fp.push(_reply(content="x", delay_s=0.5), _reply(content="x", delay_s=0.5))
        rows = speed_check(_route(), fp.base_url, TEST_KEY, MSGS, max_tokens=50, rounds=1,
                           timeout_s=5)
    assert (rows[0].mode, rows[0].ok) == ("plain", False) and "transient" in rows[0].error
    assert (rows[1].mode, rows[1].ok) == ("streamed", True)
