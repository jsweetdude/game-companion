"""The capture program. Run it from Terminal, so macOS asks for camera access.

It reads the capture card ("USB3.0 Video") through ffmpeg's AVFoundation
input, takes a frame every second, sends one every interval to the companion
service, and can record every frame to a folder for a replay at the desk.
"""

from __future__ import annotations

import queue
import re
import subprocess
import threading
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .detector import Detector

SOI, EOI = b"\xff\xd8", b"\xff\xd9"


def list_devices() -> tuple[list[str], list[str]]:
    """(video devices, audio devices) as AVFoundation names, in index order."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
        capture_output=True,
        text=True,
    )
    video, audio, cur = [], [], None
    for line in proc.stderr.splitlines():
        if "video devices" in line:
            cur = video
        elif "audio devices" in line:
            cur = audio
        else:
            m = re.search(r"\]\s\[(\d+)\]\s(.+)$", line)
            if m and cur is not None:
                cur.append(m.group(2).strip())
    return video, audio


def ffmpeg_cmd(device: str, width: int, height: int, fps_in: int, fps_out: float) -> list[str]:
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "avfoundation",
        "-framerate", str(fps_in),
        "-video_size", f"{width}x{height}",
        "-i", f"{device}:none",
        "-vf", f"fps={fps_out}",
        "-pix_fmt", "yuvj420p",
        "-c:v", "mjpeg", "-q:v", "3",
        "-f", "image2pipe", "-",
    ]  # fmt: skip


def jpeg_frames(stream):
    """Split a pipe of concatenated JPEGs into frames."""
    buf = b""
    while True:
        chunk = stream.read(65536)
        if not chunk:
            return
        buf += chunk
        while True:
            start = buf.find(SOI)
            end = buf.find(EOI, start + 2)
            if start < 0 or end < 0:
                break
            yield buf[start : end + 2]
            buf = buf[end + 2 :]


def post_frame(server: str, jpeg: bytes, ts: float, trigger: str | None = None, key: str | None = None) -> bool:
    headers = {"Content-Type": "image/jpeg", "X-Source": "capture", "X-Frame-Ts": f"{ts:.3f}"}
    if trigger:
        headers["X-Trigger"] = trigger
    if key:
        headers["X-Key"] = key
    req = urllib.request.Request(server.rstrip("/") + "/api/frame", data=jpeg, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status == 200
    except (urllib.error.URLError, TimeoutError):
        return False


class Sender:
    """Posts frames from a background thread, so a slow upload never stalls capture.

    Keeps the newest routine frame and every menu trigger; a routine frame waiting
    when a newer one arrives is dropped."""

    def __init__(self, server: str, key: str | None):
        self.server, self.key = server, key
        self.q: queue.Queue = queue.Queue(maxsize=4)
        self.sent = self.failed = 0
        threading.Thread(target=self._run, daemon=True).start()

    def put(self, jpeg: bytes, ts: float, trigger: str | None) -> None:
        try:
            self.q.put_nowait((jpeg, ts, trigger))
        except queue.Full:
            try:
                old = self.q.get_nowait()
                if old[2]:  # keep a trigger over a routine frame
                    self.q.put_nowait(old)
                    return
            except queue.Empty:
                pass
            try:
                self.q.put_nowait((jpeg, ts, trigger))
            except queue.Full:
                pass

    def _run(self) -> None:
        while True:
            jpeg, ts, trigger = self.q.get()
            if post_frame(self.server, jpeg, ts, trigger=trigger, key=self.key):
                self.sent += 1
                self.failed = 0
            else:
                self.failed += 1
                if self.failed in (1, 10):
                    print("The companion service isn't answering. Is `game-companion serve` running?", file=sys.stderr)


def run(
    device: str = "USB3.0 Video",
    server: str = "http://127.0.0.1:8765",
    width: int = 1920,
    height: int = 1080,
    interval: float = 10.0,
    record: Path | None = None,
    fps: float = 1.0,
    send: bool = True,
    key: str | None = None,
    detect: bool = True,
) -> int:
    video, _ = list_devices()
    if device not in video:
        print(f"Can't find a camera named {device!r}. Cameras macOS shows: {', '.join(video) or 'none'}.", file=sys.stderr)
        print("Check the card's USB cable, then run this again.", file=sys.stderr)
        return 2
    if record:
        record.mkdir(parents=True, exist_ok=True)
    detector = Detector() if detect and send else None
    detect_fps = 3.0
    take_fps = max(fps, detect_fps) if detector else fps
    sender = Sender(server, key) if send else None
    cmd = ffmpeg_cmd(device, width, height, 30, take_fps)
    print(f"Capturing {device} at {width}x{height}, {fps} frame(s) a second." + (f" Recording to {record}." if record else ""))
    if send:
        print(f"Sending a frame every {interval:g} s to {server}. Press Ctrl-C to stop.")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    next_send = next_record = next_detect = 0.0
    recorded = frames = triggers = 0
    sent = 0
    try:
        for jpeg in jpeg_frames(proc.stdout):
            now = time.time()
            frames += 1
            mono = time.monotonic()
            # Each job keeps its own schedule, a small tolerance so frame jitter never skips one.
            if record and mono >= next_record - 0.05:
                (record / f"{now:.3f}.jpg").write_bytes(jpeg)
                recorded += 1
                next_record = max(next_record + 1.0 / fps, mono)
            trigger = None
            if detector and mono >= next_detect - 0.05:
                next_detect = max(next_detect + 1.0 / detect_fps, mono)
                try:
                    trigger = detector.feed(jpeg, now)
                except Exception:
                    trigger = None  # a frame the detector can't read is just not a trigger
            if sender and (trigger or mono >= next_send - 0.05):
                triggers += bool(trigger)
                sender.put(jpeg, now, trigger)
                if not trigger:
                    next_send = max(next_send + interval, mono)
            if frames % max(1, round(60 * take_fps)) == 0:
                print(f"  sent {sender.sent if sender else 0} ({triggers} for menus), recorded {recorded}", flush=True)
    except KeyboardInterrupt:
        stopped_by_john = True
    else:
        stopped_by_john = False
    finally:
        proc.terminate()
        err = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
        proc.wait(timeout=5)
    if not stopped_by_john:
        # ffmpeg ended on its own: the card went away, or never started.
        print(f"Capture stopped by itself after {frames} frames." + (f" ffmpeg said:\n{err}" if err else ""), file=sys.stderr)
        if "not authorized" in err.lower() or "permission" in err.lower():
            print("Allow camera access for Terminal in System Settings > Privacy & Security > Camera.", file=sys.stderr)
        else:
            print("Check the card's USB cable, then run this again.", file=sys.stderr)
        return 1
    print(f"Stopped. Sent {sender.sent if sender else 0} frames, recorded {recorded}.")
    return 0
