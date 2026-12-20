from game_companion.reader import FrameReading
from game_companion.rules import CANDIDATE_TTL_S, Rules


def R(screen="gameplay", **kw):
    base = dict(
        tracker_title=None, tracker_step=None, compass_distance_m=None, banner_text=None, notice_text=None,
        player_level=None, quest_card=None, resources=None, combat=None,
    )
    base.update(kw)
    return FrameReading(screen=screen, **base)


def setup(kb, store, completed=("mission.start",), level=5):
    store.put_progress({"completed": list(completed), "level": level, "region": "region.alpha"})
    return Rules(kb, store)


def test_tracker_change_marks_mission_started(kb, store):
    rules = setup(kb, store)
    out = rules.apply(R(tracker_title="Hunt One", tracker_step="Hunt One step 1"), ts=100)
    assert any(e["kind"] == "tracker" and e["mission_id"] == "mission.hunt-1" for e in out.events)
    assert "mission.hunt-1" in store.progress()["started"]


def test_misread_title_still_matches(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt 0ne"), ts=100)
    assert store.get("tracker")["mission_id"] == "mission.hunt-1"


def test_completion_needs_card_and_tracker(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    assert "mission.hunt-1" not in store.progress()["completed"]  # card alone is not enough
    rules.apply(R(tracker_title="Lost Goat"), ts=130)
    prog = store.progress()
    assert "mission.hunt-1" in prog["completed"]


def test_target_killed_card_credits_tracked_hunt(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Some Name / TARGET KILLED / Open Objective Board"), ts=110)
    rules.apply(R(), ts=120)
    rules.apply(R(), ts=130)
    assert "mission.hunt-1" in store.progress()["completed"]


def test_card_without_tracker_is_held_for_john(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Lost Goat"), ts=100)
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    prog = store.progress()
    assert "mission.hunt-1" not in prog["completed"]
    assert "mission.hunt-1" in prog["pending"]


def test_candidate_expires_to_pending(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    rules.apply(R(screen="menu"), ts=110 + CANDIDATE_TTL_S + 1)
    prog = store.progress()
    assert "mission.hunt-1" in prog["pending"] and "mission.hunt-1" not in prog["completed"]


def test_level_only_from_inventory(kb, store):
    rules = setup(kb, store, level=5)
    rules.apply(R(screen="gameplay", player_level=12), ts=100)  # e.g. the Mastery hexagon
    assert store.progress()["level"] == 5
    rules.apply(R(screen="inventory", player_level=6), ts=110)
    assert store.progress()["level"] == 6
    rules.apply(R(screen="inventory", player_level=40), ts=120)  # implausible jump
    assert store.progress()["level"] == 6


def test_banner_sets_place_and_region(kb, store):
    rules = setup(kb, store)
    rules.apply(R(banner_text="Beta Port"), ts=100)
    assert store.get("place")["name"] == "Beta Port"
    assert store.progress()["region"] == "region.beta"


def test_finish_moves_open_candidate_to_pending(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    rules.finish(ts=200)
    assert "mission.hunt-1" in store.progress()["pending"]
