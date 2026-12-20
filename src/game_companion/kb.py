"""The AC Shadows knowledge base, loaded read-only from the vault.

Every record keeps its full fields here. What may be shown or said is decided
elsewhere (the view and, from B2, the spoiler filter), never by callers
reaching into these dicts for display text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

ACT_ORDER = {"prologue": 0, "act1": 1, "act2": 2, "act3": 3, "epilogue": 4}


def act_rank(act: str | None) -> int | None:
    """Story order of an act, or None for records outside the campaign (free, none)."""
    return ACT_ORDER.get(act or "")


@dataclass
class KnowledgeBase:
    root: Path
    missions: dict[str, dict] = field(default_factory=dict)
    places: dict[str, dict] = field(default_factory=dict)
    entities: dict[str, dict] = field(default_factory=dict)
    stages: list[dict] = field(default_factory=list)
    edges: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, root: Path) -> "KnowledgeBase":
        kb = cls(root=root)
        data = root / "data"
        for f in sorted((data / "missions").glob("*.json")):
            for r in _records(f):
                kb.missions[r["id"]] = r
        for f in sorted((data / "places").glob("*.json")):
            for r in _records(f):
                kb.places[r["id"]] = r
        for f in sorted((data / "entities").glob("*.json")):
            for r in _records(f):
                kb.entities[r["id"]] = r
        for f in sorted((data / "progression").glob("*.json")):
            kb.stages.extend(_records(f))
        kb.stages.sort(key=lambda s: s["id"])
        unlocks = data / "unlocks.json"
        if unlocks.exists():
            kb.edges = json.loads(unlocks.read_text())["edges"]
        return kb

    # Lookups -------------------------------------------------------------

    def get(self, rid: str) -> dict | None:
        return self.missions.get(rid) or self.places.get(rid) or self.entities.get(rid)

    def regions(self) -> dict[str, dict]:
        return {k: v for k, v in self.entities.items() if v.get("kind") == "region"}

    def region_start_levels(self) -> dict[str, int]:
        """Region display name -> starting level, as the prototype's REGION_START."""
        return {r["name"]: r.get("initial_level") or 1 for r in self.regions().values()}

    def region_name(self, region_id: str | None) -> str | None:
        r = self.entities.get(region_id or "")
        return r["name"] if r else None

    def region_id_by_name(self, name: str) -> str | None:
        key = name.strip().casefold()
        for rid, r in self.regions().items():
            if r["name"].casefold() == key:
                return rid
        return None

    def requires_all_ancestors(self, mission_id: str) -> set[str]:
        """Every mission that must be complete before this one, following requires_all only."""
        seen: set[str] = set()
        stack = [mission_id]
        while stack:
            m = self.missions.get(stack.pop())
            if not m:
                continue
            for pre in m.get("requires_all") or []:
                if pre not in seen and pre in self.missions:
                    seen.add(pre)
                    stack.append(pre)
        return seen


def _records(path: Path) -> list[dict]:
    return json.loads(path.read_text())["records"]
