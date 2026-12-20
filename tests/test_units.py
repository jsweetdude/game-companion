from types import SimpleNamespace

import anthropic
import pytest

from game_companion import oncourse
from game_companion.costs import CapReached, SpendingCap, cost_of
from game_companion.match import Matcher, norm
from game_companion.reader import CreditTooLow, FrameReader, FrameReading


# Matching ----------------------------------------------------------------------


def test_norm():
    assert norm("The Lord’s Favor!") == "the lord's favor"


def test_match_exact_fuzzy_and_none(kb):
    m = Matcher(kb)
    assert m.mission("Hunt One") == "mission.hunt-1"
    assert m.mission("HUNT ONE") == "mission.hunt-1"
    assert m.mission("Hunt Onee") == "mission.hunt-1"
    assert m.mission("Something Else Entirely") is None
    assert m.mission("") is None


# Costs ---------------------------------------------------------------------------


def test_cost_haiku_reader_read():
    usage = {"input_tokens": 1211, "output_tokens": 105, "cache_read_input_tokens": 2799, "cache_creation_input_tokens": 0}
    c = cost_of("claude-haiku-5-5", usage)
    assert c == pytest.approx((1211 * 0.10 + 105 * 0.50 + 2799 * 0.01) / 1e6)


def test_cost_long_prompt_rate():
    short = cost_of("claude-haiku-5-5", {"input_tokens": 100_000, "output_tokens": 0})
    long = cost_of("claude-haiku-5-5", {"input_tokens": 100_001, "output_tokens": 0})
    assert long > 4 * short


def test_cap():
    cap = SpendingCap(0.01)
    cap.check()
    cap.add(0.02)
    with pytest.raises(CapReached):
        cap.check()


# Reader with a stand-in client ----------------------------------------------------------


