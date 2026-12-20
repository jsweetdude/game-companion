"""Which objectives are open, and in what order.

Inputs: John's completed missions, his level and region, his chosen goal,
the unlock graph (each record's requires_all / requires_any) and the twelve
priority stages. Output: every mission's status and a ranked list of the
open ones, each with a short reason. No model is involved.

Rules, in order:
1. A mission is open when it is not complete, every requires_all mission is
   complete, at least one requires_any mission is complete (if it lists any),
   and its act has been reached. A later-act mission whose own requirements
   are met and non-empty is open regardless of the act.
2. The current priority stage is the first stage whose exit condition is not
   yet met. Its actions, in their own priority order, rank first.
3. Then main and target missions of the current act, then everything else,
   with a penalty for each level above John's and for being in another region.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .kb import KnowledgeBase, act_rank

# Rough play time per mission, minutes, used only by "Plan my time".
PER_STEP_MIN = 5
MIN_MIN, MAX_MIN = 10, 60
PLACE_MIN = {"castle": 40, "fort": 25, "palace": 45, "garrison": 25}

FAR_ABOVE = 6  # levels above John at which an objective is dimmed as "later"


@dataclass
class Ranked:
    id: str
    score: float
    why: str
    stage_action: bool = False


@dataclass
class Plan:
    """Everything the dashboard's ordering needs, computed in one pass."""

    completed: set[str]
    open: set[str]
    act: int
    stage: dict | None
    ranked: list[Ranked] = field(default_factory=list)

    def rank_ids(self) -> list[str]:
        return [r.id for r in self.ranked]


def is_done(kb: KnowledgeBase, progress: dict, rid: str) -> bool:
    completed = set(progress.get("completed", []))
    if rid in completed:
        return True
    rec = kb.get(rid)
    if not rec:
        return False
    if rec.get("kind") == "target":
        mids = rec.get("mission_ids") or []
        return bool(mids) and all(m in completed for m in mids)
    if rid.startswith("building."):
        return rid in set(progress.get("buildings", []))
    if rid.startswith("ally."):
        return rid in set(progress.get("allies", []))
    if rid.startswith("place."):
        return rid in set(progress.get("places_done", []))
    return False


def current_act(kb: KnowledgeBase, completed: set[str]) -> int:
    ranks = [act_rank(kb.missions[m]["story_point"]["act"]) for m in completed if m in kb.missions]
    ranks = [r for r in ranks if r is not None]
    return max(ranks) if ranks else 0


def is_open(kb: KnowledgeBase, mid: str, progress: dict, act: int) -> bool:
    """Open when every requirement is done. A requirement the program cannot
    observe, or one with no record, counts as not done: hiding an objective
    is safer than opening a spoiler."""
    m = kb.missions.get(mid)
    if not m or is_done(kb, progress, mid) or m.get("kind") == "system":
        return False
    req_all = list(m.get("requires_all") or [])
    req_any = list(m.get("requires_any") or [])
    if any(not is_done(kb, progress, r) for r in req_all):
        return False
    if req_any and not any(is_done(kb, progress, r) for r in req_any):
        return False
    rank = act_rank(m["story_point"]["act"])
    if rank is not None and rank > act:
        # A later act opens only through its own requirements, and only on
        # completions John or two matching signals confirmed, never on inference.
        # An old save with no confirmed list counts its completions as confirmed for opening
        # missions; story, outcomes and identities stay strict (see spoilers.Gate).
        confirmed = set(progress["confirmed"]) if "confirmed" in progress else set(progress.get("completed", []))
        mission_reqs = [r for r in req_all if r in kb.missions]
        if not mission_reqs or not all(r in confirmed for r in mission_reqs):
            return False
    return True


def active_stages(kb: KnowledgeBase, progress: dict) -> list[dict]:
    """Every stage whose entry is met and whose exit is not, in story order.

    Stages overlap: the Hideout's first upgrades run alongside the first hunts.
    A stage with no exit condition stays active until a later stage is entered.
    """
    entered = [
        st for st in kb.stages if all(is_done(kb, progress, x) for x in (st.get("applies_when") or {}).get("completed_all") or [])
    ]
    out = []
    for i, st in enumerate(entered):
        exit_ids = (st.get("exit_when") or {}).get("completed_all") or []
        if exit_ids:
            if not all(is_done(kb, progress, x) for x in exit_ids):
                out.append(st)
        elif i == len(entered) - 1:
            out.append(st)
    return out


