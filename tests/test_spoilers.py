import json

from game_companion.progress import mark_done
from game_companion.spoilers import Checker, Gate, parse_story
from game_companion.view import View


def gate_at(kb, completed, **kw):
    prog, _ = mark_done(kb, {"completed": [], "level": 5, "region": "region.alpha", **kw}, list(completed))
    return Gate(kb, prog, kw.get("tracker"))


def test_locked_mission_shows_nothing_but_its_id(kb):
    g = gate_at(kb, ["mission.start"])
    assert g.mission("mission.hunt-2") == {"id": "mission.hunt-2", "status": "locked"}


def test_open_mission_hides_outcome_notes_choices_and_later_steps(kb):
    g = gate_at(kb, ["mission.start"])
    m = g.mission("mission.hunt-1")
    assert m["status"] == "active" and m["name"] == "Hunt One"
    assert "outcome_summary" not in m and "notes" not in m and "choices" not in m
    assert [s["n"] for s in m["steps"]] == [1]
    assert "SECRET" not in json.dumps(m)


def test_steps_follow_the_tracker(kb):
    prog, _ = mark_done(kb, {"completed": [], "level": 5}, ["mission.start"])
    g = Gate(kb, prog, {"mission_id": "mission.hunt-1", "step": "Hunt One step 2"})
    assert [s["n"] for s in g.mission("mission.hunt-1")["steps"]] == [1, 2]


def test_done_mission_opens_its_outcome(kb):
    g = gate_at(kb, ["mission.hunt-1"])
    assert g.mission("mission.hunt-1")["outcome_summary"] == "SECRET OUTCOME"


def test_target_identity_waits_for_the_whole_target(kb):
    g = gate_at(kb, ["mission.hunt-1"])
    t = g.target("target.masked")
    assert t["masked_label"] == "The Masked" and "identity" not in t
    g2 = gate_at(kb, ["mission.hunt-2"])
    assert g2.target("target.masked")["identity"] == "SECRET IDENTITY"


def test_unlock_links_only_to_visible_things(kb):
    g = gate_at(kb, ["mission.start"])
    assert g.mission("mission.hunt-1")["unlocks"] == []


def test_story_blocks_follow_reveal_after(kb):
    g = gate_at(kb, ["mission.start"])
    ids = [b["beat_id"] for b in g.story_blocks()]
    assert ids == ["beat.one"]
    g2 = gate_at(kb, ["mission.hunt-2"])
    assert [b["beat_id"] for b in g2.story_blocks()] == ["beat.one", "beat.two"]


def test_parse_story():
    text = 'Intro\n{"beat_id": "b1", "reveal_after": ["m1"]}\nOne.\n\n{"beat_id": "b2", "reveal_after": ["m2"]}\nTwo.\n'
    assert parse_story(text) == [("b1", ["m1"], "One."), ("b2", ["m2"], "Two.")]


def test_checker_flags_locked_names_and_identities(kb):
    c = Checker(gate_at(kb, ["mission.start"]))
    kinds = {h.kind for h in c.check("After Hunt Two you face Big Boss, who is really Secret Identity.")}
    assert {"mission", "identity"} <= kinds
    assert c.check("Lord Kurogane waits at the end.")  # a name found only in locked story text


def test_checker_passes_what_john_can_see(kb):
    c = Checker(gate_at(kb, ["mission.start"]))
    assert c.clean("Hunt One starts near the Old Mill in Alpha Vale. Alpha Castle is level 6.")
    assert c.clean("The Masked is the target you are hunting.")


def test_checker_opens_up_with_progress(kb):
    c = Checker(gate_at(kb, ["mission.hunt-2"]))
    assert c.clean("Hunt Two is done.")
    assert c.clean("Secret Identity was the one behind the mask.")


def test_dashboard_passes_the_checker(kb, store):
    prog, _ = mark_done(kb, {"completed": [], "level": 5, "region": "region.alpha", "buildings": ["building.forge"]}, ["mission.start"])
    store.put_progress(prog)
    snap = View(kb, store).snapshot()
    c = Checker(Gate(kb, prog))
    assert c.check(json.dumps(snap)) == []


def test_likely_completion_does_not_open_story_or_outcomes(kb):
    # The Forge implies Hammer Time, but only as a likely inference.
    prog, _ = mark_done(kb, {"completed": [], "buildings": ["building.forge"]}, ["mission.hunt-1"])
    g = Gate(kb, prog)
    assert g.status("mission.forge-quest") == "done"
    assert "outcome_summary" not in g.mission("mission.forge-quest")
    assert "outcome_summary" in g.mission("mission.start")  # strictly required by a confirmed mission


def test_everyday_word_titles_match_only_as_titles(kb):
    c = Checker(gate_at(kb, ["mission.start"]))
    c.title_terms["The Mission"] = "mission"
    import re
    c._title_re = re.compile(r"(?<![A-Za-z0-9])(The Mission)(?![A-Za-z0-9])")
    assert c.clean("I can't say what the mission after this is.")
    assert not c.clean("Next comes The Mission, in the north.")
