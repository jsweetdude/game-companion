"""The frame reader: one game frame in, fixed fields out.

Each read is a single Messages API call to Haiku with thinking off and a
structured reply, so the rules never parse free text. The instructions sit in
a cached system block; the frame is the only fresh input.
"""

from __future__ import annotations

import base64
import io
import time
from dataclasses import dataclass
from typing import Literal, Optional

import anthropic
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

from .costs import MAX_CALL_USD, SpendingCap, cost_of, require_price

Screen = Literal[
    "gameplay",
    "world_map",
    "objectives",
    "inventory",
    "mastery",
    "hideout",
    "codex",
    "loading",
    "cutscene",
    "dialogue",
    "menu",
    "other",
]


class QuestCard(BaseModel):
    title: Optional[str] = Field(description="Quest title on the Objectives detail panel")
    level: Optional[int] = Field(description="Recommended level in the card's diamond")
    step: Optional[str] = Field(description="Current step on the card")


class Resources(BaseModel):
    crops: Optional[int]
    wood: Optional[int]
    minerals: Optional[int]
    mon: Optional[int]


class FrameReading(BaseModel):
    screen: Screen
    tracker_title: Optional[str] = Field(description="Quest title in the upper-left tracker")
    tracker_step: Optional[str] = Field(description="Instruction line under the tracker title")
    compass_distance_m: Optional[int] = Field(description="Meters printed by the quest marker on the compass")
    banner_text: Optional[str] = Field(description="Place name banner under the compass")
    notice_text: Optional[str] = Field(description="Center or side notice card, lines joined with ' / '")
    player_level: Optional[int] = Field(description="Only from Inventory's Level readout or a level-up card")
    quest_card: Optional[QuestCard]
    resources: Optional[Resources] = Field(description="Hideout resource strip, upper right")
    combat: Optional[bool] = Field(description="True when the player is plainly in a fight")


SYSTEM_PROMPT = """\
You read one frame from Assassin's Creed Shadows on a PS5 and report what is printed on screen, as fixed fields.

Rules:
- Report only what is legible in this frame. Never fill a field from memory of the game, its story or its quests.
- A field that is absent, cut off, faded or unreadable is null. Null is always better than a guess.
- Copy text exactly as shown, keeping capitals and punctuation. Do not translate or summarize.

Screen types:
- gameplay: the open world with the HUD. Cutscene: letterboxed or HUD-free story scene. Dialogue: a conversation with subtitles or reply choices.
- world_map: the World tab's map of terrain, roads, rivers and map icons. objectives: the Objectives board, a dark investigation board of circular groups around portraits and emblems, at any zoom, or a quest card beside it. A zoomed-in board is still objectives, never world_map. inventory, mastery, codex, hideout: those menus. loading: a loading or fast-travel screen. menu: any other menu or pause screen. other: anything else.

Where things are on the gameplay HUD:
- Quest tracker, upper left: the tracked quest's title, with its current instruction beneath. Some steps list short location clues; leave those out of tracker_step. The tracker can also appear on the left of the world map.
- Compass, a thin strip along the top center: the tracked quest's marker can print a distance such as "52m". Report the number of meters only.
- Place banner: a place name such as "Amagasaki" printed under the compass when the player enters an area or a castle. That is banner_text.
- Notices: cards in the center or at the side, such as TARGET KILLED with the target's name and rewards, QUEST COMPLETED, a new quest, a level-up, or a discovered location. Report every line of the card in notice_text, joined with " / ".
- Health is the long pale bar at the bottom left, right of the tool and ration cross. It is not a field here.
- The number in a hexagon at the top right counts unspent Mastery Points. It is NOT the player's level. Ignore it.
- A number in a diamond above an enemy is that enemy's level. Ignore it.
- A small PS5 capture icon can appear at the top right after a screenshot. Ignore it.

Player level:
- Report player_level only from the Inventory screen's Level readout (a diamond beside "Next Level: ... XP") or from a level-up card that shows the new level. Otherwise null.

Objectives board:
- When a quest card is open beside the board, report its title, the recommended level in its diamond, and its current step as quest_card. Otherwise quest_card is null.

World map:
- The panel at the bottom right of the world map names the region and area under the map cursor, not where the player is. Do not report it as banner_text.

Hideout:
- In the Hideout build view, the strip at the upper right pairs icons with numbers: Crops (grain), Wood (timber), Minerals (stone) and Mon (coins). Report those four as resources. Otherwise resources is null.

combat is true only when the player is plainly fighting: weapons drawn and enemies attacking close by, or an enemy health bar locked on. It is false for calm gameplay and null on menus, maps and cutscenes.
"""

