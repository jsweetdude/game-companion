import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from game_companion.config import Settings
from game_companion.reader import FrameReading, ReadResult
from game_companion.server import create_app
from game_companion.view import View


def seed(store, completed=("mission.start",), **kw):
    store.put_progress({"completed": list(completed), "level": 5, "region": "region.alpha", **kw})


def test_snapshot_never_carries_spoiler_fields(kb, store):
    seed(store, buildings=["building.forge"])
    snap = View(kb, store).snapshot()
    text = json.dumps(snap)
    assert "SECRET" not in text  # outcome summaries, notes, identities, target summaries
    assert "Big Boss" not in text and "Open Door" not in text  # locked titles


def test_locked_items_have_no_title(kb, store):
    seed(store)
    snap = View(kb, store).snapshot()
    masks = next(c for c in snap["circles"] if c["name"] == "The Masks")
    locked = [it for g in masks["groups"] for it in g.get("items", []) if it["status"] == "locked"]
    assert locked and all(it["name"] == "Locked objective" for it in locked)


def test_goal_defaults_to_top_ranked_and_next_steps(kb, store):
    seed(store)
    snap = View(kb, store).snapshot()
    assert snap["goal"] == "mission.hunt-1"
    assert snap["rank"][0] == "mission.hunt-1"
    assert snap["nearby"] == ["place.alpha-castle"]  # Beta Castle is far above and in another region
    assert snap["tips"]["mission.hunt-1"]["rows"][0]["k"] == "Level"


def test_hideout_upgrade_uses_resources(kb, store):
    seed(store, buildings=["building.forge"])
    store.put("resources", {"crops": 120, "wood": 30, "minerals": 25, "mon": 0, "ts": 1})
    snap = View(kb, store).snapshot()
    hide = next(c for c in snap["circles"] if c["name"] == "Hideout")
    up = hide["groups"][0]["items"][0]
    assert up["name"] == "Upgrade to tier 2" and up["step"] == "Wood 30 of 80"


class FakeReader:
    model = "claude-haiku-5-5"
    height = 720

    def __init__(self, readings):
        self.readings = list(readings)

    def read(self, jpeg, prepared=False):
        r = self.readings.pop(0)
        return ReadResult(r, self.model, {"input_tokens": 1200, "output_tokens": 100}, 0.0002, 5)


def R(**kw):
    base = dict(screen="gameplay", tracker_title=None, tracker_step=None, compass_distance_m=None, banner_text=None,
                notice_text=None, player_level=None, quest_card=None, resources=None, combat=None)
    base.update(kw)
    return FrameReading(**base)


def _jpeg():
    from io import BytesIO

    from PIL import Image

    b = BytesIO()
    Image.new("RGB", (1280, 720)).save(b, format="JPEG")
    return b.getvalue()


def test_server_end_to_end(kb, store, tmp_path):
    seed(store)
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    reader = FakeReader([R(tracker_title="Hunt One", tracker_step="Hunt One step 2", compass_distance_m=120), R(screen="world_map")])
    app = create_app(settings, kb, store, reader)
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        r = c.post("/api/frame", content=_jpeg(), headers={"X-Source": "replay", "X-Frame-Ts": "1000"})
        assert r.status_code == 200
        snap = c.get("/api/state").json()
        hunt = next(it for circ in snap["circles"] for g in circ["groups"] for it in g.get("items", []) if it["id"] == "mission.hunt-1")
        assert hunt["step"] == "Hunt One step 2"
        assert snap["map"]["goalDist"] == {"mission.hunt-1": "120 m"}
        c.post("/api/frame", content=_jpeg(), headers={"X-Source": "replay", "X-Frame-Ts": "1010"})
        snap = c.get("/api/state").json()
        assert snap["map"]["src"].startswith("/frames/map.jpg")
        assert c.get("/frames/map.jpg").status_code == 200
        assert c.post("/api/goal", json={"id": "mission.act2-boss"}).status_code == 400
        assert c.post("/api/goal", json={"id": "mission.side-a"}).status_code == 200
        assert c.get("/api/state").json()["goal"] == "mission.side-a"
        assert c.post("/api/plan", json={"minutes": 60}).status_code == 200
        assert c.get("/assets/..%2Fsecret.txt").status_code == 404
        with c.websocket_connect("/ws") as ws:
            assert json.loads(ws.receive_text())["goal"] == "mission.side-a"
    assert store.session_cost() > 0