class FakeMessages:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls = reply, exc, []

    def parse(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.reply


def _reply(stop="end_turn", parsed=None):
    usage = SimpleNamespace(input_tokens=1200, output_tokens=100, cache_read_input_tokens=2800, cache_creation_input_tokens=0)
    return SimpleNamespace(stop_reason=stop, parsed_output=parsed, usage=usage, _request_id="req_x")


def _png():
    from io import BytesIO

    from PIL import Image

    b = BytesIO()
    Image.new("RGB", (1920, 1080), (10, 20, 30)).save(b, format="PNG")
    return b.getvalue()


def test_reader_sends_one_cached_image_call_with_thinking_off():
    reading = FrameReading(screen="gameplay", tracker_title="X", tracker_step=None, compass_distance_m=5, banner_text=None,
                           notice_text=None, player_level=None, quest_card=None, resources=None, combat=False)
    fm = FakeMessages(_reply(parsed=reading))
    r = FrameReader(height=720, client=SimpleNamespace(messages=fm))
    res = r.read(_png())
    assert res.reading == reading and res.error is None and res.cost_usd > 0
    call = fm.calls[0]
    assert call["thinking"] == {"type": "disabled"}
    assert call["model"] == "claude-haiku-5-5"
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["output_format"] is FrameReading
    content = call["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"


def test_reader_refusal_and_cutoff_are_errors():
    for stop in ("refusal", "max_tokens"):
        r = FrameReader(client=SimpleNamespace(messages=FakeMessages(_reply(stop=stop))))
        res = r.read(_png())
        assert res.reading is None and res.error


def test_reader_credit_error_is_raised():
    import httpx2

    resp = httpx2.Response(400, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    exc = anthropic.BadRequestError("Your credit balance is too low to access the Anthropic API.", response=resp, body=None)
    r = FrameReader(client=SimpleNamespace(messages=FakeMessages(exc=exc)))
    with pytest.raises(CreditTooLow):
        r.read(_png())


def test_reader_respects_cap():
    r = FrameReader(client=SimpleNamespace(messages=FakeMessages(_reply())), cap=SpendingCap(0.0))
    with pytest.raises(CapReached):
        r.read(_png())


# On-course check ---------------------------------------------------------------------------


def _rd(ts, d, title="Hunt One", screen="gameplay"):
    return {"ts": ts, "screen": screen, "tracker_title": title, "compass_distance_m": d}


def _match(title):
    return {"Hunt One": "mission.hunt-1"}.get(title)


def test_oncourse_unknown_cases():
    rs = [_rd(0, 300)]
    assert oncourse.judge(rs, None, 0, _match) == "unknown"
    assert oncourse.judge(rs, "roam", 0, _match) == "unknown"
    assert oncourse.judge([_rd(0, 300, title="Other")], "mission.hunt-1", 0, _match) == "unknown"
    assert oncourse.judge([_rd(0, 300, screen="menu")], "mission.hunt-1", 0, _match) == "unknown"
    assert oncourse.judge([_rd(0, None)], "mission.hunt-1", 0, _match) == "unknown"


def test_oncourse_closing_and_rising():
    closing = [_rd(t * 10, 400 - t * 20) for t in range(10)]
    assert oncourse.judge(closing, "mission.hunt-1", 90, _match) == "on"
    rising = [_rd(t * 10, 200 + t * 40) for t in range(10)]
    assert oncourse.judge(rising, "mission.hunt-1", 90, _match) == "off"
    spike = [_rd(0, 200), _rd(10, 190), _rd(20, 400)]  # one bad frame is not a detour
    assert oncourse.judge(spike, "mission.hunt-1", 20, _match) == "on"


def test_oncourse_segments():
    pts = [oncourse.Point(t, "on") for t in range(0, 120, 10)] + [oncourse.Point(t, "off") for t in range(120, 300, 10)]
    segs = oncourse.segments(pts, 0, 300, lambda t: str(int(t)))
    assert [s["state"] for s in segs] == ["on", "off"]
    assert segs[0]["min"] == 2.0 and segs[1]["min"] == 3.0


def test_oncourse_gap_becomes_unknown():
    pts = [oncourse.Point(0, "on"), oncourse.Point(10, "on")]
    segs = oncourse.segments(pts, 0, 600, lambda t: str(int(t)))
    assert segs[-1]["state"] == "unknown" and segs[-1]["min"] > 8


def test_oncourse_needs_a_distance_now():
    rs = [_rd(0, 30), _rd(10, None)]
    assert oncourse.judge(rs, "mission.hunt-1", 10, _match) == "unknown"


def test_match_tie_is_unknown(kb):
    from game_companion.match import Matcher

    m = Matcher(kb)
    m._missions = {"road east": ["mission.a"], "road fast": ["mission.b"]}
    assert m.mission("Road Last") is None


def test_low_credit_402_pauses():
    import httpx2

    resp = httpx2.Response(402, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    exc = anthropic.APIStatusError("Your credit balance is too low to access the Anthropic API.", response=resp, body=None)
    r = FrameReader(client=SimpleNamespace(messages=FakeMessages(exc=exc)))
    with pytest.raises(CreditTooLow):
        r.read(_png())


def test_unparsable_reply_is_a_failed_read_and_keeps_its_cost():
    from pydantic import ValidationError

    try:
        FrameReading.model_validate_json('{"screen": "gameplay", "tracker_ti')
    except ValidationError as e:
        exc = e
    cap = SpendingCap(1.0)
    r = FrameReader(client=SimpleNamespace(messages=FakeMessages(exc=exc)), cap=cap)
    res = r.read(_png())
    assert res.reading is None and "did not parse" in res.error
    assert cap.spent > 0 and cap.reserved == 0


def test_bad_frame_is_a_failed_read():
    r = FrameReader(client=SimpleNamespace(messages=FakeMessages(_reply())))
    res = r.read(b"not an image")
    assert res.reading is None and res.error.startswith("bad frame")


def test_cap_reserves_before_the_call():
    cap = SpendingCap(0.005)
    held = cap.reserve(0.004)
    with pytest.raises(CapReached):
        cap.reserve(0.004)  # a second call in flight would overshoot
    cap.settle(held, 0.0003)
    assert cap.spent == pytest.approx(0.0003) and cap.reserved == 0


def test_unpriced_model_is_refused():
    from game_companion.costs import UnpricedModel

    with pytest.raises(UnpricedModel):
        FrameReader(model="claude-unknown-9", client=SimpleNamespace(messages=FakeMessages(_reply())))
