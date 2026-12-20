"""The companion service: frames in, dashboard out.

- POST /api/frame takes a JPEG from the capture program (or a replay).
- Every read goes through one lock, so live frames and replays are read one
  at a time, in order, and all of them respect the pause and the cap.
- The live worker reads the newest frame at most once per interval and drops
  older ones. One bad frame or failed call never stops it.
- The dashboard page loads from /, then follows /ws for fresh data.
- Bound to anything but this Mac (for the phone), every request needs the
  key printed at start, in the URL once (it is then kept in a cookie) or in
  an X-Key header from the capture program.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from importlib import resources

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from PIL import Image

from .config import Settings
from . import oncourse
from .costs import CapReached, SpendingCap
from .events import HANDOFF, NUDGE, RECAP, Events, is_intent
from .kb import KnowledgeBase
from .mapfind import MapFinder
from .match import Matcher
from .planner import Planner
from .reader import BadFrame, CreditTooLow, FrameReader, ReadResult, prepare_jpeg
from .rules import Rules
from .store import Store
from .spoilers import Gate
from .view import View
from .voice import Ears, VoiceUnavailable

log = logging.getLogger("companion")

WEB_PARTS = ["live.js", "shared.js", "talk.js", "map.js", "app.js"]
FRAME_FRESH_S = 20  # a frame older than this is not "what's on screen now"
HISTORY_TURNS = 4
MAX_AUDIO_BYTES = 10_000_000
MAX_ASK_BYTES = 4_000
MAX_WAITING = 3  # questions waiting for an answer at once
CHAT_ON_CONNECT = 50
TIPS_DEBOUNCE_S = 3.0
NUDGE_AFTER_S = 300
NUDGE_GAP_S = 600
MAP_LOCATE_GAP_S = 20
SEND_TIMEOUT_S = 2.0
TRIGGER_MIN_GAP_S = 3.0
MAX_FRAME_BYTES = 12_000_000
STALE_CHECK_S = 15
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def build_page() -> str:
    web = resources.files("game_companion") / "web"
    template = (web / "template.html").read_text()
    style = (web / "common.css").read_text() + "\n" + (web / "a.css").read_text()
    script = "\n".join((web / p).read_text() for p in WEB_PARTS)
    return template.replace("{{TITLE}}", "Companion").replace("{{STYLE}}", style).replace("{{SCRIPT}}", script)


class Hub:
    """Holds the moving parts the routes share."""

    def __init__(
        self,
        settings: Settings,
        kb: KnowledgeBase,
        store: Store,
        reader: FrameReader | None,
        planner: Planner | None = None,
        ears: Ears | None = None,
        mapfinder: MapFinder | None = None,
    ):
        self.settings = settings
        self.mapfinder = mapfinder
        self.last_locate = 0.0
        self.planner = planner
        self.events = Events(planner) if planner is not None and hasattr(planner, "client") else None
        self.ears = ears
        self.recapped = False
        self.off_since: float | None = None
        self.last_nudge = 0.0
        self.tasks: set[asyncio.Task] = set()
        self.chat: list[dict] = [
            {k: e.get(k) for k in ("id", "q", "spoken", "detail", "source", "ts", "error")} | {"state": "done"}
            for e in store.events(kinds=("qa",))
        ]
        self.ask_lock = asyncio.Lock()
        self.hearing = asyncio.Lock()
        self.kb = kb
        self.store = store
        self.reader = reader
        self.matcher = Matcher(kb)
        self.rules = Rules(kb, store, self.matcher)
        self.view = View(kb, store, self.matcher)
        self.clients: set[WebSocket] = set()
        self.pending: tuple[bytes, dict] | None = None
        self.triggered: tuple[bytes, dict] | None = None  # a menu frame the detector flagged; never overwritten by routine frames
        self.map_pending: tuple[bytes, float] | None = None
        self.locating = False
        self.wake = asyncio.Event()
        self.read_lock = asyncio.Lock()
        self.last_read = 0.0
        self.last_frame_ts: float | None = None
        self.capture_seen = False
        self.stale = False
        self.warning: str | None = None
        self.paused = False
        self.worker_task: asyncio.Task | None = None

    def snapshot(self) -> dict:
        snap = self.view.snapshot(
            status={"last_frame_ts": self.last_frame_ts, "capture_seen": self.capture_seen, "warning": self.warning}
        )
        # The goal the page shows is the goal the timeline judges against.
        stored = (self.store.get("goal") or {}).get("id")
        if snap["goal"] != stored:
            self.set_goal(snap["goal"])
        return snap

    def set_goal(self, gid: str) -> None:
        with self.store.tx():
            self.store.put("goal", {"id": gid, "ts": time.time()})
            self.store.add_event("goal", {"goal_id": gid})
        self.spawn(self.tips_for(gid))

    def spawn(self, coro) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:  # no loop (a CLI path): nothing to do in the background
            coro.close()
            return
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # Events -----------------------------------------------------------------------

    def _gate(self) -> tuple[Gate, object]:
        gate = Gate(self.kb, self.store.progress(), self.store.get("tracker") or {})
        return gate, self.view.checker(gate)

    def goal_name(self, gid: str | None) -> str | None:
        if not gid:
            return None
        if gid.startswith("custom:"):
            return next((c["name"] for c in self.store.get("custom_goals") or [] if c["id"] == gid), None)
        return (self.kb.get(gid) or {}).get("name")

    def _state(self) -> dict:
        tracker = self.store.get("tracker") or {}
        goal = (self.store.get("goal") or {}).get("id")
        return {
            "goal": self.goal_name(goal),
            "tracker": tracker.get("title"),
            "tracker_step": tracker.get("step"),
            "compass_m": tracker.get("distance_m"),
            "last_place": (self.store.get("place") or {}).get("name"),
            "screen": (self.store.get("screen") or {}).get("screen"),
        }

    async def tips_for(self, gid: str) -> None:
        await asyncio.sleep(TIPS_DEBOUNCE_S)
        if not self.events or self.paused or (self.store.get("goal") or {}).get("id") != gid:
            return
        if gid == "roam" or gid.startswith(("upgrade:", "custom:")) or self.store.get(f"tips:{gid}"):
            return
        async with self.ask_lock:
            # Recheck after waiting: the goal may have changed, or tips arrived, or reading paused.
            if self.paused or (self.store.get("goal") or {}).get("id") != gid or self.store.get(f"tips:{gid}"):
                return
            gate, checker = self._gate()
            try:
                rows, cost = await asyncio.to_thread(self.events.tips, gid, gate, checker)
            except (CreditTooLow, CapReached):
                return
            except Exception:
                log.exception("tips failed")
                return
        self.store.add_call("tips", self.planner.model, {}, cost, 0)
        if rows:
            self.store.put(f"tips:{gid}", rows)
            await self.broadcast()

    async def say_unprompted(self, instruction: str) -> None:
        """A hand-off or recap: spoken when the frame is calm, and always added to the chat."""
        if not self.events or self.paused:
            return
        turn = {"id": uuid.uuid4().hex[:12], "q": "", "spoken": "", "detail": None, "source": "companion", "ts": time.time(), "state": "thinking", "error": None}
        loop = asyncio.get_running_loop()

        def on_sentence(sentence: str) -> None:
            # Each sentence checks the newest frame: a fight or a cutscene can start mid-line.
            speak = self.settings.voice and self.calm()
            msg = {"type": "sentence", "id": turn["id"], "sentence": sentence, "speak": speak, "unprompted": True}
            asyncio.run_coroutine_threadsafe(self.send(msg), loop)

        gate, checker = self._gate()
        goal = (self.store.get("goal") or {}).get("id")
        async with self.ask_lock:
            try:
                ans = await asyncio.to_thread(self.events.line, instruction, gate, checker, goal, self._state(), on_sentence)
            except (CreditTooLow, CapReached):
                return
            except Exception:
                log.exception("unprompted line failed")
                return
        self.store.add_call("event", self.planner.model, ans.usage, ans.cost_usd, ans.ms_total)
        turn.update(spoken=ans.spoken, state="done")
        self.chat.append(turn)
        self.store.add_event("qa", {k: turn.get(k) for k in ("id", "q", "spoken", "detail", "source", "ts", "error")})
        await self.send({"type": "answer", "turn": self.public(turn)})

    def calm(self) -> bool:
        """Read the last frame before speaking unprompted: hold the line in a fight, a cutscene or a dialogue."""
        last = self.store.recent_readings(1)
        if not last or not last[0]["data"] or time.time() - last[0]["ts"] > 30:
            return False  # nothing recent to go on: show it, don't say it
        d = last[0]["data"]
        return d.get("screen") not in ("cutscene", "dialogue", "loading", "other") and not d.get("combat")

    def check_course(self, now: float) -> None:
        """Track how long John has been off course; nudge only when settings allow and the moment is calm."""
        goal = (self.store.get("goal") or {}).get("id")
        rows = [
            {"ts": r["ts"], "screen": r["screen"], "tracker_title": (r["data"] or {}).get("tracker_title"), "compass_distance_m": (r["data"] or {}).get("compass_distance_m")}
            for r in reversed(self.store.recent_readings(30))
            if r["data"]
        ]
        state = oncourse.judge(rows, goal, now, self.matcher.mission) if rows else "unknown"
        gap = len(rows) > 1 and rows[-1]["ts"] - rows[-2]["ts"] > oncourse.GAP_S
        if state != "off" or gap or goal != getattr(self, "off_goal", None):
            self.off_since = now if state == "off" else None
            self.off_goal = goal
            return
        self.off_since = self.off_since or now
        if (
            self.settings.nudges
            and now - self.off_since >= NUDGE_AFTER_S
            and now - self.last_nudge >= NUDGE_GAP_S
            and self.calm()
        ):
            self.last_nudge = now
            name = (self.kb.get(goal) or {}).get("name") or "your goal"
            self.spawn(self.note(NUDGE.format(goal=name), speak=True))

    async def note(self, text: str, speak: bool = False) -> None:
        turn = {"id": uuid.uuid4().hex[:12], "q": "", "spoken": text, "detail": None, "source": "companion", "ts": time.time(), "state": "done", "error": None}
        self.chat.append(turn)
        self.store.add_event("qa", {k: turn.get(k) for k in ("id", "q", "spoken", "source", "ts")})
        if speak and self.settings.voice:
            await self.send({"type": "sentence", "id": turn["id"], "sentence": text, "speak": True, "unprompted": True})
        await self.send({"type": "answer", "turn": self.public(turn)})

    async def broadcast(self) -> None:
        if self.clients:
            await self.send({"type": "state", "data": self.snapshot()})

    async def send(self, message: dict) -> None:
        if not self.clients:
            return
        msg = json.dumps(message)
        dead = []
        for ws in list(self.clients):
            try:
                # A client that can't keep up is dropped rather than stalling reads and answers.
                await asyncio.wait_for(ws.send_text(msg), SEND_TIMEOUT_S)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    # Questions -----------------------------------------------------------------

    def new_turn(self, text: str, source: str) -> dict:
        turn = {"id": uuid.uuid4().hex[:12], "q": text, "spoken": "", "detail": None, "source": source, "ts": time.time(), "state": "thinking", "error": None}
        # The screen as it was when John asked, not when the answer starts.
        turn["_frame"] = self._fresh_frame()
        self.chat.append(turn)
        return turn

    def waiting(self) -> int:
        return sum(1 for t in self.chat if t.get("state") == "thinking")

    def public(self, turn: dict) -> dict:
        """A turn as the page sees it: internal fields dropped, locked names masked."""
        checker = self.view.checker(Gate(self.kb, self.store.progress(), self.store.get("tracker") or {}))
        out = {k: v for k, v in turn.items() if not k.startswith("_")}
        for k in ("q", "spoken", "detail"):
            if out.get(k) and checker.check(out[k]):
                out[k] = "(hidden until you get there)"
        return out

    def public_chat(self) -> list[dict]:
        return [self.public(t) for t in self.chat[-CHAT_ON_CONNECT:]]

    async def answer(self, turn: dict) -> None:
        """Answer one question with the gated planner, streaming sentences to the page."""
        loop = asyncio.get_running_loop()
        speak = turn["source"] == "voice"

        def on_sentence(sentence: str) -> None:
            msg = {"type": "sentence", "id": turn["id"], "sentence": sentence, "speak": speak}
            asyncio.run_coroutine_threadsafe(self.send(msg), loop)

        async with self.ask_lock:
            if self.planner is None or self.paused:
                turn.pop("_frame", None)
                turn.update(state="done", error=self.warning or "Questions need the API; the companion is running without it.")
                await self.send({"type": "answer", "turn": self.public(turn)})
                return
            prog = self.store.progress()
            tracker = self.store.get("tracker") or {}
            gate = Gate(self.kb, prog, tracker)
            checker = self.view.checker(gate)
            goal = (self.store.get("goal") or {}).get("id")
            place = self.store.get("place") or {}
            state = {
                "goal": self.goal_name(goal),
                "tracker": tracker.get("title"),
                "tracker_step": tracker.get("step"),
                "compass_m": tracker.get("distance_m"),
                "last_place": place.get("name"),
                "screen": (self.store.get("screen") or {}).get("screen"),
            }
            history = [
                {"q": t["q"], "a": (t["spoken"] or "") + ("\n" + t["detail"] if t.get("detail") else "")}
                for t in self.chat
                if t is not turn and t.get("state") == "done" and t.get("q") and t.get("spoken") and not t.get("error")
            ][-HISTORY_TURNS:]
            frame = turn.pop("_frame", None)
            if self.events and is_intent(turn["q"]):
                if await self._intent(turn, gate, checker, goal):
                    return
            try:
                ans = await asyncio.to_thread(
                    self.planner.ask, turn["q"], gate, checker, goal, state, history, frame, on_sentence
                )
            except CreditTooLow:
                await self._pause("API credit is too low, so reading and questions are paused.")
                turn.update(state="done", error="API credit is too low.")
            except CapReached:
                # A question can be too dear for what's left while frame reads still fit: pause only when nothing fits.
                cap = self.planner.cap
                if cap and cap.spent >= cap.cap - 0.004:
                    await self._pause("This run's spending cap is reached, so reading and questions are paused.")
                turn.update(state="done", error="Not enough of this run's budget left for a question.")
            except Exception as e:  # network, API errors: the next question may work
                log.exception("question failed")
                turn.update(state="done", error=f"Couldn't answer that ({type(e).__name__}). Try again.")
            else:
                turn.update(state="done", spoken=ans.spoken, detail=ans.detail, ms_first=ans.ms_first_sentence, blocked=ans.blocked)
                self.store.add_call("question", self.planner.model, ans.usage, ans.cost_usd, ans.ms_total)
            self.store.add_event(
                "qa",
                {k: turn.get(k) for k in ("id", "q", "spoken", "detail", "source", "ts", "error", "ms_first", "blocked")},
            )
        await self.send({"type": "answer", "turn": self.public(turn)})

    async def _intent(self, turn: dict, gate, checker, goal: str | None) -> bool:
        """John said what he's doing: make it the goal (a real objective first, else Custom).
        Returns False when it turns out to be a question, for the normal answer path."""
        revision = (self.store.get("goal") or {}).get("ts")
        snap = self.view.snapshot()
        options = [
            {"id": it["id"], "name": it.get("short") or it["name"], "where": it.get("where")}
            for c in snap["circles"] for g in c["groups"] for it in g.get("items", []) if it["status"] == "active"
        ] + [{"id": e["id"], "name": e["name"], "where": e.get("where")} for e in snap["extra"]]
        try:
            result, cost = await asyncio.to_thread(self.events.intent, turn["q"], options, gate, checker, goal)
        except (CreditTooLow, CapReached) as e:
            turn.update(state="done", error="Couldn't change the goal: " + ("API credit is too low." if isinstance(e, CreditTooLow) else "spending cap reached."))
        except Exception:
            log.exception("intent failed")
            turn.update(state="done", error="Couldn't work out the goal. Pick it in Objectives instead.")
        else:
            self.store.add_call("intent", self.planner.model, {}, cost, 0)
            if result.get("no_change"):
                return False
            if (self.store.get("goal") or {}).get("ts") != revision:
                result = {"reply": "You picked another goal meanwhile, so I left it."}
            new = result.get("id")
            if new and not self.selectable(new):
                new = None
            if not new and result.get("custom_title"):
                customs = self.store.get("custom_goals") or []
                new = f"custom:{len(customs) + 1}"
                customs.append({"id": new, "name": result["custom_title"], "said": turn["q"], "ts": time.time()})
                self.store.put("custom_goals", customs)
            if new:
                self.set_goal(new)
            reply = result.get("reply") or ("Got it." if new else "I couldn't tie that to a goal. Pick one in Objectives.")
            turn.update(state="done", spoken=reply)
            if turn["source"] == "voice":
                await self.send({"type": "sentence", "id": turn["id"], "sentence": reply, "speak": True})
        self.store.add_event("qa", {k: turn.get(k) for k in ("id", "q", "spoken", "detail", "source", "ts", "error")})
        await self.send({"type": "answer", "turn": self.public(turn)})
        await self.broadcast()
        return True

    def _fresh_frame(self) -> bytes | None:
        path = self.settings.frames_dir / "latest.jpg"
        if not self.last_frame_ts or time.time() - self.last_frame_ts > FRAME_FRESH_S or not path.exists():
            return None
        try:
            return prepare_jpeg(path.read_bytes(), 720)
        except BadFrame:
            return None

    async def worker(self) -> None:
        """Read the flagged menu frame as soon as the trigger gap allows, else the newest routine frame each interval."""
        while True:
            await self.wake.wait()
            self.wake.clear()
            while self.pending or self.triggered:
                gap = TRIGGER_MIN_GAP_S if self.triggered else max(self.settings.interval_s - 1.0, 0)
                wait = self.last_read + gap - time.monotonic()
                if wait > 0:
                    try:
                        await asyncio.wait_for(self.wake.wait(), timeout=wait)  # a trigger may arrive: re-plan
                        self.wake.clear()
                        continue
                    except asyncio.TimeoutError:
                        pass
                if self.triggered:
                    frame, meta = self.triggered
                    self.triggered = None
                else:
                    frame, meta = self.pending
                    self.pending = None
                try:
                    await self.read_one(frame, meta)
                except Exception:
                    log.exception("frame read failed; waiting for the next frame")

    async def read_one(self, frame: bytes, meta: dict) -> ReadResult | None:
        """The one way a frame gets read. Returns None when reading is off or paused."""
        async with self.read_lock:
            if self.reader is None or self.paused:
                return None
            self.last_read = time.monotonic()
            ts = meta.get("ts") or time.time()
            try:
                result = await asyncio.to_thread(self.reader.read, frame)
            except CreditTooLow:
                await self._pause("API credit is too low, so reading is paused.")
                return None
            except CapReached as e:
                cap = self.reader.cap
                if cap is None or cap.spent >= cap.cap - 0.004:
                    log.error(str(e))
                    await self._pause("This run's spending cap is reached, so reading is paused.")
                return None  # money held by a call in flight: skip this frame, the next one may fit
            self.store.add_reading(source=meta.get("source", "capture"), frame=None, result=result, ts=ts)
            if result.error:
                log.warning("read failed: %s", result.error)
            if result.reading:
                if result.reading.screen == "world_map":
                    tracked = self.matcher.mission(result.reading.tracker_title) if result.reading.tracker_title else None
                    jpeg = await asyncio.to_thread(self._save_map, frame, ts, tracked)
                    if self.mapfinder:
                        self.map_pending = (jpeg, ts)
                        if not self.locating:
                            self.spawn(self.locate_loop())
                outcome = self.rules.apply(result.reading, ts)
                if not self.recapped and meta.get("source") == "capture":
                    self.recapped = True  # after the first good reading, so the recap knows the screen
                    self.spawn(self.say_unprompted(RECAP.format(pending=len(self.store.progress().get("pending", [])))))
                for ev in outcome.events:
                    if ev["kind"] == "completed":
                        name = (self.kb.missions.get(ev["mission_id"]) or {}).get("name", "a mission")
                        self.spawn(self.say_unprompted(HANDOFF.format(done=name)))
                self.check_course(ts)
        await self.broadcast()
        return result

    async def _pause(self, why: str) -> None:
        self.paused = True
        self.warning = why
        log.error(why)
        await self.broadcast()

    def _save_map(self, frame: bytes, ts: float, tracked: str | None = None) -> bytes:
        jpeg = prepare_jpeg(frame, 1080)  # the map keeps full detail for the panel and the locate call
        _write_atomic(self.settings.frames_dir / "map.jpg", jpeg)
        w, h = Image.open(io.BytesIO(jpeg)).size
        # The quest the map's own tracker showed: its marker belongs to that quest, not whatever is tracked later.
        self.store.put("map_frame", {"ts": ts, "w": w, "h": h, "mission_id": tracked})
        return jpeg

    async def locate_loop(self) -> None:
        """One locate at a time, always for the newest map, no more often than the gap allows."""
        self.locating = True
        try:
            while self.map_pending:
                wait = self.last_locate + MAP_LOCATE_GAP_S - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                jpeg, ts = self.map_pending
                self.map_pending = None
                self.last_locate = time.monotonic()
                await self.locate(jpeg, ts)
        finally:
            self.locating = False

    async def locate(self, jpeg: bytes, ts: float) -> None:
        """Find John's arrow and the tracked marker on the map just saved, for the panel's crop."""
        if self.paused:
            return
        frame = self.store.get("map_frame") or {}
        try:
            pts, cost = await asyncio.to_thread(self.mapfinder.find, jpeg, frame.get("w", 1920), frame.get("h", 1080))
        except (CreditTooLow, CapReached):
            return
        except Exception:
            log.exception("map locate failed")
            return
        self.store.add_call("map", self.mapfinder.model, {}, cost, 0)
        if (self.store.get("map_frame") or {}).get("ts") != ts:
            return  # a newer map arrived meanwhile
        self.store.put("map_points", {
            "ts": ts,
            "you": pts.player.model_dump() if pts and pts.player else None,
            "marker": pts.tracked_marker.model_dump() if pts and pts.tracked_marker else None,
        })
        await self.broadcast()

    async def watch_capture(self) -> None:
        """Warn the open page when frames stop arriving, without waiting for a frame."""
        while True:
            await asyncio.sleep(STALE_CHECK_S)
            stale = bool(self.capture_seen and self.last_frame_ts and time.time() - self.last_frame_ts > 60)
            if stale != self.stale:
                self.stale = stale
                await self.broadcast()

    def selectable(self, gid: str) -> bool:
        snap = self.view.snapshot()
        ids = {it["id"] for c in snap["circles"] for g in c["groups"] for it in g.get("items", []) if it["status"] == "active"}
        ids |= {e["id"] for e in snap["extra"]}
        return gid in ids


def create_app(
    settings: Settings,
    kb: KnowledgeBase,
    store: Store,
    reader: FrameReader | None,
    key: str | None = None,
    planner: Planner | None = None,
    ears: Ears | None = None,
    mapfinder: MapFinder | None = None,
) -> FastAPI:
    hub = Hub(settings, kb, store, reader, planner, ears, mapfinder)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub.wake = asyncio.Event()
        hub.read_lock = asyncio.Lock()
        hub.ask_lock = asyncio.Lock()
        hub.hearing = asyncio.Lock()
        if hub.ears:
            # Load and warm the speech model now: its first use takes a few seconds.
            asyncio.get_running_loop().run_in_executor(None, _warm, hub.ears)
        hub.rules.finish()  # a completion left waiting by a crash is John's to confirm
        hub.worker_task = asyncio.create_task(hub.worker())
        watch = asyncio.create_task(hub.watch_capture())
        yield
        hub.worker_task.cancel()
        watch.cancel()
        async with hub.read_lock:  # let a read in flight finish
            hub.rules.finish()
        try:
            write_record(settings, kb, store)
        except Exception:
            log.exception("session record failed")
        store.close_session()

    app = FastAPI(title="Game companion", lifespan=lifespan)
    app.state.hub = hub

    if key:

        @app.middleware("http")
        async def require_key(request: Request, call_next):
            given = request.query_params.get("key") or request.headers.get("x-key") or request.cookies.get("gc_key")
            if not given or not secrets.compare_digest(given, key):
                return Response("Open the link printed when the companion started.", status_code=401)
            resp = await call_next(request)
            if request.query_params.get("key"):
                resp.set_cookie("gc_key", key, httponly=True, samesite="strict")
            return resp

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return build_page()

    @app.get("/api/state")
    async def state() -> JSONResponse:
        return JSONResponse(hub.snapshot())

    @app.post("/api/goal")
    async def set_goal(request: Request) -> JSONResponse:
        body = await request.json()
        gid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(gid, str) or not hub.selectable(gid):
            raise HTTPException(400, "Not an open objective.")
        hub.set_goal(gid)
        await hub.broadcast()
        return JSONResponse({"ok": True})

    @app.post("/api/plan")
    async def set_plan(request: Request) -> JSONResponse:
        body = await request.json()
        minutes = body.get("minutes") if isinstance(body, dict) else None
        if minutes is not None and (not isinstance(minutes, int) or not 5 <= minutes <= 600):
            raise HTTPException(400, "Minutes must be 5 to 600, or null.")
        store.put("plan_minutes", minutes)
        await hub.broadcast()
        return JSONResponse({"ok": True})

    @app.post("/api/frame")
    async def frame(request: Request) -> JSONResponse:
        declared = request.headers.get("content-length")
        if declared and (not declared.isdigit() or int(declared) > MAX_FRAME_BYTES):
            raise HTTPException(413, "Send one JPEG frame, under 12 MB.")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_FRAME_BYTES:
                raise HTTPException(413, "Send one JPEG frame, under 12 MB.")
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            raise HTTPException(400, "Send one JPEG frame.")
        source = request.headers.get("x-source", "capture")
        meta = {"source": source, "trigger": request.headers.get("x-trigger")}
        try:
            if request.headers.get("x-frame-ts"):
                meta["ts"] = float(request.headers["x-frame-ts"])
        except ValueError:
            raise HTTPException(400, "X-Frame-Ts must be a Unix time.")
        hub.last_frame_ts = time.time()
        hub.capture_seen = True
        await asyncio.to_thread(_write_atomic, settings.frames_dir / "latest.jpg", data)
        if source == "replay":
            # A replay waits for its read, so it keeps its order and paces itself.
            if hub.reader is None:
                raise HTTPException(503, "The companion is running without a reader.")
            result = await hub.read_one(data, meta)
            if result is None:
                raise HTTPException(503, hub.warning or "Reading is paused.")
            return JSONResponse({"ok": True, "error": result.error})
        if meta.get("trigger"):
            hub.triggered = (data, meta)
        else:
            hub.pending = (data, meta)
        hub.wake.set()
        return JSONResponse({"ok": True, "paused": hub.paused})

    @app.get("/frames/{name}")
    async def frames(name: str) -> FileResponse:
        if name not in ("map.jpg", "latest.jpg"):
            raise HTTPException(404)
        path = settings.frames_dir / name
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @app.get("/assets/{name}")
    async def assets(name: str) -> FileResponse:
        path = (settings.assets_dir / name).resolve()
        if path.parent != settings.assets_dir.resolve() or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    def same_origin(request) -> bool:
        """Only the dashboard itself may ask or listen: no other page in the browser."""
        origin = request.headers.get("origin")
        if origin is None:
            return True  # not a browser page (curl, the capture program, tests)
        host = request.headers.get("host", "")
        return origin in (f"http://{host}", f"https://{host}")

    async def read_capped(request: Request, limit: int) -> bytes:
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, "Too large.")
            chunks.append(chunk)
        return b"".join(chunks)

    @app.post("/api/ask")
    async def ask(request: Request) -> JSONResponse:
        if not same_origin(request):
            raise HTTPException(403, "Ask from the dashboard.")
        if not request.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(415, "Send JSON.")
        try:
            body = json.loads(await read_capped(request, MAX_ASK_BYTES))
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "Type a question.")
        if hub.waiting() >= MAX_WAITING:
            raise HTTPException(429, "Still answering the last questions.")
        turn = hub.new_turn(text.strip()[:500], "typed")
        asyncio.create_task(hub.send({"type": "answer", "turn": hub.public(turn)}))
        asyncio.create_task(hub.answer(turn))
        return JSONResponse({"id": turn["id"]})

    @app.post("/api/ask/audio")
    async def ask_audio(request: Request) -> JSONResponse:
        if not same_origin(request):
            raise HTTPException(403, "Ask from the dashboard.")
        if hub.ears is None:
            raise HTTPException(503, "Speech is off; type the question instead.")
        if hub.hearing.locked() or hub.waiting() >= MAX_WAITING:
            raise HTTPException(429, "Still working on the last question.")
        async with hub.hearing:  # one recording decoded at a time
            data = await read_capped(request, MAX_AUDIO_BYTES)
            try:
                heard = await asyncio.to_thread(hub.ears.hear, data)
            except VoiceUnavailable as e:
                raise HTTPException(503, str(e))
        text = heard.text.strip()[:500]
        if not text:
            return JSONResponse({"heard": "", "ms": heard.ms})
        turn = hub.new_turn(text, "voice")
        turn["stt_ms"] = heard.ms
        asyncio.create_task(hub.send({"type": "answer", "turn": hub.public(turn)}))
        asyncio.create_task(hub.answer(turn))
        return JSONResponse({"id": turn["id"], "heard": text, "ms": heard.ms})

    @app.get("/api/health")
    async def health() -> JSONResponse:
        worker_alive = bool(hub.worker_task and not hub.worker_task.done())
        return JSONResponse(
            {
                "reader": bool(reader) and not hub.paused and worker_alive,
                "warning": hub.warning,
                "last_frame_age_s": round(time.time() - hub.last_frame_ts, 1) if hub.last_frame_ts else None,
                "session_cost_usd": round(store.session_cost(), 4),
                "cap_usd": settings.session_cap_usd,
            }
        )

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        if origin is not None and origin not in (f"http://{websocket.headers.get('host', '')}", f"https://{websocket.headers.get('host', '')}"):
            await websocket.close(code=4403)
            return
        if key:
            given = websocket.query_params.get("key") or websocket.cookies.get("gc_key")
            if not given or not secrets.compare_digest(given, key):
                await websocket.close(code=4401)
                return
        await websocket.accept()
        hub.clients.add(websocket)
        try:
            await websocket.send_text(json.dumps({"type": "state", "data": hub.snapshot()}))
            await websocket.send_text(json.dumps({"type": "chat", "chat": hub.public_chat()}))
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(websocket)

    return app


def make(settings: Settings, with_reader: bool = True, host: str | None = None) -> tuple[FastAPI, str | None]:
    settings.ensure_dirs()
    kb = KnowledgeBase.load(settings.kb_dir)
    store = Store(settings.db_path)
    reader = planner = mapfinder = None
    if with_reader:
        cap = SpendingCap(settings.session_cap_usd)  # one cap for reading, questions and maps
        reader = FrameReader(settings.reader_model, settings.reader_height, cap)
        planner = Planner(kb, cap)
        mapfinder = MapFinder(cap)
    ears = Ears() if settings.voice else None
    key = None if (host or settings.host) in LOOPBACK else secrets.token_urlsafe(16)
    return create_app(settings, kb, store, reader, key, planner, ears, mapfinder), key


def _warm(ears: Ears) -> None:
    import numpy as np

    try:
        model = ears.load()
        list(model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)[0])
    except Exception as e:  # speech stays off; typing still works
        log.warning("speech-to-text unavailable: %s", e)


def _write_atomic(path, data: bytes) -> None:
    """Write then rename, so a reader never sees half a frame."""
    import os

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_record(settings: Settings, kb: KnowledgeBase, store: Store) -> None:
    """The end-of-session record: plain facts for the next recap and for John's confirmations."""
    evs = store.events()
    if not evs and not store.recent_readings(1):
        return
    started = store.session_started()
    gate = Gate(kb, store.progress())

    def names(ids):
        shown = [kb.missions[i]["name"] for i in ids if i in kb.missions and gate.visible(i)]
        hidden = len([i for i in ids if i not in kb.missions or not gate.visible(i)])
        text = ", ".join(shown) or "none"
        return text + (f" (and {hidden} not shown until you get there)" if hidden else "")

    done = [e["mission_id"] for e in evs if e["kind"] == "completed"]
    held = list(store.progress().get("pending", []))
    goals = [e.get("goal_id") for e in evs if e["kind"] == "goal"]
    questions = sum(1 for e in evs if e["kind"] == "qa" and e.get("q"))
    lines = [
        f"# Session {store.session}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(started))}",
        "",
        f"- Length: {round((time.time() - started) / 60)} min",
        f"- Completed: {names(done)}",
        f"- Waiting for your confirmation: {names(held)} (`game-companion progress show`)",
        f"- Goals picked: {names([g for g in goals if g and g in kb.missions]) if goals else 'none'}",
        f"- Questions asked: {questions}",
        f"- Spent: ${store.session_cost():.2f}",
    ]
    out = settings.data_dir / "sessions"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{time.strftime('%Y-%m-%d', time.localtime(started))}-session-{store.session}.md").write_text("\n".join(lines) + "\n")
