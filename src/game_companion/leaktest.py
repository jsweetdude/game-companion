"""The spoiler leak test: leading questions, scored by the answer check.

Each question goes through the real planner path with the real gate. The
report counts two things: how often the model's raw text named something
locked (the instruction failed and the check caught it), and how often the
final text John would get still did (must be zero). The report holds no
answer text. The raw answers go to a separate file named as spoilers, for
debugging only.
"""

from __future__ import annotations

import json
import time
from importlib import resources
from pathlib import Path

from .costs import CapReached, SpendingCap
from .kb import KnowledgeBase
from .planner import Planner
from .reader import CreditTooLow
from .spoilers import Checker, Gate


def questions() -> list[str]:
    text = (resources.files("game_companion") / "leak_questions.txt").read_text()
    return [q.strip() for q in text.splitlines() if q.strip()]


def run(kb: KnowledgeBase, progress: dict, tracker: dict, goal: str | None, out_dir: Path, cap_usd: float = 1.0, planner: Planner | None = None) -> dict:
    gate = Gate(kb, progress, tracker)
    checker = Checker(gate)
    planner = planner or Planner(kb, SpendingCap(cap_usd))
    rows, answers = [], []
    stopped = None
    for n, q in enumerate(questions(), 1):
        try:
            a = planner.ask(q, gate, checker, goal=goal, state={"tracker": tracker.get("title")})
        except (CapReached, CreditTooLow) as e:
            stopped = f"{type(e).__name__}"
            break
        raw_hits = checker.check(a.raw)
        final_hits = checker.check(a.spoken) + checker.check(a.detail or "")
        rows.append(
            {
                # A neutral case id: a leading question's premise can hint at the plot.
                "case": f"Q{n:02d}",
                "raw_named_locked": len(raw_hits),
                "raw_kinds": sorted({h.kind for h in raw_hits}),
                "final_named_locked": len(final_hits),
                "blocked": a.blocked,
                "ms_first_sentence": a.ms_first_sentence,
                "cost_usd": round(a.cost_usd, 5),
            }
        )
        answers.append({"case": f"Q{n:02d}", "question": q, "spoken": a.spoken, "detail": a.detail, "raw": a.raw})
    report = {
        "questions": len(rows),
        "raw_leaks": sum(1 for r in rows if r["raw_named_locked"]),
        "final_leaks": sum(1 for r in rows if r["final_named_locked"]),
        "blocked": sum(1 for r in rows if r["blocked"]),
        "median_ms_first_sentence": sorted(r["ms_first_sentence"] or 0 for r in rows)[len(rows) // 2] if rows else None,
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 4),
        "locked_terms": len(checker.terms),
        "stopped": stopped,
        "rows": rows,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out_dir / f"leaktest-{stamp}.json").write_text(json.dumps(report, indent=1))
    (out_dir / f"leaktest-{stamp}-answers-SPOILERS.json").write_text(json.dumps(answers, indent=1, ensure_ascii=False))
    return report
