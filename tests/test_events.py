from types import SimpleNamespace

from game_companion.costs import SpendingCap
from game_companion.events import Events, IntentMatch, Tips, is_intent
from game_companion.planner import Planner
from game_companion.progress import mark_done
from game_companion.spoilers import Checker, Gate


class FakeParse:
    def __init__(self, parsed):
        self.parsed, self.calls = parsed, []
        self.messages = self

    def parse(self, **kw):
        self.calls.append(kw)
        usage = SimpleNamespace(input_tokens=800, output_tokens=80, cache_read_input_tokens=0, cache_creation_input_tokens=3000)
        return SimpleNamespace(parsed_output=self.parsed, stop_reason="end_turn", usage=usage)


def events_with(kb, parsed):
    fake = FakeParse(parsed)
    planner = Planner(kb, cap=SpendingCap(1.0), client=SimpleNamespace(beta=fake))
    return Events(planner), fake


def setup(kb):
    prog, _ = mark_done(kb, {"level": 5, "region": "region.alpha"}, ["mission.start"])
    gate = Gate(kb, prog)
    return gate, Checker(gate)


def test_intent_phrases():
    assert is_intent("I'm going to clear Alpha Castle")
    assert is_intent("let's do the goat quest")
    assert is_intent("Make this my goal")
    assert not is_intent("What should I do next?")
    assert not is_intent("Is Alpha Castle too hard?")
    assert not is_intent("I want to know whether this castle is too hard")
    assert not is_intent("I'd like to ask about the farmer quest?")


OPTIONS = [{"id": "mission.side-a", "name": "Lost Goat", "where": "Old Mill"}, {"id": "place.alpha-castle", "name": "Alpha Castle", "where": "Alpha Town"}]


def test_intent_ties_to_an_open_objective(kb):
    gate, checker = setup(kb)
    ev, fake = events_with(kb, IntentMatch(change_goal=True, objective_id="place.alpha-castle", custom_title=None, reply="Alpha Castle it is."))
    result, cost = ev.intent("I'm going to clear the castle", OPTIONS, gate, checker, None)
    assert result == {"id": "place.alpha-castle", "reply": "Alpha Castle it is."} and cost > 0
    assert fake.calls[0]["output_format"] is IntentMatch and fake.calls[0]["fallbacks"] == "default"


def test_intent_never_picks_something_not_offered(kb):
    gate, checker = setup(kb)
    ev, _ = events_with(kb, IntentMatch(change_goal=True, objective_id="mission.act2-boss", custom_title="Big Boss hunt", reply="On to Big Boss."))
    result, _ = ev.intent("I'm going after the boss", OPTIONS, gate, checker, None)
    assert "id" not in result and "custom_title" not in result  # locked id refused, locked name refused
    assert result["reply"] is None


def test_intent_custom_goal(kb):
    gate, checker = setup(kb)
    ev, _ = events_with(kb, IntentMatch(change_goal=True, objective_id=None, custom_title="Hunt for horses", reply="Custom goal: horses."))
    result, _ = ev.intent("I want to find a better horse", OPTIONS, gate, checker, None)
    assert result["custom_title"] == "Hunt for horses"


def test_tips_are_checked(kb):
    gate, checker = setup(kb)
    ev, _ = events_with(kb, Tips(rows=[{"k": "Level", "t": "Recommended 5. You're 5."}, {"k": "Later", "t": "Then Big Boss waits."}]))
    rows, _ = ev.tips("mission.hunt-1", gate, checker)
    assert rows == [{"k": "Level", "t": "Recommended 5. You're 5."}]  # everything from the locked name on is dropped


def test_a_question_is_not_a_goal_change(kb):
    gate, checker = setup(kb)
    ev, _ = events_with(kb, IntentMatch(change_goal=False, objective_id=None, custom_title=None, reply=""))
    result, _ = ev.intent("I'm going to ask about the castle", OPTIONS, gate, checker, None)
    assert result == {"no_change": True}
