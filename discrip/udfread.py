"""List the files in a disc image (.iso) without mounting it, so an ISO gets a TheDiscDB ContentHash.

Blu-ray images are UDF 2.50 (often with a metadata partition), DVD images UDF 1.02. Only the
directory entries and file sizes are read: a few kilobytes, however big the image is. Nothing is
decrypted and no video is read. If an image can't be read here, 7-Zip's listing is tried instead.

UDF: ECMA-167 3rd edition and OSTA UDF 2.60. Offsets below are bytes into each descriptor.
"""

from __future__ import annotations

import os
import platform
import shutil
import struct
from pathlib import Path
from typing import BinaryIO

from discrip.logsetup import log

SECTOR = 2048
ANCHOR_SECTOR = 256

TAG_PARTITION = 5
TAG_LOGICAL_VOLUME = 6
TAG_TERMINATOR = 8
TAG_FILE_SET = 256
TAG_FID = 257
TAG_FILE_ENTRY = 261
TAG_EXT_FILE_ENTRY = 266

MAX_ENTRIES = 200_000          # a damaged image must not keep us walking forever


class UdfError(Exception):
    pass


def _u16(b: bytes, o: int) -> int:
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from("<I", b, o)[0]


def _u64(b: bytes, o: int) -> int:
    return struct.unpack_from("<Q", b, o)[0]


def _dstring(raw: bytes) -> str:
    """An OSTA compressed unicode name: first byte 8 = one byte a character, 16 = UTF-16BE."""
    if not raw:
        return ""
    if raw[0] == 16:
        return raw[1:].decode("utf-16-be", "replace")
    return raw[1:].decode("latin-1")


