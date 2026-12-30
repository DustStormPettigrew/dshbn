"""`discrip devices`: profiles every picked device plays directly, per source type, and the 1080p UHD copy."""

import argparse
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from discrip import devices, ffmpeg_encode as fe, jobqueue
from discrip.config import parse_config
from discrip.jobqueue import Job
from discrip.tools import Tool
from tests.helpers import make_config

DUST = {"apple-tv-hd": ["dvd", "hd"], "xbox-one-s": ["dvd", "hd"],
        "xbox-series": ["dvd", "hd", "uhd"], "pc-plex-htpc": ["dvd", "hd", "uhd"]}


class PlanTests(unittest.TestCase):
    def test_apple_tv_hd_keeps_dvd_and_hd_on_h264(self):
        by = {c.tier: c for c in devices.plan(DUST)}
        self.assertEqual(set(by), {"dvd", "hd", "uhd"})
        for t in ("dvd", "hd"):
            p = by[t].profile
            self.assertEqual((p.video_codec, p.pixel_format, p.hdr_to_sdr), ("libx264", "yuv420p", True))
            self.assertEqual((p.audio_codec, p.surround_pair, p.stereo_copy), ("ac3", True, False))
        self.assertEqual(by["hd"].profile.max_height, 1080)
        self.assertEqual(by["dvd"].profile.max_height, 0)             # a DVD stays its own size

    def test_uhd_for_4k_hdr_devices_keeps_hdr(self):
        uhd = {c.tier: c for c in devices.plan(DUST)}["uhd"]
        self.assertEqual([d.key for d in uhd.devices], ["xbox-series", "pc-plex-htpc"])
        p = uhd.profile
        self.assertEqual((p.video_codec, p.pixel_format, p.hdr_to_sdr, p.max_height),
                         ("libx265", "yuv420p10le", False, 2160))
        self.assertTrue(any("subtitles switched off" in n for n in uhd.notes))

    def test_a_device_without_hdr_makes_uhd_sdr(self):
        p, notes = devices.profile_for("uhd", [devices.DEVICES["xbox-series"], devices.DEVICES["xbox-one-x"]])
        self.assertEqual((p.video_codec, p.hdr_to_sdr), ("libx265", True))
        self.assertTrue(any("SDR" in n for n in notes))

    def test_uhd_on_a_1080p_device_comes_out_1080p(self):
        p, notes = devices.profile_for("uhd", [devices.DEVICES["apple-tv-hd"], devices.DEVICES["pc-plex-htpc"]])
        self.assertEqual((p.video_codec, p.max_height), ("libx264", 1080))
        self.assertTrue(any("uhd_copy_profile" in n for n in notes))

    def test_copy_is_wanted_when_some_devices_stop_at_hd(self):
        self.assertTrue(devices.uhd_copy_wanted(DUST))
        self.assertFalse(devices.uhd_copy_wanted({"xbox-series": ["hd", "uhd"]}))
        self.assertFalse(devices.uhd_copy_wanted({"apple-tv-hd": ["dvd", "hd"]}))
        copy = devices.copy_profile(DUST)
        self.assertEqual((copy.name, copy.video_codec, copy.max_height), ("device-uhd-copy", "libx264", 1080))

    def test_surround_aac_only_where_it_plays(self):
        apple = devices.Device("a", "A", 1080, False, False, False, audio=())
        xbox = devices.Device("x", "X", 1080, True, False, False, audio=(), aac_surround=False)
        self.assertEqual(devices.profile_for("hd", [apple])[0].audio_channels, 6)        # AAC 5.1
        p, notes = devices.profile_for("hd", [apple, xbox])
        self.assertEqual((p.audio_codec, p.audio_channels), ("aac", 2))
        self.assertTrue(any("stereo AAC" in n for n in notes))

    def test_parse_use(self):
        self.assertEqual(devices.parse_use(["apple-tv-hd=dvd,hd", "xbox-series"]),
                         {"apple-tv-hd": ["dvd", "hd"], "xbox-series": ["dvd", "hd", "uhd"]})
        for bad in (["toaster=hd"], ["apple-tv-hd=uhd"], ["xbox-series=bluray"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                devices.parse_use(bad)

    def test_written_config_reads_back(self):
        from discrip import tomledit
        choices = devices.plan(DUST)
        text = tomledit.update_toml('[paths]\nrip_dir = "r"\noutput_dir = "o"\n',
                                    devices.config_changes(choices, devices.copy_profile(DUST)))
        cfg, _ = parse_config(tomllib.loads(text), Path(tempfile.gettempdir()))
        ff = cfg.ffmpeg
        self.assertTrue(ff.use)
        self.assertEqual(ff.profile_for("movie", "dvd").name, "device-dvd")
        self.assertEqual(ff.profile_for("movie", "uhd").video_codec, "libx265")
        self.assertEqual(ff.profile_for("episode", "hd").name, "device-hd")
        self.assertEqual(ff.profile_for("movie", None).name, "device-hd")
        self.assertEqual(ff.uhd_copy_profile, "device-uhd-copy")


class WizardTests(unittest.TestCase):
    def test_questions_and_write(self):
        from discrip import cli
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = make_config(tmp)
        cfg.source = tmp / "config.toml"
        cfg.source.write_text('[paths]\nrip_dir = "r"   # mine\noutput_dir = "o"\n', encoding="utf-8")
        answers = iter(["1,4,99", "1, 4, 6, 7",                       # a number that isn't listed, asked again
                        "dh", "dhx", "dh", "dhu", "dhu", "y"])         # one wrong answer, asked again
        with mock.patch("builtins.input", lambda prompt="": next(answers)), mock.patch("builtins.print"):
            rc = cli.cmd_devices(cfg, argparse.Namespace(list=False, use=[], uhd_copy=None, write=False))
        self.assertEqual(rc, 0)
        text = cfg.source.read_text(encoding="utf-8")
        self.assertIn("# mine", text)                                    # the user's comments stay
        self.assertIn('uhd_copy_profile = "device-uhd-copy"', text)
        self.assertIn("[ffmpeg.profiles.device-uhd]", text)


class NewDeviceTests(unittest.TestCase):
    def test_every_device_is_sound(self):
        for d in devices.DEVICES.values():
            self.assertIn(d.max_height, (1080, 2160), d.key)
            self.assertIn("ac3", d.audio, d.key)                           # every profile here makes AC-3 5.1
            self.assertTrue(d.source, d.key)
            self.assertFalse(d.hdr10 and not d.ten_bit, d.key)

    def test_roku_and_shared_plans(self):
        plan = devices.plan(devices.parse_use(["roku-hd=dvd,hd", "fire-tv-4k=dvd,hd,uhd", "lg-webos=hd,uhd"]))
        hd = next(c for c in plan if c.tier == "hd")
        self.assertEqual((hd.profile.video_codec, hd.profile.audio_codec, hd.profile.surround_pair),
                         ("libx264", "ac3", True))
        uhd = next(c for c in plan if c.tier == "uhd")
        self.assertEqual(uhd.profile.video_codec, "libx265")
        self.assertTrue(uhd.profile.hdr_to_sdr)                            # the LG TV gets SDR
        with self.assertRaises(ValueError):
            devices.parse_use(["playstation-4=uhd"])                       # 1080p only


class ProfileChoiceTests(unittest.TestCase):
    def test_source_type_from_the_picture(self):
        self.assertEqual([fe.tier(h) for h in (480, 576, 720, 1080, 1088, 2160, 0)],
                         ["dvd", "dvd", "hd", "hd", "hd", "uhd", "hd"])

    def _audio_cmd(self, streams, pair_codec="aac"):
        info = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264", "height": 1080}, *streams]}
        prof = fe.FFmpegProfile("t", audio_codec="ac3", audio_bitrate="640k", audio_channels=6, surround_pair=True,
                                pair_codec=pair_codec)
        tool = Tool("ffmpeg", ("ffmpeg",))
        return fe.build_commands(tool, prof, Path("in.mkv"), Path("out.mkv"), info, ["eng"], ["eng"])[-1]

    def test_surround_pair_from_one_track(self):
        cmd = " ".join(self._audio_cmd([{"index": 1, "codec_type": "audio", "codec_name": "dts", "channels": 6,
                                         "tags": {"language": "eng"}}]))
        self.assertIn("-map 0:1 -map 0:1", cmd)
        self.assertIn("-c:a:0 ac3 -b:a:0 640k -ac:a:0 6", cmd)
        self.assertIn("-c:a:1 aac -b:a:1 768k -filter:a:1 aformat=channel_layouts=5.1", cmd)
        self.assertIn("-disposition:a:0 default", cmd)
        self.assertNotIn("-c:a:2", cmd)

    def test_surround_pair_keeps_the_discs_ac3_and_uses_the_lossless_track(self):
        cmd = " ".join(self._audio_cmd([
            {"index": 1, "codec_type": "audio", "codec_name": "truehd", "channels": 8, "tags": {"language": "eng"}},
            {"index": 2, "codec_type": "audio", "codec_name": "ac3", "channels": 6, "tags": {"language": "eng"}},
            {"index": 3, "codec_type": "audio", "codec_name": "ac3", "channels": 2, "tags": {"language": "eng",
                                                                                          "title": "Commentary"}}]))
        self.assertIn("-map 0:2 -map 0:1 -map 0:3", cmd)              # AC-3 kept, AAC from TrueHD, commentary
        self.assertIn("-c:a:0 copy", cmd)
        self.assertIn("-c:a:1 aac -b:a:1 768k -filter:a:1 aformat=channel_layouts=5.1", cmd)
        self.assertIn("-c:a:2 ac3", cmd)

    def test_aac_51_has_the_standard_layout(self):
        """A 5.1(side) source must not come out as AAC with a custom channel map (Plex apps fail on it)."""
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("needs ffmpeg")
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp, "s.mkv"), Path(tmp, "d.mkv")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:d=1",
                            "-f", "lavfi", "-i", "sine=d=1", "-filter_complex",
                            "[1]asplit=6[a][b][c][d][e][f];[a][b][c][d][e][f]join=inputs=6:channel_layout=5.1(side)[o]",
                            "-map", "0:v", "-map", "[o]", "-c:v", "libx264", "-c:a", "flac",
                            "-metadata:s:a:0", "language=eng", str(src)], check=True)
            info = fe.probe(Tool("ffprobe", ("ffprobe",)), src)
            for pair_codec, second in (("aac", "aac,5.1"), ("dts", "dts,5.1(side)")):
                prof = fe.FFmpegProfile("t", preset="ultrafast", audio_codec="ac3", audio_bitrate="640k",
                                        audio_channels=6, surround_pair=True, pair_codec=pair_codec)
                [cmd] = fe.build_commands(Tool("ffmpeg", ("ffmpeg",)), prof, src, dst, info, ["eng"], [])
                subprocess.run([c for c in cmd if c not in ("-progress", "pipe:1")], check=True,
                               capture_output=True)
                out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                      "stream=codec_name,channel_layout", "-of", "csv=p=0", str(dst)],
                                     capture_output=True, text=True, check=True).stdout.split()
                self.assertEqual(out, ["ac3,5.1(side)", second])

    def test_fix_aac_layout(self):
        """HandBrake-style AAC 5.1 (custom channel map) is rewritten in the standard layout; the rest is copied."""
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("needs ffmpeg")
        ffmpeg, ffprobe = Tool("ffmpeg", ("ffmpeg",)), Tool("ffprobe", ("ffprobe",))
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp, "hb.mkv")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:d=1",
                            "-f", "lavfi", "-i", "sine=d=1", "-filter_complex",
                            "[1]asplit=8[a][b][c][d][e][f][g][h];[a][b][c][d][e][f]join=inputs=6:"
                            "channel_layout=5.1(side)[s];[g][h]join=inputs=2:channel_layout=stereo[t]",
                            "-map", "0:v", "-map", "[t]", "-map", "[s]", "-c:v", "libx264", "-c:a", "aac", str(f)],
                           check=True)
            self.assertEqual(fe.bad_aac_tracks(fe.probe(ffprobe, f)), [1])
            self.assertEqual(fe.fix_aac_layout(ffmpeg, ffprobe, f), 1)
            info = fe.probe(ffprobe, f)
            self.assertEqual(fe.bad_aac_tracks(info), [])
            self.assertEqual([(s["codec_type"], s.get("channel_layout")) for s in info["streams"]],
                             [("video", None), ("audio", "stereo"), ("audio", "5.1")])
            self.assertEqual(fe.fix_aac_layout(ffmpeg, ffprobe, f), 0)                # nothing left to fix
            with self.assertLogs("discrip", "WARNING"):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(f), "-map", "0", "-c", "copy", "-c:a:1", "aac",
                                "-filter:a:1", "aformat=channel_layouts=5.1(side)", str(Path(tmp, "b.mkv"))], check=True)
                jobqueue._fix_handbrake_aac(Path(tmp, "b.mkv"), mock.Mock(ffmpeg=None, ffprobe=ffprobe))

    def test_surround_pair_dts_hd_ma(self):
        info = {"streams": [{"index": 1, "codec_type": "audio", "codec_name": "dts", "profile": "DTS-HD MA",
                             "channels": 6, "tags": {"language": "eng"}},
                            {"index": 2, "codec_type": "audio", "codec_name": "ac3", "channels": 6,
                             "tags": {"language": "eng"}}]}
        plan = fe.main_audio_plan(info, info["streams"], "aac")
        self.assertEqual([(s["index"], how) for s, how in plan], [(2, "ac3-copy"), (1, "aac")])
        plan = fe.main_audio_plan(info, info["streams"], "dts")
        self.assertEqual([(s["index"], how) for s, how in plan], [(2, "ac3-copy"), (1, "dts-copy")])

    def test_surround_pair_dts(self):
        truehd = [{"index": 1, "codec_type": "audio", "codec_name": "truehd", "channels": 8,
                   "tags": {"language": "eng"}}]
        cmd = " ".join(self._audio_cmd(truehd, "dts"))
        self.assertIn("-c:a:0 ac3 -b:a:0 640k -ac:a:0 6", cmd)
        self.assertIn("-c:a:1 dca -strict:a:1 -2 -b:a:1 1509k -filter:a:1 aformat=channel_layouts=5.1(side)", cmd)
        dts_ma = [{"index": 1, "codec_type": "audio", "codec_name": "dts", "profile": "DTS-HD MA", "channels": 6,
                   "tags": {"language": "eng"}}]
        cmd = " ".join(self._audio_cmd(dts_ma, "dts"))
        self.assertIn("-c:a:1 copy -bsf:a:1 dca_core", cmd)

    def test_surround_pair_stereo_disc(self):
        cmd = " ".join(self._audio_cmd([{"index": 1, "codec_type": "audio", "codec_name": "ac3", "channels": 2,
                                         "tags": {"language": "eng"}}]))
        self.assertIn("-c:a:0 aac -b:a:0 192k -ac:a:0 2", cmd)
        self.assertNotIn("-c:a:1", cmd)

    def test_stereo_copy_track(self):
        info = {"streams": [{"index": 0, "codec_type": "video", "height": 1080},
                            {"index": 1, "codec_type": "audio", "channels": 6, "tags": {"language": "eng"}}]}
        prof = fe.FFmpegProfile("t", audio_codec="eac3", audio_bitrate="640k", audio_channels=6, stereo_copy=True)
        [cmd] = fe.build_commands(Tool("ffmpeg", ("ffmpeg",)), prof, Path("i.mkv"), Path("o.mkv"), info, ["eng"], [])
        maps = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"]
        self.assertEqual(maps, ["0:0", "0:1", "0:1"])
        self.assertIn("-c:a:1", cmd)
        self.assertEqual(cmd[cmd.index("-ac:a:1") + 1], "2")

    def test_hdr10_data_joins_the_x265_settings(self):
        self.assertEqual(fe.with_x265_params(["-x265-params", "hdr10=1"], "max-cll=1000,400"),
                         ["-x265-params", "hdr10=1:max-cll=1000,400"])
        self.assertEqual(fe.with_x265_params([], "max-cll=1,2"), ["-x265-params", "max-cll=1,2"])


class CopyJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = make_config(self.tmp)
        self.cfg.ffmpeg.use = True
        self.cfg.ffmpeg.uhd_copy_profile = "apple-tv-h264"

    def job(self, **kw):
        base = dict(src=str(self.tmp / "raw.mkv"), dst=str(self.tmp / "Movies" / "Alien (1979).mkv"),
                    preset_file="", preset_name="", kind="movie", source_tier="uhd", label="Alien (1979)")
        base.update(kw)
        return Job(**base)

    def test_uhd_film_gets_a_1080p_version(self):
        copy = jobqueue.uhd_copy(self.job(), self.cfg)
        self.assertEqual(Path(copy.dst).name, "Alien (1979) - 1080p.mkv")
        self.assertEqual(copy.ffmpeg_profile, "apple-tv-h264")
        self.assertEqual(copy.src, str(self.tmp / "raw.mkv"))
        self.assertEqual(Path(jobqueue.version_path(self.job().dst, "2160p")).name, "Alien (1979) - 2160p.mkv")

    def test_no_copy_for_hd_episodes_copies_or_film_parts(self):
        for kw in ({"source_tier": "hd"}, {"kind": "episode"}, {"ffmpeg_profile": "apple-tv-h264"},
                   {"parts": 2, "part": 1}):
            with self.subTest(kw=kw):
                self.assertIsNone(jobqueue.uhd_copy(self.job(**kw), self.cfg))
        self.cfg.ffmpeg.uhd_copy_profile = ""
        self.assertIsNone(jobqueue.uhd_copy(self.job(), self.cfg))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg isn't installed")
class RealHdrTests(unittest.TestCase):
    def test_mastering_display_is_kept(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        src = tmp / "hdr.mkv"
        r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=duration=1:size=320x240:rate=10",
                            "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                            "-x265-params", "log-level=error:hdr10=1:master-display=G(13250,34500)B(7500,3000)"
                            "R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400", str(src)])
        if r.returncode != 0:
            self.skipTest("this FFmpeg has no libx265")
        meta = fe.hdr10_metadata(Tool("ffprobe", ("ffprobe",)), src)
        self.assertIn("master-display=G(13250,34500)", meta)
        self.assertIn("max-cll=1000,400", meta)


if __name__ == "__main__":
    unittest.main()
