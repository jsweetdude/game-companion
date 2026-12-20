"""The planner: Sonnet, called on demand, fed only what the spoiler gate allows.

One request per question or event, on the plain Messages API. The stable part
(instructions, then the gated records) sits in cached system blocks; the
state, the recent exchange and the question are fresh. The reply streams so
the first sentence can be spoken while the rest arrives, and every sentence
passes the answer check before John sees or hears it. A sentence that names
something locked stops the answer there.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

import anthropic

from .costs import PRICES, SpendingCap, cost_of, require_price
from .reader import CreditTooLow, is_low_credit
from .kb import KnowledgeBase
from .spoilers import Checker, Gate, scrub

MODEL = "claude-sonnet-5-5"
SAFE_LINE = "That's past where you are in the story, so I'll keep it for when you get there."
DETAIL_MARK = "DETAIL:"
MAX_OUTPUT = 2000
HISTORY_CHARS = 600

INSTRUCTIONS = """\
You are a quiet companion for someone playing Assassin's Creed Shadows on a PS5. They play mainly as Naoe. You help them pick what to do next and get through what they are doing. They are mid-game and do not want spoilers.

Rules that override everything else:
- Use only the records in the KNOWLEDGE block and the STATE block. They are filtered to what the player has reached. You may know this game from elsewhere; never use that knowledge for story, characters, identities, motives, twists, later missions, later regions' story or endings. If a question needs anything past the records, say in one short sentence that you'll keep it for when they get there, then offer something useful about their current goal.
- Never name a mission, person, faction, target identity or story place that is not in the records, and never hint at one ("someone close to you", "a betrayal later").
- Gameplay mechanics (controls, combat, stealth, gear, skills, the Hideout, seasons) you may explain from general knowledge, with no story detail attached.

