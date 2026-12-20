"""Finding John and the goal on a captured world map, for the map panel's crop.

One Sonnet call per map opened (Haiku could not find the arrow in the
screenshot test). A 1920x1080 frame is within the model's image limits, so
it is not resized and the pixel coordinates map straight onto the saved
frame. When either point is not found, the panel shows the whole capture.
"""

from __future__ import annotations

import base64
from typing import Optional

import anthropic
from pydantic import BaseModel, Field

from .costs import PRICES, SpendingCap, cost_of, require_price
from .reader import CreditTooLow, is_low_credit

MODEL = "claude-sonnet-5-5"
MAX_OUT = 600

PROMPT = """\
This is the World map screen of Assassin's Creed Shadows, {w}x{h} pixels.
Give pixel coordinates in this image, origin at the top left.
- player: the player's own position marker, a small white arrowhead (a pointed chevron). Not the cursor, not a castle or other icon. The panel at the bottom right names the area under the cursor; it is not the player.
- tracked_marker: the tracked quest's marker, a blue diamond icon (or the center of a blue search-area patch). Only if one is visible.
Return null for anything you cannot see clearly. Never guess.
"""


class Point(BaseModel):
    x: int
    y: int


class MapPoints(BaseModel):
    player: Optional[Point] = Field(description="The white player arrow, or null")
    tracked_marker: Optional[Point] = Field(description="The blue tracked-quest marker, or null")


class MapFinder:
    def __init__(self, cap: SpendingCap | None = None, client: anthropic.Anthropic | None = None, model: str = MODEL):
        require_price(model)
        self.cap = cap
        self.model = model
        # No automatic retries: a lost reply may still have been billed, and the reservation covers one call and a fallback.
        self.client = client or anthropic.Anthropic(max_retries=0, timeout=60.0)

    def find(self, jpeg: bytes, w: int, h: int) -> tuple[MapPoints | None, float]:
        price = PRICES[self.model]
        worst = 2 * ((5000 * price.cache_write) + MAX_OUT * price.output) / 1_000_000
        held = self.cap.reserve(worst) if self.cap else 0.0
        try:
            resp = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=MAX_OUT,
                output_config={"effort": "medium"},
                output_format=MapPoints,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg).decode()}},
                    {"type": "text", "text": PROMPT.format(w=w, h=h)},
                ]}],
            )
        except anthropic.APIStatusError as e:
            if self.cap:
                self.cap.settle(held, 0.0)
            if is_low_credit(e):
                raise CreditTooLow(str(e)) from e
            return None, 0.0
        except Exception:
            if self.cap:
                self.cap.settle(held, None)
            return None, held
        cost = cost_of(self.model, resp.usage)
        if getattr(resp, "model", self.model) != self.model:
            cost = held
        if self.cap:
            self.cap.settle(held, cost)
        pts = resp.parsed_output if resp.stop_reason not in ("refusal", "max_tokens") else None
        if pts:
            for name in ("player", "tracked_marker"):
                p = getattr(pts, name)
                if p is not None and not (0 <= p.x < w and 0 <= p.y < h):
                    setattr(pts, name, None)
        return pts, cost
