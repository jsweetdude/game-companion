"""A small made-up knowledge base, so tests never read the real game's story."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from game_companion.kb import KnowledgeBase
from game_companion.store import Store


def mission(mid, name, act, kind="main", *, requires=(), requires_any=(), unlocks=(), level=None, region="region.alpha", board=None, target=None, steps=1, landmark="Old Mill"):
    return {
        "id": mid,
        "kind": kind,
        "name": name,
        "story_point": {"act": act, "thread": board or "Story"},
        "spoiler": "minor",
        "voice_summary": f"{name} waits near the {landmark}.",
        "sources": [{"url": f"https://guides.example/{name.lower().replace(' ', '-')}", "locator": "top"}],
        "confidence": "high",
        "notes": "SECRET NOTE",
        "hero": "naoe",
        "board": board,
        "target_id": target,
        "ally_id": None,
        "location": {"region_id": region, "landmark": landmark, "relation": "by the river"},
        "guide_url": f"https://guides.example/{name.lower().replace(' ', '-')}",
        "recommended_level": level,
        "requires_all": list(requires),
        "requires_any": list(requires_any),
        "requires_note": None,
        "gate_strength": "verified",
        "unlocks": list(unlocks),
        "steps": [{"n": i + 1, "text": f"{name} step {i + 1}", "where": landmark} for i in range(steps)],
        "choices": [],
        "rewards": [],
        "outcome_summary": "SECRET OUTCOME",
    }


MISSIONS = [
    mission("mission.start", "First Light", "prologue"),
    mission("mission.forge-quest", "Hammer Time", "act1", requires=["mission.start"], unlocks=["building.forge"]),
    mission("mission.hunt-1", "Hunt One", "act1", "target", requires=["mission.start"], level=5, board="The Masks", target="target.masked", steps=3),
    mission("mission.hunt-2", "Hunt Two", "act1", "target", requires=["mission.hunt-1"], level=8, board="The Masks", target="target.masked"),
    mission("mission.side-a", "Lost Goat", "act1", "side", requires=["mission.start"], level=3, board="People of Alpha"),
    mission("mission.far", "Far Errand", "act1", "side", requires=["mission.start"], level=30, region="region.beta", board="People of Beta"),
    mission("mission.act2-boss", "Big Boss", "act2", "target", level=20, board="The Masks"),
    mission("mission.act2-door", "Open Door", "act2", requires=["mission.hunt-2"], level=10),
    mission("mission.dojo-a", "Dojo Path", "act1", "side", requires=["mission.start"], unlocks=["building.dojo"], board="People of Alpha"),
    mission("mission.dojo-late", "Dojo Late", "act2", requires=["mission.act2-door"], unlocks=["building.dojo"]),
    mission("mission.act2-forge", "Smith Road", "act2", requires=["mission.forge-quest"], level=12),
]

ENTITIES = [
    {"id": "region.alpha", "kind": "region", "name": "Alpha Vale", "initial_level": 1, "landmarks": ["Old Mill", "Alpha Town"]},
    {"id": "region.beta", "kind": "region", "name": "Beta Coast", "initial_level": 20, "landmarks": ["Beta Port"]},
    {"id": "building.forge", "kind": "building", "name": "Forge", "voice_summary": "A forge.", "tiers": [{"tier": 1, "cost": {"crops": 10, "wood": 10, "minerals": 0, "mon": 0}}, {"tier": 2, "cost": {"crops": 100, "wood": 80, "minerals": 20, "mon": 0}, "effect": "Better gear"}]},
    {"id": "building.dojo", "kind": "building", "name": "Dojo", "voice_summary": "A dojo.", "tiers": []},
    {"id": "target.masked", "kind": "target", "name": "The Masked", "masked_label": "The Masked", "identity": "SECRET IDENTITY", "mission_ids": ["mission.hunt-1", "mission.hunt-2"], "voice_summary": "SECRET TARGET SUMMARY"},
]

PLACES = [
    {"id": "place.alpha-castle", "kind": "castle", "name": "Alpha Castle", "location": {"region_id": "region.alpha", "landmark": "Alpha Town"}, "recommended_level": 6, "daisho_count": 2, "legendary_reward": {"name": "Sword", "kind": "katana"}, "resources": [{"resource_id": "resource.wood", "method": "loot", "note": "Loose wood"}], "access_tips": ["Climb the east wall."], "voice_summary": "A castle.", "sources": [], "guide_url": None},
    {"id": "place.beta-castle", "kind": "castle", "name": "Beta Castle", "location": {"region_id": "region.beta", "landmark": "Beta Port"}, "recommended_level": 25, "daisho_count": 3, "legendary_reward": None, "resources": [], "access_tips": [], "voice_summary": "Another castle.", "sources": [], "guide_url": None},
]

STAGES = [
    {"id": "stage.01-start", "kind": "stage", "applies_when": {"completed_all": ["mission.start"]}, "exit_when": {"completed_all": ["mission.hunt-2"]}, "actions": [{"priority": 1, "subject_id": "target.masked"}, {"priority": 2, "subject_id": "mission.side-a"}]},
    {"id": "stage.02-act2", "kind": "stage", "applies_when": {"completed_all": ["mission.hunt-2"]}, "exit_when": {"completed_all": ["mission.act2-door"]}, "actions": [{"priority": 1, "subject_id": "mission.act2-door"}]},
]


STORY_MD = """# Made-up story

This file is spoiler-gated.

{"beat_id": "beat.one", "reveal_after": ["mission.start"]}
The first light rose over the Old Mill.

{"beat_id": "beat.two", "reveal_after": ["mission.hunt-2"]}
Lord Kurogane waited behind the mask, and Secret Identity fell.
"""

BEATS = [
    {"id": "beat.one", "kind": "beat", "reveal_after": ["mission.start"], "text": "The first light rose."},
    {"id": "beat.two", "kind": "beat", "reveal_after": ["mission.hunt-2"], "text": "Lord Kurogane waited behind the mask."},
]


def _edges():
    out = []
    for m in MISSIONS:
        for r in m["requires_all"]:
            out.append({"from": r, "to": m["id"], "type": "requires_all", "strength": "verified", "source_file": "x"})
        for u in m["unlocks"]:
            out.append({"from": m["id"], "to": u, "type": "unlocks", "strength": "verified", "source_file": "x"})
    return out


def write_kb(root: Path) -> Path:
    data = root / "data"
    for sub, recs in (("missions", MISSIONS), ("entities", ENTITIES), ("places", PLACES), ("progression", STAGES)):
        (data / sub).mkdir(parents=True, exist_ok=True)
        (data / sub / "all.json").write_text(json.dumps({"schema_version": "1.0", "file": sub, "records": recs}))
    (data / "unlocks.json").write_text(json.dumps({"schema_version": "1.0", "edges": _edges(), "pending": []}))
    (root / "story" / "beats").mkdir(parents=True, exist_ok=True)
    (root / "story" / "01-act-1.md").write_text(STORY_MD)
    (root / "story" / "beats" / "act1.json").write_text(json.dumps({"records": BEATS}))
    return root


@pytest.fixture
def kb(tmp_path) -> KnowledgeBase:
    return KnowledgeBase.load(write_kb(tmp_path / "kb"))


@pytest.fixture
def store(tmp_path) -> Store:
    s = Store(tmp_path / "test.db")
    yield s
    s.close_session()