def current_stage(kb: KnowledgeBase, progress: dict) -> dict | None:
    stages = active_stages(kb, progress)
    return stages[0] if stages else None


def mission_minutes(m: dict) -> int:
    steps = len(m.get("steps") or [])
    return max(MIN_MIN, min(MAX_MIN, PER_STEP_MIN * max(steps, 2)))


def place_minutes(p: dict) -> int:
    return PLACE_MIN.get(p.get("kind", ""), 20)


def level_gap(level: int | None, player_level: int | None) -> int | None:
    if level is None or player_level is None:
        return None
    return level - player_level


def plan(kb: KnowledgeBase, progress: dict) -> Plan:
    completed = set(progress.get("completed", []))
    act = current_act(kb, completed)
    opened = {mid for mid in kb.missions if is_open(kb, mid, progress, act)}
    stages = active_stages(kb, progress)
    stage = stages[0] if stages else None
    player_level = progress.get("level")
    region = progress.get("region")

    ranked: dict[str, Ranked] = {}

    # Stage actions first: earlier stages before later ones, each in its own priority order.
    for si, st in enumerate(stages):
        for a in sorted(st.get("actions") or [], key=lambda a: a.get("priority", 99)):
            for mid in _missions_for_subject(kb, a.get("subject_id")):
                if mid in opened and mid not in ranked:
                    m = kb.missions[mid]
                    gap = level_gap(m.get("recommended_level"), player_level)
                    if gap is not None and gap >= FAR_ABOVE:
                        continue  # far above John: ranked with the rest, as "later"
                    ranked[mid] = Ranked(mid, si * 20 + a.get("priority", 19), _why_stage(kb, mid), stage_action=True)

    for mid in opened:
        if mid in ranked:
            continue
        m = kb.missions[mid]
        base = 100 if is_main_story(m) else 200
        if m["story_point"]["act"] in ("free", "none"):
            base = 300
        gap = level_gap(m.get("recommended_level"), player_level)
        score = base + (max(gap, 0) * 10 if gap is not None else 5)
        if region and (m.get("location") or {}).get("region_id") not in (None, region):
            score += 40
        ranked[mid] = Ranked(mid, score, _why(kb, m, gap))

    ordered = sorted(ranked.values(), key=lambda r: (r.score, kb.missions[r.id]["name"]))
    return Plan(completed=completed, open=opened, act=act, stage=stage, ranked=ordered)


def is_main_story(m: dict) -> bool:
    """Campaign missions and the hunts for the twelve masked targets; not minor boards."""
    if act_rank(m["story_point"]["act"]) is None:
        return False
    return m["kind"] == "main" or bool(m.get("target_id"))


def _missions_for_subject(kb: KnowledgeBase, sid: str | None) -> list[str]:
    if not sid:
        return []
    if sid in kb.missions:
        return [sid]
    rec = kb.entities.get(sid)
    if rec and rec.get("kind") == "target":
        return list(rec.get("mission_ids") or [])
    if rec and rec.get("kind") == "ally":
        return list(rec.get("recruit_mission_ids") or [])
    return []


def _why_stage(kb: KnowledgeBase, mid: str) -> str:
    m = kb.missions[mid]
    if m["kind"] == "target":
        return "Next on the main hunt"
    if m["kind"] == "main":
        return "Moves the story on"
    if m["kind"] == "ally":
        return "Recruits an ally"
    return "Recommended for this stretch"


def _why(kb: KnowledgeBase, m: dict, gap: int | None) -> str:
    if gap is not None and gap >= FAR_ABOVE:
        return f"Level {m.get('recommended_level')}: come back later"
    kind = m["kind"]
    if is_main_story(m):
        return "Main story"
    if kind == "target":
        return "A target on a side board"
    if kind == "ally":
        return "Recruits an ally"
    if kind == "board":
        return "Opens a board's next lead"
    if m["story_point"]["act"] == "free":
        return "A free update quest"
    return "A side story"
