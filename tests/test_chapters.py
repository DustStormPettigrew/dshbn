"""TheDiscDB's chapter names are given to the finished file (only the names change)."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from discrip import chapters, thediscdb
from discrip.tools import Tool

XML = """\ufeff<?xml version="1.0"?>
<!-- <!DOCTYPE Chapters SYSTEM "matroskachapters.dtd"> -->
<Chapters>
  <EditionEntry>
    <EditionUID>1</EditionUID>
    <ChapterAtom><ChapterUID>11</ChapterUID><ChapterTimeStart>00:00:00.000000000</ChapterTimeStart>
      <ChapterDisplay><ChapterString>Chapter 1</ChapterString><ChapterLanguage>eng</ChapterLanguage></ChapterDisplay>
    </ChapterAtom>
    <ChapterAtom><ChapterUID>12</ChapterUID><ChapterTimeStart>00:04:10.000000000</ChapterTimeStart>
      <ChapterDisplay><ChapterString>Chapter 2</ChapterString><ChapterLanguage>eng</ChapterLanguage></ChapterDisplay>
    </ChapterAtom>
    <ChapterAtom><ChapterUID>13</ChapterUID><ChapterTimeStart>00:09:00.000000000</ChapterTimeStart></ChapterAtom>
  </EditionEntry>
</Chapters>
"""


class NameTests(unittest.TestCase):
    def test_numbers_only_are_not_worth_writing(self):
        self.assertEqual(chapters.useful(["Chapter 1", "Chapter 2", "3", ""]), [])
        self.assertEqual(chapters.useful(["Kapitel 1", "Chapitre 2"]), [])
        self.assertEqual(chapters.useful(None), [])
        self.assertEqual(chapters.useful(["Main Titles", "Chapter 2"]), ["Main Titles", "Chapter 2"])

    def test_rename_keeps_times_and_adds_a_missing_name(self):
        xml, changed = chapters.rename(XML.lstrip("\ufeff"), ["Main Titles", "", "Landing"])
        self.assertEqual(changed, 2)
        self.assertIn("<ChapterString>Main Titles</ChapterString>", xml)
        self.assertIn("<ChapterString>Chapter 2</ChapterString>", xml)       # no name for it: kept
        self.assertIn("<ChapterString>Landing</ChapterString>", xml)
        self.assertIn("00:04:10.000000000", xml)

    def test_another_count_is_left_alone(self):
        self.assertIsNone(chapters.rename(XML.lstrip("\ufeff"), ["A", "B"]))


class TheDiscDbTests(unittest.TestCase):
    def test_repo_json_chapters_in_order(self):
        data = {"Titles": [{"Index": 1, "SourceFile": "00800.mpls", "Duration": "1:56:37",
                            "Item": {"Title": "Alien", "Type": "MainMovie",
                                     "Chapters": [{"Index": 2, "Title": "The Nostromo"},
                                                  {"Index": 1, "Title": "Main Titles"}]}},
                           {"Index": 2, "SourceFile": "00801.mpls", "Duration": "0:10:00", "Item": None}]}
        titles = thediscdb.parse_repo_disc(data)
        self.assertEqual(titles[0].chapters, ["Main Titles", "The Nostromo"])
        self.assertEqual(titles[1].chapters, [])

    def test_api_titles_and_old_cache_entries(self):
        titles = thediscdb.parse_api_titles([{"index": 0, "sourceFile": "00800.mpls", "duration": "1:00:00",
                                              "item": {"title": "X", "type": "MainMovie",
                                                       "chapters": [{"index": 1, "title": "Opening"}]}}])
        self.assertEqual(titles[0].chapters, ["Opening"])
        old = {"content_hash": "A", "media_title": "X", "year": 2000,
               "titles": [{"index": 0, "source_file": "00800.mpls", "duration": 60, "size": 1}]}
        self.assertEqual(thediscdb.DbDisc.from_json(old).titles[0].chapters, [])


@unittest.skipUnless(shutil.which("mkvmerge") and shutil.which("ffmpeg"), "MKVToolNix or FFmpeg isn't installed")
class RealFileTests(unittest.TestCase):
    def test_names_are_written_into_the_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=3:size=64x36:rate=5",
                        "-c:v", "mpeg4", str(tmp / "v.avi")], check=True)
        (tmp / "ch.txt").write_text("CHAPTER01=00:00:00.000\nCHAPTER01NAME=Chapter 1\n"
                                    "CHAPTER02=00:00:01.000\nCHAPTER02NAME=Chapter 2\n", encoding="utf-8")
        subprocess.run(["mkvmerge", "-q", "-o", str(tmp / "v.mkv"), "--chapters", str(tmp / "ch.txt"),
                        str(tmp / "v.avi")], check=True)
        mkvmerge = Tool("mkvmerge", (shutil.which("mkvmerge"),))
        self.assertTrue(chapters.name_chapters(mkvmerge, tmp / "v.mkv", ["Main Titles", "The Nostromo"]))
        subprocess.run(["mkvextract", str(tmp / "v.mkv"), "chapters", str(tmp / "out.xml")], check=True)
        text = (tmp / "out.xml").read_text(encoding="utf-8-sig")
        self.assertIn("The Nostromo", text)
        self.assertIn("00:00:01.000000000", text)
        self.assertFalse(chapters.name_chapters(mkvmerge, tmp / "v.mkv", ["A", "B", "C"]))   # 3 names, 2 chapters


if __name__ == "__main__":
    unittest.main()
