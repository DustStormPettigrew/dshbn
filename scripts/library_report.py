#!/usr/bin/env python3
"""Scan a library and report, for each video, what it needs so Plex plays it directly on your devices:

  FULL      full re-encode from the source (the video itself won't play: wrong codec, 10-bit H.264,
            H.264 level above 4.2, or more than 1080p in a codec your UHD devices don't play)
  BACKUP    audio from backup: the main audio is AAC 5.1 with the custom channel map Plex on Apple TV and
            Xbox won't play, and a source backup was found, so re-encode the audio from its lossless track
  AUDIO     audio encode from the file itself: TrueHD / DTS-HD / PCM main audio (re-encode it to AAC), or
            AAC 5.1 with the custom channel map and no backup found (fix_aac_51.py)
  OK        plays as it is

Built for: DVD and HD files on Apple TV HD and Xbox One S (H.264 8-bit, level 4.2 at most, up to 1080p),
UHD files on Xbox Series X and a PC (HEVC or H.264). It only reads files; nothing is changed.

  python library_report.py "D:\\Movies"
  python library_report.py /media/movies --backups /media/backups --csv report.csv
  python library_report.py /media/movies --only FULL,BACKUP

--backups: a folder of source backups (MakeMKV backup folders, ISOs or MKV rips). A backup matches a film
when its folder or file name has the same title and year, e.g. "Serenity (2005)". TV episodes are matched
by show name only, so check those by hand.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".m2ts"}
BACKUP_EXTS = {".iso", ".mkv"}
HD_MAX_HEIGHT = 1088             # more than this is UHD
H264_MAX_LEVEL = 42              # Apple TV HD: H.264 High up to level 4.2
UHD_CODECS = {"hevc", "h264"}    # what Xbox Series X and Plex HTPC play at 4K
GOOD_AUDIO = {"ac3", "eac3", "dts", "aac", "mp3", "flac", "opus"}
LOSSLESS = ("truehd", "mlp")
ORDER = {"FULL": 0, "BACKUP": 1, "AUDIO": 2, "OK": 3}


def probe(ffprobe: str, path: Path) -> dict:
    r = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "ffprobe failed")
    return json.loads(r.stdout or "{}")


def bad_aac(s: dict) -> bool:
    return s.get("codec_name") == "aac" and int(s.get("channels") or 0) == 6 and s.get("channel_layout") != "5.1"


def lossless(s: dict) -> bool:
    c = s.get("codec_name") or ""
    return c in LOSSLESS or c.startswith("pcm_") or (c == "dts" and "DTS-HD" in (s.get("profile") or ""))


def main_audio(audio: list[dict]) -> dict | None:
    """The track Plex starts with: the default one, else the first."""
    return next((s for s in audio if (s.get("disposition") or {}).get("default")), audio[0] if audio else None)


def video_problem(v: dict) -> str:
    codec, height = v.get("codec_name") or "?", int(v.get("height") or 0)
    pix = v.get("pix_fmt") or ""
    if height > HD_MAX_HEIGHT:
        return "" if codec in UHD_CODECS else f"{codec} at {height}p"
    if codec != "h264":
        return f"{codec} video (Apple TV HD needs H.264)"
    if "10" in pix or "12" in pix:
        return "10-bit H.264 (Apple TV HD and Xbox One S need 8-bit)"
    level = int(v.get("level") or 0)
    if level > H264_MAX_LEVEL:
        return f"H.264 level {level / 10:g} (Apple TV HD plays up to 4.2)"
    return ""


def audio_problem(audio: list[dict]) -> tuple[str, str]:
    """(kind, reason): kind is "backup-or-audio" for custom-map AAC 5.1, "audio" for lossless main audio."""
    if not audio:
        return "", ""
    main = main_audio(audio)
    if bad_aac(main):
        return "backup-or-audio", "AAC 5.1 with the custom channel map"
    if lossless(main):
        name = {"truehd": "TrueHD", "mlp": "MLP"}.get(main.get("codec_name"), main.get("profile") or "PCM")
        return "audio", f"{name} main audio"
    if (main.get("codec_name") or "") not in GOOD_AUDIO:
        return "audio", f"{main.get('codec_name')} main audio"
    return "", ""


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def title_key(path: Path) -> tuple[str, str]:
    """('serenity', '2005') from 'Serenity (2005) - 1080p.mkv'; for an episode, the show's name."""
    stem = re.sub(r"\s+-\s+\d{3,4}p$", "", path.stem)
    m = re.match(r"(.+?)\s*\((\d{4})\)", stem)
    if m:
        return norm(m.group(1)), m.group(2)
    m = re.match(r"(.+?)\s*[-. ]\s*s\d+e\d+", stem, re.I)
    if m:
        return norm(m.group(1)), ""
    return norm(stem), ""


def walk(folder: Path):
    """(directory, its folder names, its file names) for every folder, following links and junctions
    (network shares can present folders as links, which Path.rglob skips)."""
    for root, dirs, files in os.walk(folder, followlinks=True, onerror=lambda e: None):
        yield Path(root), dirs, files


