"""Encode with FFmpeg instead of HandBrake, with a profile from config.toml ([ffmpeg]).

Why: FFmpeg runs a real two-pass encode with x264/x265 (a set size), can turn HDR into 8-bit SDR for
players that can't show HDR or 10-bit (Apple TV 4 HD), and can make audio a player handles
(E-AC-3 5.1 instead of AAC 5.1). The rest of DiscRip is the same: the same tracks are kept (your
languages, or the tracks picked for the title), chapters and track names come along, and the
finished file is checked and named just as after a HandBrake encode.

A profile is plain FFmpeg settings: video_codec (libx264, libx265, h264_nvenc, hevc_nvenc, copy, ...),
crf or bitrate (+ two_pass), preset, pixel_format, max_height, hdr_to_sdr, audio_codec,
audio_bitrate, audio_channels, subtitles, and *_args for anything else.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from discrip import proc
from discrip.handbrake import HandBrakeError
from discrip.logsetup import log
from discrip.naming import long_path
from discrip.tools import Tool

ProgressCallback = Callable[[float, str, float | None], None]

HDR_TRANSFERS = ("smpte2084", "arib-std-b67")      # HDR10 / Dolby Vision base layer, HLG
TEXT_SUBS = ("subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text")
TWO_PASS_CODECS = ("libx264", "libx265")
# HDR -> SDR: linear light, tone-mapped (Hable), back to BT.709. Needs an FFmpeg built with zimg
# (the usual Windows builds and Linux distribution packages have it).
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv")


class FFmpegError(HandBrakeError):
    """An encode that failed: caught wherever a failed HandBrake encode is."""


@dataclass
class FFmpegProfile:
    name: str
    video_codec: str = "libx264"
    crf: int | None = None             # quality (x264/x265: lower is better; 18-23 is usual)
    bitrate: str = ""                  # average bitrate, e.g. "6M": with two_pass, the size is known in advance
    two_pass: bool = False             # libx264 / libx265 with a bitrate
    preset: str = ""                   # -preset: slow, medium, ... (x264/x265) or p1-p7 (NVENC)
    pixel_format: str = ""             # yuv420p = 8-bit (Apple TV 4 HD, older TVs), yuv420p10le = 10-bit
    max_height: int = 0                # 1080: a 4K disc comes out 1080p; smaller ones as they are
    hdr_to_sdr: bool = False           # HDR10 / HLG / Dolby Vision's HDR10 layer -> SDR BT.709
    video_args: list[str] = field(default_factory=list)
    audio_codec: str = "copy"          # copy, eac3, ac3, aac, libopus, flac, ...
    audio_bitrate: str = ""            # e.g. "640k"
    audio_channels: int = 0            # most channels per track (6 = 5.1, 2 = stereo); 0 = as on the disc
    audio_args: list[str] = field(default_factory=list)
    subtitles: str = "copy"            # copy | none
    stereo_copy: bool = False          # also a stereo AAC copy of the first audio track, for players without surround
    surround_pair: bool = False        # a surround main track becomes AC-3 5.1 + a second 5.1 track (see main_audio_plan)
    pair_codec: str = "aac"            # the second 5.1 track: aac or dts
    extra_args: list[str] = field(default_factory=list)


# Ready to use by name ([ffmpeg] profile = "apple-tv-h264"); a profile of the same name in
# config.toml replaces one of these.
BUILTIN_PROFILES: dict[str, FFmpegProfile] = {
    "apple-tv-h264": FFmpegProfile(
        "apple-tv-h264", video_codec="libx264", crf=20, preset="slow", pixel_format="yuv420p",
        max_height=1080, hdr_to_sdr=True, video_args=["-profile:v", "high", "-level:v", "4.1"],
        audio_codec="eac3", audio_bitrate="640k", audio_channels=6),
    "h264-2pass": FFmpegProfile(
        "h264-2pass", video_codec="libx264", bitrate="8M", two_pass=True, preset="slow",
        pixel_format="yuv420p", max_height=1080, hdr_to_sdr=True, audio_codec="eac3", audio_bitrate="640k",
        audio_channels=6),
    "x265-2pass": FFmpegProfile(
        "x265-2pass", video_codec="libx265", bitrate="6M", two_pass=True, preset="slow",
        pixel_format="yuv420p10le", audio_codec="copy"),
    "nvenc-h264": FFmpegProfile(
        "nvenc-h264", video_codec="h264_nvenc", preset="p6", pixel_format="yuv420p", max_height=1080,
        hdr_to_sdr=True, video_args=["-rc", "vbr", "-cq", "21", "-b:v", "0", "-multipass", "fullres",
                                     "-profile:v", "high"],
        audio_codec="eac3", audio_bitrate="640k", audio_channels=6),
}

PROFILE_KEYS = set(FFmpegProfile.__dataclass_fields__) - {"name"}


def profile_from_toml(name: str, raw: dict, errors: list[str]) -> FFmpegProfile:
    """[ffmpeg.profiles.<name>] -> FFmpegProfile; problems go to `errors`."""
    where = f"[ffmpeg.profiles.{name}]"
    base = BUILTIN_PROFILES.get(name)
    values: dict = {}
    for key, value in raw.items():
        if key not in PROFILE_KEYS:
            errors.append(f"{where} {key!r} isn't a profile setting (known: {', '.join(sorted(PROFILE_KEYS))})")
            continue
        kind = FFmpegProfile.__dataclass_fields__[key].type
        if "list" in str(kind):
            if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                errors.append(f"{where} {key} must be a list of strings, e.g. [\"-tune\", \"film\"]")
                continue
        elif key in ("crf", "max_height", "audio_channels"):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                errors.append(f"{where} {key} must be a whole number")
                continue
        elif key in ("two_pass", "hdr_to_sdr", "stereo_copy", "surround_pair"):
            if not isinstance(value, bool):
                errors.append(f"{where} {key} must be true or false")
                continue
        elif not isinstance(value, str):
            errors.append(f"{where} {key} must be text")
            continue
        values[key] = value
    if base is not None:
        merged = {k: getattr(base, k) for k in PROFILE_KEYS}
        merged.update(values)
        values = merged
    prof = FFmpegProfile(name, **values)
    if prof.subtitles not in ("copy", "none"):
        errors.append(f"{where} subtitles must be \"copy\" or \"none\"")
    if prof.pair_codec not in ("dts", "aac"):
        errors.append(f"{where} pair_codec must be \"dts\" or \"aac\"")
    if prof.two_pass and not prof.bitrate:
        errors.append(f"{where} two_pass needs a bitrate (e.g. bitrate = \"6M\")")
    return prof


# --------------------------------------------------------------------------- what is in the file

def probe(ffprobe: Tool, src: Path) -> dict:
    r = proc.capture(ffprobe.cmd("-v", "error", "-print_format", "json", "-show_streams", "-show_format", src),
                     timeout=300)
    try:
        return json.loads(r.stdout or "{}")
    except ValueError as exc:
        raise FFmpegError(f"ffprobe couldn't read {Path(src).name}: {exc}") from None


def _lang(stream: dict) -> str:
    return ((stream.get("tags") or {}).get("language") or "und").lower()


def pick_streams(info: dict, audio_langs: list[str], sub_langs: list[str], audio_tracks: list[int] | None,
                 subtitle_tracks: list[int] | None) -> tuple[dict | None, list[dict], list[dict]]:
    """(video, audio, subtitles) to keep. Track numbers count from 1 within their kind, as in
    HandBrake; without them, the tracks in your languages (all audio if none is)."""
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    if audio_tracks is not None:
        keep_a = [audio[n - 1] for n in audio_tracks if 0 < n <= len(audio)]
    else:
        keep_a = [s for s in audio if _lang(s) in audio_langs] or audio
    if subtitle_tracks is not None:
        keep_s = [subs[n - 1] for n in subtitle_tracks if 0 < n <= len(subs)]
    else:
        keep_s = [s for s in subs if _lang(s) in sub_langs]
    return video, keep_a, keep_s


LOSSLESS_AUDIO = ("truehd", "mlp", "flac", "alac")
# Blu-ray 5.1 is "5.1(side)". FFmpeg's AAC encoder can't say that with AAC's standard 5.1 setting, so it
# writes a custom channel map (a PCE) instead, and Plex's Apple TV and Xbox apps don't play such files.
# Calling the surrounds "back" (the standard AAC 5.1 layout) keeps every channel where it was.
AAC_51 = "aformat=channel_layouts=5.1"


def is_lossless(s: dict) -> bool:
    codec = s.get("codec_name") or ""
    return (codec in LOSSLESS_AUDIO or codec.startswith("pcm_")
            or (codec == "dts" and "HD MA" in (s.get("profile") or "")))


def main_audio_plan(info: dict, audio: list[dict], pair_codec: str = "aac") -> list[tuple[dict, str]]:
    """surround_pair: the tracks made from the main (first kept) audio track, as (source stream, how),
    how being "ac3-copy", "ac3", "dts-copy" (the DTS core, taken out of DTS or DTS-HD MA as it is),
    "dts" (encoded), "aac" (5.1) or "aac-stereo".
    A surround main track gives AC-3 5.1 then AAC 5.1 (or DTS 5.1 with pair_codec "dts"). When the disc
    also has an AC-3 track in the same language beside a TrueHD or DTS-HD MA one, that AC-3 is kept as
    it is (no second lossy pass), and the second track comes from the lossless one. A stereo main track
    gives stereo AAC."""
    main = audio[0]
    if int(main.get("channels") or 0) <= 2:
        return [(main, "aac-stereo")]
    lossless = next((s for s in audio if is_lossless(s) and _lang(s) == _lang(main)), None)
    best = lossless or main
    ac3 = None
    if lossless is not None:
        ac3 = next((s for s in info.get("streams") or [] if s.get("codec_type") == "audio"
                    and s.get("codec_name") == "ac3" and _lang(s) == _lang(main)
                    and int(s.get("channels") or 0) > 2), None)
    if pair_codec == "dts":
        second = "dts-copy" if best.get("codec_name") == "dts" else "dts"
    else:
        second = "aac"
    if ac3 is not None:
        return [(ac3, "ac3-copy"), (best, second)]
    return [(best, "ac3"), (best, second)]


def bad_aac_tracks(info: dict) -> list[int]:
    """Audio track numbers (from 0) that are 6-channel AAC without AAC's standard 5.1 layout: FFmpeg's
    AAC encoder (also in HandBrake and Shutter Encoder) writes those with a custom channel map when the
    source is 5.1(side), and Plex on Apple TV and Xbox doesn't play them."""
    audio = [s for s in info.get("streams") or [] if s.get("codec_type") == "audio"]
    return [n for n, s in enumerate(audio) if s.get("codec_name") == "aac" and int(s.get("channels") or 0) == 6
            and s.get("channel_layout") != "5.1"]


