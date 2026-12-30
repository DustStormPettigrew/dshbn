"""Which devices you watch on, and the FFmpeg profiles that let each play its files as they are.

Plex plays a file "directly" when the device can decode its video, audio and subtitles itself;
anything else makes the Plex server convert it while you watch (transcoding). `discrip devices`
asks which devices you use and which sources (DVD, HD Blu-ray, UHD Blu-ray) each should play, then
works out one profile per source type that every one of those devices plays directly, and writes it
to config.toml ([ffmpeg] dvd_profile / hd_profile / uhd_profile, and the profiles themselves).

What each device plays comes from the maker's specifications and Plex's own notes (see `source`);
where they disagree, or Plex users report trouble, the safer choice is taken and `note` says why.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from discrip.ffmpeg_encode import TIERS, FFmpegProfile

TIER_NAMES = {"dvd": "DVD", "hd": "HD Blu-ray", "uhd": "UHD Blu-ray"}
TIER_HEIGHT = {"dvd": 576, "hd": 1080, "uhd": 2160}


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    max_height: int                        # the largest picture it shows (1080 or 2160)
    hevc: bool                             # plays H.265/HEVC in Plex without it being converted
    ten_bit: bool                          # 10-bit HEVC
    hdr10: bool                            # HDR10 kept (not tone-mapped to SDR)
    audio: tuple[str, ...]                 # surround formats it plays ("ac3", "eac3", "dts")
    source: str = ""
    note: str = ""
    subtitles_block_uhd: bool = False      # Plex plays its UHD files directly only with subtitles off
    aac_surround: bool = True              # AAC with more than two channels plays (stereo AAC plays everywhere)


DEVICES: dict[str, Device] = {d.key: d for d in (
    Device("apple-tv-hd", "Apple TV HD (4th generation, 2015)", 1080, hevc=False, ten_bit=False, hdr10=False,
           audio=("eac3", "ac3", "dts"),
           source="Apple TV HD technical specifications; Plex forum: Apple TV HD can't play HEVC",
           note="Apple lists HEVC SDR up to 1080p 30 fps, but in Plex it shows a black screen, so H.264 is used. "
                "Tested in Plex: a 4K HEVC Main 10 HDR file didn't play; DTS 5.1 and AAC 7.1 played; H.264 HDR10 "
                "not tested yet. AAC 5.1 plays "
                "in the standard layout but not with a custom channel map (FFmpeg's AAC from a 5.1(side) source)."),
    Device("apple-tv-4k", "Apple TV 4K", 2160, hevc=True, ten_bit=True, hdr10=True, audio=("eac3", "ac3"),
           source="Apple TV 4K technical specifications (HDR10, HDR10+, Dolby Vision, HLG; E-AC-3, AC-3)"),
    Device("xbox-one", "Xbox One (original)", 1080, hevc=True, ten_bit=False, hdr10=False, audio=("eac3", "ac3"),
           source="Plex media support for the Xbox app (MKV: H.264, HEVC; AAC, AC-3, E-AC-3)",
           note="Plex says the original Xbox One shows 4K files at 1080p."),
    Device("xbox-one-s", "Xbox One S", 2160, hevc=True, ten_bit=False, hdr10=False, audio=("eac3", "ac3", "dts"),
           source="Plex media support for the Xbox app (MKV: H.264, HEVC; 4K for One S and One X)",
           note="Plex says the One S can show 4K, but its notes don't cover HDR or 10-bit, so 8-bit SDR is used. "
                "Tested in Plex: 4K HEVC Main 10 HDR didn't play; AC-3 5.1, DTS 5.1, stereo AAC and AAC 7.1 "
                "played. AAC 5.1 plays in the standard layout, but not with a custom channel map (FFmpeg's AAC "
                "from a 5.1(side) source, as HandBrake and Shutter Encoder make it).",
           subtitles_block_uhd=True),
    Device("xbox-one-x", "Xbox One X", 2160, hevc=True, ten_bit=False, hdr10=False, audio=("eac3", "ac3"),
           source="Plex media support for the Xbox app (MKV: H.264, HEVC; 4K for One S and One X)",
           note="Plex's notes don't cover HDR or 10-bit on Xbox One, so 8-bit SDR is used.",
           subtitles_block_uhd=True),
    Device("xbox-series", "Xbox Series X or S", 2160, hevc=True, ten_bit=True, hdr10=True,
           audio=("ac3", "eac3"),
           source="Plex media support for the Xbox app; Xbox Series X|S show 4K HDR10",
           note="Plex users report HEVC files that sometimes don't play directly on Series X; test a file first.",
           subtitles_block_uhd=True),
    Device("pc-plex-htpc", "PC with Plex HTPC or Plex for Windows", 2160, hevc=True, ten_bit=True, hdr10=True,
           audio=("eac3", "ac3"),
           source="Plex forum: Plex HTPC plays nearly every format, HDR10 yes, Dolby Vision and AV1 no"),
    # Not tested on real devices yet: from the makers' specifications, Plex's pages and Plex forum reports.
    Device("roku-hd", "Roku (HD models)", 1080, hevc=False, ten_bit=False, hdr10=False, audio=("ac3", "eac3"),
           source="Roku developer streaming specifications (HEVC only on 4K models; multichannel AAC not on all)",
           note="UNTESTED. AC-3 and E-AC-3 pass through to a receiver or soundbar; on TV speakers Plex may convert "
                "them. Roku downmixes or skips AAC 5.1, so surround AAC is avoided.",
           aac_surround=False),
    Device("roku-4k", "Roku 4K (Ultra, Express 4K, Streaming Stick 4K, Roku TV 4K)", 2160, hevc=True,
           ten_bit=True, hdr10=True, audio=("ac3", "eac3", "dts"),
           source="Roku developer streaming specifications (4K HEVC up to level 5.1 and 25 Mbit/s, HDR10, "
                  "Dolby Vision; DTS pass-through only)",
           note="UNTESTED. HDR10 needs an HDR TV on HDMI 2.0a with HDCP 2.2. DTS only passes through to a "
                "receiver. Roku downmixes or skips AAC 5.1, so surround AAC is avoided.",
           aac_surround=False),
    Device("fire-tv-hd", "Fire TV Stick (1080p: 3rd gen, Lite, HD)", 1080, hevc=True, ten_bit=True, hdr10=True,
           audio=("ac3", "eac3"),
           source="Amazon Fire TV developer specifications (H.265, HDR10, HLG; Dolby Digital and Digital+; "
                  "AAC up to 6 channels)",
           note="UNTESTED. Fire TV Sticks from before 2020 have no HDR and only 8-bit HEVC: pick Roku (HD models) "
                "for those, which gives H.264 SDR."),
    Device("fire-tv-4k", "Fire TV Stick 4K, 4K Max or Cube", 2160, hevc=True, ten_bit=True, hdr10=True,
           audio=("ac3", "eac3"),
           source="Amazon Fire TV developer specifications (4K60, HEVC, HDR10, HDR10+, Dolby Vision; Dolby "
                  "Digital, Digital+, Atmos; DTS pass-through only on the 2023 models)",
           note="UNTESTED. DTS passes through only on the 2023 Stick 4K and 4K Max."),
    Device("google-tv-hd", "Chromecast with Google TV (HD)", 1080, hevc=True, ten_bit=True, hdr10=True,
           audio=("ac3", "eac3"),
           source="Google Chromecast specifications (1080p60; HDR10, HDR10+, HLG; Dolby Digital and Digital+ "
                  "pass-through)",
           note="UNTESTED. Google doesn't list its video codecs; HDR10 at 1080p means 10-bit HEVC or VP9."),
    Device("google-tv-4k", "Chromecast with Google TV (4K) or Google TV Streamer", 2160, hevc=True, ten_bit=True,
           hdr10=True, audio=("ac3", "eac3"),
           source="Google Chromecast specifications (4K60; HDR10, HDR10+, Dolby Vision, HLG; Dolby Digital, "
                  "Digital+, Atmos)",
           note="UNTESTED. Some Plex users report 4K HEVC files that don't play directly on the Chromecast "
                "with Google TV; test a file first."),
    Device("playstation-4", "PlayStation 4 or 4 Pro", 1080, hevc=False, ten_bit=False, hdr10=False,
           audio=("ac3",),
           source="PlayStation media player support (MKV and MP4: H.264 with AAC); Plex forum",
           note="UNTESTED. Kept to 1080p H.264 SDR, which the PlayStation media formats list."),
    Device("playstation-5", "PlayStation 5", 2160, hevc=True, ten_bit=True, hdr10=True, audio=("ac3", "eac3"),
           source="Plex forum reports: 4K HDR HEVC plays on PS5 with subtitles off; Sony lists only H.264 and VP9",
           note="UNTESTED. Plex users report HEVC files that skip or won't play directly on PS5, worst with "
                "subtitles on; test a file first.",
           subtitles_block_uhd=True),
    Device("nvidia-shield", "Nvidia Shield TV or Shield TV Pro", 2160, hevc=True, ten_bit=True, hdr10=True,
           audio=("ac3", "eac3", "dts"),
           source="NVIDIA Shield product pages (4K HDR, Dolby Atmos); Plex forum: passes TrueHD and DTS-HD "
                  "through to a receiver",
           note="UNTESTED. Plays nearly every format; TrueHD and DTS-HD pass through only to a receiver."),
    Device("lg-webos", "LG TV (webOS, 4K models)", 2160, hevc=True, ten_bit=False, hdr10=False,
           audio=("ac3", "dts"),
           source="Plex media support for Smart TVs: LG (MKV and MP4: H.264, HEVC on 4K sets; AAC, AC-3, DTS; "
                  "no E-AC-3 or TrueHD)",
           note="UNTESTED. Plex's Smart TV notes don't cover HDR or 10-bit, so 8-bit SDR is used."),
    Device("samsung-tizen", "Samsung TV (Tizen, 2016 or newer, 4K models)", 2160, hevc=True, ten_bit=False,
           hdr10=False, audio=("ac3", "eac3", "dts"),
           source="Plex media support for Smart TVs: Samsung 2016+ (MKV and MP4: H.264, HEVC; AAC, AC-3, "
                  "E-AC-3, DTS; no TrueHD)",
           note="UNTESTED. Plex's Smart TV notes don't cover HDR or 10-bit, so 8-bit SDR is used. Only the "
                "default audio track plays directly, files may have at most 30 tracks, and 4K may be converted "
                "to 1080p."),
)}


@dataclass
class Choice:
    """The devices that should play one source type directly, and the profile that does it."""
    tier: str
    devices: list[Device] = field(default_factory=list)
    profile: FFmpegProfile | None = None
    notes: list[str] = field(default_factory=list)


def profile_for(tier: str, devices: list[Device]) -> tuple[FFmpegProfile, list[str]]:
    """The profile every device in `devices` plays directly for a `tier` source, and notes on what
    was given up for the weakest of them."""
    notes: list[str] = []
    if not devices:
        raise ValueError("no devices for this source type")
    height = min([TIER_HEIGHT[tier], *(d.max_height for d in devices)])
    hevc = tier == "uhd" and height > 1080 and all(d.hevc for d in devices)
    keep_hdr = hevc and all(d.hdr10 and d.ten_bit for d in devices)
    # AC-3 first: at 5.1 and 640 kbit/s it sounds the same as E-AC-3, and it plays on every device here
    common = [c for c in ("ac3", "eac3") if all(c in d.audio for d in devices)]
    audio = common[0] if common else "aac"
    aac_channels = 6 if all(d.aac_surround for d in devices) else 2
    name = f"device-{tier}"
    if tier == "uhd" and height <= 1080:
        weakest = ", ".join(d.name for d in devices if d.max_height <= 1080)
        notes.append(f"UHD comes out 1080p H.264, because {weakest} shows at most 1080p. A 1080p copy beside a "
                     f"4K file (uhd_copy_profile) keeps 4K for the others.")
    if hevc:
        prof = FFmpegProfile(name, video_codec="libx265", crf=20, preset="slow",
                             pixel_format="yuv420p10le" if keep_hdr or all(d.ten_bit for d in devices) else "yuv420p",
                             max_height=height, hdr_to_sdr=not keep_hdr,
                             video_args=["-x265-params", "hdr10=1:hdr10-opt=1:repeat-headers=1"] if keep_hdr else [],
                             audio_codec=audio, audio_bitrate="640k" if audio != "aac" else "192k",
                             audio_channels=6 if audio != "aac" else aac_channels, stereo_copy=False,
                             surround_pair=audio == "ac3")
        if not keep_hdr:
            no_hdr = ", ".join(d.name for d in devices if not (d.hdr10 and d.ten_bit))
            notes.append(f"HDR is turned into SDR for {no_hdr}.")
    else:
        prof = FFmpegProfile(name, video_codec="libx264", crf={"dvd": 18, "hd": 20, "uhd": 20}[tier],
                             preset="slow", pixel_format="yuv420p", max_height=height if tier != "dvd" else 0,
                             hdr_to_sdr=True, video_args=["-profile:v", "high", "-level:v", "4.1"],
                             audio_codec=audio, audio_bitrate="640k" if audio != "aac" else "192k",
                             audio_channels=6 if audio != "aac" else aac_channels, stereo_copy=False,
                             surround_pair=audio == "ac3")
    if audio == "aac" and aac_channels == 2:
        notes.append("No surround format plays on every device: audio is stereo AAC.")
    if tier == "uhd" and any(d.subtitles_block_uhd for d in devices):
        names = ", ".join(d.name for d in devices if d.subtitles_block_uhd)
        notes.append(f"Plex plays 4K files directly on {names} only with subtitles switched off.")
    return prof, notes


def plan(use: dict[str, list[str]]) -> list[Choice]:
    """use: device key -> the source types it should play. One Choice per source type anyone plays."""
    out = []
    for t in TIERS:
        devs = [DEVICES[k] for k, tiers in use.items() if t in tiers]
        if not devs:
            continue
        prof, notes = profile_for(t, devs)
        out.append(Choice(t, devs, prof, notes))
    return out


def uhd_copy_wanted(use: dict[str, list[str]]) -> bool:
    """Some devices play HD but not UHD while others play UHD: a 1080p copy of UHD films lets the
    first ones play those films too."""
    return any("uhd" in t for t in use.values()) and any("hd" in t and "uhd" not in t for t in use.values())


def copy_profile(use: dict[str, list[str]]) -> FFmpegProfile:
    """The 1080p copy of a UHD film: made for the devices that play HD but not UHD."""
    hd_only = [DEVICES[k] for k, t in use.items() if "hd" in t and "uhd" not in t]
    prof, _ = profile_for("hd", hd_only)
    prof.name = "device-uhd-copy"
    prof.max_height = 1080
    prof.hdr_to_sdr = True
    return prof


def config_changes(choices: list[Choice], copy: FFmpegProfile | None) -> dict[str, dict]:
    """The config.toml changes (tomledit.update_toml) for this plan: [ffmpeg] and each profile's table."""
    ff: dict = {"use": True, "dvd_profile": "", "hd_profile": "", "uhd_profile": "",
                "uhd_copy_profile": copy.name if copy else ""}
    changes: dict[str, dict] = {"ffmpeg": ff}
    profiles = [c.profile for c in choices if c.profile] + ([copy] if copy else [])
    for c in choices:
        ff[f"{c.tier}_profile"] = c.profile.name
    if choices:
        ff["profile"] = next((c.profile.name for c in choices if c.tier == "hd"), choices[0].profile.name)
    for p in profiles:
        table = {}
        for key, value in vars(p).items():
            if key == "name" or value in (None, "", []):
                continue
            table[key] = value
        changes[f"ffmpeg.profiles.{p.name}"] = table
    return changes


