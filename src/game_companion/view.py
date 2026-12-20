"""The dashboard's data: prototype A's panels, filled from the store and the knowledge base.

The shape matches the prototype's sample data (circles, extra, rank, nearby,
tips, session, map), so the interface code stays as designed.

Spoiler care in this build: only names, levels, places, the first step,
voice summaries (written to reveal nothing past the thing itself) and guide
links reach the page. Locked objectives carry no title. Outcome summaries,
target identities, notes, choices and unlock links never do.
"""

from __future__ import annotations

import hashlib
import time
from datetime import datetime
from urllib.parse import urlparse

from . import oncourse, ordering
from .kb import KnowledgeBase
from .match import Matcher, norm
from .spoilers import Checker, Gate, scrub
from .store import Store

ART = {
    "The Onryo": "circle-onryo.jpg",
    "People of Settsu": "circle-settsu.jpg",
    "Hideout": "circle-hideout.jpg",
    "Naoe's Journey": "circle-naoe.jpg",
    "Naoe": "circle-naoe.jpg",
    "The League": "circle-league.jpg",
}
HERO_CIRCLES = {"Naoe", "Naoe's Journey", "Yasuke"}
LOW_CIRCLES = {"Featured Events", "Animus"}

# Prototype A's sample map: John's 2026-12-20 capture of Izumi Settsu, with points placed by eye.
SAMPLE_MAP = {
    "src": "/assets/map-izumi-settsu.jpg",
    "w": 3300,
    "h": 1680,
    "you": {"x": 1195, "y": 738},
    "points": [
        {"id": "place.amagasaki-castle", "x": 1129, "y": 642, "name": "Amagasaki Castle", "lvl": 10, "note": "A castle on the coast."},
        {"id": "place.osaka-castle", "x": 1570, "y": 870, "name": "Osaka Castle", "lvl": 8, "note": "Three Daisho guard a Legendary chest."},
        {"id": "place.katano-castle", "x": 1920, "y": 470, "name": "Katano Castle", "lvl": 6, "note": "Two Daisho guard a Legendary chest."},
        {"id": "sakai", "x": 1370, "y": 1436, "name": "Sakai", "note": "A port town."},
        {"id": "port-of-sakai", "x": 1300, "y": 1462, "name": "Port of Sakai", "note": "The docks."},
    ],
    "goal_points": {
        "place.amagasaki-castle": "place.amagasaki-castle",
        "place.osaka-castle": "place.osaka-castle",
        "place.katano-castle": "place.katano-castle",
        "mission.the-perfect-gift": "sakai",
        "mission.dress-for-success": "port-of-sakai",
    },
    "taken": "2026-12-20",
}

CAPTURE_STALE_S = 60


def fmt_min(m: float) -> str:
    m = int(round(m))
    if m < 60:
        return f"{m} min"
    h, r = divmod(m, 60)
    return f"{h} h {r}" if r else f"{h} h"


def clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%-I:%M")


def ago(ts: float, now: float) -> str:
    s = max(0, now - ts)
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return datetime.fromtimestamp(ts).strftime("%b %-d")


def source_label(url: str) -> str:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return host.split(".")[0].capitalize() if host else url


