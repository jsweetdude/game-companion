"""The companion service: frames in, dashboard out.

- POST /api/frame takes a JPEG from the capture program (or a replay).
- One worker reads the newest frame at most once per interval, applies the
  rules and saves state. Older frames waiting in line are dropped.
- The dashboard page loads from /, then follows /ws for fresh data.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import time
from contextlib import asynccontextmanager
from importlib import resources

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from PIL import Image

from .config import Settings
from .costs import CapReached, SpendingCap
from .kb import KnowledgeBase
from .match import Matcher
from .reader import CreditTooLow, FrameReader, prepare_jpeg
from .rules import Rules
from .store import Store
from .view import View

log = logging.getLogger("companion")

WEB_PARTS = ["live.js", "shared.js", "map.js", "app.js"]
TRIGGER_MIN_GAP_S = 3.0


def build_page() -> str:
    web = resources.files("game_companion") / "web"
    template = (web / "template.html").read_text()
    style = (web / "common.css").read_text() + "\n" + (web / "a.css").read_text()
    script = "\n".join((web / p).read_text() for p in WEB_PARTS)
    return template.replace("{{TITLE}}", "Companion").replace("{{STYLE}}", style).replace("{{SCRIPT}}", script)


class Hub:
    """Holds the moving parts the routes share."""

    def __init__(self, settings: Settings, kb: KnowledgeBase, store: Store, reader: FrameReader | None):
        self.settings = settings
        self.kb = kb
        self.store = store
        self.reader = reader
        self.matcher = Matcher(kb)
        self.rules = Rules(kb, store, self.matcher)
        self.view = View(kb, store, self.matcher)
        self.clients: set[WebSocket] = set()
        self.pending: tuple[bytes, dict] | None = None
        self.wake = asyncio.Event()
        self.last_read = 0.0
        self.last_frame_ts: float | None = None
        self.capture_seen = False
        self.warning: str | None = None
        self.paused = False

    def snapshot(self) -> dict:
        return self.view.snapshot(
            status={"last_frame_ts": self.last_frame_ts, "capture_seen": self.capture_seen, "warning": self.warning}
        )

    async def broadcast(self) -> None:
        if not self.clients:
            return
        msg = json.dumps(self.snapshot())
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def worker(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            if self.pending is None or self.reader is None or self.paused:
                continue
            frame, meta = self.pending
            trigger = meta.get("trigger")
            gap = TRIGGER_MIN_GAP_S if trigger else max(self.settings.interval_s - 1.0, 0)
            wait = self.last_read + gap - time.monotonic()
            if wait > 0 and not meta.get("replay"):
                # A newer frame may arrive while waiting; the newest one is read.
                await asyncio.sleep(wait)
                frame, meta = self.pending or (frame, meta)
            self.pending = None
            await self.read_one(frame, meta)

    async def read_one(self, frame: bytes, meta: dict) -> None:
        self.last_read = time.monotonic()
        ts = meta.get("ts") or time.time()
        try:
            jpeg = await asyncio.to_thread(prepare_jpeg, frame, self.reader.height)
            result = await asyncio.to_thread(self.reader.read, jpeg, True)
        except CreditTooLow:
            self.paused = True
            self.warning = "API credit is too low, so reading is paused."
            log.error("credit balance is too low; reading paused")
            await self.broadcast()
            return
        except CapReached as e:
            self.paused = True
            self.warning = "This run's spending cap is reached, so reading is paused."
            log.error(str(e))
            await self.broadcast()
            return
        self.store.add_reading(source=meta.get("source", "capture"), frame=None, result=result, ts=ts)
        if result.error:
            log.warning("read failed: %s", result.error)
        if result.reading:
            if result.reading.screen == "world_map":
                await asyncio.to_thread(self._save_map, jpeg, ts)
            self.rules.apply(result.reading, ts)
        await self.broadcast()

    def _save_map(self, jpeg: bytes, ts: float) -> None:
        path = self.settings.frames_dir / "map.jpg"
        path.write_bytes(jpeg)
        w, h = Image.open(io.BytesIO(jpeg)).size
        self.store.put("map_frame", {"ts": ts, "w": w, "h": h})

    def selectable(self, gid: str) -> bool:
        snap = self.view.snapshot()
        ids = {it["id"] for c in snap["circles"] for g in c["groups"] for it in g.get("items", []) if it["status"] == "active"}
        ids |= {e["id"] for e in snap["extra"]}
        return gid in ids


def create_app(settings: Settings, kb: KnowledgeBase, store: Store, reader: FrameReader | None) -> FastAPI:
    hub = Hub(settings, kb, store, reader)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub.wake = asyncio.Event()
        task = asyncio.create_task(hub.worker())
        yield
        task.cancel()
        store.close_session()

    app = FastAPI(title="Game companion", lifespan=lifespan)
    app.state.hub = hub

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return build_page()

    @app.get("/api/state")
    async def state() -> JSONResponse:
        return JSONResponse(hub.snapshot())

    @app.post("/api/goal")
    async def set_goal(request: Request) -> JSONResponse:
        body = await request.json()
        gid = body.get("id")
        if not isinstance(gid, str) or not hub.selectable(gid):
            raise HTTPException(400, "Not an open objective.")
        store.put("goal", {"id": gid, "ts": time.time()})
        store.add_event("goal", {"goal_id": gid})
        await hub.broadcast()
        return JSONResponse({"ok": True})

    @app.post("/api/plan")
    async def set_plan(request: Request) -> JSONResponse:
        body = await request.json()
        minutes = body.get("minutes")
        if minutes is not None and (not isinstance(minutes, int) or not 5 <= minutes <= 600):
            raise HTTPException(400, "Minutes must be 5 to 600, or null.")
        store.put("plan_minutes", minutes)
        await hub.broadcast()
        return JSONResponse({"ok": True})

    @app.post("/api/frame")
    async def frame(request: Request) -> JSONResponse:
        data = await request.body()
        if not data or len(data) > 12_000_000:
            raise HTTPException(400, "Send one JPEG frame, under 12 MB.")
        source = request.headers.get("x-source", "capture")
        meta = {"source": source, "trigger": request.headers.get("x-trigger"), "replay": source == "replay"}
        if request.headers.get("x-frame-ts"):
            meta["ts"] = float(request.headers["x-frame-ts"])
        hub.last_frame_ts = time.time()
        hub.capture_seen = True
        if hub.warning and hub.warning.startswith("Capture stopped"):
            hub.warning = None
        latest = settings.frames_dir / "latest.jpg"
        await asyncio.to_thread(latest.write_bytes, data)
        if meta["replay"]:
            # A replay waits for its read, so it can pace itself and keep order.
            await hub.read_one(data, meta)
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

    @app.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse(
            {
                "reader": bool(reader) and not hub.paused,
                "warning": hub.warning,
                "last_frame_age_s": round(time.time() - hub.last_frame_ts, 1) if hub.last_frame_ts else None,
                "session_cost_usd": round(store.session_cost(), 4),
                "cap_usd": settings.session_cap_usd,
            }
        )

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        hub.clients.add(websocket)
        try:
            await websocket.send_text(json.dumps(hub.snapshot()))
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(websocket)

    return app


def make(settings: Settings, with_reader: bool = True) -> FastAPI:
    settings.ensure_dirs()
    kb = KnowledgeBase.load(settings.kb_dir)
    store = Store(settings.db_path)
    reader = None
    if with_reader:
        reader = FrameReader(settings.reader_model, settings.reader_height, SpendingCap(settings.session_cap_usd))
    return create_app(settings, kb, store, reader)