def fix_aac_layout(ffmpeg: Tool, ffprobe: Tool, path: Path) -> int:
    """Re-encode only the AAC 5.1 tracks that have the custom channel map, into the standard layout
    (everything else is copied). Returns how many tracks were fixed. Raises FFmpegError."""
    bad = bad_aac_tracks(probe(ffprobe, path))
    if not bad:
        return 0
    tmp = path.with_name(path.stem + ".aacfix" + path.suffix)
    acodec: list[str] = []
    for n in bad:
        acodec += [f"-c:a:{n}", "aac", f"-b:a:{n}", "384k", f"-filter:a:{n}", AAC_51]
    cmd = ffmpeg.cmd("-hide_banner", "-nostdin", "-y", "-i", str(path), "-map", "0", "-c", "copy", *acodec,
                     "-map_metadata", "0", "-map_chapters", "0", "-max_muxing_queue_size", "4096", tmp)
    r = proc.capture(cmd)
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise FFmpegError(f"couldn't fix the AAC 5.1 layout in {path.name}: {(r.stderr or '').strip()[-300:]}")
    os.replace(tmp, path)
    return len(bad)


def hdr10_metadata(ffprobe: Tool, src: Path) -> str:
    """The first frame's HDR10 mastering display and light levels as x265 settings
    ("master-display=G(..)B(..)R(..)WP(..)L(..):max-cll=1000,400"), or "" when there are none.
    FFmpeg passes the light levels to x265 by itself but not always the mastering display."""
    r = proc.capture(ffprobe.cmd("-v", "error", "-select_streams", "v:0", "-show_frames", "-read_intervals", "%+#1",
                                 "-show_entries", "frame=side_data_list", "-of", "json", src), timeout=120)
    try:
        frames = json.loads(r.stdout or "{}").get("frames") or []
    except ValueError:
        return ""
    side = {d.get("side_data_type"): d for d in (frames[0].get("side_data_list") or [])} if frames else {}

    def scaled(value, unit: int) -> int:
        num, _, den = str(value).partition("/")
        try:
            return round(int(num) / int(den or 1) * unit)
        except (ValueError, ZeroDivisionError):
            return -1
    out = []
    md = side.get("Mastering display metadata")
    if md:
        c = {k: scaled(md.get(k), 50000) for k in ("green_x", "green_y", "blue_x", "blue_y", "red_x", "red_y",
                                                    "white_point_x", "white_point_y")}
        lum = scaled(md.get("max_luminance"), 10000), scaled(md.get("min_luminance"), 10000)
        if min(*c.values(), *lum) >= 0:
            out.append(f"master-display=G({c['green_x']},{c['green_y']})B({c['blue_x']},{c['blue_y']})"
                       f"R({c['red_x']},{c['red_y']})WP({c['white_point_x']},{c['white_point_y']})L({lum[0]},{lum[1]})")
    cll = side.get("Content light level metadata")
    if cll and cll.get("max_content") is not None:
        out.append(f"max-cll={int(cll.get('max_content') or 0)},{int(cll.get('max_average') or 0)}")
    return ":".join(out)


