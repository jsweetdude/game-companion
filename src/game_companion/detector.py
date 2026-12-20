"""The screen detector: which menu tab is open, from the pixels alone, at no API cost.

Every menu screen in AC Shadows shares one tab bar along the top: L1 and R1
badges around Objectives, World, Inventory, Mastery and Codex, with the open
tab drawn bright and the others dim. The detector looks only there, a few
times a second in the capture program. Two matching frames in a row trigger
an immediate read, so a map opened for three seconds is not missed between
the 10-second reads. It never reads text; Haiku does that.
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

W, H = 1280, 720
# Boxes on a 1280x720 frame: (x0, y0, x1, y1).
TABS = {
    "objectives": (434, 28, 512, 49),
    "world_map": (538, 28, 588, 49),
    "inventory": (612, 28, 684, 49),
    "mastery": (708, 28, 770, 49),
    "codex": (796, 28, 846, 49),
}
BADGES = [(392, 29, 415, 48), (864, 29, 888, 48)]
TRIGGER_SCREENS = {"world_map", "inventory", "objectives"}


def gray(frame: bytes | Image.Image) -> np.ndarray:
    img = frame if isinstance(frame, Image.Image) else Image.open(io.BytesIO(frame))
    return np.asarray(img.convert("L").resize((W, H), Image.Resampling.BILINEAR), dtype=np.float32)


def _box(a: np.ndarray, b) -> np.ndarray:
    x0, y0, x1, y1 = b
    return a[y0:y1, x0:x1]


BAR = (430, 26, 850, 52)


def scores(a: np.ndarray) -> dict:
    # Relative to the bar's own background, so a dimmer or brighter picture changes nothing.
    floor = float(np.median(_box(a, BAR)))
    tabs = {k: float(np.percentile(_box(a, b), 97)) - floor for k, b in TABS.items()}
    badges = [float(np.percentile(_box(a, b), 95)) - float(np.median(_box(a, b))) for b in BADGES]
    return {"tabs": tabs, "badges": badges}


def tab_of(a: np.ndarray) -> str | None:
    """The open menu tab, or None for gameplay and anything else."""
    s = scores(a)
    # Calibrated on John's screenshots (2026-12-20): on menus both badges score 128-146 and
    # gameplay near 0 on at least one; the open tab beats the next by 46 or more. The margins
    # below leave room for a picture 30% dimmer.
    if min(s["badges"]) < 60:
        return None
    ranked = sorted(s["tabs"].items(), key=lambda kv: kv[1], reverse=True)
    (best, top), (_, second) = ranked[0], ranked[1]
    if top < 60 or top < 1.25 * max(second, 1) or top - second < 25:
        return None
    return best


@dataclass
class Detector:
    """Two matching frames in a row, then at most one trigger per screen per cooldown."""

    cooldown_s: float = 20.0
    rearm_frames: int = 3  # frames away from the menus before a menu may trigger again
    last: str | None = None
    away: int = 0
    fired: dict = field(default_factory=dict)

    def feed(self, frame: bytes, now: float | None = None) -> str | None:
        now = time.time() if now is None else now
        tab = tab_of(gray(frame))
        trigger = None
        cooled = tab not in self.fired or now - self.fired[tab] >= self.cooldown_s
        if tab and tab == self.last and tab in TRIGGER_SCREENS and cooled:
            self.fired[tab] = now
            trigger = tab
        if tab is None:
            self.away += 1
            if self.away >= self.rearm_frames:
                self.fired.clear()  # really left the menus (not a pop-up's flicker): the next visit triggers again
        else:
            self.away = 0
        self.last = tab
        return trigger