How to answer:
- Start with the spoken answer: one or two plain sentences, under 35 words, no lists, no markdown, nothing that needs a screen.
- If more would help (steps, a list, a route), add a line that starts with "DETAIL:" and put it after that line, short. Skip it when the spoken answer is enough.
- Levels: the player's level and each record's recommended level are given. Say plainly when something is above them.
- If a frame is attached, it shows the game right now.
"""


@dataclass
class Answer:
    spoken: str
    detail: str | None
    blocked: bool
    hits: list = field(default_factory=list)
    ms_first_sentence: int | None = None
    ms_total: int = 0
    cost_usd: float = 0.0
    usage: dict = field(default_factory=dict)
    raw: str = ""  # the model's full text, before any blocking; never shown to John


_END = re.compile(r"(?<=[.!?])\s+")


class Planner:
    def __init__(self, kb: KnowledgeBase, cap: SpendingCap | None = None, client: anthropic.Anthropic | None = None, model: str = MODEL):
        require_price(model)
        self.kb = kb
        self.cap = cap
        self.model = model
        self.client = client or anthropic.Anthropic(max_retries=2, timeout=60.0)

    # Context ---------------------------------------------------------------------

    def knowledge(self, gate: Gate, goal: str | None, checker: Checker | None = None) -> dict:
        """The gated records the model may use: the goal, what is open, the story so far."""
        open_ids = [r.id for r in gate.plan.ranked][:12]
        k: dict = {"open_objectives_ranked": [gate.mission(m) for m in open_ids]}
        if goal and goal in self.kb.missions and gate.visible(goal):
            k["goal"] = gate.mission(goal)
        elif goal and goal in self.kb.places:
            k["goal"] = gate.place(goal)
        region = gate.progress.get("region")
        if region:
            k["region"] = gate.entity(region)
            k["castles_and_forts_here"] = [
                gate.place(p) for p, rec in self.kb.places.items()
                if (rec.get("location") or {}).get("region_id") == region and rec.get("kind") in ("castle", "fort")
            ]
        k["completed_missions"] = [self.kb.missions[m]["name"] for m in sorted(gate.certain) if m in self.kb.missions]
        k["story_so_far"] = [b["text"] for b in gate.story_blocks()]
        return scrub(k, checker) if checker else k

    STATE_KEYS = ("goal", "tracker", "tracker_step", "compass_m", "last_place", "screen", "recent")

    def state(self, gate: Gate, extra: dict, checker: Checker | None = None) -> dict:
        """What is going on now, from an allowlist of fields, each read against the check."""
        out = {
            "level": gate.progress.get("level"),
            "hero": gate.progress.get("hero"),
            "region": self.kb.region_name(gate.progress.get("region")),
        }
        out.update({k: v for k, v in (extra or {}).items() if k in self.STATE_KEYS})
        return scrub(out, checker) if checker else out

    # Call -------------------------------------------------------------------------

    def ask(
        self,
        question: str,
        gate: Gate,
        checker: Checker,
        goal: str | None = None,
        state: dict | None = None,
        history: Iterable[dict] = (),
        frame_jpeg: bytes | None = None,
        on_sentence: Callable[[str], None] | None = None,
        effort: str = "low",
    ) -> Answer:
        knowledge = json.dumps(self.knowledge(gate, goal, checker), ensure_ascii=False, sort_keys=True)
        system = [
            {"type": "text", "text": INSTRUCTIONS},
            {"type": "text", "text": "KNOWLEDGE:\n" + knowledge, "cache_control": {"type": "ephemeral"}},
        ]
        messages: list[dict] = []
        for h in history:
            # Earlier answers are replayed only if they still pass today's check.
            if checker.clean(h.get("q")) and checker.clean(h.get("a")):
                messages.append({"role": "user", "content": h["q"][:HISTORY_CHARS]})
                messages.append({"role": "assistant", "content": h["a"][:HISTORY_CHARS]})
        content: list[dict] = []
        if frame_jpeg:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(frame_jpeg).decode()}})
        content.append({"type": "text", "text": "STATE:\n" + json.dumps(self.state(gate, state or {}, checker), ensure_ascii=False, sort_keys=True) + "\n\nQUESTION:\n" + question})
        messages.append({"role": "user", "content": content})

        t0 = time.monotonic()
        spoken: list[str] = []
        hits: list = []
        first_ms: int | None = None
        stopped = False
        buf = ""
        in_detail = False
        detail_parts: list[str] = []
        raw_parts: list[str] = []

        tail = ""

        def say(sentence: str) -> None:
            nonlocal first_ms, stopped, tail
            if stopped or not sentence:
                return
            # Check across the boundary too: "Big. Boss is next." must not pass in two halves.
            found = checker.check(sentence) or checker.check(tail + " " + sentence)
            tail = re.sub(r"[.!?\u2026]+$", "", " ".join(sentence.split()[-5:]))
            if found:
                hits.extend(found)
                stopped = True
                return
            if first_ms is None:
                first_ms = int((time.monotonic() - t0) * 1000)
            spoken.append(sentence)
            if on_sentence:
                on_sentence(sentence)

        def feed(text: str) -> None:
            nonlocal buf, in_detail
            raw_parts.append(text)
            if in_detail:
                detail_parts.append(text)
                return
            buf += text
            if DETAIL_MARK in buf:
                head, tail = buf.split(DETAIL_MARK, 1)
                for sent in _sentences(head):
                    say(sent)
                in_detail, buf = True, ""
                detail_parts.append(tail)
                return
            parts = _END.split(buf)
            for sent in parts[:-1]:
                say(sent.strip())
            buf = parts[-1]

        held = self.cap.reserve(2 * self._worst_case(system, messages)) if self.cap else 0.0  # a fallback can bill twice
        try:
            final = self._stream(system, messages, effort, feed)
        except anthropic.APIStatusError as e:
            if self.cap:
                self.cap.settle(held, 0.0)  # refused: nothing billed
            if is_low_credit(e):
                raise CreditTooLow(str(e)) from e
            raise
        except BaseException:
            if self.cap:
                self.cap.settle(held, None)
            raise
        if not in_detail:
            for sent in _sentences(buf):
                say(sent)
        cost = cost_of(self.model, final.usage)
        if getattr(final, "model", self.model) != self.model:
            cost = held  # a fallback answered: two attempts billed, keep the whole reservation
        if self.cap:
            self.cap.settle(held, cost)
        detail = "".join(detail_parts).strip() or None
        if detail and stopped:
            detail = None  # nothing more goes out once an answer is stopped
        if detail:
            found = checker.check(detail) or checker.check(" ".join(spoken[-1:]) + " " + detail)
            if found:
                hits.extend(found)
                detail = None
        if stopped and not spoken:
            spoken = [SAFE_LINE]
            if on_sentence:
                on_sentence(SAFE_LINE)
        usage = {k: getattr(final.usage, k, 0) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
        return Answer(
            spoken=" ".join(spoken),
            detail=detail,
            blocked=bool(hits),
            hits=hits,
            ms_first_sentence=first_ms,
            ms_total=int((time.monotonic() - t0) * 1000),
            cost_usd=cost,
            usage=usage,
            raw="".join(raw_parts),
        )

    def _worst_case(self, system, messages) -> float:
        """Most this call can cost: every input token written to the cache, plus full output."""
        price = PRICES[self.model]
        chars = len(json.dumps(system)) + len(json.dumps([m for m in messages if isinstance(m.get("content"), str)]))
        images = sum(1 for m in messages if isinstance(m.get("content"), list) for b in m["content"] if b.get("type") == "image")
        text = sum(len(b.get("text", "")) for m in messages if isinstance(m.get("content"), list) for b in m["content"])
        tokens = (chars + text) / 3 + images * 4784
        return (tokens * price.cache_write + MAX_OUTPUT * price.output) / 1_000_000

    def _stream(self, system, messages, effort: str, feed: Callable[[str], None]):
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=MAX_OUTPUT,
            system=system,
            messages=messages,
            output_config={"effort": effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            for text in stream.text_stream:
                feed(text)
            return stream.get_final_message()


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in _END.split(text) if p.strip()]
