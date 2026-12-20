"""Token prices and the per-run spending cap.

Prices are per million tokens, from Anthropic's pricing page as read on
2026-12-20 (see the vault review). A 5-minute cache write costs 1.25x input.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float
    # Haiku 5.5 bills a higher rate on prompts over 100K tokens.
    long_input: float | None = None
    long_output: float | None = None
    long_threshold: int = 100_000


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01, 0.125, long_input=0.50, long_output=2.50),
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": Price(4.00, 20.00, 0.20, 5.00),
}


def cost_of(model: str, usage) -> float:
    """Dollar cost of one response's usage block (SDK object or dict)."""
    get = (lambda k: getattr(usage, k, None) or 0) if not isinstance(usage, dict) else (lambda k: usage.get(k) or 0)
    p = PRICES.get(model)
    if p is None:
        return 0.0
    inp, out = get("input_tokens"), get("output_tokens")
    cr, cw = get("cache_read_input_tokens"), get("cache_creation_input_tokens")
    prompt = inp + cr + cw
    rate_in, rate_out = p.input, p.output
    if p.long_input and prompt > p.long_threshold:
        rate_in, rate_out = p.long_input, p.long_output or p.output
    scale = rate_in / p.input
    return (inp * rate_in + out * rate_out + cr * p.cache_read * scale + cw * p.cache_write * scale) / 1_000_000


# Most a single call can cost, reserved before it is sent and settled after.
MAX_CALL_USD = {"claude-haiku-5-5": 0.004, "claude-sonnet-5-5": 0.08, "claude-opus-5-5": 0.15}


class CapReached(RuntimeError):
    pass


class UnpricedModel(ValueError):
    pass


def require_price(model: str) -> Price:
    """Refuse a model with no price here: its spend would count as zero."""
    if model not in PRICES or model not in MAX_CALL_USD:
        raise UnpricedModel(f"No price on record for {model!r}; add it to costs.py before using it.")
    return PRICES[model]


class SpendingCap:
    """Dollars spent in this run, with room reserved for calls in flight.

    Each call reserves its worst case before it is sent, so concurrent calls
    cannot all slip under the cap, and settles to the real cost afterward.
    A call whose cost is unknown (a timeout, a reply that failed to parse)
    keeps its reservation.
    """

    def __init__(self, cap_usd: float):
        if not math.isfinite(cap_usd) or cap_usd < 0:
            raise ValueError("The spending cap must be a finite number of dollars, 0 or more.")
        self.cap = cap_usd
        self.spent = 0.0
        self.reserved = 0.0
        self._lock = threading.Lock()

    def reserve(self, dollars: float) -> float:
        with self._lock:
            if self.spent + self.reserved + dollars > self.cap:
                raise CapReached(f"Spending cap of ${self.cap:.2f} reached for this run (${self.spent:.2f} spent).")
            self.reserved += dollars
            return dollars

    def settle(self, reserved: float, actual: float | None) -> None:
        with self._lock:
            self.reserved = max(0.0, self.reserved - reserved)
            self.spent += reserved if actual is None else actual

    def check(self) -> None:
        with self._lock:
            if self.spent + self.reserved >= self.cap:
                raise CapReached(f"Spending cap of ${self.cap:.2f} reached for this run (${self.spent:.2f} spent).")

    def add(self, dollars: float) -> None:
        with self._lock:
            self.spent += dollars
