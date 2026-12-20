"""John's progress: what is complete, and what can be safely inferred.

Progress gates spoilers, so it only grows on evidence:
- a mission John or a confirmed completion names;
- every mission that mission requires (requires_all, followed back);
- a mission whose verified unlock is already in hand, such as Way of the
  Blacksmith when the Forge is built.
Anything weaker stays pending until John confirms it.
"""

from __future__ import annotations

from collections import defaultdict

from .kb import KnowledgeBase, act_rank


def confirmed_of(progress: dict) -> set[str]:
    """Completions John or two signals confirmed. An empty list means none, never 'all of them'."""
    return set(progress.get("confirmed") or []) if "confirmed" in progress else set()


def _act(kb: KnowledgeBase, mid: str) -> int | None:
    m = kb.missions.get(mid)
    return act_rank(m["story_point"]["act"]) if m else None


def infer_completed(kb: KnowledgeBase, progress: dict) -> tuple[set[str], list[tuple[str, str]]]:
    """The completed set plus what it implies, with a reason for each inference.

    Two guards keep a wrong inference from opening spoilers: an unlock counts
    only when it is the one recorded way to get that thing, and nothing is
    inferred from a later act than the latest mission John has confirmed.
    """
    stated = confirmed_of(progress) if "confirmed" in progress else set(progress.get("completed", []))
    done = set(stated)
    acts = [a for a in (_act(kb, m) for m in stated) if a is not None]
    act_cap = max(acts) if acts else 0
    have = done | set(progress.get("buildings", [])) | set(progress.get("allies", []))
    sources: dict[str, list[dict]] = defaultdict(list)
    for e in kb.edges:
        if e["type"] == "unlocks":
            sources[e["to"]].append(e)

    def within_cap(mid: str) -> bool:
        a = _act(kb, mid)
        return a is None or a <= act_cap

    inferred: list[tuple[str, str]] = []
    changed = True
    while changed:
        changed = False
        # A verified, sole unlock: if A is the only way to get B and B is in hand, A is complete.
        for target in list(have):
            edges = sources.get(target, [])
            if len(edges) != 1:
                continue
            e = edges[0]
            src = e["from"]
            if e["strength"] == "verified" and src in kb.missions and src not in done and within_cap(src):
                done.add(src)
                have.add(src)
                inferred.append((src, f"the only way to {target}, which you have"))
                changed = True
        # Requirements: everything a completed mission requires is complete.
        for mid in list(done):
            for pre in kb.requires_all_ancestors(mid):
                if pre not in done and within_cap(pre):
                    done.add(pre)
                    have.add(pre)
                    inferred.append((pre, f"required before {mid}"))
                    changed = True
    return done, inferred


def mark_done(kb: KnowledgeBase, progress: dict, ids: list[str]) -> tuple[dict, list[tuple[str, str]]]:
    """Record confirmed completions, then recompute what they imply.

    `confirmed` keeps the provenance: only these may open a later act.
    """
    p = dict(progress)
    base = confirmed_of(p)
    p["confirmed"] = sorted(base | {i for i in ids if i in kb.missions})
    done, inferred = infer_completed(kb, p)
    p["completed"] = sorted(done)
    p["pending"] = [x for x in p.get("pending", []) if x not in done]
    return p, inferred
