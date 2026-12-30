"""Reading the file list of a disc image (.iso) without mounting it, for TheDiscDB's ContentHash."""

import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from discrip import discid, identify, makemkv, udfread
from discrip.robot import parse_info
from tests.helpers import make_config

SECTOR = 2048


class _Builder:
    """A small UDF image made byte by byte, as a Blu-ray (metadata partition) or DVD (one partition) has it."""

    def __init__(self, files: dict[str, int], metadata: bool, extended: bool, embedded_dirs: bool):
        self.img = bytearray(SECTOR * 700)
        self.metadata, self.extended, self.embedded = metadata, extended, embedded_dirs
        self.part_start = 300                    # partition 0 starts at sector 300
        self.meta_phys = 10                      # metadata blocks 0.. live at partition blocks 10..
        self.next = 0                            # next free block in the space files are put in
        self.ref = 1 if metadata else 0          # partition reference used for files and folders
        self.files = files

    # ------------------------------------------------------------------ bytes
    def tag(self, ident: int, body: bytes, location: int) -> bytes:
        head = bytearray(struct.pack("<HHBBHHHI", ident, 3, 0, 0, 1, 0, 0, location))
        head[4] = (sum(head[0:4]) + sum(head[5:16])) & 0xFF
        return bytes(head) + body

    def put_sector(self, n: int, data: bytes) -> None:
        self.img[n * SECTOR:n * SECTOR + len(data)] = data

    def put_block(self, block: int, data: bytes) -> None:
        phys = self.meta_phys + block if self.metadata else block
        self.put_sector(self.part_start + phys, data)

    def alloc(self) -> int:
        self.next += 1
        return self.next - 1

    @staticmethod
    def long_ad(length: int, block: int, ref: int) -> bytes:
        return struct.pack("<IIH6x", length, block, ref)

    def entry(self, block: int, ftype: int, length: int, ads: bytes, adtype: int) -> bytes:
        icb = bytearray(20)
        icb[11] = ftype
        struct.pack_into("<H", icb, 18, adtype)
        if self.extended:
            body = bytearray(216 - 16)
            body[0:20] = icb
            struct.pack_into("<Q", body, 56 - 16, length)
            struct.pack_into("<II", body, 208 - 16, 0, len(ads))
            return self.tag(266, bytes(body) + ads, block)
        body = bytearray(176 - 16)
        body[0:20] = icb
        struct.pack_into("<Q", body, 56 - 16, length)
        struct.pack_into("<II", body, 168 - 16, 0, len(ads))
        return self.tag(261, bytes(body) + ads, block)

    def fid(self, name: str, chars: int, block: int) -> bytes:
        raw = (b"\x08" + name.encode("latin-1")) if name else b""
        body = struct.pack("<HBB", 1, chars, len(raw)) + self.long_ad(SECTOR, block, self.ref) + struct.pack("<H", 0)
        data = self.tag(257, body + raw, 0)
        return data + b"\0" * (-len(data) % 4)

    # ------------------------------------------------------------------ tree
    def folder(self, path: str, parent: int) -> int:
        block = self.alloc()
        names = sorted({p[len(path):].lstrip("/").split("/", 1)[0] for p in self.files
                        if p.startswith(path) and p != path} if path else
                       {p.split("/", 1)[0] for p in self.files})
        listing = self.fid("", 0x0A, parent)
        for name in names:
            full = f"{path}/{name}" if path else name
            if full in self.files:
                fblock = self.alloc()
                self.put_block(fblock, self.entry(fblock, 5, self.files[full], b"", 0))
                listing += self.fid(name, 0, fblock)
            else:
                listing += self.fid(name, 0x02, self.folder(full, block))
        if self.embedded:
            self.put_block(block, self.entry(block, 4, len(listing), listing, 3))
        else:
            data = self.alloc()
            self.put_block(data, listing)
            self.put_block(block, self.entry(block, 4, len(listing), self.long_ad(len(listing), data, self.ref), 1))
        return block

    def build(self) -> bytes:
        anchor = struct.pack("<IIII", 16 * SECTOR, 32, 16 * SECTOR, 48)
        self.put_sector(256, self.tag(2, anchor, 256))
        pd = bytearray(512 - 16)
        struct.pack_into("<H", pd, 22 - 16, 0)
        struct.pack_into("<II", pd, 188 - 16, self.part_start, 380)
        self.put_sector(32, self.tag(5, bytes(pd), 32))
        maps = struct.pack("<BBHH", 1, 6, 1, 0)
        if self.metadata:
            ident = b"\0" + b"*UDF Metadata Partition".ljust(23, b"\0") + b"\0" * 8
            maps += struct.pack("<BBH", 2, 64, 0) + ident + struct.pack("<HHIIIIHB5x", 1, 0, 0, 1, 0xFFFFFFFF, 32, 1, 0)
        lvd = bytearray(440 - 16)
        struct.pack_into("<I", lvd, 212 - 16, SECTOR)
        lvd[248 - 16:264 - 16] = self.long_ad(SECTOR, 0, self.ref)
        struct.pack_into("<II", lvd, 264 - 16, len(maps), 2 if self.metadata else 1)
        self.put_sector(33, self.tag(6, bytes(lvd) + maps, 33))
        self.put_sector(34, self.tag(8, b"", 34))
        if self.metadata:            # the metadata file: one extent, partition blocks 10..109
            ads = struct.pack("<II", 100 * SECTOR, self.meta_phys)
            self.put_sector(self.part_start + 0, self.entry(0, 250, 100 * SECTOR, ads, 0))
        fsd_block = self.alloc()
        root = self.folder("", 0)
        fsd = bytearray(512 - 16)
        fsd[400 - 16:416 - 16] = self.long_ad(SECTOR, root, self.ref)
        self.put_block(fsd_block, self.tag(256, bytes(fsd), fsd_block))
        return bytes(self.img)


