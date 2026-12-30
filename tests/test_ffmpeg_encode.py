"""Encoding with FFmpeg and a profile from config.toml instead of HandBrake."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from discrip import ffmpeg_encode as fe
from discrip.config import ConfigError, parse_config
from discrip.tools import Tool, Toolset

FF = Tool("ffmpeg", ("ffmpeg",))
INFO = {"format": {"duration": "6.0"}, "streams": [
    {"index": 0, "codec_type": "video", "codec_name": "hevc", "height": 2160, "color_transfer": "smpte2084"},
    {"index": 1, "codec_type": "audio", "codec_name": "truehd", "channels": 8, "tags": {"language": "eng"}},
    {"index": 2, "codec_type": "audio", "codec_name": "ac3", "channels": 6, "tags": {"language": "fre"}},
    {"index": 3, "codec_type": "audio", "codec_name": "ac3", "channels": 2, "tags": {"language": "dan"}},
    {"index": 4, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "eng"}},
    {"index": 5, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "dan"}},
    {"index": 6, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "fre"}},
]}


def args_after(cmd, flag):
    return [cmd[i + 1] for i, a in enumerate(cmd[:-1]) if a == flag]


class CommandTests(unittest.TestCase):
    def test_apple_tv_profile_from_4k_hdr(self):
        [cmd] = fe.build_commands(FF, fe.BUILTIN_PROFILES["apple-tv-h264"], Path("in.mkv"), Path("out.mkv"), INFO,
                                  ["eng", "dan"], ["eng", "dan"])
        self.assertEqual(args_after(cmd, "-map"), ["0:0", "0:1", "0:3", "0:4", "0:5"])     # French left out
        vf = args_after(cmd, "-vf")[0]
        self.assertIn("tonemap=tonemap=hable", vf)
        self.assertIn("scale=-2:1080", vf)
        self.assertEqual(args_after(cmd, "-pix_fmt"), ["yuv420p"])
        self.assertEqual(args_after(cmd, "-c:a:0"), ["eac3"])
        self.assertEqual(args_after(cmd, "-ac:a:0"), ["6"])           # 7.1 -> 5.1
        self.assertEqual(args_after(cmd, "-ac:a:1"), [])               # stereo stays stereo
        self.assertEqual(args_after(cmd, "-c:s:0"), ["copy"])
        self.assertIn("-map_chapters", cmd)

    def test_tracks_picked_for_the_title_win(self):
        [cmd] = fe.build_commands(FF, fe.BUILTIN_PROFILES["apple-tv-h264"], Path("in.mkv"), Path("out.mkv"), INFO,
                                  ["eng"], ["eng"], audio_tracks=[2], subtitle_tracks=[])
        self.assertEqual(args_after(cmd, "-map"), ["0:0", "0:2"])

    def test_mp4_keeps_only_text_subtitles(self):
        [cmd] = fe.build_commands(FF, fe.BUILTIN_PROFILES["apple-tv-h264"], Path("in.mkv"), Path("out.mp4"), INFO,
                                  ["eng"], ["eng", "dan"])
        self.assertEqual(args_after(cmd, "-map"), ["0:0", "0:1", "0:5"])
        self.assertEqual(args_after(cmd, "-c:s:0"), ["mov_text"])

    def test_sdr_source_isnt_tone_mapped_and_small_isnt_scaled(self):
        sdr = {"streams": [{"index": 0, "codec_type": "video", "height": 576, "color_transfer": "bt709"}]}
        [cmd] = fe.build_commands(FF, fe.BUILTIN_PROFILES["apple-tv-h264"], Path("in.mkv"), Path("o.mkv"), sdr, [], [])
        self.assertEqual(args_after(cmd, "-vf"), [])

    def test_two_pass(self):
        x264 = fe.build_commands(FF, fe.BUILTIN_PROFILES["h264-2pass"], Path("in.mkv"), Path("out.mkv"), INFO,
                                 ["eng"], [], passlog=Path("/t/log"))
        self.assertEqual(len(x264), 2)
        self.assertEqual(args_after(x264[0], "-pass"), ["1"])
        self.assertIn("-an", x264[0])
        self.assertEqual(x264[0][-3:-1], ["-f", "null"])
        self.assertEqual(args_after(x264[1], "-pass"), ["2"])
        self.assertEqual(args_after(x264[1], "-b:v"), ["8M"])
        self.assertEqual(x264[1][-1], "out.mkv")
        x265 = fe.build_commands(FF, fe.BUILTIN_PROFILES["x265-2pass"], Path("in.mkv"), Path("out.mkv"), INFO,
                                 ["eng"], [], passlog=Path("/t/log"))
        self.assertEqual(args_after(x265[1], "-x265-params"), [f"pass=2:stats={Path('/t/log')}.log"])

    def test_progress_over_two_passes(self):
        p = fe.Progress(100, 2)
        self.assertTrue(p.feed("out_time_us=50000000"))
        self.assertAlmostEqual(p.fraction, 0.25)
        p.pass_no = 2
        p.feed("out_time_us=100000000")
        p.feed("speed=2.0x")
        self.assertAlmostEqual(p.fraction, 1.0)
        self.assertEqual(p.status, "pass 2/2")


BASE = {"paths": {"rip_dir": "r", "output_dir": "o"}}


class ConfigTests(unittest.TestCase):
    def parse(self, ffmpeg):
        return parse_config({**BASE, "ffmpeg": ffmpeg}, Path(tempfile.gettempdir()))[0]

    def test_ffmpeg_needs_no_handbrake_preset(self):
        cfg = self.parse({"use": True})
        self.assertEqual(cfg.ffmpeg.profile_for("movie").name, "apple-tv-h264")
        with self.assertRaises(ConfigError):
            self.parse({"use": False})                 # HandBrake encodes: its preset is needed

    def test_own_profile_and_series_profile(self):
        cfg = self.parse({"use": True, "profile": "mine", "series_profile": "x265-2pass",
                          "profiles": {"mine": {"video_codec": "libx264", "crf": 18, "video_args": ["-tune", "film"]},
                                       "apple-tv-h264": {"crf": 22}}})
        self.assertEqual(cfg.ffmpeg.profile_for("movie").video_args, ["-tune", "film"])
        self.assertEqual(cfg.ffmpeg.profile_for("episode").name, "x265-2pass")
        tuned = cfg.ffmpeg.profiles["apple-tv-h264"]
        self.assertEqual((tuned.crf, tuned.audio_codec), (22, "eac3"))   # the rest from the built-in one

    def test_mistakes_are_reported(self):
        for bad in ({"use": True, "profile": "nope"},
                    {"use": True, "profiles": {"x": {"crf": "high"}}},
                    {"use": True, "profiles": {"x": {"two_pass": True}}},
                    {"use": True, "profiles": {"x": {"colour": "red"}}}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.parse(bad)

    def test_require_handbrake_means_ffmpeg_when_chosen(self):
        tools = Toolset(None, None, None, Tool("ffprobe", ("ffprobe",)), ffmpeg=FF, encoder="ffmpeg")
        tools.require("handbrake")                     # no error: FFmpeg and ffprobe are there
        tools.ffprobe = None
        with self.assertRaises(Exception):
            tools.require("handbrake")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg isn't installed")
class RealEncodeTests(unittest.TestCase):
    def test_a_small_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        src = tmp / "in.mkv"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
                        "-f", "lavfi", "-i", "sine=duration=2", "-map", "0", "-map", "1", "-c:v", "mpeg4",
                        "-c:a", "pcm_s16le", "-metadata:s:a:0", "language=eng", str(src)], check=True)
        prof = fe.FFmpegProfile("t", video_codec="mpeg4", audio_codec="aac", audio_bitrate="96k")
        seen = []
        out = fe.encode(FF, Tool("ffprobe", ("ffprobe",)), prof, src, tmp / "out.mkv", ["eng"], [], duration=2,
                        on_progress=lambda f, s, e: seen.append(f))
        self.assertTrue(out.is_file())
        self.assertFalse((tmp / "out.incomplete.mkv").exists())
        self.assertEqual(seen[-1], 1.0)
        with self.assertRaises(fe.FFmpegError):
            fe.encode(FF, Tool("ffprobe", ("ffprobe",)), fe.FFmpegProfile("bad", video_codec="no-such-codec"),
                      src, tmp / "bad.mkv", ["eng"], [], duration=2)


if __name__ == "__main__":
    unittest.main()
