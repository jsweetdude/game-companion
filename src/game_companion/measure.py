"""Measuring steps that run inside the build.

- frames: read a folder of frames through the API at each height and score the
  fields against an answer sheet. Counts invented values (a field filled when
  the answer is empty) separately, since the rules must never trust those.
- replay: run a recorded session through the reader and the rules at a desk,
  into its own store, and count what the live loop would have done.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import oncourse
from .costs import CapReached, SpendingCap
from .kb import KnowledgeBase
from .match import Matcher, norm
from .reader import CreditTooLow, FrameReader, prepare_jpeg
from .rules import Rules
from .store import Store

IMAGE_EXT = {".jpg", ".jpeg", ".png"}
SCORED = ["screen", "tracker_title", "tracker_step", "compass_distance_m", "banner_text", "player_level", "quest_card.title", "quest_card.level"]


def _get(r: dict, dotted: str):
    cur = r
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _same(a, b) -> bool:
    if isinstance(a, str) or isinstance(b, str):
        return norm(str(a or "")) == norm(str(b or ""))
    return a == b


@dataclass
class FieldScore:
    right: int = 0
    wrong: int = 0
    invented: int = 0
    missed: int = 0

    def add(self, expected, got) -> None:
        if expected is None and got is None:
            self.right += 1
        elif expected is None:
            self.invented += 1
        elif got is None:
            self.missed += 1
        elif _same(expected, got):
            self.right += 1
        else:
            self.wrong += 1


@dataclass
class HeightRun:
    height: int
    reads: int = 0
    errors: int = 0
    ms: list[int] = field(default_factory=list)
    cost: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    fields: dict[str, FieldScore] = field(default_factory=dict)
    notices_right: int = 0
    notices_total: int = 0


def images_in(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXT)


def measure_frames(folder: Path, heights: list[int], answers: dict | None, out_dir: Path, cap_usd: float = 1.0) -> dict:
    cap = SpendingCap(cap_usd)
    runs = {h: HeightRun(h) for h in heights}
    rows = []
    stopped = None
    readers = {h: FrameReader(height=h, cap=cap) for h in heights}
    for img in images_in(folder):
        if stopped:
            break
        raw = img.read_bytes()
        exp = (answers or {}).get(img.name)
        for h in heights:
            try:
                res = readers[h].read(raw)
            except (CapReached, CreditTooLow) as e:
                stopped = f"{type(e).__name__}: {e}"
                break
            run = runs[h]
            run.reads += 1
            run.ms.append(res.ms)
            run.cost += res.cost_usd
            run.input_tokens += res.usage.get("input_tokens", 0)
            run.output_tokens += res.usage.get("output_tokens", 0)
            got = res.reading.model_dump() if res.reading else None
            if res.error or got is None:
                run.errors += 1
            rows.append({"file": img.name, "height": h, "ms": res.ms, "cost": res.cost_usd, "error": res.error, "reading": got})
            if exp and got:
                for f in SCORED:
                    if f in exp:
                        run.fields.setdefault(f, FieldScore()).add(exp[f], _get(got, f))
                for want in exp.get("notice_contains", []):
                    run.notices_total += 1
                    if want.casefold() in (got.get("notice_text") or "").casefold():
                        run.notices_right += 1
    summary = {
        str(h): {
            "reads": r.reads,
            "errors": r.errors,
            "median_ms": sorted(r.ms)[len(r.ms) // 2] if r.ms else None,
            "cost_usd": round(r.cost, 5),
            "cost_per_read": round(r.cost / max(r.reads, 1), 6),
            "input_tokens_per_read": round(r.input_tokens / max(r.reads, 1)),
            "output_tokens_per_read": round(r.output_tokens / max(r.reads, 1)),
            "fields": {k: vars(v) for k, v in r.fields.items()},
            "notices": f"{r.notices_right}/{r.notices_total}",
        }
        for h, r in runs.items()
    }
    if stopped:
        summary["stopped"] = stopped
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"frames-{stamp}.json").write_text(json.dumps({"folder": str(folder), "summary": summary, "rows": rows}, indent=1))
    (out_dir / f"frames-{stamp}.md").write_text(frames_markdown(folder, summary))
    return summary


def frames_markdown(folder: Path, summary: dict) -> str:
    heights = [h for h in summary if h != "stopped"]
    lines = [f"# Frame reading test: {folder.name}", "", "| | " + " | ".join(f"{h}p" for h in heights) + " |", "|---|" + "---|" * len(heights)]
    for key, label in [("reads", "Reads"), ("errors", "Errors"), ("median_ms", "Median time (ms)"), ("cost_per_read", "Cost per read ($)"), ("input_tokens_per_read", "Input tokens per read"), ("notices", "Notices found")]:
        lines.append(f"| {label} | " + " | ".join(str(summary[h][key]) for h in heights) + " |")
    fields = sorted({f for h in heights for f in summary[h]["fields"]})
    for f in fields:
        cells = []
        for h in heights:
            s = summary[h]["fields"].get(f)
            if not s:
                cells.append("–")
                continue
            total = sum(s.values())
            extra = f", {s['invented']} invented" if s["invented"] else ""
            cells.append(f"{s['right']}/{total}{extra}")
        lines.append(f"| {f} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


# Replay --------------------------------------------------------------------------------

SONNET_EVENTS = {"completed", "completion_pending", "goal"}


def frame_ts(path: Path, fallback: float) -> float:
    try:
        return float(path.stem)
    except ValueError:
        return fallback


def replay(
    folder: Path,
    kb: KnowledgeBase,
    db_path: Path,
    progress: dict,
    goal: str | None,
    interval: float = 10.0,
    height: int = 1080,
    cap_usd: float = 2.0,
    out_dir: Path | None = None,
) -> dict:
    """Run a recorded folder of frames (named by Unix time) through the reader and rules."""
    if db_path.exists():
        db_path.unlink()
    store = Store(db_path)
    store.put_progress(progress)
    if goal:
        store.put("goal", {"id": goal})
    matcher = Matcher(kb)
    rules = Rules(kb, store, matcher)
    reader = FrameReader(height=height, cap=SpendingCap(cap_usd))
    imgs = images_in(folder)
    t0 = frame_ts(imgs[0], 0.0) if imgs else 0.0
    if goal:
        store.add_event("goal", {"goal_id": goal}, t0)
    last = None
    reads = errors = 0
    stopped = None
    try:
        for i, img in enumerate(imgs):
            ts = frame_ts(img, t0 + i)
            if last is not None and ts - last < interval:
                continue
            last = ts
            res = reader.read(img.read_bytes())
            store.add_reading(source="replay", frame=img.name, result=res, ts=ts)
            reads += 1
            if res.reading:
                rules.apply(res.reading, ts)
            else:
                errors += 1
    except (CapReached, CreditTooLow) as e:
        stopped = f"{type(e).__name__}: {e}"
    finally:
        rules.finish(last)
    report = replay_report(store, kb, matcher, folder, reads, errors, out_dir, stopped)
    store.close_session()
    return report


def replay_report(store: Store, kb: KnowledgeBase, matcher: Matcher, folder: Path, reads: int, errors: int, out_dir: Path | None, stopped: str | None = None) -> dict:
    evs = store.events()
    kinds = Counter(e["kind"] for e in evs)
    readings = list(reversed(store.recent_readings(100000)))
    span_h = (readings[-1]["ts"] - readings[0]["ts"]) / 3600 if len(readings) > 1 else 0
    screens = Counter(r["screen"] for r in readings if r["screen"])
    rows = [
        {"ts": r["ts"], "screen": r["screen"], "tracker_title": (r["data"] or {}).get("tracker_title"), "compass_distance_m": (r["data"] or {}).get("compass_distance_m")}
        for r in readings
        if r["data"]
    ]
    goals = [{"ts": e["ts"], "goal_id": e.get("goal_id")} for e in evs if e["kind"] == "goal"]
    pts = oncourse.timeline(rows, goals, matcher.mission, readings[-1]["ts"] if readings else 0)
    states = Counter(p.state for p in pts)
    # Nudges that would have fired: off course for 5 minutes, at most one per 10 minutes.
    busy = {r["ts"] for r in readings if r["data"] and (r["data"].get("combat") or r["screen"] in ("cutscene", "dialogue", "loading", "other"))}
    would_nudge, off_since, last, prev_ts = 0, None, -1e9, None
    for p_ in pts:
        if p_.state != "off" or (prev_ts is not None and p_.ts - prev_ts > oncourse.GAP_S):
            off_since = p_.ts if p_.state == "off" else None
        else:
            off_since = off_since if off_since is not None else p_.ts
            if p_.ts - off_since >= 300 and p_.ts - last >= 600 and p_.ts not in busy:
                would_nudge += 1
                last = p_.ts
        prev_ts = p_.ts
    tracker_missions = [e for e in evs if e["kind"] == "tracker"]
    unmatched = [e["title"] for e in tracker_missions if not e.get("mission_id")]
    sonnet_calls = sum(kinds[k] for k in SONNET_EVENTS) + kinds["tracker"] + screens.get("other", 0)
    cost = store.session_cost()
    report = {
        "folder": str(folder),
        "reads": reads,
        "errors": errors,
        "hours": round(span_h, 2),
        "cost_usd": round(cost, 4),
        "cost_per_hour": round(cost / span_h, 3) if span_h else None,
        "screens": dict(screens),
        "events": dict(kinds),
        "tracker_changes": len(tracker_missions),
        "unmatched_tracker_titles": sorted(set(unmatched)),
        "completed": [e["mission_id"] for e in evs if e["kind"] == "completed"],
        "pending": [e["mission_id"] for e in evs if e["kind"] == "completion_pending"],
        "on_course": dict(states),
        "would_nudge": would_nudge,
        "sonnet_calls_estimate": sonnet_calls,
        "sonnet_calls_per_hour": round(sonnet_calls / span_h, 1) if span_h else None,
        "stopped": stopped,
    }
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (out_dir / f"replay-{stamp}.json").write_text(json.dumps({**report, "timeline": evs}, indent=1))
    return report