BLURAY = {"BDMV/STREAM/00002.m2ts": 9_000_000_000, "BDMV/STREAM/00000.m2ts": 3000,
          "BDMV/STREAM/00001.m2ts": 1234, "BDMV/PLAYLIST/00800.mpls": 10, "BDMV/BACKUP/x.m2ts": 5,
          "CERTIFICATE/id.bdmv": 99}
DVD = {"VIDEO_TS/VIDEO_TS.IFO": 12288, "VIDEO_TS/VTS_01_1.VOB": 1073709056, "VIDEO_TS/VTS_01_0.BUP": 12288,
       "AUDIO_TS/x": 1}


class UdfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def image(self, files, **kw) -> Path:
        path = self.tmp / "disc.iso"
        path.write_bytes(_Builder(files, **kw).build())
        return path

    def test_every_layout_lists_the_disc_folders(self):
        want = sorted((p, s) for p, s in BLURAY.items() if p.startswith("BDMV/"))
        for metadata in (True, False):
            for extended in (True, False):
                for embedded in (True, False):
                    with self.subTest(metadata=metadata, extended=extended, embedded=embedded):
                        img = self.image(BLURAY, metadata=metadata, extended=extended, embedded_dirs=embedded)
                        self.assertEqual(sorted(udfread.list_udf(img)), want)

    def test_hash_is_the_same_as_for_the_copied_folder(self):
        img = self.image(BLURAY, metadata=True, extended=True, embedded_dirs=False)
        on_disk = [(p, s) for p, s in BLURAY.items()]
        self.assertEqual(discid.hash_image(img), (discid.content_hash(on_disk, False), "bluray"))

    def test_dvd_image(self):
        img = self.image(DVD, metadata=False, extended=False, embedded_dirs=True)
        self.assertEqual(discid.hash_image(img), (discid.content_hash(list(DVD.items()), True), "dvd"))

    def test_not_a_disc_image(self):
        path = self.tmp / "x.iso"
        path.write_bytes(b"\0" * SECTOR * 300)
        with self.assertRaises(udfread.UdfError):
            udfread.list_udf(path)

    def test_seven_zip_listing(self):
        text = ("Path = BDMV\nFolder = +\nSize = \n\nPath = BDMV\\STREAM\\00000.m2ts\nFolder = -\nSize = 3000\n"
                "Packed Size = 4096\n\nPath = BDMV/STREAM/00001.m2ts\nFolder = -\nSize = 1234\n")
        self.assertEqual(udfread.parse_7z_listing(text),
                         [("BDMV/STREAM/00000.m2ts", 3000), ("BDMV/STREAM/00001.m2ts", 1234)])

    @unittest.skipUnless(shutil.which("genisoimage"), "genisoimage isn't installed")
    def test_an_image_made_by_genisoimage(self):
        src = self.tmp / "src"
        for rel, size in (("BDMV/STREAM/00000.m2ts", 3000), ("BDMV/STREAM/00001.m2ts", 1234)):
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_bytes(b"\0" * size)
        img = self.tmp / "g.iso"
        subprocess.run(["genisoimage", "-quiet", "-udf", "-r", "-o", str(img), str(src)], check=True)
        self.assertEqual(discid.hash_image(img), discid.hash_mounted_disc(src))


class ScanTests(unittest.TestCase):
    """An iso: source now gets a ContentHash, so TheDiscDB is asked about it."""

    def test_iso_scan_looks_up_thediscdb(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = make_config(tmp, thediscdb={"enabled": True})
        img = tmp / "disc.iso"
        img.write_bytes(_Builder(DVD, metadata=False, extended=True, embedded_dirs=False).build())
        fixture = Path(__file__).parent / "fixtures" / "makemkv-alien-1.18.4.txt"
        client = mock.Mock()
        client.lookup.return_value = None
        with mock.patch.object(makemkv, "disc_info",
                               return_value=parse_info(fixture.read_text(encoding="utf-8").splitlines())), \
             mock.patch.object(identify, "resolve_drive", return_value=None), \
             mock.patch.object(identify, "save_contribution_log"):
            sc = identify.scan(cfg, None, f"iso:{img}", [], db_client=client)
        self.assertEqual(sc.content_hash, discid.content_hash(list(DVD.items()), True))
        self.assertEqual(sc.kind, "dvd")
        client.lookup.assert_called_once_with(sc.content_hash, sc.label)


if __name__ == "__main__":
    unittest.main()