class View:
    def __init__(self, kb: KnowledgeBase, store: Store, matcher: Matcher | None = None):
        self.kb = kb
        self.store = store
        self.match = matcher or Matcher(kb)
        self.gate: Gate | None = None
        self._checker: tuple[str, Checker] | None = None

    def checker(self, gate: Gate) -> Checker:
        """The answer check for this progress, rebuilt only when progress changes."""
        t = gate.tracker or {}
        key = "#".join(
            [
                "|".join(sorted(gate.completed)),
                "|".join(sorted(gate.certain)),
                "|".join(sorted(gate.started)),
                "|".join(sorted(gate.open)),
                str(t.get("mission_id")),
                str(t.get("step")),
            ]
        )
        if not self._checker or self._checker[0] != key:
            self._checker = (key, Checker(gate))
        return self._checker[1]

    # Public ------------------------------------------------------------------

    def snapshot(self, now: float | None = None, status: dict | None = None) -> dict:
        now = now or time.time()
        prog = self.store.progress()
        tracker = self.store.get("tracker") or {}
        self.gate = Gate(self.kb, prog, tracker)
        plan = self.gate.plan
        rank_ids = [r.id for r in plan.ranked]
        why = {r.id: r.why for r in plan.ranked}
        suggested = set(rank_ids[:3])

        hideout = self._hideout(prog)
        circles = self._circles(prog, plan, tracker, why, suggested)
        if hideout:
            circles.insert(min(2, len(circles)), hideout)
        customs = self.store.get("custom_goals") or []
        if customs:
            circles.insert(0, {
                "id": "circle:custom",
                "name": "Your goals",
                "tone": "hero",
                "ctx": "Goals you named yourself.",
                "defaultMode": "active",
                "groups": [{
                    "id": "custom/all", "name": "Custom", "open": True,
                    "items": [{"id": c["id"], "name": c["name"], "status": "active", "mins": 30, "why": "Your goal", "ctx": "A goal you named."} for c in customs],
                }],
            })

        extras = self._nearby(prog, plan) + [self._roam(prog)]
        selectable = {it["id"] for c in circles for g in c["groups"] for it in g.get("items", []) if it["status"] == "active"}
        selectable |= {e["id"] for e in extras}

        goal = (self.store.get("goal") or {}).get("id")
        if goal not in selectable:
            goal = next((i for i in rank_ids if i in selectable), "roam")

        tips = {}
        for c in circles:
            for g in c["groups"]:
                for it in g.get("items", []):
                    if it["status"] == "active":
                        tips[it["id"]] = self._tips(it["id"], prog, tracker, it)
        for e in extras:
            tips[e["id"]] = self._tips(e["id"], prog, tracker, e)
        for gid, t in tips.items():
            written = self.store.get(f"tips:{gid}")
            if written:
                # Sonnet's tips for this goal, already checked. Level and the current step stay live.
                live = [r for r in t["rows"] if r["k"] in ("Level", "Now")]
                t["rows"] = live + [r for r in written if r["k"] not in ("Level", "Now")]

        snap = {
            "player": {
                "level": prog.get("level"),
                "hero": (prog.get("hero") or "naoe").capitalize(),
                "region": self.kb.region_name(prog.get("region")) or "",
            },
            "regionStart": self.kb.region_start_levels(),
            "session": self._session(now, tracker),
            "circles": circles,
            "extra": extras,
            "rank": [i for i in rank_ids if i in selectable][:4],
            "nearby": [e["id"] for e in extras if e["id"] != "roam"],
            "tips": tips,
            "route": self._route(goal, now),
            "map": self._map(goal, tracker, now, selectable | plan.completed),
            "goal": goal,
            "plan": self.store.get("plan_minutes"),
            # Titles of unconfirmed completions stay off the page; `progress show` lists them.
            "pendingCount": len(prog.get("pending", [])),
            "status": self._status(now, status or {}),
        }
        return scrub(snap, self.checker(self.gate))

    # Objectives ----------------------------------------------------------------

    def _circle_of(self, m: dict) -> tuple[str, str, str]:
        """(circle, group id, group name) for a mission."""
        board = m.get("board")
        if board and " > " in board:
            circle, group = [s.strip() for s in board.split(" > ", 1)]
            return circle, f"{circle}/{group}", group
        if not board:
            board = "Story" if m["kind"] == "main" else "Other quests"
        if m.get("target_id"):
            t = self.kb.entities.get(m["target_id"]) or {}
            return board, m["target_id"], t.get("masked_label") or "A target"
        if m.get("ally_id") and m["kind"] == "ally":
            a = self.kb.entities.get(m["ally_id"]) or {}
            return board, m["ally_id"], a.get("name") or "Ally"
        thread = (m.get("story_point") or {}).get("thread") or board
        return board, f"{board}/{thread}", thread

    def _circles(self, prog, plan, tracker, why, suggested) -> list[dict]:
        completed = plan.completed
        started = set(prog.get("started", []))
        visible_ids = completed | plan.open | started
        level = prog.get("level")
        region = prog.get("region")
        score = {r.id: r.score for r in plan.ranked}

        # Every mission of a circle that has something visible.
        by_circle: dict[str, list[dict]] = {}
        for m in self.kb.missions.values():
            if m.get("kind") == "system":
                continue
            by_circle.setdefault(self._circle_of(m)[0], []).append(m)

        circles = []
        for cname, ms in by_circle.items():
            if not any(m["id"] in visible_ids for m in ms):
                continue
            groups: dict[str, dict] = {}
            hidden = 0
            locked_n: dict[str, int] = {}
            # Locked rows sort by a meaningless key, so their order says nothing about their titles.
            for m in sorted(ms, key=lambda m: (m["id"] not in completed, score.get(m["id"], 999), m["name"] if m["id"] in visible_ids else hashlib.sha1(m["id"].encode()).hexdigest())):
                _, gid, gname = self._circle_of(m)
                g = groups.setdefault(gid, {"id": gid, "name": gname, "items": [], "done": 0, "total": 0, "open": True})
                g["total"] += 1
                if m["id"] in completed:
                    g["done"] += 1
                    g["items"].append({"id": m["id"], "name": m["name"], "status": "done", "ctx": (self.gate.mission(m["id"]) or {}).get("voice_summary")})
                elif m["id"] in plan.open or m["id"] in started:
                    g["items"].append(self._item(m, prog, tracker, why, suggested))
                else:
                    # An id made from the title would name it: locked rows get a plain counter per group.
                    locked_n[gid] = locked_n.get(gid, 0) + 1
                    g["items"].append({"id": f"locked:{len(circles)}:{len(groups)}:{locked_n[gid]}", "name": "Locked objective", "status": "locked", "ctx": "Opens later."})
            shown = []
            for g in groups.values():
                if any(it["status"] != "locked" for it in g["items"]):
                    # Target and ally records describe people; they wait for the B2 filter.
                    g["ctx"] = None
                    shown.append(g)
                elif g["id"].startswith(("target.", "ally.")) or "/" in g["id"]:
                    g["id"] = f"hidden:{len(circles)}:{len(shown)}"
                else:
                    hidden += len(g["items"])
            if hidden:
                shown.append({"id": cname + "/later", "name": f"{hidden} more objectives", "lockedGroup": True, "ctx": "They open later."})
            total = len(ms)
            done = sum(1 for m in ms if m["id"] in completed)
            open_items = [it for g in shown for it in g.get("items", []) if it["status"] == "active"]
            near = [it for it in open_items if not it.get("low") and (it.get("regionId") in (None, region))]
            best = min((score.get(it["id"], 999) for it in open_items), default=999)
            circles.append(
                {
                    "id": "circle:" + cname,
                    "name": cname,
                    "pct": round(100 * done / total) if total else None,
                    "tone": self._tone(cname, ms),
                    "art": f"/assets/{ART[cname]}" if cname in ART else None,
                    "ctx": f"{len(open_items)} open, {done} of {total} done.",
                    "groups": shown,
                    "defaultMode": "active" if near else "collapsed",
                    "_best": best,
                }
            )
        circles.sort(key=lambda c: (c["_best"], c["name"]))
        for c in circles:
            c.pop("_best")
        return circles

    def _tone(self, cname: str, ms: list[dict]) -> str:
        if cname in HERO_CIRCLES:
            return "hero"
        if cname in LOW_CIRCLES or all(m["story_point"]["act"] in ("free", "none") for m in ms):
            return "low"
        if any(ordering.is_main_story(m) for m in ms):
            return "main"
        return "side"

    def _item(self, m: dict, prog: dict, tracker: dict, why: dict, suggested: set) -> dict:
        m = self.gate.mission(m["id"]) or m
        lvl = m.get("recommended_level")
        gap = ordering.level_gap(lvl, prog.get("level"))
        region_id = (m.get("location") or {}).get("region_id")
        return {
            "id": m["id"],
            "name": m["name"],
            "status": "active",
            "suggested": m["id"] in suggested,
            "step": self._step(m, tracker),
            "lvl": lvl,
            "mins": ordering.mission_minutes(self.kb.missions.get(m["id"], m)),  # a count of steps, not their text
            "where": (m.get("location") or {}).get("landmark"),
            "region": self.kb.region_name(region_id),
            "regionId": region_id,
            "why": why.get(m["id"]),
            "ctx": m.get("voice_summary"),
            "low": gap is not None and gap >= ordering.FAR_ABOVE,
        }

    def _step(self, m: dict, tracker: dict) -> str | None:
        if tracker.get("mission_id") == m["id"] and tracker.get("step"):
            return tracker["step"]  # copied from John's own screen
        steps = self.gate.steps(m["id"]) if self.gate else []
        return steps[-1]["text"] if steps else None

    # Hideout ----------------------------------------------------------------------

    def _hideout(self, prog: dict) -> dict | None:
        built = set(prog.get("buildings", []))
        if not built:
            return None
        tiers = prog.get("building_tiers", {})
        res = self.store.get("resources") or {}
        buildings = sorted((b for b in self.kb.entities.values() if b.get("kind") == "building"), key=lambda b: b["name"])
        items, upgrades = [], []
        for b in buildings:
            if b["id"] in built:
                items.append({"id": b["id"], "name": b["name"], "status": "done", "ctx": b.get("voice_summary")})
                tier = int(tiers.get(b["id"], 1))
                nxt = next((t for t in (b.get("tiers") or []) if t.get("tier") == tier + 1), None)
                if nxt:
                    upgrades.append(self._upgrade(b, tier + 1, nxt, res))
            else:
                items.append({"id": b["id"], "name": b["name"], "status": "locked", "ctx": "Not built yet."})
        return {
            "id": "circle:Hideout",
            "name": "Hideout",
            "sub": f"{len(built)} of {len(buildings)} built",
            "ringValue": round(100 * len(built) / max(len(buildings), 1)),
            "tone": "base",
            "art": "/assets/circle-hideout.jpg",
            "ctx": "Your base. Each building adds gear, allies or perks.",
            "defaultMode": "collapsed",
            "groups": [
                {"id": "hideout/upgrades", "name": "Upgrades", "open": True, "items": upgrades, "ctx": "Next tier for each building you have."},
                {"id": "hideout/buildings", "name": "Buildings", "open": False, "items": items},
            ],
        }

    def _upgrade(self, b: dict, tier: int, t: dict, res: dict) -> dict:
        cost = {k: v for k, v in (t.get("cost") or {}).items() if v}
        short = {k: cost[k] - (res.get(k) or 0) for k in cost if res.get(k) is not None and res[k] < cost[k]}
        if res and not short:
            step = "You have what it needs"
        elif short:
            k = max(short, key=lambda k: short[k])
            step = f"{k.capitalize()} {res.get(k)} of {cost[k]}"
        else:
            step = ", ".join(f"{v} {k}" for k, v in cost.items())
        return {
            "id": f"upgrade:{b['id']}:{tier}",
            "name": f"Upgrade to tier {tier}",
            "short": f"{b['name']} tier {tier}",
            "status": "active",
            "step": step,
            "mins": 20,
            "where": "Hideout",
            "why": (t.get("effect") or "")[:40] or None,
            "ctx": t.get("effect"),
            "res": [{"k": k.capitalize(), "have": res.get(k), "need": v} for k, v in cost.items()],
        }

    # Next steps extras ----------------------------------------------------------------

    def _nearby(self, prog: dict, plan) -> list[dict]:
        region = prog.get("region")
        level = prog.get("level")
        done = set(prog.get("places_done", []))
        out = []
        for p in self.kb.places.values():
            if p.get("kind") not in ("castle", "fort") or p["id"] in done:
                continue
            if (p.get("location") or {}).get("region_id") != region:
                continue
            gap = ordering.level_gap(p.get("recommended_level"), level)
            if gap is not None and gap > 2:
                continue
            out.append((gap if gap is not None else 1, p))
        out.sort(key=lambda x: (x[0], x[1]["name"]))
        extras = []
        for _, raw in out[:2]:
            p = self.gate.place(raw["id"]) if self.gate else raw
            lvl = p.get("recommended_level")
            reward = (p.get("legendary_reward") or {}).get("name")
            daisho = p.get("daisho_count")
            step = f"Defeat {daisho} Daisho, open the chest" if daisho else "Clear it"
            extras.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "circle": "Nearby",
                    "step": step,
                    "mins": ordering.place_minutes(p),
                    "lvl": lvl,
                    "lvlNote": f"Its Daisho are level {lvl}." if lvl and daisho else None,
                    "where": (p.get("location") or {}).get("landmark"),
                    "region": self.kb.region_name(region),
                    "why": "Legendary chest, XP" if reward else "XP and loot",
                    "ctx": p.get("voice_summary"),
                }
            )
        return extras

    def _roam(self, prog: dict) -> dict:
        return {
            "id": "roam",
            "name": "Free roam",
            "circle": "Your call",
            "step": "30 minutes, no nudges",
            "mins": 30,
            "why": "Explore; your goal waits",
            "ctx": "Explore freely. Your goal waits for you.",
            "where": "Anywhere",
        }

    # Tips --------------------------------------------------------------------------------

    def _tips(self, rid: str, prog: dict, tracker: dict, it: dict) -> dict:
        level = prog.get("level")
        rows: list[dict] = []
        sources: list[dict] = []
        if rid == "roam":
            return {"rows": [{"k": "Timer", "t": "30 minutes, then a check-in."}]}
        if rid.startswith("upgrade:"):
            for r in it.get("res", []):
                have = r["have"]
                rows.append({"k": r["k"], "t": f"{have} of {r['need']}" if have is not None else f"Needs {r['need']}"})
            rows.append({"k": "Then", "t": "Upgrade at the Hideout's build menu."})
            if it.get("ctx"):
                rows.append({"k": "Gives", "t": it["ctx"]})
            return {"rows": rows}
        rec = (self.gate.mission(rid) if rid in self.kb.missions else self.gate.place(rid)) or {}
        if rec.get("status") == "locked":
            return {"rows": []}
        lvl = rec.get("recommended_level")
        if lvl and level:
            gap = lvl - level
            advice = "" if gap <= 0 else (" Stay unseen where you can." if gap <= 3 else " Come back later.")
            rows.append({"k": "Level", "t": f"Recommended {lvl}. You're {level}.{advice}"})
        loc = rec.get("location") or {}
        if loc.get("landmark"):
            rows.append({"k": "Go to", "t": loc["landmark"] + (f". {loc['relation']}" if loc.get("relation") else "")})
        if rec.get("hero") in ("naoe", "yasuke"):
            rows.append({"k": "Play as", "t": rec["hero"].capitalize()})
        if rid in self.kb.missions:
            step = self._step(rec, tracker)
            if step:
                rows.append({"k": "Now", "t": step})
        if rid in self.kb.places:
            if rec.get("daisho_count"):
                rows.append({"k": "Daisho", "t": str(rec["daisho_count"])})
            for tip in (rec.get("access_tips") or [])[:4]:
                rows.append({"k": "Way in", "t": tip})
            how = {"loot": "Loot it on the grounds", "smuggle": "Smuggle it out with scouts", "purchase": "Buy it", "contract": "From a contract"}
            for r in rec.get("resources") or []:
                if r.get("resource_id"):
                    name = r["resource_id"].split(".", 1)[1].capitalize()
                    rows.append({"k": name, "t": how.get(r.get("method"), "Found here")})
        # Links only to pages about this thing itself: a walkthrough URL can name later content.
        slug = "-".join(norm(rec.get("name")).replace("'", "").split())
        urls = []
        if rec.get("guide_url"):
            urls.append(rec["guide_url"])
        urls += [s["url"] for s in rec.get("sources") or [] if s.get("url") and slug and slug in s["url"].lower()]
        seen = set()
        for u in urls:
            if u not in seen:
                seen.add(u)
                sources.append({"label": source_label(u), "url": u})
        return {"rows": rows, "sources": sources[:3]}

    # Session, map, route, status --------------------------------------------------------

    def _session(self, now: float, tracker: dict) -> dict:
        start = self.store.session_started()
        readings = [
            {
                "ts": r["ts"],
                "screen": r["screen"],
                "tracker_title": (r["data"] or {}).get("tracker_title"),
                "compass_distance_m": (r["data"] or {}).get("compass_distance_m"),
            }
            for r in reversed(self.store.recent_readings(5000))
            if r["data"]
        ]
        goals = [{"ts": e["ts"], "goal_id": e.get("goal_id")} for e in self.store.events(kinds=("goal",))]
        if not goals:
            g = (self.store.get("goal") or {}).get("id")
            goals = [{"ts": start, "goal_id": g}]
        cache: dict[str, str | None] = {}

        def match_fn(title):
            if title not in cache:
                cache[title] = self.match.mission(title)
            return cache[title]

        pts = oncourse.timeline(readings, goals, match_fn, now)
        segs = oncourse.segments(pts, start, now, clock)
        off = sum(s["min"] for s in segs if s["state"] == "off")
        return {"total": fmt_min((now - start) / 60), "offCourse": round(off), "segments": segs}

    def _map(self, goal: str, tracker: dict, now: float, visible: set[str] | None = None) -> dict:
        last = self.store.get("map_frame")
        dist = {}
        if goal and tracker.get("mission_id") == goal and tracker.get("distance_m") is not None:
            dist[goal] = f"{tracker['distance_m']} m"
        if last:
            found = self.store.get("map_points") or {}
            fresh = found.get("ts") == last["ts"]
            you = found.get("you") if fresh else None
            marker = found.get("marker") if fresh else None
            points, goal_point = [], {}
            # The marker is the game's tracked quest: tie it to the goal only when the tracker shows the goal.
            if marker and goal and tracker.get("mission_id") == goal:
                points = [{"id": "tracked", "x": marker["x"], "y": marker["y"], "name": "Tracked quest", "note": "Your goal's marker on the map."}]
                goal_point = {goal: "tracked"}
            return {
                "src": f"/frames/map.jpg?ts={int(last['ts'])}",
                "w": last["w"],
                "h": last["h"],
                "you": you,
                "seen": "Map seen " + ago(last["ts"], now),
                "points": points,
                "goalPoint": goal_point,
                "goalDist": dist,
            }
        return {
            "src": SAMPLE_MAP["src"],
            "w": SAMPLE_MAP["w"],
            "h": SAMPLE_MAP["h"],
            "you": SAMPLE_MAP["you"],
            "seen": "Map from Dec 20",
            "points": SAMPLE_MAP["points"],
            "goalPoint": {k: v for k, v in SAMPLE_MAP["goal_points"].items() if k.startswith("place.") or k in (visible or set())},
            "goalDist": dist,
        }

    def _route(self, goal: str, now: float) -> dict:
        place = self.store.get("place") or {}
        rec = self.kb.get(goal) or {}
        where = (rec.get("location") or {}).get("landmark") or rec.get("name") or "Your goal"
        here = place.get("name") or "You"
        return {
            "goal": goal,
            "stops": [
                {"name": here, "note": "Last seen " + ago(place["ts"], now) if place.get("ts") else "Where you are", "state": "here", "ctx": "Your last known spot."},
                {"name": where, "note": rec.get("name") or "", "state": "goal", "ctx": rec.get("voice_summary")},
            ],
        }

    def _status(self, now: float, extra: dict) -> dict:
        last_frame = extra.get("last_frame_ts")
        warning = extra.get("warning")
        if not warning and extra.get("capture_seen") and last_frame and now - last_frame > CAPTURE_STALE_S:
            warning = "Capture stopped. Check the capture window in Terminal."
        return {"warning": warning, "cost": round(self.store.session_cost(), 4)}

