"""Rules that compare each reading with the state so far and write events.

Completion is the careful part, because it opens spoilers: a mission is
marked complete only when a completion card names it (or names its target)
and the tracker agrees, by having shown that mission before the card and
moving off it afterward. Anything less becomes pending for John to confirm.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .kb import KnowledgeBase
from .match import Matcher, norm
from .progress import mark_done
from .reader import FrameReading
from .store import Store

COMPLETION_WORDS = re.compile(r"\b(quest|mission|target)\s+(completed?|killed|eliminated|assassinated)\b|\bcompleted\b", re.I)
CANDIDATE_TTL_S = 15 * 60
TRACKER_OFF_READS = 2  # gameplay reads with the tracker off the mission before it counts as moved on


@dataclass
class Outcome:
    events: list[dict]
    changed: bool


class Rules:
    def __init__(self, kb: KnowledgeBase, store: Store, matcher: Matcher | None = None):
        self.kb = kb
        self.store = store
        self.match = matcher or Matcher(kb)

    def apply(self, r: FrameReading, ts: float | None = None) -> Outcome:
        ts = ts or time.time()
        events: list[dict] = []

        def emit(kind: str, **data):
            self.store.add_event(kind, data, ts)
            events.append({"kind": kind, **data})

        prog = self.store.progress()
        prev_screen = (self.store.get("screen") or {}).get("screen")
        if r.screen != prev_screen:
            self.store.put("screen", {"screen": r.screen, "ts": ts})
            emit("screen", screen=r.screen)

        self._tracker(r, ts, prog, emit)
        self._place(r, ts, prog, emit)
        self._notice(r, ts, emit)
        self._level(r, prog, emit)
        if r.resources and any(v is not None for v in r.resources.model_dump().values()):
            self.store.put("resources", {**r.resources.model_dump(), "ts": ts})
            emit("resources", **r.resources.model_dump())
        self._resolve_candidate(r, ts, emit)
        return Outcome(events, bool(events))

    def finish(self, ts: float | None = None) -> None:
        """End of a session or replay: a completion still waiting on the tracker goes to John."""
        cand = self.store.get("candidate")
        if cand:
            self._hold(cand["mission_id"], lambda kind, **d: self.store.add_event(kind, d, ts or time.time()), "session ended first")

    # Tracker -----------------------------------------------------------------

    def _tracker(self, r: FrameReading, ts: float, prog: dict, emit) -> None:
        if r.screen not in ("gameplay", "world_map"):
            return
        old = self.store.get("tracker") or {}
        title = (r.tracker_title or "").strip() or None
        if title is None:
            if r.screen == "gameplay":
                miss = old.get("absent", 0) + 1
                self.store.put("tracker", {**old, "absent": miss})
            return
        prefer = set(prog.get("started", [])) | (set(self.kb.missions) - set(prog.get("completed", [])))
        mid = self.match.mission(title, prefer=prefer)
        new = {
            "title": title,
            "step": r.tracker_step,
            "mission_id": mid,
            "distance_m": r.compass_distance_m,
            "ts": ts,
            "absent": 0,
        }
        if norm(title) != norm(old.get("title")):
            emit("tracker", title=title, mission_id=mid, previous=old.get("mission_id"))
            if mid and mid not in prog.get("started", []):
                prog["started"] = sorted(set(prog.get("started", [])) | {mid})
                self.store.put_progress(prog)
        elif r.tracker_step and norm(r.tracker_step) != norm(old.get("step")):
            emit("step", mission_id=mid, step=r.tracker_step)
        if r.tracker_step is None:
            new["step"] = old.get("step") if norm(title) == norm(old.get("title")) else None
        self.store.put("tracker", new)

    # Places ------------------------------------------------------------------

    def _place(self, r: FrameReading, ts: float, prog: dict, emit) -> None:
        if not r.banner_text or r.screen != "gameplay":
            return
        name = r.banner_text.strip()
        old = self.store.get("place") or {}
        if norm(name) == norm(old.get("name")):
            self.store.put("place", {**old, "ts": ts})
            return
        pid = self.match.place(name)
        region = None
        if pid:
            region = (self.kb.places[pid].get("location") or {}).get("region_id")
        else:
            region = self._region_of_landmark(name)
        self.store.put("place", {"name": name, "place_id": pid, "region_id": region, "ts": ts})
        emit("place", name=name, place_id=pid, region_id=region)
        if region and region != prog.get("region"):
            prog["region"] = region
            self.store.put_progress(prog)

    def _region_of_landmark(self, name: str) -> str | None:
        key = norm(name)
        for rid, reg in self.kb.regions().items():
            if key == norm(reg["name"]):
                return rid
            for lm in reg.get("landmarks") or []:
                if isinstance(lm, str) and norm(lm) == key:
                    return rid
                if isinstance(lm, dict) and norm(lm.get("name")) == key:
                    return rid
        return None

    # Notices and completion ----------------------------------------------------

    def _notice(self, r: FrameReading, ts: float, emit) -> None:
        if not r.notice_text:
            return
        text = r.notice_text.strip()
        last = self.store.get("notice") or {}
        if norm(text) == norm(last.get("text")) and ts - last.get("ts", 0) < 120:
            return
        self.store.put("notice", {"text": text, "ts": ts})
        emit("notice", text=text)
        if not COMPLETION_WORDS.search(text):
            return
        mid = self._mission_named_in(text)
        if mid:
            t = self.store.get("tracker") or {}
            self.store.put(
                "candidate",
                {"mission_id": mid, "ts": ts, "seen_tracker": self._tracker_showed(mid), "absent0": t.get("absent", 0)},
            )
            emit("completion_seen", mission_id=mid)

    def _mission_named_in(self, text: str) -> str | None:
        """A mission the card names, or the tracked mission when the card names its target."""
        tracker = self.store.get("tracker") or {}
        tracked = tracker.get("mission_id")
        for part in [p.strip() for p in text.split("/")]:
            mid = self.match.mission(part)
            if mid:
                return mid
        # A TARGET KILLED card names the person. Credit the tracked mission only when
        # it belongs to a target hunt; the card and the tracker are the two signals.
        if tracked:
            m = self.kb.missions.get(tracked) or {}
            if m.get("target_id") and re.search(r"target", text, re.I):
                return tracked
        return None

    def _tracker_showed(self, mid: str) -> bool:
        t = self.store.get("tracker") or {}
        return t.get("mission_id") == mid

    def _resolve_candidate(self, r: FrameReading, ts: float, emit) -> None:
        cand = self.store.get("candidate")
        if not cand:
            return
        mid = cand["mission_id"]
        if ts - cand["ts"] > CANDIDATE_TTL_S:
            self._hold(mid, emit, "no tracker change after the card")
            return
        if not cand.get("seen_tracker"):
            # The tracker never showed this mission: one signal only.
            self._hold(mid, emit, "the tracker never showed it")
            return
        t = self.store.get("tracker") or {}
        switched = t.get("mission_id") != mid and t.get("ts", 0) > cand["ts"]
        gone = t.get("absent", 0) - cand.get("absent0", 0) >= TRACKER_OFF_READS
        moved = switched or gone
        if moved:
            prog = self.store.progress()
            prog, inferred = mark_done(self.kb, prog, [mid])
            self.store.put_progress(prog)
            self.store.put("candidate", None)
            emit("completed", mission_id=mid, inferred=[i for i, _ in inferred])

    def _hold(self, mid: str, emit, why: str) -> None:
        prog = self.store.progress()
        if mid not in prog.get("pending", []) and mid not in prog.get("completed", []):
            prog["pending"] = prog.get("pending", []) + [mid]
            self.store.put_progress(prog)
            emit("completion_pending", mission_id=mid, why=why)
        self.store.put("candidate", None)

    # Level ------------------------------------------------------------------------

    def _level(self, r: FrameReading, prog: dict, emit) -> None:
        lvl = r.player_level
        if lvl is None:
            return
        trusted = r.screen == "inventory" or (r.notice_text and re.search(r"level", r.notice_text, re.I))
        cur = prog.get("level") or 0
        if trusted and cur <= lvl <= max(cur, 1) + 5 and lvl != cur:
            prog["level"] = lvl
            self.store.put_progress(prog)
            emit("level", level=lvl)
