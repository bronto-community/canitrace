"""Agents behind one small adapter (ADR-0030, "Agents").

Given the workspace, the prompt, the proxy and the limits, an adapter says how to run the agent
headless in the phase A container (its argv and environment) and reads back what it did: the
exit status, the transcript, the final message, and the tokens and cost it reports. The eval
does not change with the agent.

The first adapter is Claude Code (``claude-code``), installed from npm at a pinned version into
the agent image (``agent_image/``) and run with ``claude -p``: one fixed prompt, the built-in
tools limited to reading, editing, searching, the shell and fetching, no permission prompts, a
turn limit and a budget, ``stream-json`` output (the whole transcript, then a result event with
the usage), and ``--bare`` (no hooks, skills, plugins, MCP servers, memory or CLAUDE.md: the
agent sees the repository and the prompt, nothing of the machine). Its model calls go to the
egress proxy with the attempt's token; the proxy adds the key.

The application under test may use the Anthropic SDK, which reads the same variables
(``ANTHROPIC_BASE_URL``, ``ANTHROPIC_API_KEY``) as Claude Code. Claude Code therefore runs every
shell command through ``app-env`` (``CLAUDE_CODE_SHELL_PREFIX``), which gives the command the
application's wiring (the mock, a dummy key) instead of the proxy and the token.

The ``stub`` adapter runs a script that applies a known-good recipe, for the plumbing tests: no
model is called.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

CLAUDE_CODE_PACKAGE = "@anthropic-ai/claude-code"
CLAUDE_CODE_VERSION = "2.1.346"
"""Pinned: npm dist-tag latest on 2026-12-11 (registry.npmjs.org/@anthropic-ai/claude-code)."""
DEFAULT_MODEL = "claude-sonnet-5-5"
MODELS = ("claude-sonnet-5-5", "claude-opus-5-5")
TOOLS = ("Read", "Edit", "Write", "Glob", "Grep", "Bash", "WebFetch")

PRICES_PER_MTOK: Mapping[str, tuple[int, int, int, int]] = {
    "claude-sonnet-5-5": (2_000_000, 10_000_000, 2_500_000, 100_000),
    "claude-opus-5-5": (4_000_000, 20_000_000, 5_000_000, 200_000),
}
"""Micro-dollars per million tokens: input, output, cache write (5 minutes), cache read, from
platform.claude.com/docs/en/about-claude/pricing, read 2026-12-14. Documents hold no floats, so
costs are integers in micro-dollars."""

SHELL_PREFIX = "/usr/local/bin/app-env"
"""In the agent image: runs a shell command with the application's wiring (see module doc)."""
APP_PREFIX = "APP_"
"""The application's values of the variables Claude Code also reads, passed as APP_<NAME> and
restored by ``app-env`` for each shell command."""


@dataclass(frozen=True)
class Limits:
    wall_seconds: int = 1200
    tokens: int = 6_000_000
    """Enforced by the proxy: input, output and cache tokens of every answer, summed."""
    turns: int = 60
    budget_micro_usd: int = 8_000_000


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    by_model: Mapping[str, Mapping[str, int]] = field(default_factory=dict[str, Mapping[str, int]])

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens
        )

    def document(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "total_tokens": self.total,
            "by_model": {m: dict(u) for m, u in sorted(self.by_model.items())},
        }


@dataclass(frozen=True)
class AgentOutcome:
    final_message: str
    stop: str
    """``success``, or why the agent stopped otherwise (``error_max_turns``, ...)."""
    turns: int | None
    reported_cost_micro_usd: int | None
    """What the agent itself estimates it cost, when it says."""