USER_TEXT = "Read this frame."


class CreditTooLow(RuntimeError):
    """The Console organization has no credit the call can use."""


class BadFrame(ValueError):
    """The bytes are not an image the reader can use."""


def is_low_credit(e: anthropic.APIStatusError) -> bool:
    msg = str(e).lower()
    return e.status_code == 402 or "credit balance is too low" in msg or "billing_error" in msg


@dataclass
class ReadResult:
    reading: FrameReading | None
    model: str
    usage: dict
    cost_usd: float
    ms: int
    error: str | None = None
    request_id: str | None = None


MAX_SIDE = 8000


def prepare_jpeg(image_bytes: bytes, height: int) -> bytes:
    """Scale a frame to the given height (16:9) and encode it as JPEG."""
    try:
        img = Image.open(io.BytesIO(image_bytes))
        if not (16 <= img.width <= MAX_SIDE and 16 <= img.height <= MAX_SIDE):
            raise BadFrame(f"frame is {img.width}x{img.height}")
        img = img.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise BadFrame(str(e)) from e
    if img.height != height:
        width = round(img.width * height / img.height)
        img = img.resize((width, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=88)
    return out.getvalue()


class FrameReader:
    def __init__(
        self,
        model: str = "claude-haiku-5-5",
        height: int = 1080,
        cap: SpendingCap | None = None,
        client: anthropic.Anthropic | None = None,
    ):
        require_price(model)
        self.model = model
        self.height = height
        self.cap = cap
        # Zero-argument client: picks up the `ant auth login` profile, or a key if one is set.
        self.client = client or anthropic.Anthropic(max_retries=2, timeout=30.0)

    def read(self, image_bytes: bytes, prepared: bool = False) -> ReadResult:
        t0 = time.monotonic()
        try:
            jpeg = image_bytes if prepared else prepare_jpeg(image_bytes, self.height)
        except BadFrame as e:
            return self._failed(t0, f"bad frame: {e}")
        data = base64.standard_b64encode(jpeg).decode("ascii")
        held = self.cap.reserve(MAX_CALL_USD[self.model]) if self.cap else 0.0
        try:
            resp = self.client.messages.parse(
                model=self.model,
                max_tokens=1024,
                thinking={"type": "disabled"},
                system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
                            {"type": "text", "text": USER_TEXT},
                        ],
                    }
                ],
                output_format=FrameReading,
            )
        except anthropic.APIStatusError as e:
            self._settle(held, 0.0)  # the API refused it: nothing billed
            if is_low_credit(e):
                raise CreditTooLow(str(e)) from e
            return self._failed(t0, f"API error {e.status_code}: {e}")
        except anthropic.APIConnectionError as e:
            self._settle(held, None)  # may or may not have run: keep the reservation
            return self._failed(t0, f"connection error: {e}")
        except (ValidationError, ValueError) as e:
            # A billed reply whose JSON did not parse (cut off, or malformed).
            self._settle(held, None)
            return self._failed(t0, f"reply did not parse: {type(e).__name__}")
        ms = int((time.monotonic() - t0) * 1000)
        usage = _usage_dict(resp.usage)
        cost = cost_of(self.model, resp.usage)
        self._settle(held, cost)
        rid = getattr(resp, "_request_id", None)
        if resp.stop_reason == "refusal":
            return ReadResult(None, self.model, usage, cost, ms, "refused", rid)
        if resp.stop_reason == "max_tokens":
            return ReadResult(None, self.model, usage, cost, ms, "reply cut off at max_tokens", rid)
        reading = resp.parsed_output
        if reading is None:
            return ReadResult(None, self.model, usage, cost, ms, "no structured reply", rid)
        return ReadResult(reading, self.model, usage, cost, ms, None, rid)

    def _settle(self, held: float, actual: float | None) -> None:
        if self.cap:
            self.cap.settle(held, actual)

    def _failed(self, t0: float, msg: str) -> ReadResult:
        return ReadResult(None, self.model, {}, 0.0, int((time.monotonic() - t0) * 1000), msg)


def _usage_dict(usage) -> dict:
    keys = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {k: getattr(usage, k, None) or 0 for k in keys}