class _Image:
    def __init__(self, fh: BinaryIO):
        self.fh = fh
        self.parts: dict[int, int] = {}        # partition number -> first sector
        self.maps: list[tuple] = []            # per partition reference: ("phys", number) | ("meta", number, extents)
        self.block = SECTOR

    # ---------------------------------------------------------------- raw reads
    def sector(self, n: int, count: int = 1) -> bytes:
        self.fh.seek(n * SECTOR)
        data = self.fh.read(count * SECTOR)
        if len(data) < count * SECTOR:
            raise UdfError(f"image ends before sector {n}")
        return data

    def tag(self, data: bytes) -> int:
        if len(data) < 16:
            return -1
        ident = _u16(data, 0)
        if sum(data[0:4]) + sum(data[5:16]) & 0xFF != data[4]:       # tag checksum
            return -1
        return ident

    # ---------------------------------------------------------------- volume
    def open(self) -> tuple[int, int]:
        anchor = self.sector(ANCHOR_SECTOR)
        if self.tag(anchor) != 2:
            raise UdfError("no UDF anchor (not a Blu-ray or DVD image?)")
        length, loc = _u32(anchor, 16), _u32(anchor, 20)
        lvd = None
        for i in range(max(1, length // SECTOR)):
            d = self.sector(loc + i)
            t = self.tag(d)
            if t == TAG_PARTITION:
                self.parts[_u16(d, 22)] = _u32(d, 188)
            elif t == TAG_LOGICAL_VOLUME:
                lvd = d
            elif t == TAG_TERMINATOR:
                break
        if lvd is None or not self.parts:
            raise UdfError("no partition or logical volume descriptor")
        self.block = _u32(lvd, 212) or SECTOR
        if self.block != SECTOR:
            raise UdfError(f"block size {self.block} isn't supported")
        fsd_block, fsd_ref = _u32(lvd, 252), _u16(lvd, 256)
        count, pos = _u32(lvd, 268), 440
        raw_maps = []
        for _ in range(count):
            kind, size = lvd[pos], lvd[pos + 1]
            if size == 0:
                break
            raw_maps.append(lvd[pos:pos + size])
            pos += size
        for m in raw_maps:
            if m[0] == 1:
                self.maps.append(("phys", _u16(m, 4)))
            elif m[0] == 2:
                ident = m[5:28].rstrip(b"\0")
                number = _u16(m, 38)
                if ident.startswith(b"*UDF Metadata Partition"):
                    self.maps.append(("meta", number, _u32(m, 40), _u32(m, 44)))
                elif ident.startswith(b"*UDF Sparable Partition"):
                    self.maps.append(("phys", number))      # an image has no bad blocks to spare
                else:
                    raise UdfError(f"partition type {ident.decode('latin-1', 'replace')!r} isn't supported")
            else:
                raise UdfError(f"partition map type {m[0]} isn't supported")
        # a metadata partition is a file in the physical one: find where its blocks are
        for i, m in enumerate(self.maps):
            if m[0] == "meta":
                extents = None
                for where in (m[2], m[3]):              # the main copy, then the mirror
                    try:
                        fe = self.block_at(("phys", m[1]), where)
                        extents = [(b, n) for b, n, _ in self._extents(fe, ("phys", m[1]))]
                        break
                    except UdfError:
                        continue
                if extents is None:
                    raise UdfError("metadata partition can't be read")
                self.maps[i] = ("meta", m[1], extents)
        return fsd_block, fsd_ref

    def block_at(self, pmap: tuple, block: int, count: int = 1) -> bytes:
        if pmap[0] == "phys":
            start = self.parts.get(pmap[1])
            if start is None:
                raise UdfError(f"partition {pmap[1]} is missing")
            return self.sector(start + block, count)
        # metadata partition: block N is the N-th block of the metadata file's extents
        out = b""
        for i in range(count):
            n = block + i
            for ext_block, ext_count in pmap[2]:
                if n < ext_count:
                    out += self.block_at(("phys", pmap[1]), ext_block + n)
                    break
                n -= ext_count
            else:
                raise UdfError("block outside the metadata partition")
        return out

    def by_ref(self, ref: int) -> tuple:
        if ref >= len(self.maps):
            raise UdfError(f"partition reference {ref} is missing")
        return self.maps[ref]

    # ---------------------------------------------------------------- files
    def _entry(self, data: bytes) -> tuple[int, int, int, int, int]:
        """(file type, information length, AD type, offset of ADs, length of ADs)."""
        t = self.tag(data)
        if t == TAG_FILE_ENTRY:
            ea, ad, start = _u32(data, 168), _u32(data, 172), 176
        elif t == TAG_EXT_FILE_ENTRY:
            ea, ad, start = _u32(data, 208), _u32(data, 212), 216
        else:
            raise UdfError(f"expected a file entry, found tag {t}")
        return data[16 + 11], _u64(data, 56), _u16(data, 16 + 18) & 7, start + ea, ad

    def _extents(self, data: bytes, pmap: tuple) -> list[tuple[int, int, tuple]]:
        """(first block, block count, partition map) of a file's recorded data. Embedded data -> []."""
        _ftype, length, adtype, off, adlen = self._entry(data)
        out: list[tuple[int, int, tuple]] = []
        step = {0: 8, 1: 16}.get(adtype)
        if step is None:
            if adtype == 3:
                return []
            raise UdfError(f"allocation type {adtype} isn't supported")
        ads, guard = data[off:off + adlen], 0
        while ads and guard < 10_000:
            guard += 1
            nxt = None
            for p in range(0, len(ads) - step + 1, step):
                raw_len = _u32(ads, p)
                size, kind = raw_len & 0x3FFFFFFF, raw_len >> 30
                if size == 0:
                    break
                block = _u32(ads, p + 4)
                where = pmap if step == 8 else self.by_ref(_u16(ads, p + 8))
                if kind == 3:                            # the rest of the list is in another block
                    more = self.block_at(where, block)
                    nxt = more[24:24 + _u32(more, 20)]
                    break
                if kind == 0:
                    out.append((block, (size + self.block - 1) // self.block, where))
            ads = nxt or b""
        return out

    def read_file(self, data: bytes, pmap: tuple) -> bytes:
        ftype, length, adtype, off, adlen = self._entry(data)
        if adtype == 3:
            return data[off:off + adlen][:length]
        out = b""
        for block, count, where in self._extents(data, pmap):
            out += self.block_at(where, block, count)
            if len(out) >= length:
                break
        return out[:length]

    def walk(self, fsd_block: int, fsd_ref: int, wanted: tuple[str, ...]) -> list[tuple[str, int]]:
        """(path, size) of every file under the top folders named in `wanted` (any case)."""
        fsd_map = self.by_ref(fsd_ref)
        fsd = self.block_at(fsd_map, fsd_block)
        if self.tag(fsd) != TAG_FILE_SET:
            raise UdfError("no file set descriptor")
        root_block, root_map = _u32(fsd, 404), self.by_ref(_u16(fsd, 408))
        out: list[tuple[str, int]] = []
        todo = [("", root_block, root_map)]
        seen = 0
        while todo:
            prefix, block, pmap = todo.pop()
            entry = self.block_at(pmap, block)
            data = self.read_file(entry, pmap)
            p = 0
            while p + 38 <= len(data):
                if self.tag(data[p:p + 16]) != TAG_FID:
                    break
                chars, lfi, liu = data[p + 18], data[p + 19], _u16(data, p + 36)
                icb_block, icb_ref = _u32(data, p + 24), _u16(data, p + 28)
                name = _dstring(data[p + 38 + liu:p + 38 + liu + lfi])
                p += (38 + liu + lfi + 3) & ~3
                seen += 1
                if seen > MAX_ENTRIES:
                    raise UdfError("too many files: the image looks damaged")
                if chars & 0x0C or not name:            # deleted, or the parent folder
                    continue
                path = f"{prefix}/{name}" if prefix else name
                top = path.split("/", 1)[0].upper()
                if top not in wanted:
                    continue
                where = self.by_ref(icb_ref)
                if chars & 0x02:                        # a folder
                    todo.append((path, icb_block, where))
                else:
                    _ftype, size, *_ = self._entry(self.block_at(where, icb_block))
                    out.append((path, size))
        return out


def list_udf(image: Path, wanted: tuple[str, ...] = ("BDMV", "VIDEO_TS")) -> list[tuple[str, int]]:
    """(path inside the image with '/', size) of the files under BDMV and VIDEO_TS."""
    with open(image, "rb") as fh:
        img = _Image(fh)
        fsd_block, fsd_ref = img.open()
        return img.walk(fsd_block, fsd_ref, tuple(w.upper() for w in wanted))


# --------------------------------------------------------------------------- 7-Zip, if the above can't

def seven_zip() -> str | None:
    for name in ("7z", "7zz", "7za"):
        found = shutil.which(name)
        if found:
            return found
    if platform.system() == "Windows":
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            exe = Path(root, "7-Zip", "7z.exe")
            if exe.is_file():
                return str(exe)
    return None


def parse_7z_listing(text: str) -> list[tuple[str, int]]:
    """`7z l -slt -ba` output -> (path, size) of each file (folders left out)."""
    out, cur = [], {}
    for line in [*text.splitlines(), ""]:
        if not line.strip():
            if cur.get("Path") and cur.get("Folder") != "+" and cur.get("Size", "").isdigit():
                out.append((cur["Path"].replace("\\", "/"), int(cur["Size"])))
            cur = {}
            continue
        key, sep, value = line.partition(" = ")
        if sep:
            cur[key.strip()] = value.strip()
    return out


def list_with_7zip(image: Path) -> list[tuple[str, int]] | None:
    exe = seven_zip()
    if not exe:
        return None
    from discrip import proc
    try:
        res = proc.capture([exe, "l", "-slt", "-ba", str(image)], timeout=120)
    except (OSError, Exception) as exc:  # noqa: BLE001 - a timeout or a missing program alike
        log.debug("7-Zip couldn't list %s: %s", image, exc)
        return None
    if res.returncode != 0:
        log.debug("7-Zip couldn't list %s: %s", image, res.stderr.strip()[:300])
        return None
    return parse_7z_listing(res.stdout)


def list_image(image: Path) -> list[tuple[str, int]]:
    """The image's BDMV / VIDEO_TS files, read here, or by 7-Zip when that fails. [] if neither can."""
    try:
        return list_udf(image)
    except (OSError, UdfError, struct.error, IndexError) as exc:
        log.info("Couldn't read the files in %s directly (%s); trying 7-Zip", image.name, exc)
    listed = list_with_7zip(image)
    if listed is None:
        log.info("7-Zip isn't installed (or couldn't read %s): no ContentHash for this image", image.name)
        return []
    return listed
