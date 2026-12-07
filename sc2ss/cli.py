"""Command line entry point:  python -m sc2ss <soundcloud playlist url>"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
import time
from pathlib import Path

from .matching import MatchOptions
from .pipeline import Options, _fmt_dur, process_all, write_report
from .textclean import Track, fold, parse_plain_line, safe_filename

from .paths import DATA_DIR, default_downloads


def _say(msg: str) -> None:
    print(time.strftime("%H:%M:%S "), msg, sep="", flush=True)


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for p in (Path.cwd() / ".env", DATA_DIR / ".env"):
        if p.is_file():
            load_dotenv(p, override=False)


def _read_source(source: str) -> tuple[str, list[Track]]:
    path = Path(source)
    if path.is_file():
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        tracks = [t for t in (parse_plain_line(line) for line in lines) if t]
        return path.stem, tracks
    if "soundcloud.com" in source or "snd.sc" in source:
        from .soundcloud import fetch_playlist
        return fetch_playlist(source, log=_say)
    raise SystemExit(f"'{source}' is neither a SoundCloud URL nor an existing text file")


def _dedupe(tracks: list[Track]) -> list[Track]:
    seen, out = set(), []
    for t in tracks:
        key = fold(t.display)
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sc2ss",
        description="Take a SoundCloud playlist, find each track on Soulseek and download the "
                    "biggest lossless (FLAC/WAV) copy.")
    p.add_argument("source", help="SoundCloud playlist/album/track URL, or a .txt file with one "
                                  "'Artist - Title' per line")
    p.add_argument("-o", "--out", default=str(default_downloads()),
                   help="output folder (a subfolder per playlist is created) [%(default)s]")
    p.add_argument("--formats", default="flac,wav", help="allowed extensions [%(default)s]")
    p.add_argument("--list", action="store_true", help="only print the parsed track list")
    p.add_argument("--dry-run", action="store_true", help="search and show what would be downloaded")
    p.add_argument("--search-time", type=float, default=10, help="seconds per search [%(default)s]")
    p.add_argument("--queue-timeout", type=float, default=120,
                   help="seconds to wait for a peer to start sending before trying the next file [%(default)s]")
    p.add_argument("--stall-timeout", type=float, default=60, help="[%(default)s]")
    p.add_argument("--max-attempts", type=int, default=10,
                   help="people to try per track, falling back to smaller FLAC/WAV files; refusals and "
                        "unreachable peers don't count [%(default)s]")
    p.add_argument("--max-duration-diff", type=float, default=20,
                   help="max seconds a file may differ from the SoundCloud length; 0 = off [%(default)s]")
    p.add_argument("--concurrency", type=int, default=2, help="tracks in parallel [%(default)s]")
    p.add_argument("--min-speed", type=float, default=0, metavar="KB/S",
                   help="drop a peer that stays slower than this over 30 s and try the next file "
                        "(never the last option); 0 = off [%(default)s]")
    p.add_argument("--port", type=int, default=int(os.environ.get("SLSK_PORT", 60000)),
                   help="Soulseek listening port (port+1 is also used) [%(default)s]")
    p.add_argument("--share", action="append", default=[], metavar="DIR",
                   help="share this folder on Soulseek (many peers refuse users who share nothing)")
    p.add_argument("--user", help="Soulseek username (or SLSK_USERNAME in .env)")
    p.add_argument("--password", help="Soulseek password (or SLSK_PASSWORD in .env)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


async def _run(args, title: str, tracks: list[Track]) -> int:
    from .slsk import SoulseekSession

    user = args.user or os.environ.get("SLSK_USERNAME")
    password = args.password or os.environ.get("SLSK_PASSWORD")
    if not user or not password:
        if not sys.stdin.isatty():
            raise SystemExit("No Soulseek credentials: set SLSK_USERNAME / SLSK_PASSWORD in .env")
        user = user or input("Soulseek username: ").strip()
        password = password or getpass.getpass("Soulseek password: ")

    out_dir = Path(args.out).resolve()
    dest_dir = out_dir / safe_filename(title)
    shares = os.environ.get("SLSK_SHARE_DIRS", "")
    share_dirs = tuple(args.share) + tuple(d.strip() for d in shares.split(";") if d.strip())
    formats = tuple(f.strip().lower().lstrip(".") for f in args.formats.split(",") if f.strip())

    opts = Options(
        out_dir=out_dir,
        match=MatchOptions(formats=formats, max_duration_diff=args.max_duration_diff),
        search_time=args.search_time, queue_timeout=args.queue_timeout,
        stall_timeout=args.stall_timeout, max_attempts=args.max_attempts,
        concurrency=args.concurrency, dry_run=args.dry_run, min_speed=args.min_speed * 1024,
    )

    session = SoulseekSession(user, password, out_dir / "_incomplete", listen_port=args.port,
                              share_dirs=share_dirs)
    _say(f"Logging in to Soulseek as '{user}'...")
    try:
        await session.start()
    except Exception as exc:
        await session.stop()
        raise SystemExit(f"Soulseek login failed: {exc}")
    _say("Logged in. Waiting a few seconds for the network to settle...")
    await asyncio.sleep(3)

    try:
        outcomes = await process_all(session, tracks, opts, dest_dir, say=_say)
    finally:
        await session.stop()

    report = dest_dir / ("_dry_run_report.csv" if args.dry_run else "_report.csv")
    write_report(outcomes, report)
    if not args.dry_run:
        try:    # the app's Not downloaded list (all sessions): add misses, drop what we got now
            from .missed import record_outcomes
            record_outcomes(outcomes, title)
        except (OSError, ValueError) as exc:
            _say(f"Couldn't update the Not downloaded list: {exc}")

    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    labels = {"downloaded": "downloaded", "exists": "already had", "would_download": "would download",
              "unavailable": "unavailable at the moment",
              "not_found": "not on Soulseek", "failed": "failed"}
    print("\n" + "=" * 70)
    print("Summary: " + ", ".join(f"{v} {labels.get(k, k)}" for k, v in counts.items()))
    missing = [o for o in outcomes if o.status in ("unavailable", "not_found", "failed")]
    for status, heading in (("unavailable", "Unavailable at the moment (on Soulseek, try again later):"),
                            ("not_found", "Not on Soulseek:"),
                            ("failed", "Failed:")):
        group = [o for o in missing if o.status == status]
        if group:
            print(f"\n{heading}")
            for o in group:
                print(f"  {o.index:>3}. {o.track.display}  -  {o.detail[:140]}")
    print(f"\nFiles:  {dest_dir}\nReport: {report}")
    if missing and not args.dry_run:
        print("These are also kept in the app's Not downloaded list.")
    return 0 if not missing else 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    if not args.verbose:
        logging.getLogger("aioslsk").setLevel(logging.CRITICAL)
        logging.getLogger("async_upnp_client").setLevel(logging.CRITICAL)
    _load_env()

    title, tracks = _read_source(args.source)
    tracks = _dedupe(tracks)
    if not tracks:
        raise SystemExit("No tracks found.")

    print(f"\n{title}: {len(tracks)} tracks")
    for i, t in enumerate(tracks, 1):
        src = f"   <- {t.source_title}" if t.source_title and t.source_title != t.display else ""
        print(f"  {i:>3}. [{_fmt_dur(t.duration)}] {t.display}{src}")
    print()
    if args.list:
        return 0

    try:
        return asyncio.run(_run(args, title, tracks))
    except KeyboardInterrupt:
        print("\nInterrupted. Finished tracks are kept; run the same command again to continue.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
