"""Timing the planner's two possible harnesses, for the open question in the vault.

- plain: the planner as built, one Messages API request streamed.
- sdk: the Claude Agent SDK with no settings, no built-in tools and the same
  instructions and gated records, streamed with partial messages.

Both bill the Console organization: the SDK child gets a short-lived access
token from `ant auth` in its own environment, so it never falls back to the
Claude Code subscription login. The token is held in memory only.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from dataclasses import dataclass

from .costs import SpendingCap
from .planner import INSTRUCTIONS, MODEL, Planner
from .spoilers import Checker, Gate


@dataclass
class Timing:
    harness: str
    question: str
    first_text_ms: int | None
    total_ms: int
    auth: str | None = None
    error: str | None = None


def _access_token() -> str:
    out = subprocess.run(["ant", "auth", "print-credentials", "--access-token"], capture_output=True, text=True, timeout=20)
    tok = out.stdout.strip()
    if out.returncode != 0 or not tok:
        raise RuntimeError("ant auth gave no access token; run `ant auth login`")
    return tok


def time_plain(planner: Planner, gate: Gate, checker: Checker, question: str, goal: str | None, state: dict) -> Timing:
    t0 = time.monotonic()
    a = planner.ask(question, gate, checker, goal=goal, state=state)
    return Timing("plain", question, a.ms_first_sentence, int((time.monotonic() - t0) * 1000), "console org")


async def _time_sdk(system: str, user: str, question: str, token: str) -> Timing:
    from claude_agent_sdk import ClaudeAgentOptions, query

    opts = ClaudeAgentOptions(
        system_prompt=system,
        tools=[],
        allowed_tools=[],
        setting_sources=[],
        model=MODEL,
        effort="low",
        max_turns=1,
        include_partial_messages=True,
        # The token goes only to Anthropic's own API, never to a proxy set elsewhere,
        # and the child's own error output is dropped so it cannot echo the token.
        env={
            "ANTHROPIC_AUTH_TOKEN": token,
            "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
            "CLAUDE_CODE_USE_BEDROCK": "",
            "CLAUDE_CODE_USE_VERTEX": "",
        },
        stderr=lambda _line: None,
    )
    t0 = time.monotonic()
    first = None
    auth = None
    cost = None
    try:
        async for msg in query(prompt=user, options=opts):
            kind = type(msg).__name__
            if kind == "SystemMessage" and getattr(msg, "subtype", "") == "init":
                data = getattr(msg, "data", {}) or {}
                auth = data.get("apiKeySource") or data.get("authSource")
            if kind == "ResultMessage":
                cost = getattr(msg, "total_cost_usd", None)
            if first is None and kind == "StreamEvent":
                ev = getattr(msg, "event", {}) or {}
                if ev.get("type") == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                    first = int((time.monotonic() - t0) * 1000)
        t = Timing("sdk", question, first, int((time.monotonic() - t0) * 1000), auth)
        t.cost = cost
        return t
    except Exception as e:  # only the error's class is kept: its message could carry the token
        t = Timing("sdk", question, first, int((time.monotonic() - t0) * 1000), auth, type(e).__name__)
        t.cost = None
        return t


def time_sdk(planner: Planner, gate: Gate, question: str, goal: str | None, state: dict, cap: SpendingCap | None = None) -> Timing:
    knowledge = json.dumps(planner.knowledge(gate, goal), ensure_ascii=False, sort_keys=True)
    system = INSTRUCTIONS + "\nKNOWLEDGE:\n" + knowledge
    user = "STATE:\n" + json.dumps(planner.state(gate, state), sort_keys=True) + "\n\nQUESTION:\n" + question
    held = cap.reserve(0.15) if cap else 0.0  # the SDK's own prompt is larger than ours
    token = _access_token()
    try:
        t = asyncio.run(_time_sdk(system, user, question, token))
    finally:
        token = None  # noqa: F841
    if cap:
        cap.settle(held, getattr(t, "cost", None))
    return t