def with_x265_params(args: list[str], extra: str) -> list[str]:
    """Add x265 settings to a list of FFmpeg arguments, joining an -x265-params that is already there."""
    if not extra:
        return list(args)
    args = list(args)
    if "-x265-params" in args:
        i = args.index("-x265-params") + 1
        args[i] = f"{args[i]}:{extra}" if args[i] else extra
        return args
    return [*args, "-x265-params", extra]


def is_hdr(video: dict | None) -> bool:
    return bool(video) and (video.get("color_transfer") or "").lower() in HDR_TRANSFERS


# --------------------------------------------------------------------------- source types

TIERS = ("dvd", "hd", "uhd")


def tier(height: int | None) -> str:
    """dvd (576 lines or fewer), hd (up to 1080) or uhd (more), from the picture's height."""
    h = int(height or 0)
    if 0 < h <= 576:
        return "dvd"
    if h > 1088:
        return "uhd"
    return "hd"


def video_height(info: dict) -> int:
    v = next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    return int((v or {}).get("height") or 0)


# --------------------------------------------------------------------------- the command

def video_filters(profile: FFmpegProfile, video: dict | None) -> list[str]:
    out = []
    if profile.hdr_to_sdr and is_hdr(video):
        out.append(TONEMAP)
    height = int((video or {}).get("height") or 0)
    if profile.max_height and height > profile.max_height:
        out.append(f"scale=-2:{profile.max_height}:flags=lanczos")
    if profile.pixel_format and out:
        out.append(f"format={profile.pixel_format}")
    return out


