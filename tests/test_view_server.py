import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from game_companion.config import Settings
from game_companion.reader import FrameReading, ReadResult
from game_companion.server import create_app
from game_companion.view import View


def seed(store, completed=("mission.start",), kb=None, **kw):
    from game_companion.kb import KnowledgeBase  # noqa: F401
    from game_companion.progress import mark_done

    base = {"level": 5, "region": "region.alpha", **kw}
    if kb is not None:
        base, _ = mark_done(kb, base, list(completed))
    else:
        base.update({"confirmed": list(completed), "completed": list(completed)})
    store.put_progress(base)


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
            first = json.loads(ws.receive_text())
            assert first["type"] == "state" and first["data"]["goal"] == "mission.side-a"
            assert json.loads(ws.receive_text())["type"] == "chat"
    assert store.session_cost() > 0


def test_locked_rows_have_opaque_ids(kb, store):
    seed(store)
    snap = View(kb, store).snapshot()
    text = json.dumps(snap)
    assert "act2-boss" not in text and "act2-door" not in text and "dojo-late" not in text


def test_replay_respects_pause_and_missing_reader(kb, store, tmp_path):
    seed(store)
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    with TestClient(create_app(settings, kb, store, None)) as c:
        r = c.post("/api/frame", content=_jpeg(), headers={"X-Source": "replay"})
        assert r.status_code == 503
    app = create_app(settings, kb, store, FakeReader([R()]))
    with TestClient(app) as c:
        app.state.hub.paused = True
        r = c.post("/api/frame", content=_jpeg(), headers={"X-Source": "replay"})
        assert r.status_code == 503


def test_open_to_the_phone_needs_the_key(kb, store, tmp_path):
    seed(store)
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    with TestClient(create_app(settings, kb, store, None, key="k123")) as c:
        assert c.get("/api/state").status_code == 401
        assert c.get("/?key=wrong").status_code == 401
        assert c.get("/?key=k123").status_code == 200
        assert c.get("/api/state").status_code == 200  # the cookie from the first visit
    with TestClient(create_app(settings, kb, store, None, key="k123")) as c:
        assert c.post("/api/frame", content=_jpeg(), headers={"X-Key": "k123"}).status_code == 200


def test_restart_sends_a_waiting_completion_to_john(kb, store, tmp_path):
    seed(store)
    store.put("candidate", {"mission_id": "mission.hunt-1", "ts": 1, "seen_tracker": True, "absent0": 0})
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    with TestClient(create_app(settings, kb, store, None)):
        pass
    prog = store.progress()
    assert "mission.hunt-1" in prog["pending"] and "mission.hunt-1" not in prog["completed"]


def test_oversized_frame_is_refused(kb, store, tmp_path):
    seed(store)
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    with TestClient(create_app(settings, kb, store, None)) as c:
        r = c.post("/api/frame", content=b"x" * 10, headers={"Content-Length": "999999999"})
        assert r.status_code == 413


class FakePlanner:
    model = "claude-sonnet-5-5"

    def __init__(self):
        self.calls = []

    def ask(self, q, gate, checker, goal=None, state=None, history=(), frame_jpeg=None, on_sentence=None, effort="low"):
        from game_companion.planner import Answer

        self.calls.append({"q": q, "goal": goal, "state": state, "history": list(history), "frame": frame_jpeg})
        if on_sentence:
            on_sentence("Hunt One is next.")
        return Answer(spoken="Hunt One is next.", detail="- Go to the Old Mill.", blocked=False, ms_first_sentence=900, ms_total=1500, cost_usd=0.01, usage={"input_tokens": 100})


class FakeEars:
    def hear(self, audio):
        from game_companion.voice import Heard

        return Heard("what next" if audio else "", 120, 1.5)


def _drain(ws, until):
    for _ in range(20):
        m = json.loads(ws.receive_text())
        if m["type"] == until[0] and (len(until) < 2 or until[1](m)):
            return m
    raise AssertionError("message never came")


def test_typed_and_spoken_questions(kb, store, tmp_path):
    seed(store)
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    planner = FakePlanner()
    app = create_app(settings, kb, store, None, planner=planner, ears=FakeEars())
    with TestClient(app) as c:
        with c.websocket_connect("/ws") as ws:
            _drain(ws, ("chat",))
            r = c.post("/api/ask", json={"text": "What next?"})
            assert r.status_code == 200
            s1 = _drain(ws, ("sentence",))
            assert s1["sentence"] == "Hunt One is next." and s1["speak"] is False  # typed: shown, not spoken
            done = _drain(ws, ("answer", lambda m: m["turn"]["state"] == "done"))
            assert done["turn"]["detail"] == "- Go to the Old Mill."
            r = c.post("/api/ask/audio", content=b"fake-audio", headers={"Content-Type": "audio/webm"})
            assert r.json()["heard"] == "what next"
            s2 = _drain(ws, ("sentence",))
            assert s2["speak"] is True  # spoken question: spoken answer
            _drain(ws, ("answer", lambda m: m["turn"]["state"] == "done"))
        assert c.post("/api/ask", json={"text": "  "}).status_code == 400
    assert planner.calls[1]["history"][0]["q"] == "What next?"  # follow-ups see the last exchange
    assert store.session_cost() >= 0.02
    assert [e["q"] for e in store.events(kinds=("qa",))] == ["What next?", "what next"]


def test_question_guards(kb, store, tmp_path):
    seed(store)
    settings = Settings(vault_dir=tmp_path / "vault", data_dir=tmp_path / "data")
    settings.ensure_dirs()
    app = create_app(settings, kb, store, None, planner=FakePlanner(), ears=FakeEars())
    with TestClient(app) as c:
        assert c.post("/api/ask", json={"text": "hi"}, headers={"Origin": "http://evil.example"}).status_code == 403
        assert c.post("/api/ask", content=b"text=hi", headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
        assert c.post("/api/ask", json={"text": 5}).status_code == 400
        hub = app.state.hub
        for _ in range(3):
            hub.chat.append({"id": "x", "q": "q", "state": "thinking"})
        assert c.post("/api/ask", json={"text": "one more"}).status_code == 429
        hub.chat.clear()
        turn = hub.new_turn("Is Big Boss next?", "typed")
        assert hub.public(turn)["q"] == "(hidden until you get there)"


def test_planner_billing_refusal_raises_credit_too_low(kb):
    import anthropic
    import httpx2
    import pytest

    from game_companion.costs import SpendingCap
    from game_companion.planner import Planner
    from game_companion.progress import mark_done
    from game_companion.reader import CreditTooLow
    from game_companion.spoilers import Checker, Gate

    class Refusing:
        messages = None

        def stream(self, **kw):
            resp = httpx2.Response(402, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
            raise anthropic.APIStatusError("Your credit balance is too low.", response=resp, body=None)

    fake = Refusing()
    fake.messages = fake
    prog, _ = mark_done(kb, {"level": 5}, ["mission.start"])
    gate = Gate(kb, prog)
    cap = SpendingCap(1.0)
    p = Planner(kb, cap=cap, client=SimpleNamespace(beta=fake))
    with pytest.raises(CreditTooLow):
        p.ask("hi", gate, Checker(gate))
    assert cap.spent == 0 and cap.reserved == 0