class Agent(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    @property
    def model(self) -> str: ...

    def command(self, prompt: str, limits: Limits) -> list[str]: ...

    def environment(self, proxy_url: str, token: str) -> dict[str, str]: ...

    def outcome(self, transcript: bytes) -> AgentOutcome: ...


def ledger_usage(ledger: bytes) -> Usage:
    """Token counts the proxy saw in the model's answers, summed, per model too. This is what
    the attempt used, whatever the agent reports."""
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    by_model: dict[str, dict[str, int]] = {}
    for line in ledger.splitlines():
        try:
            entry = cast(dict[str, Any], json.loads(line))
        except ValueError:
            continue
        usage = cast(dict[str, Any] | None, entry.get("usage"))
        if entry.get("kind") != "model" or not usage:
            continue
        model = str(usage.get("model") or "unknown")
        slot = by_model.setdefault(model, dict.fromkeys(totals, 0))
        for name in totals:
            value = usage.get(name)
            if isinstance(value, int):
                totals[name] += value
                slot[name] += value
    return Usage(**totals, by_model=by_model)


def limit_reached(ledger: bytes) -> bool:
    return any(b'"limit": true' in line for line in ledger.splitlines())


def cost_micro_usd(usage: Usage) -> tuple[int, list[str]]:
    """The cost at list prices, and the models without a price (counted as zero)."""
    total = 0
    unpriced: list[str] = []
    for model, counts in sorted(usage.by_model.items()):
        price = PRICES_PER_MTOK.get(model) or next(
            (p for m, p in PRICES_PER_MTOK.items() if model.startswith(m)), None
        )
        if price is None:
            unpriced.append(model)
            continue
        names = (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        )
        total += sum(counts.get(n, 0) * p for n, p in zip(names, price, strict=True)) // 1_000_000
    return total, unpriced


def stream_events(transcript: bytes) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in transcript.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(cast(dict[str, Any], event))
    return events


def result_outcome(transcript: bytes) -> AgentOutcome:
    """Read a ``stream-json`` transcript's last ``result`` event."""
    results = [e for e in stream_events(transcript) if e.get("type") == "result"]
    if not results:
        return AgentOutcome("", "no-result", None, None)
    last = results[-1]
    cost = last.get("total_cost_usd")
    return AgentOutcome(
        final_message=str(last.get("result") or ""),
        stop=str(last.get("subtype") or "unknown"),
        turns=last.get("num_turns") if isinstance(last.get("num_turns"), int) else None,
        reported_cost_micro_usd=round(cost * 1_000_000) if isinstance(cost, int | float) else None,
    )


@dataclass(frozen=True)
class ClaudeCode:
    model: str = DEFAULT_MODEL
    name: str = "claude-code"
    version: str = CLAUDE_CODE_VERSION

    def command(self, prompt: str, limits: Limits) -> list[str]:
        tools = ",".join(TOOLS)
        return [
            "claude",
            "-p",
            prompt,
            "--model",
            self.model,
            "--output-format",
            "stream-json",
            "--verbose",
            "--max-turns",
            str(limits.turns),
            "--max-budget-usd",
            f"{limits.budget_micro_usd / 1_000_000:.2f}",
            "--tools",
            tools,
            "--allowedTools",
            tools,
            "--permission-mode",
            "dontAsk",
            "--no-session-persistence",
            "--bare",
            "--settings",
            json.dumps({"skipWebFetchPreflight": True}, separators=(",", ":")),
        ]

    def environment(self, proxy_url: str, token: str) -> dict[str, str]:
        return {
            "ANTHROPIC_BASE_URL": proxy_url,
            "ANTHROPIC_API_KEY": token,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_SHELL_PREFIX": SHELL_PREFIX,
        }

    def outcome(self, transcript: bytes) -> AgentOutcome:
        return result_outcome(transcript)


@dataclass(frozen=True)
class Stub:
    """Applies the known-good recipe with a script (``stub/stub_agent.py``), for plumbing runs.
    ``recipe`` names the subjects, comma-separated; empty means the repository's own."""

    recipe: str = ""
    mode: str = "good"
    model: str = "none"
    name: str = "stub"
    version: str = "1"

    def command(self, prompt: str, limits: Limits) -> list[str]:
        return ["python3", "/opt/eval-stub/stub_agent.py", self.recipe, self.mode, prompt]

    def environment(self, proxy_url: str, token: str) -> dict[str, str]:
        return {"ANTHROPIC_BASE_URL": proxy_url, "ANTHROPIC_API_KEY": token}

    def outcome(self, transcript: bytes) -> AgentOutcome:
        return result_outcome(transcript)


def agent_for(name: str, model: str = DEFAULT_MODEL) -> Agent:
    if name == "claude-code":
        return ClaudeCode(model=model)
    if name == "stub" or name.startswith("stub:"):
        _, _, rest = name.partition(":")
        recipe, _, mode = rest.partition(":")
        return Stub(recipe=recipe, mode=mode or "good")
    raise ValueError(f"unknown agent {name!r}")


def app_environment(
    wiring: Sequence[tuple[str, str]], agent_env: Mapping[str, str]
) -> dict[str, str]:
    """The application's wiring for the agent container. Where the agent's tool reads the same
    variable, the application's value goes into APP_<NAME> for ``app-env`` to restore."""
    env: dict[str, str] = {}
    for name, value in wiring:
        if name in agent_env:
            env[f"{APP_PREFIX}{name}"] = value
        else:
            env[name] = value
    return env
