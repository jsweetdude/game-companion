"""Rules that compare each reading with the state so far and write events.

Completion is the careful part, because it opens spoilers. A mission is
marked complete only when both of these hold:

1. A completion card names it: a QUEST/MISSION COMPLETED card with its title,
   or a TARGET KILLED card whose name matches the tracked hunt's target.
2. The tracker agrees: it showed that mission this session, within the last
   few minutes before the card, and afterward it moved to another known
   mission or stayed empty for two gameplay reads.

Anything less goes to `pending` for John to confirm. A tracker title that
matches only approximately can mark a mission started only if it is
already open, so a misread can never surface a locked title.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from . import ordering
from .kb import KnowledgeBase
from .match import Matcher, norm
from .progress import mark_done
from .reader import FrameReading
from .store import Store

COMPLETION_CARD = re.compile(r"\b(quest|mission)\s+complete(d)?\b", re.I)
TARGET_CARD = re.compile(r"\btarget\s+(killed|eliminated|assassinated)\b", re.I)
CANDIDATE_TTL_S = 15 * 60
TRACKER_FRESH_S = 10 * 60  # how recent the tracker must be to back a card
TRACKER_OFF_READS = 2  # gameplay reads with no tracker after a card that count as moving on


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

        with self.store.tx():
            prev_screen = (self.store.get("screen") or {}).get("screen")
            if r.screen != prev_screen:
                self.store.put("screen", {"screen": r.screen, "ts": ts})
                emit("screen", screen=r.screen)
            self._tracker(r, ts, emit)
            self._place(r, ts, emit)
            self._notice(r, ts, emit)
            self._level(r, emit)
            if r.resources and any(v is not None for v in r.resources.model_dump().values()):
                self.store.put("resources", {**r.resources.model_dump(), "ts": ts})
                emit("resources", **r.resources.model_dump())
            self._resolve_candidate(ts, emit)
        return Outcome(events, bool(events))

    def finish(self, ts: float | None = None) -> None:
        """End of a session or replay, or a start after a crash: a completion
        still waiting on the tracker goes to John."""
        ts = ts or time.time()
        with self.store.tx():
            cand = self.store.get("candidate")
            if cand:
                self._hold(cand["mission_id"], lambda kind, **d: self.store.add_event(kind, d, ts), "session ended first")

    # Tracker -----------------------------------------------------------------

    def _tracker(self, r: FrameReading, ts: float, emit) -> None:
        if r.screen not in ("gameplay", "world_map"):
            return
        old = self.store.get("tracker") or {}
        title = (r.tracker_title or "").strip() or None
        if title is None:
            if r.screen == "gameplay":
                self.store.put("tracker", {**old, "absent": old.get("absent", 0) + 1})
            return
        prog = self.store.progress()
        act = ordering.current_act(self.kb, set(prog.get("completed", [])))
        mid = self.match.mission(title, prefer=set(self.kb.missions) - set(prog.get("completed", [])))
        exact = self.match.exact_mission(title)
        if mid and mid != exact and not ordering.is_open(self.kb, mid, prog, act) and mid not in prog.get("completed", []):
            mid = None  # an approximate match to something locked is not evidence
        new = {
            "title": title,
            "step": r.tracker_step,
            "mission_id": mid,
            "distance_m": r.compass_distance_m,
            "ts": ts,
            "session": self.store.session,
            "absent": 0,
        }
        if norm(title) != norm(old.get("title")):
            emit("tracker", title=title, mission_id=mid, previous=old.get("mission_id"))
            if mid and mid not in prog.get("started", []) and mid not in prog.get("completed", []):
                self.store.update_progress(lambda p: {**p, "started": sorted(set(p.get("started", [])) | {mid})})
        elif r.tracker_step and norm(r.tracker_step) != norm(old.get("step")):
            emit("step", mission_id=mid, step=r.tracker_step)
        if r.tracker_step is None and norm(title) == norm(old.get("title")):
            new["step"] = old.get("step")
        self.store.put("tracker", new)

    # Places ------------------------------------------------------------------

    def _place(self, r: FrameReading, ts: float, emit) -> None:
        if not r.banner_text or r.screen != "gameplay":
            return
        name = r.banner_text.strip()
        old = self.store.get("place") or {}
        if norm(name) == norm(old.get("name")):
            self.store.put("place", {**old, "ts": ts})
            return
        pid = self.match.place(name)
        region = (self.kb.places[pid].get("location") or {}).get("region_id") if pid else self._region_of_landmark(name)
        self.store.put("place", {"name": name, "place_id": pid, "region_id": region, "ts": ts})
        emit("place", name=name, place_id=pid, region_id=region)
        if region:
            self.store.update_progress(lambda p: {**p, "region": region} if p.get("region") != region else p)

    def _region_of_landmark(self, name: str) -> str | None:
        key = norm(name)
        for rid, reg in self.kb.regions().items():
            if key == norm(reg["name"]):
                return rid
            for lm in reg.get("landmarks") or []:
                lm_name = lm if isinstance(lm, str) else (lm or {}).get("name")
                if norm(lm_name) == key:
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
        if not (COMPLETION_CARD.search(text) or TARGET_CARD.search(text)):
            return
        mid = self._mission_named_in(text)
        if not mid:
            return
        old = self.store.get("candidate")
        if old and old["mission_id"] != mid:
            self._hold(old["mission_id"], emit, "another card came first")
        t = self.store.get("tracker") or {}
        backed = (
            t.get("mission_id") == mid
            and t.get("session") == self.store.session
            and 0 <= ts - t.get("ts", 0) <= TRACKER_FRESH_S
        )
        self.store.put("candidate", {"mission_id": mid, "ts": ts, "seen_tracker": backed, "absent0": t.get("absent", 0)})
        emit("completion_seen", mission_id=mid)

    def _mission_named_in(self, text: str) -> str | None:
        """The mission a card names.

        A QUEST COMPLETED card names the quest. A TARGET KILLED card names a
        person: it credits the tracked hunt only when that name is the hunt's
        target. A minor target's mission carries the person's name as its title.
        """
        parts = [p.strip() for p in text.split("/") if p.strip()]
        for part in parts:
            mid = self.match.exact_mission(part) or self.match.mission(part)
            if mid:
                return mid
        if TARGET_CARD.search(text):
            tracked = (self.store.get("tracker") or {}).get("mission_id")
            m = self.kb.missions.get(tracked or "") or {}
            target = self.kb.entities.get(m.get("target_id") or "") or {}
            ident = norm(target.get("identity"))
            card = " " + norm(text) + " "
            if ident and (f" {ident} " in card or any(len(w) >= 5 and f" {w} " in card for w in ident.split()[-1:])):
                return tracked
        return None

    def _resolve_candidate(self, ts: float, emit) -> None:
        cand = self.store.get("candidate")
        if not cand:
            return
        mid = cand["mission_id"]
        if ts - cand["ts"] > CANDIDATE_TTL_S:
            self._hold(mid, emit, "no tracker change after the card")
            return
        if not cand.get("seen_tracker"):
            self._hold(mid, emit, "the tracker did not show it just before the card")
            return
        t = self.store.get("tracker") or {}
        switched = t.get("mission_id") not in (None, mid) and t.get("ts", 0) > cand["ts"]
        gone = t.get("absent", 0) - cand.get("absent0", 0) >= TRACKER_OFF_READS
        if switched or gone:
            inferred: list = []

            def confirm(p):
                nonlocal inferred
                p, inferred = mark_done(self.kb, p, [mid])
                return p

            self.store.update_progress(confirm)
            self.store.put("candidate", None)
            emit("completed", mission_id=mid, inferred=[i for i, _ in inferred])

    def _hold(self, mid: str, emit, why: str) -> None:
        prog = self.store.progress()
        if mid not in prog.get("pending", []) and mid not in prog.get("completed", []):
            self.store.update_progress(lambda p: {**p, "pending": p.get("pending", []) + [mid]})
            emit("completion_pending", mission_id=mid, why=why)
        self.store.put("candidate", None)

    # Level ------------------------------------------------------------------------

    def _level(self, r: FrameReading, emit) -> None:
        lvl = r.player_level
        if lvl is None:
            return
        trusted = r.screen == "inventory" or (r.notice_text and re.search(r"level", r.notice_text, re.I))
        cur = self.store.progress().get("level") or 0
        if trusted and cur <= lvl <= max(cur, 1) + 5 and lvl != cur:
            self.store.update_progress(lambda p: {**p, "level": lvl})
            emit("level", level=lvl)
