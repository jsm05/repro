"""Streamed vs plain generation speed on one route (D-M7-18).

The same prompt goes out plain and streamed in turn, so both see the same endpoint load,
and the report compares tokens per second. Used once, to check that streaming (D-M7-17)
doesn't slow the free endpoint down before the eval code is frozen.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from repro.llm.client import OpenAICompatClient
from repro.llm.errors import LLMError
from repro.llm.registry import Route
from repro.llm.types import Message


@dataclass
class SpeedRow:
    mode: str
    ok: bool
    latency_s: float
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    finish_reason: str = ""
    error: str = ""

    @property
    def tokens_per_s(self) -> float | None:
        return self.completion_tokens / self.latency_s if self.ok and self.latency_s else None


def speed_check(route: Route, base_url: str, key: str, messages: Sequence[Message], *,
                max_tokens: int, rounds: int, timeout_s: float = 600.0) -> list[SpeedRow]:
    clients = {
        "plain": OpenAICompatClient(route.model_copy(update={"stream": False}), base_url, key,
                                    timeout_s),
        "streamed": OpenAICompatClient(route.model_copy(update={"stream": True}), base_url, key,
                                       timeout_s),
    }
    rows: list[SpeedRow] = []
    for _ in range(rounds):
        for mode in ("plain", "streamed"):
            try:
                r = clients[mode].complete(messages, max_tokens=max_tokens, temperature=0.0)
                rows.append(SpeedRow(mode, True, r.latency_s, r.completion_tokens,
                                     r.reasoning_tokens, r.finish_reason))
            except LLMError as exc:
                rows.append(SpeedRow(mode, False, exc.elapsed_s, error=str(exc)[:200]))
    return rows


def speed_markdown(rows: Sequence[SpeedRow], when: str, note: str = "") -> str:
    lines = [f"# Streamed vs plain speed ({when})", "", note, "",
             "| # | Mode | OK | Latency s | Completion | Reasoning | Tokens/s | Finish | Error |",
             "|---|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        tps = f"{r.tokens_per_s:.1f}" if r.tokens_per_s is not None else ""
        lines.append(f"| {i} | {r.mode} | {'yes' if r.ok else 'no'} | {r.latency_s:.0f} | "
                     f"{r.completion_tokens} | {r.reasoning_tokens} | {tps} | "
                     f"{r.finish_reason} | {r.error.replace('|', '/')} |")
    lines += ["", "| Mode | Calls ok | Median tokens/s |", "|---|---|---|"]
    for mode in ("plain", "streamed"):
        rates = [r.tokens_per_s for r in rows if r.mode == mode and r.tokens_per_s is not None]
        med = f"{statistics.median(rates):.1f}" if rates else "n/a"
        lines.append(f"| {mode} | {len(rates)} of {sum(1 for r in rows if r.mode == mode)} "
                     f"| {med} |")
    return "\n".join(lines) + "\n"
