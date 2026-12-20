"""Tie what the reader saw to knowledge-base records.

A tracker title is matched to one mission by exact name first, then by a
tolerant string match that allows a misread letter or two. Anything weaker
is "no match", which the rules treat as unknown rather than guessing.
"""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import process
from rapidfuzz.distance import Levenshtein

from .kb import KnowledgeBase


def allowed_typos(key: str) -> int:
    """One misread character per eight, at least one: "Hunt 0ne" still finds "Hunt One"."""
    return max(1, len(key) // 8)


def norm(text: str | None) -> str:
    if not text:
        return ""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("\u2019", "'").replace("\u2018", "'").casefold()
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


class Matcher:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        self._missions: dict[str, list[str]] = {}
        for mid, m in kb.missions.items():
            self._missions.setdefault(norm(m["name"]), []).append(mid)
        self._places: dict[str, list[str]] = {}
        for pid, p in kb.places.items():
            self._places.setdefault(norm(p["name"]), []).append(pid)

    def mission(self, title: str | None, prefer: set[str] | None = None) -> str | None:
        """The mission id a tracker title names, or None."""
        return self._lookup(self._missions, title, prefer)

    def exact_mission(self, title: str | None) -> str | None:
        """Only an exact (normalized) title match, for evidence that can open something new."""
        hits = self._missions.get(norm(title))
        return hits[0] if hits and len(hits) == 1 else None

    def place(self, name: str | None) -> str | None:
        return self._lookup(self._places, name, None)

    def _lookup(self, table: dict[str, list[str]], text: str | None, prefer: set[str] | None) -> str | None:
        key = norm(text)
        if len(key) < 3:
            return None
        hits = table.get(key)
        if not hits:
            near = process.extract(key, table.keys(), scorer=Levenshtein.distance, score_cutoff=allowed_typos(key), limit=2)
            if not near:
                return None
            if len(near) > 1 and near[0][1] == near[1][1]:
                return None  # two titles equally close to the misread: unknown, not a coin toss
            hits = table[near[0][0]]
        if len(hits) == 1:
            return hits[0]
        if prefer:
            preferred = [h for h in hits if h in prefer]
            if len(preferred) == 1:
                return preferred[0]
        # Two records share a name and nothing tells them apart: say so rather than guess.
        return None
