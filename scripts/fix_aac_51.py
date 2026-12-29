#!/usr/bin/env python3
"""Find videos whose AAC 5.1 audio has a custom channel map, and rewrite just that audio in AAC's
standard 5.1 layout so Plex on Apple TV and Xbox plays it.

Why: Blu-ray 5.1 is "5.1(side)". FFmpeg's AAC encoder (used by HandBrake and Shutter Encoder too) can't
store that with AAC's standard 5.1 setting, so it writes a custom channel map instead, and Plex's Apple TV
and Xbox apps won't play those files. Calling the side surrounds "back" keeps every channel in place.

Only the affected AAC tracks are re-encoded (384 kbit/s by default); video, other audio, subtitles,
chapters and attachments are copied as they are. Each fixed file is checked before it replaces the
original. Needs ffmpeg and ffprobe on PATH (or --ffmpeg / --ffprobe).

  python fix_aac_51.py "D:\\Movies"              fix every affected file under the folder
  python fix_aac_51.py "D:\\Movies" --dry-run    only list them
  python fix_aac_51.py /media/movies --keep      keep each original as "<name>.orig.mkv"
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".mov"}
FIX = "aformat=channel_layouts=5.1"


def probe(ffprobe: str, path: Path) -> dict:
    r = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                        str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"ffprobe failed on {path}")
    return json.loads(r.stdout or "{}")


def audio_streams(info: dict) -> list[dict]:
    return [s for s in info.get("streams") or [] if s.get("codec_type") == "audio"]


def bad_tracks(info: dict) -> list[int]:
    """Audio track numbers (from 0) that are 6-channel AAC without the standard 5.1 layout."""
    return [n for n, s in enumerate(audio_streams(info))
            if s.get("codec_name") == "aac" and int(s.get("channels") or 0) == 6
            and s.get("channel_layout") != "5.1"]


def duration(info: dict) -> float:
    try:
        return float((info.get("format") or {}).get("duration") or 0)
    except ValueError:
        return 0.0


def fix(ffmpeg: str, ffprobe: str, path: Path, info: dict, bad: list[int], bitrate: str, keep: bool) -> None:
    tmp = path.with_name(path.stem + ".aacfix" + path.suffix)
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(path), "-map", "0"]
    if path.suffix.lower() != ".mkv":
        cmd += ["-map", "-0:d"]                  # MP4 data tracks can't always be copied
    cmd += ["-c", "copy"]
    for n in bad:
        cmd += [f"-c:a:{n}", "aac", f"-b:a:{n}", bitrate, f"-filter:a:{n}", FIX]
    cmd += ["-map_metadata", "0", "-map_chapters", "0", "-max_muxing_queue_size", "4096", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "").strip()[-500:] or "ffmpeg failed")
        new = probe(ffprobe, tmp)                # check before replacing anything
        if bad_tracks(new):
            raise RuntimeError("the new file still has AAC 5.1 with the custom channel map")
        if len(audio_streams(new)) != len(audio_streams(info)):
            raise RuntimeError("the new file has a different number of audio tracks")
        if not any(s.get("codec_type") == "video" for s in new.get("streams") or []):
            raise RuntimeError("the new file has no video")
        if duration(info) and abs(duration(new) - duration(info)) > 2:
            raise RuntimeError(f"the new file is {duration(new):.0f}s long, not {duration(info):.0f}s")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    orig = path.with_name(path.stem + ".orig" + path.suffix)
    try:                                         # a file Plex or a player has open can't be replaced
        if keep:
            os.replace(path, orig)
        os.replace(tmp, path)
    except OSError:
        if keep and orig.exists() and not path.exists():
            os.replace(orig, path)
        tmp.unlink(missing_ok=True)
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description="Rewrite AAC 5.1 audio that has a custom channel map in the "
                                             "standard 5.1 layout (for Plex on Apple TV and Xbox).")
    ap.add_argument("folder", type=Path, help="folder to scan, with every folder inside it")
    ap.add_argument("--dry-run", action="store_true", help="only list the files that need fixing")
    ap.add_argument("--keep", action="store_true", help='keep each original as "<name>.orig.<ext>"')
    ap.add_argument("--bitrate", default="384k", help="AAC 5.1 bitrate (default 384k)")
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--ffprobe", default=shutil.which("ffprobe") or "ffprobe")
    args = ap.parse_args()
    if not args.folder.is_dir():
        print(f"Not a folder: {args.folder}", file=sys.stderr)
        return 2
    for tool in (args.ffmpeg, args.ffprobe):
        if not shutil.which(tool) and not Path(tool).is_file():
            print(f"Can't find {tool}: install FFmpeg or pass --ffmpeg / --ffprobe", file=sys.stderr)
            return 2

    files = sorted(p for p in args.folder.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS
                   and ".aacfix." not in p.name and ".orig." not in p.name)
    found = fixed = failed = 0
    for i, path in enumerate(files, 1):
        try:
            info = probe(args.ffprobe, path)
        except Exception as e:
            print(f"[{i}/{len(files)}] skipped (can't read): {path}  {e}")
            failed += 1
            continue
        bad = bad_tracks(info)
        if not bad:
            continue
        found += 1
        tracks = ", ".join(str(n + 1) for n in bad)
        if args.dry_run:
            print(f"[{i}/{len(files)}] needs fixing (audio track {tracks}): {path}")
            continue
        print(f"[{i}/{len(files)}] fixing audio track {tracks}: {path}", flush=True)
        try:
            fix(args.ffmpeg, args.ffprobe, path, info, bad, args.bitrate, args.keep)
            fixed += 1
        except Exception as e:
            print(f"    failed, original left as it was: {e}")
            failed += 1
    verb = "need fixing" if args.dry_run else f"found, {fixed} fixed"
    print(f"\n{len(files)} videos scanned; {found} {verb}" + (f"; {failed} failed or unreadable" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
