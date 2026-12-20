"""Settings, read from environment variables with sensible defaults.

Nothing here is secret. The Anthropic SDK finds credentials on its own
(the `ant auth login` profile on John's Mac), so no key is configured here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _path(env: str, default: str) -> Path:
    return Path(os.environ.get(env, default)).expanduser()


@dataclass(frozen=True)
class Settings:
    # The vault project folder holds the knowledge base and the prototype's art.
    vault_dir: Path = field(default_factory=lambda: _path("GC_VAULT_DIR", "~/Vault/01 - Projects/Game-Companion"))
    # Local state: the store, saved frames, recordings and reports. Never in git.
    data_dir: Path = field(default_factory=lambda: _path("GC_DATA_DIR", "~/.local/share/game-companion"))

    reader_model: str = field(default_factory=lambda: os.environ.get("GC_READER_MODEL", "claude-haiku-5-5"))
    # Frame height sent to the reader: 1080 or 720.
    reader_height: int = field(default_factory=lambda: int(os.environ.get("GC_READER_HEIGHT", "1080")))
    # Seconds between routine reads.
    interval_s: float = field(default_factory=lambda: float(os.environ.get("GC_INTERVAL", "10")))
    # Hard spending cap for one server run, in US dollars.
    session_cap_usd: float = field(default_factory=lambda: float(os.environ.get("GC_CAP_USD", "3.00")))

    # Speech in (local Whisper) for spoken questions.
    voice: bool = field(default_factory=lambda: os.environ.get("GC_VOICE", "1") != "0")
    # Spoken nudges when off course; off until recorded play shows the check agrees with John.
    nudges: bool = field(default_factory=lambda: os.environ.get("GC_NUDGES", "0") == "1")

    host: str = field(default_factory=lambda: os.environ.get("GC_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("GC_PORT", "8765")))

    @property
    def kb_dir(self) -> Path:
        return self.vault_dir / "ac-shadows"

    @property
    def assets_dir(self) -> Path:
        return self.vault_dir / "design" / "prototypes" / "assets"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "companion.db"

    @property
    def frames_dir(self) -> Path:
        return self.data_dir / "frames"

    @property
    def recordings_dir(self) -> Path:
        return self.data_dir / "recordings"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.frames_dir, self.recordings_dir, self.reports_dir):
            d.mkdir(parents=True, exist_ok=True)


def load() -> Settings:
    return Settings()
