"""The language this PC runs in, as a 3-letter ISO 639-2 code: the default for [languages].

DISCRIP_LANGUAGE (any of 'de', 'de_DE', 'ger') overrides what the system says. On Windows the
display language comes from GetUserDefaultUILanguage; elsewhere from LANGUAGE, LC_ALL, LC_MESSAGES
and LANG, in that order. Anything that can't be read (or 'C' / 'POSIX') gives English.
"""

from __future__ import annotations

import locale
import os
import sys
from functools import lru_cache

from discrip import langcodes
from discrip.logsetup import log

ENV = "DISCRIP_LANGUAGE"
TOKEN = "system"           # the word in config.toml that stands for this language


def _windows_names() -> list[str]:
    try:
        import ctypes
        lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return []
    name = locale.windows_locale.get(lcid, "")
    return [name] if name else []


def _posix_names(env=os.environ) -> list[str]:
    out = []
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        val = env.get(var, "")
        if val:
            out += val.split(":") if var == "LANGUAGE" else [val]
    try:
        loc = locale.getlocale()[0]
    except ValueError:
        loc = None
    if loc:
        out.append(loc)
    return out


def detect(env=os.environ, platform: str = sys.platform) -> str:
    """The system's language as ISO 639-2/B ('dan', 'ger', 'eng'). Never ''."""
    forced = env.get(ENV, "").strip()
    if forced:
        code = langcodes.to_iso2(forced)
        if code:
            return code
        log.warning("%s=%r isn't a language code: using the system language", ENV, forced)
    names = _windows_names() if platform == "win32" else []
    names += _posix_names(env)
    for n in names:
        if n.upper() in ("C", "POSIX") or n.upper().startswith(("C.", "POSIX.")):
            continue
        code = langcodes.to_iso2(n)
        if code:
            return code
    return langcodes.DEFAULT


@lru_cache(maxsize=1)
def system_language() -> str:
    code = detect()
    log.debug("System language: %s (%s)", code, langcodes.name(code))
    return code


def expand(codes: list[str], system: str | None = None) -> list[str]:
    """['system', 'eng'] -> ['ger', 'eng'] on a German PC; duplicates dropped, order kept."""
    sys_code = system or system_language()
    out: list[str] = []
    for c in codes:
        c = sys_code if c == TOKEN else c
        if c not in out:
            out.append(c)
    return out


def default_languages(system: str | None = None) -> list[str]:
    """The system language, then English (just English on an English PC)."""
    return expand([TOKEN, langcodes.DEFAULT], system)
