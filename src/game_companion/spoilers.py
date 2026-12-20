"""The spoiler gate: one visibility rule for every reader of the knowledge base.

Both the dashboard and the planner get records only through `Gate`. It hands
out copies with the fields John may see at his point in the game:

- A locked mission (not complete, not open, not started) shows only that it
  exists. No name, no steps, no links.
- An open or started mission shows its name, level, place, a short summary
  written to reveal nothing past itself, its guide link, and its steps up to
  the one John is on.
- A completed mission adds its outcome summary, its choices and every step.
- A target's identity, and its summary, open only once the target is done.
- A story block opens only after its `reveal_after` mission.
- Build notes never leave the knowledge base: they hold source disputes that
  name later content.

`Checker` is the second gate. It reads any text bound for John (a spoken
answer, a chat reply, a dashboard payload) against a list of names and titles
John has not reached, built from the locked records.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import ordering
from .kb import KnowledgeBase, act_rank
from .match import norm

# Before completion only rewards that name nothing: a named item, an ally, intel or an
# achievement can say how the mission ends.
PLAIN_REWARDS = {"xp", "mastery_points", "mastery", "mon", "currency", "resource", "material"}
MISSION_ALWAYS = ("id", "kind", "name", "hero", "board", "recommended_level", "location", "voice_summary", "guide_url", "rewards", "target_id", "ally_id")
PLACE_FIELDS = ("id", "kind", "name", "location", "recommended_level", "daisho_count", "legendary_reward", "resources", "access_tips", "voice_summary", "guide_url", "repeatable")
ENTITY_SAFE = ("id", "kind", "name", "voice_summary", "how_it_works", "player_tips", "how_to_get", "used_for", "tiers", "present_at_start", "initial_level", "planning_band", "landmarks", "kakurega_note", "tree", "hero", "knowledge_rank", "mastery_points", "why_it_matters")


class Gate:
    def __init__(self, kb: KnowledgeBase, progress: dict, tracker: dict | None = None):
        self.kb = kb
        self.progress = progress
        self.tracker = tracker or {}
        self.plan = ordering.plan(kb, progress)
        self.completed = set(self.plan.completed)
        # Certain: what John or two signals confirmed, plus what those strictly required.
        # Story and outcomes open only on these, never on a likely inference.
        confirmed = set(progress.get("confirmed") or []) if "confirmed" in progress else set()
        self.certain = set(confirmed)
        for mid in confirmed:
            self.certain |= kb.requires_all_ancestors(mid)
        self.started = set(progress.get("started", []))
        self.open = set(self.plan.open)
        self.act = self.plan.act

    # Status --------------------------------------------------------------------

    def status(self, mid: str) -> str:
        if mid in self.completed:
            return "done"
        if mid in self.open or mid in self.started:
            return "active"
        return "locked"

    def visible(self, mid: str) -> bool:
        return self.status(mid) != "locked"

    def target_revealed(self, tid: str) -> bool:
        return ordering.is_done(self.kb, {"completed": sorted(self.certain)}, tid)

    # Records ---------------------------------------------------------------------

    def mission(self, mid: str) -> dict | None:
        m = self.kb.missions.get(mid)
        if not m:
            return None
        st = self.status(mid)
        if st == "locked":
            return {"status": "locked"}
        out = {k: m.get(k) for k in MISSION_ALWAYS}
        out["status"] = st
        out["sources"] = [{"url": u["url"]} for u in self._own_sources(m)]
        if st != "done":
            out["rewards"] = [r for r in m.get("rewards") or [] if r.get("kind") in PLAIN_REWARDS]
        if m.get("ally_id") and (self.ally(m["ally_id"]) or {}).get("status") == "locked":
            out["ally_id"] = None
        out["steps"] = self.steps(mid)
        out["requires_all"] = [r for r in m.get("requires_all") or [] if self._ref_visible(r)]
        out["unlocks"] = [u for u in m.get("unlocks") or [] if self._ref_visible(u)]
        if st == "done" and mid in self.certain:
            out["outcome_summary"] = m.get("outcome_summary")
            out["choices"] = m.get("choices") or []
        if m.get("target_id"):
            out["target"] = self.target(m["target_id"])
        return out

    def steps(self, mid: str) -> list[dict]:
        m = self.kb.missions.get(mid) or {}
        steps = m.get("steps") or []
        st = self.status(mid)
        if st == "done":
            return steps if mid in self.certain else []
        if st == "locked" or not steps:
            return []
        upto = 0
        if self.tracker.get("mission_id") == mid and self.tracker.get("step"):
            upto = self._step_index(steps, self.tracker["step"])
        return steps[: upto + 1]

    def target(self, tid: str) -> dict | None:
        t = self.kb.entities.get(tid)
        if not t:
            return None
        if not any(self.visible(m) for m in t.get("mission_ids") or []):
            return {"id": tid, "status": "locked"}
        out = {"id": tid, "kind": "target", "masked_label": t.get("masked_label"), "region_id": t.get("region_id")}
        if self.target_revealed(tid):
            out.update({"identity": t.get("identity"), "voice_summary": t.get("voice_summary"), "status": "done"})
        else:
            out["status"] = "active"
        return out

    def ally(self, aid: str) -> dict | None:
        a = self.kb.entities.get(aid)
        if not a:
            return None
        if not any(self.visible(m) for m in a.get("recruit_mission_ids") or []):
            return {"id": aid, "status": "locked"}
        out = {"id": aid, "kind": "ally", "name": a.get("name")}
        if aid in set(self.progress.get("allies", [])):
            out["voice_summary"] = a.get("voice_summary")
        return out

    def place(self, pid: str) -> dict | None:
        p = self.kb.places.get(pid)
        if not p:
            return None
        rank = act_rank((p.get("story_point") or {}).get("act"))
        if p.get("spoiler") == "major" and rank is not None and rank > self.act:
            return {k: p.get(k) for k in ("id", "kind", "name", "location", "recommended_level")}
        return {k: p.get(k) for k in PLACE_FIELDS}

    def entity(self, eid: str) -> dict | None:
        e = self.kb.entities.get(eid)
        if not e:
            return None
        if e.get("kind") == "target":
            return self.target(eid)
        if e.get("kind") == "ally":
            return self.ally(eid)
        rank = act_rank((e.get("story_point") or {}).get("act"))
        if rank is not None and rank > self.act:
            return {"id": eid, "status": "locked"}
        return {k: e.get(k) for k in ENTITY_SAFE if k in e}

    def story_blocks(self) -> list[dict]:
        """Narrated story blocks John has unlocked, in order."""
        out = []
        story = self.kb.root / "story"
        for f in sorted(story.glob("*.md")):
            for beat_id, reveal, text in parse_story(f.read_text()):
                if reveal and all(r in self.certain for r in reveal):
                    out.append({"beat_id": beat_id, "text": text})
        return out

    # Helpers ---------------------------------------------------------------------

    def _ref_visible(self, rid: str) -> bool:
        if rid in self.kb.missions:
            return self.visible(rid)
        e = self.kb.entities.get(rid)
        if e and e.get("kind") in ("target", "ally"):
            return (self.entity(rid) or {}).get("status") != "locked"
        return rid.startswith(("building.", "resource.", "region.", "place."))

    def _own_sources(self, rec: dict) -> list[dict]:
        slug = "-".join(norm(rec.get("name")).replace("'", "").split())
        return [s for s in rec.get("sources") or [] if s.get("url") and slug and slug in s["url"].lower()]

    @staticmethod
    def _step_index(steps: list[dict], step_text: str) -> int:
        """How far into the steps John's tracker is. Only a strong, unambiguous match
        moves past the first step; a partial reading never releases later steps."""
        key = set(norm(step_text).split())
        scores = []
        for i, s in enumerate(steps):
            words = set(norm(s.get("text")).split())
            scores.append((len(key & words) / len(key | words) if words else 0.0, i))
        scores.sort(reverse=True)
        if not scores or scores[0][0] < 0.6:
            return 0
        if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.15:
            return 0
        return scores[0][1]


HEADER = re.compile(r"^\s*\{.*\}\s*$")


def parse_story(text: str) -> list[tuple[str, list[str], str]]:
    """Split a story file into (beat_id, reveal_after, prose) blocks by their JSON header lines.

    Any line that looks like a header starts a new block. A header that does not
    parse, or lacks beat_id or reveal_after, starts a block nobody can open."""
    blocks: list[tuple[str, list[str], str]] = []
    cur_id, cur_reveal, cur_lines = None, [], []
    for line in text.splitlines():
        if HEADER.match(line) and ("beat_id" in line or "reveal_after" in line):
            if cur_id:
                blocks.append((cur_id, cur_reveal, "\n".join(cur_lines).strip()))
            try:
                head = json.loads(line)
                cur_id = str(head["beat_id"])
                cur_reveal = [str(r) for r in head["reveal_after"]] or ["?unopenable"]
            except (ValueError, KeyError, TypeError):
                cur_id, cur_reveal = "?malformed", ["?unopenable"]
            cur_lines = []
        elif cur_id:
            cur_lines.append(line)
    if cur_id:
        blocks.append((cur_id, cur_reveal, "\n".join(cur_lines).strip()))
    return blocks


# The answer check -------------------------------------------------------------------

NAME_RE = re.compile(r"\b[A-Z][A-Za-z'\u2019\-]+(?:\s+(?:(?:no|de|of|the)\s+)?[A-Z][A-Za-z'\u2019\-]+){0,3}")
GAME_TITLE = ["Assassin's Creed Shadows", "Assassins Creed Shadows", "Assassin's Creed", "Assassins Creed", "assassins creed shadows"]


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def common_words(kb: KnowledgeBase) -> set[str]:
    """Words that appear in lowercase somewhere: ordinary words, not names."""
    out: set[str] = set()
    recs = list(kb.missions.values()) + list(kb.places.values()) + list(kb.entities.values()) + kb.stages
    for text in _strings(recs):
        out.update(w for w in re.findall(r"\b[a-z][a-z'\-]+\b", text))
    return out
STOP = {
    "the", "a", "an", "and", "but", "after", "before", "when", "while", "with", "this", "that", "these", "those", "they", "their",
    "she", "he", "his", "her", "its", "it", "in", "on", "at", "as", "by", "for", "from", "into", "later", "then", "once", "if",
    "act", "chapter", "quest", "mission", "target", "ally", "naoe", "yasuke", "both", "together", "finally", "meanwhile",
}


@dataclass(frozen=True)
class Hit:
    term: str
    kind: str


class Checker:
    """Finds names and titles John has not reached in text bound for him."""

    def __init__(self, gate: Gate):
        self.gate = gate
        kb = gate.kb
        visible_text: list[str] = list(GAME_TITLE)
        locked: dict[str, str] = {}
        locked_text: list[str] = []
        common = common_words(kb)

        for mid, m in kb.missions.items():
            if gate.visible(mid):
                shown = gate.mission(mid) or {}
                loc = m.get("location") or {}
                sp = m.get("story_point") or {}
                visible_text += [m["name"], m.get("voice_summary") or "", loc.get("landmark") or "", loc.get("relation") or ""]
                visible_text += [m.get("board") or "", sp.get("thread") or ""]
                visible_text += [part for part in (m.get("board") or "").split(" > ")]
                visible_text += [s.get("text") or "" for s in shown.get("steps") or []]
                if shown.get("outcome_summary"):
                    visible_text.append(shown["outcome_summary"])
                if not gate.status(mid) == "done":
                    locked_text.append(m.get("outcome_summary") or "")
                    locked_text += [s.get("text") or "" for s in (m.get("steps") or [])[len(shown.get("steps") or []):]]
            else:
                locked[m["name"]] = "mission"
                locked_text += [m.get("outcome_summary") or "", m.get("voice_summary") or ""]
                locked_text += [s.get("text") or "" for s in m.get("steps") or []]
        for e in kb.entities.values():
            kind = e.get("kind")
            if kind == "target":
                view = gate.target(e["id"]) or {}
                if view.get("identity"):
                    visible_text += [e.get("identity") or "", e.get("masked_label") or ""]
                else:
                    if e.get("identity"):
                        locked[e["identity"]] = "identity"
                        last = e["identity"].split()[-1]
                        if len(last) >= 5:
                            locked.setdefault(last, "identity")
                    if view.get("status") == "locked" and e.get("masked_label"):
                        locked[e["masked_label"]] = "target"
                    else:
                        visible_text.append(e.get("masked_label") or "")
                    locked_text.append(e.get("voice_summary") or "")
            elif kind == "ally":
                view = gate.ally(e["id"]) or {}
                if view.get("status") == "locked":
                    locked[e["name"]] = "ally"
                    locked_text.append(e.get("voice_summary") or "")
                else:
                    visible_text.append(e["name"])
            else:
                visible_text += [e.get("name") or "", e.get("voice_summary") or ""]
                visible_text += [lm if isinstance(lm, str) else (lm or {}).get("name", "") for lm in e.get("landmarks") or []]
        for p in kb.places.values():
            visible_text += [p.get("name") or "", (p.get("location") or {}).get("landmark") or ""]
        revealed = {b["beat_id"] for b in gate.story_blocks()}
        for b in gate.story_blocks():
            visible_text.append(b["text"])
        for f in sorted((kb.root / "story").glob("*.md")):
            for beat_id, _, text in parse_story(f.read_text()):
                if beat_id not in revealed:
                    locked_text.append(text)
        beats_dir = kb.root / "story" / "beats"
        for f in sorted(beats_dir.glob("*.json")) if beats_dir.exists() else []:
            for b in json.loads(f.read_text()).get("records", []):
                if b.get("id") not in revealed and not all(r in gate.completed for r in b.get("reveal_after") or ["?"]):
                    locked_text.append(b.get("text") or "")

        vis = " " + " ".join(norm(t) for t in visible_text if t) + " "
        vis_words = set(vis.split())
        for text in locked_text:
            for phrase in NAME_RE.findall(text or ""):
                phrase = re.sub(r"['\u2019]s$", "", phrase)
                words = phrase.split()
                if words and words[0].lower() in STOP:
                    words = words[1:]
                if not words:
                    continue
                if all(w.lower() in common or w.lower() in STOP for w in words):
                    continue  # ordinary words that happen to be capitalized
                phrase = " ".join(words)
                if len(words) == 1 and len(phrase) < 5:
                    continue
                locked.setdefault(phrase, "name")
        self.terms: dict[str, str] = {}
        # Titles (missions, targets, allies) are proper names: a model citing one writes it
        # as a title. They match case-sensitively, so ordinary speech ("use the open door")
        # never trips them. People's names and identities match in any case.
        self.title_terms: dict[str, str] = {}
        rank = {"identity": 0, "mission": 1, "target": 2, "ally": 3, "name": 4}
        for term, kind in sorted(locked.items(), key=lambda kv: rank.get(kv[1], 9)):
            key = norm(term)
            bare = key[4:] if key.startswith("the ") else key
            # A title whose words John can already see in context is no secret; one everyday
            # word ("The Mission" when "mission" is visible) is not enough to drop it.
            if len(key) < 4 or f" {key} " in vis or (" " in bare and f" {bare} " in vis):
                continue
            if " " not in key and key in vis_words:
                continue
            if kind in ("mission", "target", "ally"):
                title = term.replace("\u2019", "'").strip()
                self.title_terms.setdefault(title[:1].upper() + title[1:], kind)
                if title.lower().startswith("the ") and len(title.split()) >= 3:
                    self.title_terms.setdefault(title[4:], kind)
                continue
            words = key.split()
            if all(w in common or w in STOP for w in words):
                continue
            self.terms.setdefault(key, kind)
            # A surname or given name alone ("Kurogane") counts too, when it is distinctive.
            if len(words) > 1:
                for w in words:
                    if len(w) >= 5 and w not in common and w not in STOP and w not in vis_words:
                        self.terms.setdefault(w, kind)
        alts = sorted(self.terms, key=len, reverse=True)
        self._re = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(t) for t in alts) + r")(?![a-z0-9])") if alts else None
        talts = sorted(self.title_terms, key=len, reverse=True)
        self._title_re = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(t) for t in talts) + r")(?![A-Za-z0-9])") if talts else None

    def check(self, text: str | None) -> list[Hit]:
        if not text:
            return []
        seen, hits = set(), []
        if self._re:
            for m in self._re.finditer(norm(text)):
                t = m.group(1)
                if t not in seen:
                    seen.add(t)
                    hits.append(Hit(t, self.terms[t]))
        if self._title_re:
            plain = text.replace("\u2019", "'")
            for m in self._title_re.finditer(plain):
                t = m.group(1)
                if t not in seen:
                    seen.add(t)
                    hits.append(Hit(t, self.title_terms[t]))
        return hits

    def clean(self, text: str | None) -> bool:
        return not self.check(text)


HIDDEN = "Hidden until you get there"
# Internal keys: ids of things already visible, art paths, states. Never shown as text.
KEEP_KEYS = {"id", "goal", "rank", "nearby", "src", "art", "regionId", "state", "status", "tone", "defaultMode", "goalPoint"}


def scrub(obj, checker: Checker):
    """Last gate before the page: any text naming something John hasn't reached is replaced,
    and a link that names one is dropped."""
    if isinstance(obj, dict):
        if "url" in obj and isinstance(obj["url"], str) and checker.check(obj["url"]):
            return None
        return {k: (v if k in KEEP_KEYS else scrub(v, checker)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [x for x in (scrub(v, checker) for v in obj) if x is not None]
    if isinstance(obj, str) and checker.check(obj):
        return HIDDEN
    return obj
