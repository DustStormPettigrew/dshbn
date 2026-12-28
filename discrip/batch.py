"""Rip a whole folder of disc images (.iso) and disc backups (folders holding BDMV or VIDEO_TS), one after
the other, unattended: the same as putting each disc in with Watch running.

What was ripped is remembered (batch_done.json in the state folder, by the image's or folder's path,
size and date), so running it again on the same folder only takes what is new or failed last time.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from discrip import pipeline
from discrip.config import Config
from discrip.jobqueue import EncodeQueue
from discrip.logsetup import log
from discrip.tools import Toolset

DISC_FOLDERS = ("BDMV", "VIDEO_TS")
SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", ".Trash-1000", "@eaDir", "lost+found"}


@dataclass
class BatchSource:
    path: Path
    kind: str                      # "iso" | "folder"

    @property
    def source(self) -> str:
        return f"iso:{self.path}" if self.kind == "iso" else f"file:{self.path}"

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class BatchResult:
    item: BatchSource
    status: str                    # "ripped" | "flagged" | "failed" | "skipped"
    note: str = ""


def is_disc_folder(folder: Path) -> bool:
    """A disc backup: a folder with BDMV or VIDEO_TS directly inside (any case)."""
    try:
        return any(p.is_dir() and p.name.upper() in DISC_FOLDERS for p in folder.iterdir())
    except OSError:
        return False


def find_sources(folder: Path, recurse: bool = True) -> list[BatchSource]:
    """Every .iso and disc folder in `folder` (and below), sorted by path. A disc folder's insides
    aren't searched further; a folder named BDMV or VIDEO_TS itself counts as its parent."""
    folder = Path(folder)
    if folder.is_file():
        return [BatchSource(folder, "iso")] if folder.suffix.lower() == ".iso" else []
    if folder.name.upper() in DISC_FOLDERS:
        folder = folder.parent
    if is_disc_folder(folder):
        return [BatchSource(folder, "folder")]
    found: list[BatchSource] = []
    for root, dirs, files in os.walk(folder):
        here = Path(root)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        keep = []
        for d in dirs:
            if is_disc_folder(here / d):
                found.append(BatchSource(here / d, "folder"))
            elif d.upper() not in DISC_FOLDERS:
                keep.append(d)
        dirs[:] = keep if recurse else []
        found += [BatchSource(here / f, "iso") for f in files if f.lower().endswith(".iso")]
    found.sort(key=lambda s: str(s.path).lower())
    return found


# --------------------------------------------------------------------------- what was done before

def _stamp(item: BatchSource) -> str:
    """Changes when the image or backup changes: size and date of the image, or of the disc's files."""
    try:
        if item.kind == "iso":
            st = item.path.stat()
            return f"{st.st_size}:{int(st.st_mtime)}"
        total, newest = 0, 0
        for sub in item.path.iterdir():
            if sub.is_dir() and sub.name.upper() in DISC_FOLDERS:
                for root, _dirs, files in os.walk(sub):
                    for f in files:
                        st = (Path(root) / f).stat()
                        total, newest = total + st.st_size, max(newest, int(st.st_mtime))
        return f"{total}:{newest}"
    except OSError:
        return ""


class DoneList:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.data: dict = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.data = {}

    @staticmethod
    def key(item: BatchSource) -> str:
        return os.path.normcase(str(item.path.resolve()))

    def done(self, item: BatchSource) -> bool:
        entry = self.data.get(self.key(item))
        return bool(entry) and entry.get("stamp") == _stamp(item) and entry.get("status") in ("ripped", "flagged")

    def record(self, item: BatchSource, status: str, note: str = "") -> None:
        self.data[self.key(item)] = {"stamp": _stamp(item), "status": status, "note": note,
                                     "when": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("Couldn't note what the batch has done (%s): it may rip it again next time", exc)

    def forget(self, item: BatchSource) -> None:
        self.data.pop(self.key(item), None)


def done_list(cfg: Config) -> DoneList:
    return DoneList(Path(cfg.state_dir) / "batch_done.json")


# --------------------------------------------------------------------------- the loop

def batch_loop(cfg: Config, tools: Toolset, queue: EncodeQueue, items: list[BatchSource], stop: threading.Event,
               *, ui: pipeline.UI | None = None, mode: str = "auto", encode: bool = True, again: bool = False,
               on_item: Callable[[BatchSource, int, int], None] | None = None,
               on_result: Callable[[BatchResult], None] | None = None) -> list[BatchResult]:
    """Rip each image/backup in turn. One that fails is noted and the next one is ripped."""
    from discrip.watcher import DISC_ERRORS
    ui = ui or pipeline.UI()
    done = done_list(cfg)
    results: list[BatchResult] = []
    for n, item in enumerate(items, 1):
        if stop.is_set():
            break
        if not again and done.done(item):
            log.info("(%d/%d) %s was ripped before: skipped", n, len(items), item.name)
            res = BatchResult(item, "skipped", "ripped before")
            results.append(res)
            if on_result:
                on_result(res)
            continue
        log.info("(%d/%d) Ripping %s", n, len(items), item.path)
        if on_item:
            on_item(item, n, len(items))
        try:
            rip = pipeline.rip_disc(cfg, tools, queue, pipeline.RipOptions(source=item.source, mode=mode,
                                                                            encode=encode), ui)
        except pipeline.Cancelled:
            break
        except DISC_ERRORS as exc:
            log.error("FLAGGED %s: %s", item.name, exc)
            res = BatchResult(item, "failed", str(exc))
        else:
            if not rip.ripped:
                res = BatchResult(item, "failed", rip.skipped or "nothing was ripped")
            elif rip.flagged:
                log.warning("FLAGGED %s: %s", item.name, rip.flagged)
                res = BatchResult(item, "flagged", rip.flagged)
            else:
                res = BatchResult(item, "ripped", rip.label)
        done.record(item, res.status, res.note)
        results.append(res)
        if on_result:
            on_result(res)
    return results


def summary(results: list[BatchResult]) -> list[str]:
    """Lines for the end of the batch: counts, then each one that needs a look."""
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    order = ("ripped", "flagged", "failed", "skipped")
    lines = [", ".join(f"{counts[s]} {s}" for s in order if counts.get(s))] if results else ["nothing to rip"]
    lines += [f"{r.status.upper()}: {r.item.name}: {r.note}" for r in results if r.status in ("flagged", "failed")]
    return lines
