"""`discrip batch <folder>`: every .iso and disc folder in a folder, ripped one after the other."""

import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from discrip import batch, pipeline
from discrip.makemkv import MakeMKVError
from tests.helpers import make_config


class FindTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for rel in ("Movies/Alien.iso", "Movies/b.ISO", "Movies/notes.txt",
                    "Movies/Heat/BDMV/STREAM/00000.m2ts", "Movies/Heat/BDMV/index.bdmv",
                    "TV/Show S1D1/VIDEO_TS/VTS_01_1.VOB", "TV/deep/er/Up.iso",
                    "$RECYCLE.BIN/old.iso", ".hidden/x.iso"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x" * 10)

    def names(self, items):
        return [(i.kind, i.path.relative_to(self.root).as_posix()) for i in items]

    def test_images_and_disc_folders_everywhere(self):
        self.assertEqual(self.names(batch.find_sources(self.root)), [
            ("iso", "Movies/Alien.iso"), ("iso", "Movies/b.ISO"), ("folder", "Movies/Heat"),
            ("iso", "TV/deep/er/Up.iso"), ("folder", "TV/Show S1D1")])

    def test_only_the_folder_itself(self):
        self.assertEqual(self.names(batch.find_sources(self.root / "TV", recurse=False)),
                         [("folder", "TV/Show S1D1")])

    def test_a_disc_folder_or_its_bdmv_or_one_image(self):
        self.assertEqual(self.names(batch.find_sources(self.root / "Movies" / "Heat")), [("folder", "Movies/Heat")])
        self.assertEqual(self.names(batch.find_sources(self.root / "Movies" / "Heat" / "BDMV")),
                         [("folder", "Movies/Heat")])
        self.assertEqual(self.names(batch.find_sources(self.root / "Movies" / "Alien.iso")),
                         [("iso", "Movies/Alien.iso")])

    def test_sources_for_makemkv(self):
        iso, folder = batch.BatchSource(Path("/x/a.iso"), "iso"), batch.BatchSource(Path("/x/Heat"), "folder")
        self.assertEqual(iso.source, f"iso:{Path('/x/a.iso')}")
        self.assertEqual(folder.source, f"file:{Path('/x/Heat')}")


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = make_config(self.tmp)
        self.items = []
        for name in ("a.iso", "b.iso", "c.iso"):
            (self.tmp / name).write_bytes(b"x")
            self.items.append(batch.BatchSource(self.tmp / name, "iso"))

    def fake_rip(self, cfg, tools, queue, opts, ui):
        self.calls.append(opts.source)
        if opts.source.endswith("b.iso"):
            raise MakeMKVError("the image can't be read")
        r = pipeline.RipResult("A", "movie")
        r.ripped.append(self.tmp / "a.mkv")
        if opts.source.endswith("c.iso"):
            r.flagged = "two cuts ripped"
        return r

    def run_batch(self, **kw):
        self.calls = []
        with mock.patch.object(pipeline, "rip_disc", side_effect=self.fake_rip):
            return batch.batch_loop(self.cfg, None, None, self.items, threading.Event(), **kw)

    def test_a_failure_doesnt_stop_the_rest_and_done_ones_are_skipped_next_time(self):
        first = self.run_batch()
        self.assertEqual([r.status for r in first], ["ripped", "failed", "flagged"])
        self.assertEqual(len(self.calls), 3)
        again = self.run_batch()
        self.assertEqual([r.status for r in again], ["skipped", "failed", "skipped"])
        self.assertEqual(self.calls, [self.items[1].source])           # only the one that failed
        self.assertEqual(len(self.run_batch(again=True)), 3)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(batch.summary(first), ["1 ripped, 1 flagged, 1 failed",
                                                "FAILED: b.iso: the image can't be read",
                                                "FLAGGED: c.iso: two cuts ripped"])

    def test_a_changed_image_is_ripped_again(self):
        self.run_batch()
        (self.tmp / "a.iso").write_bytes(b"a new image")
        self.run_batch()
        self.assertIn(self.items[0].source, self.calls)


if __name__ == "__main__":
    unittest.main()