def build_commands(ffmpeg: Tool, profile: FFmpegProfile, src: Path, dst: Path, info: dict,
                   audio_langs: list[str], sub_langs: list[str], audio_tracks: list[int] | None = None,
                   subtitle_tracks: list[int] | None = None, passlog: Path | None = None,
                   grayscale: bool = False, hdr10: str = "") -> list[list[str]]:
    """The ffmpeg command(s): one, or two for a two-pass encode (the first writes no file)."""
    video, audio, subs = pick_streams(info, audio_langs, sub_langs, audio_tracks, subtitle_tracks)
    if video is None:
        raise FFmpegError(f"{Path(src).name} has no video track")
    mp4 = dst.suffix.lower() in (".mp4", ".m4v")
    if mp4 or profile.subtitles == "none":
        dropped = [s for s in subs if profile.subtitles == "none" or (s.get("codec_name") or "") not in TEXT_SUBS]
        if dropped and profile.subtitles != "none":
            log.warning("%d subtitle track(s) are pictures, which an MP4 file can't hold: left out "
                        "(use .mkv to keep them)", len(dropped))
        subs = [s for s in subs if s not in dropped]

    head = ["-hide_banner", "-nostdin", "-y", "-i", str(src)]
    vcodec = ["-c:v", profile.video_codec]
    copy_video = profile.video_codec == "copy"
    if not copy_video:
        if profile.preset:
            vcodec += ["-preset", profile.preset]
        if profile.bitrate:
            vcodec += ["-b:v", profile.bitrate]
        elif profile.crf is not None:
            vcodec += ["-crf", str(profile.crf)]
        filters = video_filters(profile, video)
        if grayscale:
            filters.append("hue=s=0")
        if filters:
            vcodec += ["-vf", ",".join(filters)]
        if profile.pixel_format:
            vcodec += ["-pix_fmt", profile.pixel_format]
        if profile.hdr_to_sdr and is_hdr(video):
            vcodec += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
        elif is_hdr(video) and profile.video_codec == "libx265":     # HDR kept: say so in the stream
            vcodec += ["-color_primaries", video.get("color_primaries") or "bt2020",
                       "-color_trc", video.get("color_transfer") or "smpte2084",
                       "-colorspace", video.get("color_space") or "bt2020nc"]
        if hdr10 and profile.video_codec == "libx265" and is_hdr(video) and not profile.hdr_to_sdr:
            vcodec += with_x265_params(profile.video_args, hdr10)
        else:
            vcodec += profile.video_args
    maps = ["-map", f"0:{video['index']}"]
    acodec: list[str] = []
    pair: list[tuple[dict, str]] = []
    if profile.surround_pair and audio:
        pair = main_audio_plan(info, audio, profile.pair_codec)
        used = {id(src_s) for src_s, _ in pair}
        audio = [s for s in audio if id(s) not in used]          # the rest (commentary, other languages)
        for n, (s, how) in enumerate(pair):
            maps += ["-map", f"0:{s['index']}"]
            if how == "ac3-copy":
                acodec += [f"-c:a:{n}", "copy", f"-metadata:s:a:{n}", "title=AC-3 5.1"]
            elif how == "ac3":
                acodec += [f"-c:a:{n}", "ac3", f"-b:a:{n}", "640k", f"-ac:a:{n}", "6",
                           f"-metadata:s:a:{n}", "title=AC-3 5.1"]
            elif how == "dts-copy":           # the DTS core of DTS-HD MA, untouched (about 1.5 Mbit/s)
                acodec += [f"-c:a:{n}", "copy", f"-bsf:a:{n}", "dca_core", f"-metadata:s:a:{n}", "title=DTS 5.1"]
            elif how == "dts":                # FFmpeg's DTS encoder is marked experimental; full DTS rate
                acodec += [f"-c:a:{n}", "dca", f"-strict:a:{n}", "-2", f"-b:a:{n}", "1509k",
                           f"-filter:a:{n}", "aformat=channel_layouts=5.1(side)", f"-metadata:s:a:{n}", "title=DTS 5.1"]
            elif how == "aac":
                acodec += [f"-c:a:{n}", "aac", f"-b:a:{n}", "384k", f"-filter:a:{n}", AAC_51,
                           f"-metadata:s:a:{n}", "title=AAC 5.1"]
            else:
                acodec += [f"-c:a:{n}", "aac", f"-b:a:{n}", "192k", f"-ac:a:{n}", "2",
                           f"-metadata:s:a:{n}", "title=Stereo"]
            acodec += [f"-disposition:a:{n}", "default" if n == 0 else "0"]
    for n, s in enumerate(audio, start=len(pair)):
        maps += ["-map", f"0:{s['index']}"]
        if profile.audio_codec == "copy":
            acodec += [f"-c:a:{n}", "copy"]
            continue
        acodec += [f"-c:a:{n}", profile.audio_codec]
        if profile.audio_bitrate:
            acodec += [f"-b:a:{n}", profile.audio_bitrate]
        channels = int(s.get("channels") or 0)
        out_channels = min(channels, profile.audio_channels) if profile.audio_channels else channels
        if profile.audio_codec == "aac" and out_channels == 6:
            acodec += [f"-filter:a:{n}", AAC_51]
        elif profile.audio_channels and channels > profile.audio_channels:
            acodec += [f"-ac:a:{n}", str(profile.audio_channels)]
    if profile.stereo_copy and audio and not pair:     # players without surround pick this one
        n = len(audio)
        maps += ["-map", f"0:{audio[0]['index']}"]
        acodec += [f"-c:a:{n}", "aac", f"-b:a:{n}", "192k", f"-ac:a:{n}", "2",
                   f"-metadata:s:a:{n}", "title=Stereo", f"-disposition:a:{n}", "0"]
    acodec += profile.audio_args
    scodec: list[str] = []
    for n, s in enumerate(subs):
        maps += ["-map", f"0:{s['index']}"]
        scodec += [f"-c:s:{n}", "mov_text" if mp4 else "copy"]
    tail = ["-map_metadata", "0", "-map_chapters", "0", "-max_muxing_queue_size", "4096",
            *profile.extra_args, "-progress", "pipe:1", "-nostats"]

    if not (profile.two_pass and profile.bitrate and profile.video_codec in TWO_PASS_CODECS):
        if profile.two_pass:
            log.warning("FFmpeg profile %r: two_pass works with libx264/libx265 and a bitrate; one pass is used",
                        profile.name)
        return [ffmpeg.cmd(*head, *maps, *vcodec, *acodec, *scodec, *tail, dst)]
    log_base = str(passlog or Path(tempfile.gettempdir()) / f"discrip-2pass-{os.getpid()}")
    passes = []
    for n in (1, 2):
        if profile.video_codec == "libx265":
            pass_args = ["-x265-params", f"pass={n}:stats={log_base}.log"]
            if "-x265-params" in vcodec:             # one -x265-params only: the pass goes into it
                i = vcodec.index("-x265-params") + 1
                vcodec_n = [*vcodec[:i], f"{vcodec[i]}:pass={n}:stats={log_base}.log", *vcodec[i + 1:]]
                pass_args = []
            else:
                vcodec_n = vcodec
        else:
            pass_args = ["-pass", str(n), "-passlogfile", log_base]
            vcodec_n = vcodec
        if n == 1:
            passes.append(ffmpeg.cmd(*head, "-map", f"0:{video['index']}", *vcodec_n, *pass_args, "-an", "-sn",
                                     "-progress", "pipe:1", "-nostats", "-f", "null", os.devnull))
        else:
            passes.append(ffmpeg.cmd(*head, *maps, *vcodec_n, *pass_args, *acodec, *scodec, *tail, dst))
    return passes


