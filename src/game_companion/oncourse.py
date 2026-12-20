"""The on-course check: on course, off course, or unknown.

Unknown whenever the tracker does not show the goal, no distance is printed,
the game is in a menu or cutscene, or John is in free roam. Otherwise the
compass distance is judged over the last few minutes, not frame by frame: a
path around a wall raises it for a while, so only a sustained rise counts.
"""

from __future__ import annotations

from dataclasses import dataclass

WINDOW_S = 180  # judge the trend over this many seconds
RISE_M = 60  # a rise this large ...
RISE_FRAC = 0.25  # ... and this large a share of the starting distance means off course
CLOSE_M = 40  # within this distance, John is there
GAP_S = 45  # no reading for this long means the state is unknown


@dataclass
class Point:
    ts: float
    state: str  # on | off | unknown


def judge(readings: list[dict], goal_id: str | None, ts: float, match_fn) -> str:
    """State at time ts from readings (oldest first) up to ts.

    Each reading is {"ts", "screen", "tracker_title", "compass_distance_m"}.
    match_fn maps a tracker title to a mission id.
    """
    if not goal_id or goal_id == "roam":
        return "unknown"
    window = [r for r in readings if ts - WINDOW_S <= r["ts"] <= ts]
    if not window:
        return "unknown"
    last = window[-1]
    if last.get("screen") != "gameplay" or match_fn(last.get("tracker_title")) != goal_id:
        return "unknown"
    if last.get("compass_distance_m") is None:
        return "unknown"
    pts = [
        (r["ts"], r["compass_distance_m"])
        for r in window
        if r.get("screen") == "gameplay"
        and r.get("compass_distance_m") is not None
        and match_fn(r.get("tracker_title")) == goal_id
    ]
    if not pts:
        return "unknown"
    d_now = pts[-1][1]
    if d_now <= CLOSE_M:
        return "on"
    d_min = min(d for _, d in pts)
    rise = d_now - d_min
    if len(pts) >= 3 and rise >= RISE_M and rise >= RISE_FRAC * max(d_min, 1):
        # Sustained: the rise holds across the last two points, not a single spike.
        if pts[-2][1] - d_min >= RISE_M * 0.5:
            return "off"
    return "on"


def timeline(readings: list[dict], goal_events: list[dict], match_fn, now: float) -> list[Point]:
    """One point per reading, judged against the goal in force at that moment."""
    pts: list[Point] = []
    goals = sorted(goal_events, key=lambda e: e["ts"])
    gi, goal, left = 0, None, 0
    for i, r in enumerate(readings):
        while gi < len(goals) and goals[gi]["ts"] <= r["ts"]:
            goal = goals[gi].get("goal_id")
            gi += 1
        while readings[left]["ts"] < r["ts"] - WINDOW_S:
            left += 1
        pts.append(Point(r["ts"], judge(readings[left : i + 1], goal, r["ts"], match_fn)))
    return pts


def segments(points: list[Point], start: float, now: float, fmt_clock) -> list[dict]:
    """Merge points into the time bar's segments, in minutes."""
    if not points:
        return [{"min": round((now - start) / 60, 1), "state": "unknown", "label": "No readings yet"}] if now - start > 30 else []
    # A reading's state holds until the next reading, or for GAP_S at most; past that it is unknown.
    spans: list[tuple[str, float, float]] = []
    if points[0].ts - start > GAP_S:
        spans.append(("unknown", start, points[0].ts))
    for i, p in enumerate(points):
        end = points[i + 1].ts if i + 1 < len(points) else now
        held = min(end, p.ts + GAP_S)
        spans.append((p.state, p.ts if spans or p.ts - start > GAP_S else start, held))
        if end > held:
            spans.append(("unknown", held, end))
    segs: list[dict] = []
    for state, a, b in spans:
        if segs and segs[-1]["state"] == state:
            segs[-1]["_b"] = b
        else:
            segs.append({"state": state, "_a": a, "_b": b})
    out = []
    for sg in segs:
        d = _seg(sg["state"], sg["_a"], sg["_b"], fmt_clock)
        if d["min"] > 0:
            out.append(d)
    return out


LABEL = {"on": "on course", "off": "off course", "unknown": "goal not in view"}


def _seg(state: str, a: float, b: float, fmt_clock) -> dict:
    mins = round((b - a) / 60, 1)
    return {"min": mins, "state": state, "label": f"{fmt_clock(a)} to {fmt_clock(b)}, {LABEL[state]}"}
