import io
from types import SimpleNamespace

from PIL import Image, ImageDraw

from game_companion.detector import BADGES, TABS, Detector, gray, tab_of
from game_companion.mapfind import MapFinder, MapPoints, Point


def frame(open_tab=None, badges=True):
    """A stand-in menu bar drawn on a dark frame: dim labels, one bright."""
    im = Image.new("RGB", (1280, 720), (20, 20, 22))
    d = ImageDraw.Draw(im)
    if badges:
        for (x0, y0, x1, y1) in BADGES:
            d.rectangle((x0 + 4, y0 + 4, x1 - 4, y1 - 4), outline=(220, 220, 220), width=2)
    for name, (x0, y0, x1, y1) in TABS.items():
        shade = 235 if name == open_tab else 110
        d.rectangle((x0 + 6, y0 + 6, x1 - 6, y1 - 8), fill=(shade, shade, shade))
    b = io.BytesIO()
    im.save(b, format="JPEG", quality=92)
    return b.getvalue()


def test_tab_detection():
    assert tab_of(gray(frame("world_map"))) == "world_map"
    assert tab_of(gray(frame("inventory"))) == "inventory"
    assert tab_of(gray(frame(None))) is None  # a menu bar with nothing lit
    assert tab_of(gray(frame("world_map", badges=False))) is None  # no L1/R1: not a menu


def test_two_in_a_row_then_cooldown():
    d = Detector(cooldown_s=20)
    assert d.feed(frame("world_map"), 0) is None  # first sighting
    assert d.feed(frame("world_map"), 0.3) == "world_map"  # second in a row
    assert d.feed(frame("world_map"), 0.6) is None  # cooling down
    assert d.feed(frame("mastery"), 1.0) is None and d.feed(frame("mastery"), 1.3) is None  # not a trigger screen
    d.feed(frame(None, badges=False), 1.6)  # one flicker is not leaving the menus
    d.feed(frame("world_map"), 1.7)
    assert d.feed(frame("world_map"), 1.8) is None
    for t_ in (2.0, 2.3, 2.6):
        d.feed(frame(None, badges=False), t_)  # back to the game for a second
    d.feed(frame("world_map"), 3.0)
    assert d.feed(frame("world_map"), 3.3) == "world_map"  # a new visit triggers again


class FakeParse:
    def __init__(self, parsed):
        self.parsed = parsed
        self.messages = self

    def parse(self, **kw):
        usage = SimpleNamespace(input_tokens=2800, output_tokens=40, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(parsed_output=self.parsed, stop_reason="end_turn", usage=usage)


def test_mapfinder_drops_points_off_the_image():
    mf = MapFinder(client=SimpleNamespace(beta=FakeParse(MapPoints(player=Point(x=649, y=480), tracked_marker=Point(x=5000, y=10)))))
    pts, cost = mf.find(b"jpeg", 1920, 1080)
    assert pts.player == Point(x=649, y=480) and pts.tracked_marker is None and cost > 0


def test_map_panel_crops_to_found_points(kb, store):
    from game_companion.progress import mark_done
    from game_companion.view import View

    prog, _ = mark_done(kb, {"level": 5, "region": "region.alpha"}, ["mission.start"])
    store.put_progress(prog)
    store.put("goal", {"id": "mission.hunt-1"})
    store.put("tracker", {"title": "Hunt One", "mission_id": "mission.hunt-1", "ts": 10})
    store.put("map_frame", {"ts": 100.0, "w": 1920, "h": 1080, "mission_id": "mission.hunt-1"})
    store.put("map_points", {"ts": 100.0, "you": {"x": 649, "y": 480}, "marker": {"x": 900, "y": 300}})
    m = View(kb, store).snapshot()["map"]
    assert m["you"] == {"x": 649, "y": 480}
    assert m["goalPoint"] == {"mission.hunt-1": "tracked"} and m["points"][0]["x"] == 900
    store.put("map_points", {"ts": 99.0, "you": {"x": 1, "y": 1}, "marker": None})  # points from an older map
    assert View(kb, store).snapshot()["map"]["you"] is None


def test_dimmed_picture_still_reads():
    import numpy as np

    a = gray(frame("world_map")) * 0.7
    assert tab_of(np.clip(a, 0, 255)) == "world_map"


def test_whole_map_when_the_goal_is_not_found(kb, store):
    from game_companion.progress import mark_done
    from game_companion.view import View

    prog, _ = mark_done(kb, {"level": 5, "region": "region.alpha"}, ["mission.start"])
    store.put_progress(prog)
    store.put("goal", {"id": "mission.hunt-1"})
    store.put("map_frame", {"ts": 100.0, "w": 1920, "h": 1080, "mission_id": "mission.side-a"})
    store.put("map_points", {"ts": 100.0, "you": {"x": 649, "y": 480}, "marker": {"x": 900, "y": 300}})
    m = View(kb, store).snapshot()["map"]
    assert m["goalPoint"] == {}  # the map tracked another quest: its marker is not the goal