# --------------------------------------------------------------------------- running it

class Progress:
    """Reads `-progress pipe:1` lines: out_time_us=..., fps=..., progress=end."""

    def __init__(self, duration: float, passes: int):
        self.duration, self.passes = max(1.0, duration or 1.0), passes
        self.pass_no, self.fraction, self.fps, self.speed = 1, 0.0, None, None

    def feed(self, line: str) -> bool:
        key, sep, value = line.strip().partition("=")
        if not sep:
            return False
        if key in ("out_time_us", "out_time_ms"):          # both are microseconds in FFmpeg
            try:
                done = max(0.0, int(value) / 1e6) / self.duration
            except ValueError:
                return False
            self.fraction = min(1.0, (self.pass_no - 1 + min(1.0, done)) / self.passes)
            return True
        if key == "progress" and value.strip() == "end":   # this pass is done
            self.fraction = self.pass_no / self.passes
            return True
        if key == "fps":
            try:
                self.fps = float(value)
            except ValueError:
                pass
        elif key == "speed":
            m = re.match(r"([\d.]+)x", value)
            self.speed = float(m.group(1)) if m else None
        return False

    @property
    def eta(self) -> float | None:
        if not self.speed:
            return None
        left = (1.0 - self.fraction) * self.passes * self.duration
        return left / self.speed

    @property
    def status(self) -> str:
        parts = [f"pass {self.pass_no}/{self.passes}"] if self.passes > 1 else []
        if self.fps:
            parts.append(f"{self.fps:.0f} fps")
        return ", ".join(parts)


