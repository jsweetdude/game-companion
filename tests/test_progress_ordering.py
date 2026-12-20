from game_companion import ordering
from game_companion.progress import infer_completed, mark_done


def test_requirements_are_followed_back(kb):
    done, inferred = infer_completed(kb, {"completed": ["mission.hunt-2"]})
    assert {"mission.hunt-1", "mission.start"} <= done
    assert all(why.startswith("required before") for _, why in inferred)


def test_sole_unlock_is_inferred(kb):
    done, _ = infer_completed(kb, {"completed": ["mission.hunt-1"], "buildings": ["building.forge"]})
    assert "mission.forge-quest" in done


def test_sole_unlock_waits_for_its_act(kb):
    done, _ = infer_completed(kb, {"completed": ["mission.start"], "buildings": ["building.forge"]})
    assert "mission.forge-quest" not in done


def test_unlock_with_two_sources_is_not_inferred(kb):
    # The Dojo can come from an act 1 or an act 2 mission: guessing either could open spoilers.
    done, _ = infer_completed(kb, {"completed": ["mission.start"], "buildings": ["building.dojo"]})
    assert "mission.dojo-a" not in done
    assert "mission.dojo-late" not in done
    assert "mission.act2-door" not in done


def test_nothing_inferred_past_the_confirmed_act(kb):
    done, _ = infer_completed(kb, {"completed": ["mission.start"]})
    assert all(kb.missions[m]["story_point"]["act"] in ("prologue",) for m in done)


def test_mark_done_clears_pending(kb):
    p, _ = mark_done(kb, {"completed": [], "pending": ["mission.hunt-1"]}, ["mission.hunt-1"])
    assert "mission.hunt-1" in p["completed"] and p["pending"] == []


def test_open_missions_and_act_gate(kb):
    prog = {"completed": ["mission.start"], "level": 5}
    plan = ordering.plan(kb, prog)
    assert "mission.hunt-1" in plan.open
    assert "mission.hunt-2" not in plan.open  # needs hunt-1
    assert "mission.act2-boss" not in plan.open  # act 2, no requirements: waits for the act
    assert "mission.act2-door" not in plan.open


def test_later_act_opens_by_its_own_requirements(kb):
    prog, _ = mark_done(kb, {"completed": []}, ["mission.hunt-2"])
    plan = ordering.plan(kb, prog)
    assert "mission.act2-door" in plan.open
    assert "mission.act2-boss" not in plan.open  # still act 1 until an act 2 mission is done


def test_stage_actions_rank_first(kb):
    plan = ordering.plan(kb, {"completed": ["mission.start"], "level": 5, "region": "region.alpha"})
    ids = plan.rank_ids()
    assert ids[0] == "mission.hunt-1"
    assert ids.index("mission.side-a") < ids.index("mission.forge-quest")
    assert plan.ranked[0].stage_action


def test_far_above_is_ranked_late_and_says_so(kb):
    plan = ordering.plan(kb, {"completed": ["mission.start"], "level": 5, "region": "region.alpha"})
    far = next(r for r in plan.ranked if r.id == "mission.far")
    assert far.id == plan.rank_ids()[-1]
    assert "come back later" in far.why


def test_overlapping_stages(kb):
    prog, _ = mark_done(kb, {"completed": []}, ["mission.hunt-2"])
    stages = [s["id"] for s in ordering.active_stages(kb, prog)]
    assert stages == ["stage.02-act2"]


def test_target_done_when_all_its_missions_are(kb):
    assert not ordering.is_done(kb, {"completed": ["mission.hunt-1"]}, "target.masked")
    assert ordering.is_done(kb, {"completed": ["mission.hunt-1", "mission.hunt-2"]}, "target.masked")
