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
from .costs import CapReached, SpendingCap
from .kb import KnowledgeBase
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
    ):
        self.settings = settings
        self.planner = planner
        self.ears = ears
        self.chat: list[dict] = [
            {k: e.get(k) for k in ("id", "q", "spoken", "detail", "source", "ts", "error")} | {"state": "done"}
            for e in store.events(kinds=("qa",))
        ]
        self.ask_lock = asyncio.Lock()
        self.kb = kb
        self.store = store
        self.reader = reader
        self.matcher = Matcher(kb)
        self.rules = Rules(kb, store, self.matcher)
        self.view = View(kb, store, self.matcher)
        self.clients: set[WebSocket] = set()
        self.pending: tuple[bytes, dict] | None = None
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
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    # Questions -----------------------------------------------------------------

    def new_turn(self, text: str, source: str) -> dict:
        turn = {"id": uuid.uuid4().hex[:12], "q": text, "spoken": "", "detail": None, "source": source, "ts": time.time(), "state": "thinking", "error": None}
        self.chat.append(turn)
        return turn

    async def answer(self, turn: dict) -> None:
        """Answer one question with the gated planner, streaming sentences to the page."""
        loop = asyncio.get_running_loop()
        speak = turn["source"] == "voice"

        def on_sentence(sentence: str) -> None:
            msg = {"type": "sentence", "id": turn["id"], "sentence": sentence, "speak": speak}
            asyncio.run_coroutine_threadsafe(self.send(msg), loop)

        async with self.ask_lock:
            if self.planner is None or self.paused:
                turn.update(state="done", error=self.warning or "Questions need the API; the companion is running without it.")
                await self.send({"type": "answer", "turn": turn})
                return
            prog = self.store.progress()
            tracker = self.store.get("tracker") or {}
            gate = Gate(self.kb, prog, tracker)
            checker = self.view.checker(gate)
            goal = (self.store.get("goal") or {}).get("id")
            place = self.store.get("place") or {}
            state = {
                "goal": (self.kb.get(goal) or {}).get("name") if goal else None,
                "tracker": tracker.get("title"),
                "tracker_step": tracker.get("step"),
                "compass_m": tracker.get("distance_m"),
                "last_place": place.get("name"),
                "screen": (self.store.get("screen") or {}).get("screen"),
            }
            history = [
                {"q": t["q"], "a": (t["spoken"] or "") + ("\n" + t["detail"] if t.get("detail") else "")}
                for t in self.chat
                if t is not turn and t.get("state") == "done" and t.get("spoken") and not t.get("error")
            ][-HISTORY_TURNS:]
            frame = await asyncio.to_thread(self._fresh_frame)
            try:
                ans = await asyncio.to_thread(
                    self.planner.ask, turn["q"], gate, checker, goal, state, history, frame, on_sentence
                )
            except CreditTooLow:
                await self._pause("API credit is too low, so reading and questions are paused.")
                turn.update(state="done", error="API credit is too low.")
            except CapReached:
                await self._pause("This run's spending cap is reached, so reading and questions are paused.")
                turn.update(state="done", error="Spending cap reached.")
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
        await self.send({"type": "answer", "turn": turn})

    def _fresh_frame(self) -> bytes | None:
        path = self.settings.frames_dir / "latest.jpg"
        if not self.last_frame_ts or time.time() - self.last_frame_ts > FRAME_FRESH_S or not path.exists():
            return None
        try:
            return prepare_jpeg(path.read_bytes(), 720)
        except BadFrame:
            return None

    async def worker(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            if self.pending is None:
                continue
            frame, meta = self.pending
            gap = TRIGGER_MIN_GAP_S if meta.get("trigger") else max(self.settings.interval_s - 1.0, 0)
            wait = self.last_read + gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)  # a newer frame may arrive meanwhile; the newest is read
                frame, meta = self.pending or (frame, meta)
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
                log.error(str(e))
                await self._pause("This run's spending cap is reached, so reading is paused.")
                return None
            self.store.add_reading(source=meta.get("source", "capture"), frame=None, result=result, ts=ts)
            if result.error:
                log.warning("read failed: %s", result.error)
            if result.reading:
                if result.reading.screen == "world_map":
                    await asyncio.to_thread(self._save_map, frame, ts)
                self.rules.apply(result.reading, ts)
        await self.broadcast()
        return result

    async def _pause(self, why: str) -> None:
        self.paused = True
        self.warning = why
        log.error(why)
        await self.broadcast()

    def _save_map(self, frame: bytes, ts: float) -> None:
        jpeg = prepare_jpeg(frame, self.reader.height if self.reader else 1080)
        (self.settings.frames_dir / "map.jpg").write_bytes(jpeg)
        w, h = Image.open(io.BytesIO(jpeg)).size
        self.store.put("map_frame", {"ts": ts, "w": w, "h": h})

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
) -> FastAPI:
    hub = Hub(settings, kb, store, reader, planner, ears)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub.wake = asyncio.Event()
        hub.read_lock = asyncio.Lock()
        hub.ask_lock = asyncio.Lock()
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
        await asyncio.to_thread((settings.frames_dir / "latest.jpg").write_bytes, data)
        if source == "replay":
            # A replay waits for its read, so it keeps its order and paces itself.
            if hub.reader is None:
                raise HTTPException(503, "The companion is running without a reader.")
            result = await hub.read_one(data, meta)
            if result is None:
                raise HTTPException(503, hub.warning or "Reading is paused.")
            return JSONResponse({"ok": True, "error": result.error})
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

    @app.post("/api/ask")
    async def ask(request: Request) -> JSONResponse:
        body = await request.json()
        text = (body.get("text") if isinstance(body, dict) else "") or ""
        text = text.strip()[:500]
        if not text:
            raise HTTPException(400, "Type a question.")
        turn = hub.new_turn(text, "typed")
        await hub.send({"type": "answer", "turn": turn})
        asyncio.create_task(hub.answer(turn))
        return JSONResponse({"id": turn["id"]})

    @app.post("/api/ask/audio")
    async def ask_audio(request: Request) -> JSONResponse:
        if hub.ears is None:
            raise HTTPException(503, "Speech is off; type the question instead.")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_AUDIO_BYTES:
                raise HTTPException(413, "That recording is too long.")
            chunks.append(chunk)
        try:
            heard = await asyncio.to_thread(hub.ears.hear, b"".join(chunks))
        except VoiceUnavailable as e:
            raise HTTPException(503, str(e))
        text = heard.text.strip()
        if not text:
            return JSONResponse({"heard": "", "ms": heard.ms})
        turn = hub.new_turn(text, "voice")
        turn["stt_ms"] = heard.ms
        await hub.send({"type": "answer", "turn": turn})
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
        if key:
            given = websocket.query_params.get("key") or websocket.cookies.get("gc_key")
            if not given or not secrets.compare_digest(given, key):
                await websocket.close(code=4401)
                return
        await websocket.accept()
        hub.clients.add(websocket)
        try:
            await websocket.send_text(json.dumps({"type": "state", "data": hub.snapshot()}))
            await websocket.send_text(json.dumps({"type": "chat", "chat": hub.chat}))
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
    reader = planner = None
    if with_reader:
        cap = SpendingCap(settings.session_cap_usd)  # one cap for reading and questions
        reader = FrameReader(settings.reader_model, settings.reader_height, cap)
        planner = Planner(kb, cap)
    ears = Ears() if settings.voice else None
    key = None if (host or settings.host) in LOOPBACK else secrets.token_urlsafe(16)
    return create_app(settings, kb, store, reader, key, planner, ears), key


def _warm(ears: Ears) -> None:
    import numpy as np

    try:
        model = ears.load()
        list(model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)[0])
    except Exception as e:  # speech stays off; typing still works
        log.warning("speech-to-text unavailable: %s", e)