def encode(ffmpeg: Tool, ffprobe: Tool | None, profile: FFmpegProfile, src: Path, dst: Path,
           audio_langs: list[str], sub_langs: list[str], audio_tracks: list[int] | None = None,
           subtitle_tracks: list[int] | None = None, duration: float | None = None,
           on_progress: ProgressCallback | None = None, grayscale: bool = False) -> Path:
    """Encode src -> dst with `profile`. Writes '<name>.incomplete.<ext>' first and renames it."""
    if ffprobe is None:
        raise FFmpegError("Encoding with FFmpeg needs ffprobe too (it comes with FFmpeg)")
    dst = long_path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.stem}.incomplete{dst.suffix}")
    tmp.unlink(missing_ok=True)
    info = probe(ffprobe, src)
    length = duration or float((info.get("format") or {}).get("duration") or 0)
    with tempfile.TemporaryDirectory(prefix="discrip-ffmpeg-") as work:
        video = next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"), None)
        hdr10 = (hdr10_metadata(ffprobe, src) if profile.video_codec == "libx265" and not profile.hdr_to_sdr
                 and is_hdr(video) else "")
        cmds = build_commands(ffmpeg, profile, src, tmp, info, audio_langs, sub_langs, audio_tracks,
                              subtitle_tracks, Path(work) / "2pass", grayscale, hdr10)
        state = Progress(length, len(cmds))
        tail: list[str] = []

        def on_line(line: str) -> None:
            if state.feed(line):
                if on_progress:
                    on_progress(state.fraction, state.status, state.eta)
                return
            if "=" not in line:
                tail.append(line.strip())
                del tail[:-8]
                log.debug("FFmpeg: %s", line.rstrip())

        log.info("Encoding %s -> %s with FFmpeg (profile %r)", src.name, dst, profile.name)
        for n, cmd in enumerate(cmds, 1):
            state.pass_no = n
            try:
                rc = proc.stream(cmd, on_line, split_cr=True, check=False, keep_tail=200)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            if rc != 0:
                tmp.unlink(missing_ok=True)
                detail = "\n    ".join(x for x in tail if x)
                raise FFmpegError(f"FFmpeg failed on {src.name} (pass {n}, exit code {rc})"
                                  + (f":\n    {detail}" if detail else ""))
    if not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise FFmpegError(f"FFmpeg wrote nothing for {src.name}")
    tmp.replace(dst)
    log.info("Encoded %s (%.2f GB, was %.2f GB)", dst.name, dst.stat().st_size / 1e9, src.stat().st_size / 1e9)
    return dst
