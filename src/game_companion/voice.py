"""Speech in, on this Mac: audio from the page, transcribed by faster-whisper.

The model is the small English-capable Whisper already in the Hugging Face
cache; it is loaded from there only (`local_files_only`), never downloaded.
Speech out happens in the page, with the browser's own macOS voices.
"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass

MODEL = "Systran/faster-whisper-small"


class VoiceUnavailable(RuntimeError):
    pass


@dataclass
class Heard:
    text: str
    ms: int
    seconds_of_audio: float


class Ears:
    def __init__(self, model: str = MODEL):
        self.model_name = model
        self._model = None
        self.device = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as e:
                    raise VoiceUnavailable("faster-whisper is not installed") from e
                last = None
                for device, compute in (("mps", "float16"), ("cpu", "int8")):
                    try:
                        self._model = WhisperModel(self.model_name, device=device, compute_type=compute, local_files_only=True)
                        self.device = device
                        break
                    except Exception as e:  # no MPS support here, or missing from the cache
                        last = e
                if self._model is None:
                    raise VoiceUnavailable(f"Whisper model {self.model_name} could not load from the local cache") from last
            return self._model

    def hear(self, audio: bytes) -> Heard:
        """Any browser recording (webm/ogg/mp4/wav) to text. Time includes decoding."""
        t0 = time.monotonic()
        samples = to_samples16k(audio)
        model = self.load()
        segments, info = model.transcribe(samples, language="en", beam_size=1, vad_filter=True, condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segments).strip()
        return Heard(text, int((time.monotonic() - t0) * 1000), float(getattr(info, "duration", 0.0) or 0.0))


def to_samples16k(audio: bytes):
    """Any recording to 16 kHz mono float samples, with ffmpeg."""
    import numpy as np

    proc = subprocess.run(
        # -t caps the decoded audio at 30 seconds, whatever the upload's size.
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-t", "30", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
        input=audio,
        capture_output=True,
        timeout=20,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise VoiceUnavailable("could not read that recording: " + proc.stderr.decode(errors="replace")[:200])
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def say_to_file(text: str, path: str, voice: str = "Samantha") -> None:
    """Make a spoken test question with macOS's own speech (for the timing test)."""
    subprocess.run(["say", "-v", voice, "-o", path, "--data-format=LEI16@16000", text], check=True, timeout=30)
