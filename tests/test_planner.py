from types import SimpleNamespace

from game_companion.costs import SpendingCap
from game_companion.planner import SAFE_LINE, Planner
from game_companion.progress import mark_done
from game_companion.spoilers import Checker, Gate


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        yield from self.chunks

    def get_final_message(self):
        usage = SimpleNamespace(input_tokens=500, output_tokens=60, cache_read_input_tokens=4000, cache_creation_input_tokens=0)
        return SimpleNamespace(usage=usage)


class FakeBeta:
    def __init__(self, chunks):
        self.chunks, self.calls = chunks, []
        self.messages = self

    def stream(self, **kw):
        self.calls.append(kw)
        return FakeStream(self.chunks)


def planner_with(chunks, cap=None):
    fake = FakeBeta(chunks)
    return Planner_kb(fake, cap), fake


def Planner_kb(fake, cap):
    return lambda kb: Planner(kb, cap=cap, client=SimpleNamespace(beta=fake))


def setup(kb):
    prog, _ = mark_done(kb, {"completed": [], "level": 5, "region": "region.alpha"}, ["mission.start"])
    gate = Gate(kb, prog)
    return gate, Checker(gate)


def test_sentences_stream_out_and_detail_splits(kb):
    gate, checker = setup(kb)
    make, fake = planner_with(["Hunt One is next. ", "It is level 5", ".\nDETAIL:\n- Go to the Old Mill."])
    heard = []
    a = make(kb).ask("What next?", gate, checker, on_sentence=heard.append)
    assert heard == ["Hunt One is next.", "It is level 5."]
    assert a.detail == "- Go to the Old Mill." and not a.blocked
    call = fake.calls[0]
    assert call["model"] == "claude-sonnet-5-5" and call["output_config"] == {"effort": "low"}
    assert call["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in call["betas"]
    assert call["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert "SECRET" not in call["system"][1]["text"]  # the gate kept outcomes, notes and identities out


def test_a_locked_name_stops_the_answer(kb):
    gate, checker = setup(kb)
    make, _ = planner_with(["Finish Hunt One first. ", "Then Big Boss waits. ", "Good luck."])
    heard = []
    a = make(kb).ask("What later?", gate, checker, on_sentence=heard.append)
    assert heard == ["Finish Hunt One first."]
    assert a.blocked and a.spoken == "Finish Hunt One first."


def test_fully_blocked_answer_says_the_safe_line(kb):
    gate, checker = setup(kb)
    make, _ = planner_with(["Secret Identity is behind it all."])
    a = make(kb).ask("Who is it?", gate, checker)
    assert a.spoken == SAFE_LINE and a.blocked


def test_blocked_detail_is_dropped(kb):
    gate, checker = setup(kb)
    make, _ = planner_with(["Keep going. DETAIL: after that, Open Door."])
    a = make(kb).ask("Then?", gate, checker)
    assert a.spoken == "Keep going." and a.detail is None and a.blocked


def test_planner_uses_the_cap(kb):
    gate, checker = setup(kb)
    cap = SpendingCap(1.0)
    make, _ = planner_with(["Fine."], cap)
    a = make(kb).ask("Hi", gate, checker)
    assert cap.reserved == 0 and cap.spent == a.cost_usd > 0


def test_a_title_split_across_sentences_is_caught(kb):
    gate, checker = setup(kb)
    make, _ = planner_with(["Head for Big. ", "Boss is next."])
    heard = []
    a = make(kb).ask("Next?", gate, checker, on_sentence=heard.append)
    assert heard == ["Head for Big."] and a.blocked


def test_nothing_follows_a_block(kb):
    gate, checker = setup(kb)
    make, _ = planner_with(["Secret Identity did it. DETAIL: Your contact switches sides."])
    a = make(kb).ask("Who?", gate, checker)
    assert a.spoken == SAFE_LINE and a.detail is None


def test_locked_goal_and_stale_history_stay_out(kb):
    gate, checker = setup(kb)
    make, fake = planner_with(["Fine."])
    p = make(kb)
    p.ask("Hi", gate, checker, goal="mission.act2-boss", history=[{"q": "Who?", "a": "Big Boss, later."}, {"q": "Where?", "a": "The Old Mill."}])
    call = fake.calls[0]
    assert "act2-boss" not in call["system"][1]["text"]
    replayed = [m["content"] for m in call["messages"] if isinstance(m["content"], str)]
    assert replayed == ["Where?", "The Old Mill."]
