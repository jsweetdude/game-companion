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
    from game_companion.progress import mark_done

    prog, _ = mark_done(kb, {"level": level, "region": "region.alpha"}, list(completed))
    store.put_progress(prog)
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


def test_target_killed_card_credits_tracked_hunt_only_for_its_target(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Some Name / TARGET KILLED / Open Objective Board"), ts=110)
    rules.apply(R(), ts=120)
    rules.apply(R(), ts=130)
    assert "mission.hunt-1" not in store.progress()["completed"]  # someone else died
    rules.apply(R(tracker_title="Hunt One"), ts=140)
    rules.apply(R(notice_text="Secret Identity / TARGET KILLED / Open Objective Board"), ts=150)
    rules.apply(R(), ts=160)
    rules.apply(R(), ts=170)
    assert "mission.hunt-1" in store.progress()["completed"]


def test_objective_completed_is_not_a_quest_completion(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    out = rules.apply(R(notice_text="Objective Completed / Hunt One"), ts=110)
    assert not any(e["kind"] == "completion_seen" for e in out.events)


def test_approximate_title_cannot_surface_a_locked_mission(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Big Bos"), ts=100)  # one letter from a locked act 2 mission
    assert store.get("tracker")["mission_id"] is None
    assert "mission.act2-boss" not in store.progress().get("started", [])


def test_unreadable_new_title_is_not_a_switch(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    rules.apply(R(tracker_title="Zzqx Vvwy"), ts=120)
    assert "mission.hunt-1" not in store.progress()["completed"]


def test_tracker_from_another_session_does_not_back_a_card(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    t = store.get("tracker")
    store.put("tracker", {**t, "session": store.session - 1})
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    prog = store.progress()
    assert "mission.hunt-1" in prog["pending"] and "mission.hunt-1" not in prog["completed"]


def test_second_card_keeps_the_first_as_pending(kb, store):
    rules = setup(kb, store)
    rules.apply(R(tracker_title="Hunt One"), ts=100)
    rules.apply(R(notice_text="Hunt One / QUEST COMPLETED"), ts=110)
    rules.apply(R(notice_text="Lost Goat / QUEST COMPLETED"), ts=115)
    assert "mission.hunt-1" in store.progress()["pending"]


def test_inferred_completion_does_not_open_a_later_act(kb, store):
    from game_companion import ordering
    from game_companion.progress import mark_done

    prog, _ = mark_done(kb, {"completed": [], "buildings": ["building.forge"]}, ["mission.hunt-1"])
    assert "mission.forge-quest" in prog["completed"] and "mission.forge-quest" not in prog["confirmed"]
    assert "mission.act2-forge" not in ordering.plan(kb, prog).open  # inferred: not enough for act 2
    prog, _ = mark_done(kb, prog, ["mission.forge-quest"])
    assert "mission.act2-forge" in ordering.plan(kb, prog).open  # confirmed: opens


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
