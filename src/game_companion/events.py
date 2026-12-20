"""Sonnet on events: the moments the rules hand to a model.

- John says what he's doing ("I'm going to clear Osaka Castle"): tie it to an
  open objective, or add a Custom goal, and make it the goal.
- A goal is picked: write tips for it from the gated records.
- A mission is completed: one line handing off to the next.
- A session starts: a short recap of where things stand.

Every call goes through the spoiler gate and the answer check, and the
spending cap. The record at the end of a session is plain facts, written in
code. Nudges are rules, not model calls, and stay off until recorded play
shows the on-course check agrees with John.
"""

from __future__ import annotations

import json
import re
from typing import Optional

import anthropic
from pydantic import BaseModel, Field

from .costs import PRICES, SpendingCap, cost_of
from .planner import INSTRUCTIONS, MODEL, Answer, Planner
from .reader import CreditTooLow, is_low_credit
from .spoilers import Checker, Gate, scrub

NOT_INTENT = re.compile(r"\b(know|ask|understand|check|find out|learn|hear)\b.*\?|\b(want|like) to (know|ask|check|understand|find out)\b|\?\s*$", re.I)
INTENT = re.compile(
    r"^\s*(i'?m (going to|gonna|heading|off to|doing|about to)|i am (going to|doing)|i'?ll|i will|i want to|i'?d like to|let'?s|"
    r"going to|gonna|make (this|that|it) my goal|switch (my goal )?to|new goal)\b",
    re.I,
)


def is_intent(text: str) -> bool:
    """A statement of what John is doing, not a question about it."""
    return bool(INTENT.search(text or "")) and not NOT_INTENT.search(text or "")


class IntentMatch(BaseModel):
    change_goal: bool = Field(description="False if John is asking something rather than saying what he will do")
    objective_id: Optional[str] = Field(description="The id of the open objective John means, exactly as listed, or null")
    custom_title: Optional[str] = Field(description="If nothing listed fits: a short title for a custom goal, else null")
    reply: str = Field(description="One short spoken sentence confirming the new goal")


class TipRow(BaseModel):
    k: str = Field(description="A one- or two-word label such as Level, Go to, First, Watch out")
    t: str = Field(description="One short, practical sentence")


class Tips(BaseModel):
    rows: list[TipRow]


class Events:
    def __init__(self, planner: Planner):
        self.planner = planner
        self.kb = planner.kb

    @property
    def cap(self) -> SpendingCap | None:
        return self.planner.cap

    def _parse(self, system: list, user: str, schema, max_tokens: int = 1200):
        """One structured Sonnet call under the cap; returns (parsed, cost)."""
        price = PRICES[self.planner.model]
        # Two attempts at worst: a refusal can be billed before its fallback answers.
        worst = 2 * ((len(json.dumps(system)) + len(user)) / 3 * price.cache_write + max_tokens * price.output) / 1_000_000
        held = self.cap.reserve(worst) if self.cap else 0.0
        try:
            resp = self.planner.client.beta.messages.parse(
                model=self.planner.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "low"},
                output_format=schema,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.APIStatusError as e:
            if self.cap:
                self.cap.settle(held, 0.0)
            if is_low_credit(e):
                raise CreditTooLow(str(e)) from e
            raise
        except BaseException:
            if self.cap:
                self.cap.settle(held, None)
            raise
        cost = cost_of(self.planner.model, resp.usage)
        if getattr(resp, "model", self.planner.model) != self.planner.model:
            cost = None  # a fallback answered: two attempts were billed, so keep the whole reservation
        if self.cap:
            self.cap.settle(held, cost)
        cost = cost if cost is not None else held
        if resp.stop_reason in ("refusal", "max_tokens"):
            return None, cost
        return resp.parsed_output, cost

    def _system(self, gate: Gate, checker: Checker, goal: str | None) -> list:
        knowledge = json.dumps(self.planner.knowledge(gate, goal, checker), ensure_ascii=False, sort_keys=True)
        return [
            {"type": "text", "text": INSTRUCTIONS},
            {"type": "text", "text": "KNOWLEDGE:\n" + knowledge, "cache_control": {"type": "ephemeral"}},
        ]

    # Intent ---------------------------------------------------------------------

    def intent(self, text: str, options: list[dict], gate: Gate, checker: Checker, goal: str | None) -> tuple[dict, float]:
        """options: [{id, name, where}] of what John may pick. Returns ({id|custom_title, reply}, cost)."""
        user = (
            "John just said what he is doing. Tie it to one of these open objectives if one fits, "
            "else give a short custom goal title. Then confirm in one sentence.\n\n"
            f"OPEN OBJECTIVES:\n{json.dumps(options, ensure_ascii=False)}\n\nJOHN SAID:\n{text}"
        )
        state = json.dumps(self.planner.state(gate, {}, checker), ensure_ascii=False, sort_keys=True)
        out, cost = self._parse(self._system(gate, checker, goal), "STATE:\n" + state + "\n\n" + user, IntentMatch, 400)
        if out is None:
            return {"reply": None}, cost
        ids = {o["id"] for o in options}
        if not out.change_goal:
            return {"no_change": True}, cost
        result: dict = {"reply": out.reply if checker.clean(out.reply) else None}
        if out.objective_id in ids:
            result["id"] = out.objective_id
        elif out.custom_title and checker.clean(out.custom_title):
            result["custom_title"] = out.custom_title.strip()[:60]
        return result, cost

    # Tips -------------------------------------------------------------------------

    def tips(self, goal: str, gate: Gate, checker: Checker) -> tuple[list[dict] | None, float]:
        user = (
            "Write 4 to 7 tip rows for the goal in the KNOWLEDGE block: the level against John's, where to come in, "
            "the first moves, what to watch out for, Naoe or Yasuke where it matters. Practical play advice only; "
            "no story. Each row one short sentence."
        )
        state = json.dumps(self.planner.state(gate, {}, checker), ensure_ascii=False, sort_keys=True)
        out, cost = self._parse(self._system(gate, checker, goal), "STATE:\n" + state + "\n\n" + user, Tips, 900)
        if out is None:
            return None, cost
        # Read in order, across each row's label and text: everything after a locked name is dropped,
        # since the rows that follow may describe what that person or place holds.
        kept, prev = [], ""
        for r in out.rows[:8]:
            row = r.model_dump()
            text = f"{row['k']}: {row['t']}"
            if checker.check(text) or checker.check(prev + " " + text):
                break
            kept.append(row)
            prev = text
        return (kept or None), cost

    # Spoken lines ---------------------------------------------------------------

    def line(self, instruction: str, gate: Gate, checker: Checker, goal: str | None, state: dict, on_sentence=None) -> Answer:
        """A short unprompted line (hand-off, recap) through the planner's checked stream."""
        return self.planner.ask(instruction, gate, checker, goal=goal, state=state, on_sentence=on_sentence)


HANDOFF = (
    "John just finished a mission ({done}). In one or two spoken sentences: say well done, then suggest the next "
    "objective from the ranked open objectives and why, in a few words. No DETAIL."
)
RECAP = (
    "A play session is starting. In two spoken sentences: where John stands (level, region, current goal) and the "
    "one thing worth doing first, from the ranked open objectives. Mention anything waiting for his confirmation: "
    "{pending} completions. No DETAIL."
)
NUDGE = "You've been heading away from {goal} for a while. Head back, pick another goal, or say what you're doing and I'll make it the goal."