def describe(prof: FFmpegProfile) -> str:
    """'H.265 10-bit HDR kept, up to 2160p; AC-3 5.1 + AAC 5.1 ...' for showing a plan."""
    codec = {"libx264": "H.264", "libx265": "H.265"}.get(prof.video_codec, prof.video_codec)
    bits = "10-bit" if "10" in (prof.pixel_format or "") else "8-bit"
    hdr = "SDR" if prof.hdr_to_sdr else "HDR kept"
    size = f"up to {prof.max_height}p" if prof.max_height else "its own size"
    audio = {"eac3": "E-AC-3", "ac3": "AC-3", "aac": "AAC"}.get(prof.audio_codec, prof.audio_codec)
    ch = {6: "5.1", 2: "stereo"}.get(prof.audio_channels, "")
    if prof.surround_pair:
        second = {"dts": "DTS", "aac": "AAC"}.get(prof.pair_codec, prof.pair_codec)
        return f"{codec} {bits} {hdr}, {size}; AC-3 5.1 + {second} 5.1 (stereo AAC from a stereo disc)"
    return f"{codec} {bits} {hdr}, {size}; {audio} {ch}".strip() + (" + stereo AAC" if prof.stereo_copy else "")


def parse_use(items: list[str]) -> dict[str, list[str]]:
    """['apple-tv-hd=dvd,hd', 'xbox-series=dvd,hd,uhd'] -> {key: [tiers]}. Raises ValueError."""
    out: dict[str, list[str]] = {}
    for item in items:
        key, _, tiers = item.partition("=")
        key = key.strip()
        if key not in DEVICES:
            raise ValueError(f"unknown device {key!r}; known: {', '.join(DEVICES)}")
        picked = [t.strip().lower() for t in (tiers or "dvd,hd,uhd").split(",") if t.strip()]
        bad = [t for t in picked if t not in TIERS]
        if bad:
            raise ValueError(f"{key}: {', '.join(bad)} isn't a source type (dvd, hd, uhd)")
        if "uhd" in picked and DEVICES[key].max_height < 2160:
            raise ValueError(f"{DEVICES[key].name} shows at most {DEVICES[key].max_height}p: leave uhd out for it")
        out[key] = picked
    return out
