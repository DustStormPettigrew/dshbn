#!/usr/bin/env python3
"""Find H.264 videos (SDR or HDR10) whose audio is a lossless or high-rate disc format that Plex players
often can't play directly (TrueHD, DTS-HD MA, DTS-HD HRA, PCM), and re-encode just those audio tracks to
AAC. The video is copied as it is, never re-encoded.

Each converted track keeps its place, language and default flag, and its channels:
  stereo -> AAC stereo 192k, 5.1 -> AAC 5.1 768k, 7.1 -> AAC 7.1 1024k,
always in AAC's standard channel layouts (Plex on Apple TV and Xbox won't play AAC 5.1 in the custom
channel map FFmpeg otherwise writes for Blu-ray audio). Other audio (AC-3, E-AC-3, plain DTS, AAC),
subtitles, chapters and attachments are copied. Each new file is checked before it replaces the old one.
Needs ffmpeg and ffprobe on PATH (or --ffmpeg / --ffprobe).

  python lossless_audio_to_aac.py "D:\\Movies" --dry-run   only list what would change
  python lossless_audio_to_aac.py "D:\\Movies" --keep      convert, keeping originals as "<name>.orig.mkv"
  python lossless_audio_to_aac.py /media/movies            convert and replace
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
LAYOUT = {2: "stereo", 6: "5.1", 8: "7.1"}           # AAC's standard layouts
BITRATE = {1: "128k", 2: "192k", 6: "768k", 8: "1024k"}


def probe(ffprobe: str, path: Path) -> dict:
    r = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                        str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"ffprobe failed on {path}")
    return json.loads(r.stdout or "{}")


def audio_streams(info: dict) -> list[dict]:
    return [s for s in info.get("streams") or [] if s.get("codec_type") == "audio"]


def main_video(info: dict) -> dict | None:
    return next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"
                 and not (s.get("disposition") or {}).get("attached_pic")), None)


def video_kind(v: dict) -> str:
    hdr = v.get("color_transfer") in ("smpte2084", "arib-std-b67")
    return "H.264 HDR10" if hdr else "H.264"


def needs_aac(s: dict) -> bool:
    """TrueHD (and its MLP base), DTS-HD MA / HRA (DTS:X included), and PCM. Plain DTS, AC-3, E-AC-3,
    AAC, FLAC and Opus are left alone."""
    codec = s.get("codec_name") or ""
    if codec in ("truehd", "mlp") or codec.startswith("pcm_"):
        return True
    return codec == "dts" and "DTS-HD" in (s.get("profile") or "")


def describe(s: dict) -> str:
    codec = s.get("codec_name") or "?"
    name = "PCM" if codec.startswith("pcm_") else {"truehd": "TrueHD", "mlp": "MLP"}.get(
        codec, s.get("profile") or codec.upper())
    ch = int(s.get("channels") or 0)
    return f"{name} {({2: '2.0', 6: '5.1', 8: '7.1'}).get(ch, f'{ch}ch')}"


def duration(info: dict) -> float:
    try:
        return float((info.get("format") or {}).get("duration") or 0)
    except ValueError:
        return 0.0


def convert(ffmpeg: str, ffprobe: str, path: Path, info: dict, tracks: list[int], keep: bool) -> None:
    audio = audio_streams(info)
    tmp = path.with_name(path.stem + ".aac-tmp" + path.suffix)
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(path), "-map", "0"]
    if path.suffix.lower() != ".mkv":
        cmd += ["-map", "-0:d"]                  # MP4 data tracks can't always be copied
    cmd += ["-c", "copy"]
    for n in tracks:
        ch = int(audio[n].get("channels") or 0)
        out_ch = ch if ch in LAYOUT or ch == 1 else (8 if ch > 8 else 6 if ch > 2 else 2)
        cmd += [f"-c:a:{n}", "aac", f"-b:a:{n}", BITRATE.get(out_ch, "768k")]
        if out_ch in LAYOUT:
            cmd += [f"-filter:a:{n}", f"aformat=channel_layouts={LAYOUT[out_ch]}"]
        title = ((audio[n].get("tags") or {}).get("title") or "")
        if not title or any(w in title.lower() for w in ("truehd", "dts", "atmos", "pcm", "lpcm", "master")):
            cmd += [f"-metadata:s:a:{n}", f"title=AAC {({2: '2.0', 6: '5.1', 8: '7.1'}).get(out_ch, '')}".strip()]
    cmd += ["-map_metadata", "0", "-map_chapters", "0", "-max_muxing_queue_size", "4096", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "").strip()[-500:] or "ffmpeg failed")
        new = probe(ffprobe, tmp)                # check before replacing anything
        new_audio = audio_streams(new)
        if len(new_audio) != len(audio):
            raise RuntimeError("the new file has a different number of audio tracks")
        if any(new_audio[n].get("codec_name") != "aac" for n in tracks):
            raise RuntimeError("a converted track isn't AAC in the new file")
        v = main_video(new)
        if v is None or v.get("codec_name") != "h264":
            raise RuntimeError("the new file's video isn't the H.264 it started as")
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
    ap = argparse.ArgumentParser(description="Re-encode TrueHD, DTS-HD and PCM audio in H.264 videos to AAC, "
                                             "copying the video.")
    ap.add_argument("folder", type=Path, help="folder to scan, with every folder inside it")
    ap.add_argument("--dry-run", action="store_true", help="only list the files and tracks that would change")
    ap.add_argument("--keep", action="store_true", help='keep each original as "<name>.orig.<ext>"')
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
                   and ".aac-tmp." not in p.name and ".orig." not in p.name)
    found = done = failed = 0
    for i, path in enumerate(files, 1):
        try:
            info = probe(args.ffprobe, path)
        except Exception as e:
            print(f"[{i}/{len(files)}] skipped (can't read): {path}  {e}")
            failed += 1
            continue
        v = main_video(info)
        if v is None or v.get("codec_name") != "h264":
            continue
        audio = audio_streams(info)
        tracks = [n for n, s in enumerate(audio) if needs_aac(s)]
        if not tracks:
            continue
        found += 1
        what = ", ".join(f"track {n + 1} {describe(audio[n])}" for n in tracks)
        if args.dry_run:
            print(f"[{i}/{len(files)}] {video_kind(v)}; to AAC: {what}  {path}")
            continue
        print(f"[{i}/{len(files)}] {video_kind(v)}; converting {what}: {path}", flush=True)
        try:
            convert(args.ffmpeg, args.ffprobe, path, info, tracks, args.keep)
            done += 1
        except Exception as e:
            print(f"    failed, original left as it was: {e}")
            failed += 1
    verb = "would change" if args.dry_run else f"found, {done} converted"
    print(f"\n{len(files)} videos scanned; {found} {verb}" + (f"; {failed} failed or unreadable" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
