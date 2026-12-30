"""What still has to be set up before ripping works (shown by the GUI, and by `discrip check`)."""

from __future__ import annotations

import platform
import re
from dataclasses import dataclass

from discrip.config import Config
from discrip.handbrake import HandBrakeError, load_preset
from discrip.tools import Toolset

IS_WINDOWS = platform.system() == "Windows"


@dataclass
class SetupItem:
    name: str
    ok: bool
    required: bool
    hint: str        # what to do when not ok


def _windows_path(p) -> bool:
    return not IS_WINDOWS and bool(re.search(r"(^|/)[A-Za-z]:(/|$)", str(p).replace("\\", "/")))


def setup_items(cfg: Config, tools: Toolset) -> list[SetupItem]:
    if cfg.ffmpeg.use:
        return _ffmpeg_items(cfg, tools)
    items = [
        SetupItem("MakeMKV", tools.makemkvcon is not None, True,
                  "Install MakeMKV (makemkv.com; on Linux the makemkv-bin + makemkv-oss packages)."),
        SetupItem("HandBrakeCLI", tools.handbrake is not None, True,
                  "Install HandBrakeCLI: Windows — the separate 'Command Line Version' from handbrake.fr; "
                  "Linux — the handbrake-cli package or the HandBrake Flatpak."),
    ]
    preset_ok, hint = False, ""
    if cfg.handbrake.preset_file is None or not cfg.handbrake.preset_file.is_file():
        hint = ("Make a preset in the HandBrake window (DiscRip finds those by itself) or export one "
                "(Presets → Export), then choose it in Settings → HandBrake.")
    else:
        try:
            load_preset(cfg.handbrake.preset_file, cfg.handbrake.preset_name)
            if cfg.handbrake.dvd_preset_file:
                load_preset(cfg.handbrake.dvd_preset_file, cfg.handbrake.dvd_preset_name)
            preset_ok = True
        except HandBrakeError as exc:
            hint = f"{exc} — choose the preset in Settings → HandBrake."
    items.append(SetupItem("Your HandBrake preset", preset_ok, True, hint))
    bad = [p for p in (cfg.paths.rip_dir, cfg.paths.output_dir, cfg.paths.series_dir) if _windows_path(p)]
    items.append(SetupItem("Folders for rips, movies and series", not bad, True,
                           "Choose the folders in Settings → Folders (they still point at Windows drives)."))
    items.append(SetupItem("mkvmerge or ffprobe (optional)", bool(tools.mkvmerge or tools.ffprobe), False,
                           "Optional: install MKVToolNix or FFmpeg so every rip and encode is checked."))
    return items


def _ffmpeg_items(cfg: Config, tools: Toolset) -> list[SetupItem]:
    """[ffmpeg] use = true: FFmpeg and ffprobe encode; no HandBrake or HandBrake preset is needed."""
    bad = [p for p in (cfg.paths.rip_dir, cfg.paths.output_dir, cfg.paths.series_dir) if _windows_path(p)]
    return [
        SetupItem("MakeMKV", tools.makemkvcon is not None, True,
                  "Install MakeMKV (makemkv.com; on Linux the makemkv-bin + makemkv-oss packages)."),
        SetupItem("FFmpeg and ffprobe", tools.ffmpeg is not None and tools.ffprobe is not None, True,
                  "Install FFmpeg (Windows: a build from ffmpeg.org's download page; Linux: the ffmpeg package), "
                  "or set [ffmpeg] use = false to encode with HandBrake."),
        SetupItem("Folders for rips, movies and series", not bad, True,
                  "Choose the folders in Settings → Folders (they still point at Windows drives)."),
        SetupItem("mkvmerge (optional)", bool(tools.mkvmerge), False,
                  "Optional: install MKVToolNix so tracks and chapters are named after each encode."),
    ]


def missing_required(items: list[SetupItem]) -> list[SetupItem]:
    return [i for i in items if i.required and not i.ok]
