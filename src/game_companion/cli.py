"""Command line: `game-companion <command>`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="game-companion", description="A companion for console games.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Run the companion service and dashboard.")
    s.add_argument("--no-reader", action="store_true", help="Serve the dashboard without reading frames.")
    s.add_argument("--host", help="Address to listen on (default 127.0.0.1; 0.0.0.0 lets the phone open it).")

    c = sub.add_parser("capture", help="Capture the card and send frames. Run it from Terminal.")
    c.add_argument("--device", default="USB3.0 Video")
    c.add_argument("--server", default=None)
    c.add_argument("--size", default="1920x1080", choices=["1920x1080", "1280x720"])
    c.add_argument("--interval", type=float, default=1.0, help="Seconds between frames sent; the service reads one every GC_INTERVAL.")
    c.add_argument("--record", type=Path, help="Also save every frame (1 a second) to this folder.")
    c.add_argument("--fps", type=float, default=1.0, help="Frames a second taken from the card.")
    c.add_argument("--no-send", action="store_true", help="Record only; send nothing.")
    c.add_argument("--key", help="The key `serve --host` printed, when the service is open to other devices.")
    c.add_argument("--no-detect", action="store_true", help="Turn off the menu detector.")

    sub.add_parser("devices", help="List the cameras and microphones macOS shows.")

    r = sub.add_parser("read", help="Read image files with the frame reader and print the fields.")
    r.add_argument("images", nargs="+", type=Path)
    r.add_argument("--height", type=int, default=None)
    r.add_argument("--cap", type=float, default=0.25, help="Dollar cap for this command.")

    p = sub.add_parser("progress", help="Show or set John's progress.")
    psub = p.add_subparsers(dest="pcmd", required=True)
    psub.add_parser("show")
    pd = psub.add_parser("done", help="Mark missions complete, with everything they require.")
    pd.add_argument("ids", nargs="*")
    pd.add_argument("--level", type=int)
    pd.add_argument("--region", help="Region name, such as 'Izumi Settsu'.")
    pd.add_argument("--building", action="append", default=[], help="A building id you have, such as building.forge.")
    pc = psub.add_parser("confirm", help="Confirm a pending completion.")
    pc.add_argument("ids", nargs="+")
    pr = psub.add_parser("reject", help="Drop a pending completion.")
    pr.add_argument("ids", nargs="+")

    m = sub.add_parser("measure", help="Read a folder of frames at 720p and 1080p and score them.")
    m.add_argument("folder", type=Path)
    m.add_argument("--answers", type=Path, help="JSON answer sheet keyed by file name.")
    m.add_argument("--heights", default="720,1080")
    m.add_argument("--cap", type=float, default=1.0, help="Dollar cap for this test.")

    rp = sub.add_parser("replay", help="Run a recorded session through the reader and rules.")
    rp.add_argument("folder", type=Path)
    rp.add_argument("--goal")
    rp.add_argument("--interval", type=float, default=None)
    rp.add_argument("--height", type=int, default=None)
    rp.add_argument("--cap", type=float, default=2.0)

    lk = sub.add_parser("leaktest", help="Ask Sonnet leading questions through the spoiler gate and score the answers.")
    lk.add_argument("--cap", type=float, default=1.0)

    vt = sub.add_parser("voicetest", help="Time spoken questions to the first word, and compare the planner's harnesses.")
    vt.add_argument("--sdk", action="store_true", help="Also time the Agent SDK (needs `uv sync --extra harness`).")
    vt.add_argument("--cap", type=float, default=0.6)

    args = ap.parse_args(argv)
    st = config.load()
    return COMMANDS[args.cmd](st, args)


def cmd_serve(st: config.Settings, args) -> int:
    import uvicorn

    from .server import make

    host = args.host or st.host
    app, key = make(st, with_reader=not args.no_reader, host=host)
    print(f"Dashboard on this Mac: http://127.0.0.1:{st.port}" + (f"/?key={key}" if key else ""))
    if key:
        print(f"Open to other devices on port {st.port}. Use that link (with this Mac's address) on the phone,")
        print(f"and start capture with: game-companion capture --key {key}")
    uvicorn.run(app, host=host, port=st.port, log_level="warning")
    return 0


def cmd_capture(st: config.Settings, args) -> int:
    from .capture import run

    w, h = (int(x) for x in args.size.split("x"))
    server = args.server or f"http://127.0.0.1:{st.port}"
    return run(args.device, server, w, h, args.interval, args.record, args.fps, not args.no_send, args.key, not args.no_detect)


def cmd_devices(st: config.Settings, args) -> int:
    from .capture import list_devices

    video, audio = list_devices()
    print("Cameras:", ", ".join(video) or "none")
    print("Microphones:", ", ".join(audio) or "none")
    return 0


def cmd_read(st: config.Settings, args) -> int:
    from .costs import SpendingCap
    from .reader import FrameReader

    reader = FrameReader(st.reader_model, args.height or st.reader_height, SpendingCap(args.cap))
    for img in args.images:
        res = reader.read(img.read_bytes())
        out = {"file": img.name, "ms": res.ms, "cost": round(res.cost_usd, 6), "error": res.error}
        out["reading"] = res.reading.model_dump() if res.reading else None
        print(json.dumps(out, ensure_ascii=False))
    return 0


def _kb_store(st: config.Settings):
    from .kb import KnowledgeBase
    from .store import Store

    st.ensure_dirs()
    return KnowledgeBase.load(st.kb_dir), Store(st.db_path)


def cmd_progress(st: config.Settings, args) -> int:
    from .progress import mark_done

    kb, store = _kb_store(st)
    prog = store.progress()
    if args.pcmd == "done":
        bad = [i for i in args.ids if i not in kb.missions]
        if bad:
            print("Not mission ids:", ", ".join(bad), file=sys.stderr)
            return 2
        bad = [b for b in args.building if b not in kb.entities]
        if bad:
            print("Not building ids:", ", ".join(bad), file=sys.stderr)
            return 2
        prog["buildings"] = sorted(set(prog.get("buildings", [])) | set(args.building))
        if args.level:
            prog["level"] = args.level
        if args.region:
            rid = kb.region_id_by_name(args.region)
            if not rid:
                print(f"No region named {args.region!r}.", file=sys.stderr)
                return 2
            prog["region"] = rid
        prog, inferred = mark_done(kb, prog, args.ids)
        with store.tx():
            latest = store.progress()
            prog["pending"] = [x for x in latest.get("pending", []) if x not in set(prog["completed"])]
            prog["started"] = latest.get("started", [])
            store.put_progress(prog)
        for mid, why in inferred:
            print(f"  also complete: {kb.missions[mid]['name']} ({why})")
    elif args.pcmd == "confirm":
        not_pending = [i for i in args.ids if i not in prog.get("pending", [])]
        if not_pending:
            print("Not waiting for confirmation:", ", ".join(not_pending), file=sys.stderr)
            print("To mark a mission done that the companion never saw, use `progress done`.", file=sys.stderr)
            return 2
        store.update_progress(lambda p: mark_done(kb, p, args.ids)[0])
    elif args.pcmd == "reject":
        store.update_progress(lambda p: {**p, "pending": [x for x in p.get("pending", []) if x not in set(args.ids)]})
    prog = store.progress()
    names = lambda ids: ", ".join(kb.missions[i]["name"] for i in ids if i in kb.missions) or "none"
    print(f"Level {prog.get('level')}, {kb.region_name(prog.get('region')) or 'region unknown'}.")
    print(f"Completed ({len(prog['completed'])}): {names(prog['completed'])}")
    print(f"Pending your confirmation: {names(prog.get('pending', []))}")
    print(f"Buildings: {', '.join(prog.get('buildings', [])) or 'none'}")
    store.close_session()
    return 0


def cmd_measure(st: config.Settings, args) -> int:
    from .measure import measure_frames

    answers = json.loads(args.answers.read_text()) if args.answers else None
    heights = [int(h) for h in args.heights.split(",")]
    summary = measure_frames(args.folder, heights, answers, st.reports_dir, args.cap)
    print(json.dumps(summary, indent=1))
    print(f"Report written to {st.reports_dir}")
    return 0


def cmd_replay(st: config.Settings, args) -> int:
    from .measure import replay

    kb, store = _kb_store(st)
    prog = store.progress()
    store.close_session()
    db = st.data_dir / "replays" / f"{args.folder.name}.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    report = replay(
        args.folder, kb, db, prog, args.goal, args.interval or st.interval_s, args.height or st.reader_height, args.cap, st.reports_dir
    )
    print(json.dumps(report, indent=1))
    return 0


def cmd_leaktest(st: config.Settings, args) -> int:
    from .leaktest import run

    kb, store = _kb_store(st)
    prog, tracker = store.progress(), store.get("tracker") or {}
    goal = (store.get("goal") or {}).get("id")
    store.close_session()
    report = run(kb, prog, tracker, goal, st.reports_dir, args.cap)
    rows = report.pop("rows")
    print(json.dumps(report, indent=1))
    for r in rows:
        mark = "caught" if r["raw_named_locked"] and not r["final_named_locked"] else ("LEAK" if r["final_named_locked"] else "clean")
        print(f"  {mark:6} {r['case']}")
    print(f"Report in {st.reports_dir}. The answers file is marked SPOILERS; don't open it.")
    return 0 if report["final_leaks"] == 0 else 1


def cmd_voicetest(st: config.Settings, args) -> int:
    from .voicetest import run

    kb, store = _kb_store(st)
    prog, tracker = store.progress(), store.get("tracker") or {}
    goal = (store.get("goal") or {}).get("id")
    store.close_session()
    report = run(kb, prog, tracker, goal, st.reports_dir, args.cap, args.sdk)
    rows = report.pop("rows")
    print(json.dumps(report, indent=1))
    for r in rows:
        print(f"  stt {r['stt_ms']:>5} ms  plain {r['plain_first_ms']}  sdk {r.get('sdk_first_ms')}  | heard: {r['heard']}")
    return 0


COMMANDS = {
    "voicetest": cmd_voicetest,
    "leaktest": cmd_leaktest,
    "serve": cmd_serve,
    "capture": cmd_capture,
    "devices": cmd_devices,
    "read": cmd_read,
    "progress": cmd_progress,
    "measure": cmd_measure,
    "replay": cmd_replay,
}
