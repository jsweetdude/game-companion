"""Voice timing: from the end of a spoken question to the first sentence of the answer.

Each question is spoken by macOS `say`, encoded as the browser would send it
(Opus in WebM), transcribed by local Whisper, then answered by the planner.
The time to the first spoken word is speech-to-text plus the planner's first
sentence; the browser's own speech starts within about a tenth of a second.
With `sdk=True` the same questions are also timed through the Agent SDK.
"""

from __future__ import annotations

import json
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from .costs import SpendingCap
from .harness import time_plain, time_sdk
from .kb import KnowledgeBase
from .planner import Planner
from .spoilers import Checker, Gate
from .voice import Ears

QUESTIONS = [
    "What should I do next?",
    "Is Osaka Castle too hard for me right now?",
    "Where do I go for the tea merchant?",
    "How do I get wood for the forge upgrade?",
    "What's my fastest way to Sakai from here?",
]


def spoken(text: str, folder: Path) -> bytes:
    aiff, webm = folder / "q.aiff", folder / "q.webm"
    subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), text], check=True, timeout=30)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(aiff), "-c:a", "libopus", str(webm)], check=True, timeout=30)
    return webm.read_bytes()


def run(kb: KnowledgeBase, progress: dict, tracker: dict, goal: str | None, out_dir: Path, cap_usd: float = 0.6, sdk: bool = False) -> dict:
    gate = Gate(kb, progress, tracker)
    checker = Checker(gate)
    planner = Planner(kb, SpendingCap(cap_usd))
    ears = Ears()
    ears.load()
    ears.hear(spoken("Hello there.", Path(tempfile.mkdtemp())))  # warm up, as the service does at start
    state = {"goal": (kb.get(goal) or {}).get("name") if goal else None, "tracker": tracker.get("title")}
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for q in QUESTIONS:
            heard = ears.hear(spoken(q, Path(tmp)))
            t = time_plain(planner, gate, checker, heard.text, goal, state)
            row = {"question": q, "heard": heard.text, "stt_ms": heard.ms, "plain_first_ms": t.first_text_ms}
            row["plain_to_first_word_ms"] = heard.ms + t.first_text_ms if t.first_text_ms else None  # no sentence: excluded
            if sdk:
                s = time_sdk(planner, gate, heard.text, goal, state, planner.cap)
                row.update({"sdk_first_ms": s.first_text_ms, "sdk_total_ms": s.total_ms, "sdk_auth": s.auth, "sdk_error": s.error})
                row["sdk_to_first_word_ms"] = heard.ms + (s.first_text_ms or 0) if s.first_text_ms else None
            rows.append(row)

    def med(key):
        vals = [r[key] for r in rows if r.get(key) is not None]
        return int(statistics.median(vals)) if vals else None

    report = {
        "questions": len(rows),
        "median_stt_ms": med("stt_ms"),
        "median_plain_first_sentence_ms": med("plain_first_ms"),
        "median_plain_to_first_word_ms": med("plain_to_first_word_ms"),
        "transcripts_exact": sum(1 for r in rows if r["heard"].rstrip("?.!").lower() == r["question"].rstrip("?.!").lower()),
        "cost_usd": round(planner.cap.spent, 4) if planner.cap else None,
        "rows": rows,
    }
    if sdk:
        report["median_sdk_first_text_ms"] = med("sdk_first_ms")
        report["median_sdk_to_first_word_ms"] = med("sdk_to_first_word_ms")
        report["sdk_auth"] = sorted({str(r.get("sdk_auth")) for r in rows})
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"voice-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(report, indent=1))
    return report
