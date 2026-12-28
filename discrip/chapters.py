"""Name a finished file's chapters as TheDiscDB names them ("Main Titles", "The Nostromo", ...).

The disc and HandBrake only give "Chapter 1", "Chapter 2", .... After the encode the file's own
chapters are read with mkvextract, their names replaced, and written back with mkvpropedit: the
chapter times stay exactly as they are and nothing is re-encoded or remuxed. Only when TheDiscDB
has a name for the title's chapters and its count matches the file's; MKV files only.
"""

from __future__ import annotations

import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from discrip import proc
from discrip.logsetup import log
from discrip.tools import Tool

_GENERIC = re.compile(r"^\s*(chapter|chap\.?|ch\.?|kapitel|chapitre|cap[ií]tulo|capitolo|hoofdstuk)?\s*\d+\s*$", re.I)


def useful(names: list[str] | None) -> list[str]:
    """The names, or [] when they say nothing more than the numbers already do."""
    names = [str(n or "").strip() for n in (names or [])]
    if not any(n and not _GENERIC.match(n) for n in names):
        return []
    return names


def rename(xml_text: str, names: list[str]) -> tuple[str, int] | None:
    """The chapters XML with each chapter of the first edition renamed in order, and how many
    changed. None when the counts don't match (another cut, or a chapter added or dropped)."""
    root = ET.fromstring(xml_text)
    edition = root.find("EditionEntry")
    if edition is None:
        return None
    atoms = edition.findall("ChapterAtom")
    if len(atoms) != len(names):
        return None
    changed = 0
    for atom, name in zip(atoms, names):
        if not name:
            continue
        display = atom.find("ChapterDisplay")
        if display is None:
            display = ET.SubElement(atom, "ChapterDisplay")
            ET.SubElement(display, "ChapterLanguage").text = "und"
        string = display.find("ChapterString")
        if string is None:
            string = ET.SubElement(display, "ChapterString")
        if string.text != name:
            string.text = name
            changed += 1
    return '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode"), changed


def name_chapters(mkvmerge: Tool | None, path: Path, names: list[str]) -> bool:
    """Give `path` these chapter names. True when they were set; never raises."""
    from discrip.tracknames import mkvtoolnix_tool
    path, names = Path(path), useful(names)
    if mkvmerge is None or path.suffix.lower() != ".mkv" or not names:
        return False
    with tempfile.TemporaryDirectory(prefix="discrip-chapters-") as tmp:
        xml_in, xml_out = Path(tmp, "in.xml"), Path(tmp, "out.xml")
        try:
            r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(path, "chapters", xml_in))
            text = xml_in.read_text(encoding="utf-8-sig") if r.returncode < 2 and xml_in.is_file() else ""
        except OSError as exc:
            log.warning("Couldn't read the chapters of %s: %s", path.name, exc)
            return False
        if not text.strip():
            log.info("%s has no chapters: TheDiscDB's chapter names aren't used", path.name)
            return False
        try:
            renamed = rename(text, names)
        except ET.ParseError as exc:
            log.warning("Couldn't read the chapters of %s: %s", path.name, exc)
            return False
        if renamed is None:
            log.info("%s's chapters don't match TheDiscDB's %d: their names are left as they are",
                     path.name, len(names))
            return False
        xml, changed = renamed
        if not changed:
            return True
        xml_out.write_text(xml, encoding="utf-8")
        try:
            r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvpropedit").cmd(path, "--chapters", xml_out))
        except OSError as exc:
            log.warning("Couldn't name the chapters of %s: %s", path.name, exc)
            return False
    if r.returncode >= 2:
        log.warning("mkvpropedit couldn't name the chapters of %s: %s", path.name,
                    (r.stdout or r.stderr or "").strip()[-200:])
        return False
    log.info("Chapters of %s named as on TheDiscDB (%d)", path.name, len(names))
    return True