def index_backups(folder: Path, seen: Counter | None = None) -> list[tuple[str, Path]]:
    found = []
    for root, dirs, files in walk(folder):
        upper = {d.upper() for d in dirs}
        if "BDMV" in upper or "VIDEO_TS" in upper:          # a MakeMKV / disc backup folder
            found.append((norm(root.name), root))
            dirs[:] = []                                    # nothing more to find inside it
            continue
        for f in files:
            ext = Path(f).suffix.lower()
            if seen is not None:
                seen[ext or "(none)"] += 1
            if ext in BACKUP_EXTS:
                found.append((norm(Path(f).stem) + " " + norm(root.name), root / f))
    return found


def find_backup(path: Path, backups: list[tuple[str, Path]]) -> Path | None:
    title, year = title_key(path)
    if not title:
        return None
    for text, p in backups:
        words = f" {text} "
        if f" {title} " in words and (not year or f" {year} " in words):
            return p
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Report which videos need a full re-encode, an audio re-encode "
                                             "(from a backup or from the file) or nothing.")
    ap.add_argument("folder", type=Path, help="library folder to scan, with every folder inside it")
    ap.add_argument("--backups", type=Path, help="folder of source backups to look for each film's backup in")
    ap.add_argument("--csv", type=Path, help="also write the report to this CSV file")
    ap.add_argument("--only", help="show only these results, e.g. FULL,BACKUP")
    ap.add_argument("--ffprobe", default=shutil.which("ffprobe") or "ffprobe")
    args = ap.parse_args()
    if not args.folder.is_dir():
        print(f"Not a folder: {args.folder}", file=sys.stderr)
        return 2
    if not shutil.which(args.ffprobe) and not Path(args.ffprobe).is_file():
        print(f"Can't find {args.ffprobe}: install FFmpeg or pass --ffprobe", file=sys.stderr)
        return 2
    backups: list[tuple[str, Path]] = []
    if args.backups:
        if not args.backups.is_dir():
            print(f"Backups folder not found: {args.backups}  (on Windows give it as B:\\ or "
                  f"\\\\NAS\\Share, not B:)", file=sys.stderr)
            return 2
        seen: Counter = Counter()
        backups = index_backups(args.backups, seen)
        print(f"Backups: {len(backups)} found in {args.backups}", file=sys.stderr)
        if not backups:
            common = ", ".join(f"{e} ({n})" for e, n in seen.most_common(8)) or "no files at all"
            print(f"  No MakeMKV backup folders (with BDMV or VIDEO_TS inside), ISOs or MKVs there. "
                  f"File types seen: {common}", file=sys.stderr)
    only = {x.strip().upper() for x in args.only.split(",")} if args.only else None

    files = sorted(root / f for root, _, names in walk(args.folder) for f in names
                   if Path(f).suffix.lower() in VIDEO_EXTS
                   and ".orig." not in f and ".aacfix." not in f and ".aac-tmp." not in f)
    rows = []
    for i, path in enumerate(files, 1):
        print(f"\rReading {i}/{len(files)}...", end="", file=sys.stderr, flush=True)
        try:
            info = probe(args.ffprobe, path)
        except Exception as e:
            rows.append(("ERROR", path, f"can't read: {e}", "", ""))
            continue
        streams = info.get("streams") or []
        v = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        if v is None:
            continue
        desc = f"{v.get('codec_name')} {v.get('height')}p" + (" 10-bit" if "10" in (v.get("pix_fmt") or "") else "")
        bp = find_backup(path, backups) if backups else None
        vp = video_problem(v)
        kind, ap_reason = audio_problem(audio)
        if vp:
            reasons = [vp] + ([ap_reason] if ap_reason else [])
            rows.append(("FULL", path, "; ".join(reasons), desc, str(bp or "")))
        elif kind == "backup-or-audio":
            if bp:
                rows.append(("BACKUP", path, ap_reason, desc, str(bp)))
            else:
                why = ap_reason + ("; no backup found" if backups else "; no --backups folder given")
                rows.append(("AUDIO", path, why, desc, ""))
        elif kind == "audio":
            rows.append(("AUDIO", path, ap_reason, desc, ""))
        else:
            note = ""
            if any(bad_aac(s) for s in audio):
                note = "a non-default AAC 5.1 track has the custom channel map"
            rows.append(("OK", path, note, desc, ""))
    print("\r" + " " * 40 + "\r", end="", file=sys.stderr)

    rows.sort(key=lambda r: (ORDER.get(r[0], 9), str(r[1]).lower()))
    shown = [r for r in rows if only is None or r[0] in only]
    for result, path, reason, desc, backup in shown:
        line = f"{result:7} {path}"
        details = " | ".join(x for x in (desc, reason, f"backup: {backup}" if backup else "") if x)
        print(line + (f"\n        {details}" if details else ""))
    counts = {k: sum(1 for r in rows if r[0] == k) for k in ("FULL", "BACKUP", "AUDIO", "OK", "ERROR")}
    print(f"\n{len(rows)} videos: " + ", ".join(f"{n} {k}" for k, n in counts.items() if n))
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["result", "file", "reason", "video", "backup"])
            for r in rows:
                w.writerow([r[0], str(r[1]), r[2], r[3], r[4]])
        print(f"Report written to {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
