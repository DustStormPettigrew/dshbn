"""The default languages come from the PC's own language; "system" in config.toml means the same."""

import tempfile
import unittest
from pathlib import Path

from discrip import langcodes, subtranslate, syslang
from discrip.config import parse_config


class LangCodeTests(unittest.TestCase):
    def test_every_spelling_gives_the_bibliographic_code(self):
        for given, want in (("da", "dan"), ("da-DK", "dan"), ("da_DK.UTF-8", "dan"), ("de", "ger"),
                            ("deu", "ger"), ("ger", "ger"), ("fr_CA", "fre"), ("nb_NO", "nor"),
                            ("EN", "eng"), ("", ""), ("xx", ""), ("C", "")):
            with self.subTest(given=given):
                self.assertEqual(langcodes.to_iso2(given), want)

    def test_two_letter_tesseract_and_tmdb_forms(self):
        self.assertEqual(langcodes.iso1("ger"), "de")
        self.assertEqual(langcodes.tesseract("ger"), "deu")
        self.assertEqual(langcodes.tesseract("dan"), "dan")
        self.assertEqual(langcodes.tmdb_language("dan"), "da")
        self.assertEqual(langcodes.tmdb_language("eng"), "en-US")
        self.assertEqual(langcodes.name("fre"), "French")
        self.assertEqual(langcodes.name("xyz"), "xyz")


class DetectTests(unittest.TestCase):
    def test_override_wins(self):
        self.assertEqual(syslang.detect({"DISCRIP_LANGUAGE": "es", "LANG": "de_DE.UTF-8"}, "linux"), "spa")

    def test_linux_variables_in_order(self):
        self.assertEqual(syslang.detect({"LANGUAGE": "sv:en", "LANG": "de_DE.UTF-8"}, "linux"), "swe")
        self.assertEqual(syslang.detect({"LC_ALL": "fr_FR.UTF-8", "LANG": "de_DE"}, "linux"), "fre")
        self.assertEqual(syslang.detect({"LANG": "ja_JP.UTF-8"}, "linux"), "jpn")

    def test_c_locale_is_english(self):
        env = {"LANG": "C.UTF-8"}
        self.assertIn(syslang.detect(env, "linux"), ("eng", langcodes.to_iso2(__import__("locale").getlocale()[0])))

    def test_unreadable_override_falls_back(self):
        self.assertEqual(syslang.detect({"DISCRIP_LANGUAGE": "klingon!", "LANG": "it_IT"}, "linux"), "ita")

    def test_defaults_are_system_then_english(self):
        self.assertEqual(syslang.default_languages("ger"), ["ger", "eng"])
        self.assertEqual(syslang.default_languages("eng"), ["eng"])
        self.assertEqual(syslang.expand(["system", "eng", "ger"], "ger"), ["ger", "eng"])


BASE = {"paths": {"rip_dir": "r", "output_dir": "o"}, "handbrake": {"preset_file": "p.json", "preset_name": "P"}}


class ConfigTests(unittest.TestCase):
    """tests/__init__ makes the system language Danish."""

    def test_missing_languages_section_uses_the_system_language(self):
        cfg, _ = parse_config({**BASE}, Path(tempfile.gettempdir()))
        self.assertEqual(cfg.languages.audio, ["dan", "eng"])
        self.assertEqual(cfg.languages.subtitles, ["dan", "eng"])
        self.assertEqual(cfg.languages.preferred, "dan")

    def test_system_token_and_manual_codes(self):
        cfg, _ = parse_config({**BASE,
                               "languages": {"audio": ["system", "jpn"], "subtitles": ["ger", "eng"],
                                             "preferred": "system"}}, Path(tempfile.gettempdir()))
        self.assertEqual(cfg.languages.audio, ["dan", "jpn"])
        self.assertEqual(cfg.languages.subtitles, ["ger", "eng"])
        self.assertEqual(cfg.languages.preferred, "dan")

    def test_manual_preferred_stays(self):
        cfg, _ = parse_config({**BASE, "languages": {"preferred": "fre"}}, Path(tempfile.gettempdir()))
        self.assertEqual(cfg.languages.preferred, "fre")


class TranslatePairTests(unittest.TestCase):
    def tearDown(self):
        subtranslate.set_home_language("dan")

    def test_home_language_pairs_with_english(self):
        self.assertEqual(subtranslate.set_home_language("ger"), "ger")
        self.assertEqual(subtranslate.Track(1, 3, "eng", "HDMV PGS").target, "ger")
        self.assertEqual(subtranslate.Track(2, 4, "ger", "SubRip/SRT").target, "eng")
        self.assertEqual(subtranslate.Track(3, 5, "dan", "HDMV PGS").target, "")
        self.assertEqual(subtranslate.NAMES["ger"], "German")
        self.assertEqual(subtranslate.ISO1["ger"], "de")

    def test_english_home_uses_the_next_subtitle_language(self):
        self.assertEqual(subtranslate.set_home_language("eng", ["eng", "spa"]), "spa")
        self.assertEqual(subtranslate.Track(1, 3, "eng", "HDMV PGS").target, "spa")

    def test_english_only_has_nothing_to_translate(self):
        self.assertEqual(subtranslate.set_home_language("eng", ["eng"]), "")
        self.assertEqual(subtranslate.Track(1, 3, "eng", "HDMV PGS").target, "")


if __name__ == "__main__":
    unittest.main()
