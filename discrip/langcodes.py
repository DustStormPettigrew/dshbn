"""Language codes in one place: ISO 639-1 (two letters, what the system and web services use),
ISO 639-2/B (three letters, what MakeMKV, HandBrake and the config use) and an English name.

Only languages people are likely to have on a disc or as their system language are listed; any
other 3-letter code still works everywhere, it just has no name or 2-letter form here.
"""

from __future__ import annotations

# 639-2/B code: (639-1 code, 639-2/T code or "" when it is the same, English name)
_TABLE: dict[str, tuple[str, str, str]] = {
    "ara": ("ar", "", "Arabic"),
    "bul": ("bg", "", "Bulgarian"),
    "cat": ("ca", "", "Catalan"),
    "chi": ("zh", "zho", "Chinese"),
    "cze": ("cs", "ces", "Czech"),
    "dan": ("da", "", "Danish"),
    "dut": ("nl", "nld", "Dutch"),
    "eng": ("en", "", "English"),
    "est": ("et", "", "Estonian"),
    "fin": ("fi", "", "Finnish"),
    "fre": ("fr", "fra", "French"),
    "ger": ("de", "deu", "German"),
    "gre": ("el", "ell", "Greek"),
    "heb": ("he", "", "Hebrew"),
    "hin": ("hi", "", "Hindi"),
    "hrv": ("hr", "", "Croatian"),
    "hun": ("hu", "", "Hungarian"),
    "ice": ("is", "isl", "Icelandic"),
    "ind": ("id", "", "Indonesian"),
    "ita": ("it", "", "Italian"),
    "jpn": ("ja", "", "Japanese"),
    "kor": ("ko", "", "Korean"),
    "lav": ("lv", "", "Latvian"),
    "lit": ("lt", "", "Lithuanian"),
    "may": ("ms", "msa", "Malay"),
    "nob": ("nb", "", "Norwegian"),
    "nor": ("no", "", "Norwegian"),
    "per": ("fa", "fas", "Persian"),
    "pol": ("pl", "", "Polish"),
    "por": ("pt", "", "Portuguese"),
    "rum": ("ro", "ron", "Romanian"),
    "rus": ("ru", "", "Russian"),
    "slo": ("sk", "slk", "Slovak"),
    "slv": ("sl", "", "Slovenian"),
    "spa": ("es", "", "Spanish"),
    "srp": ("sr", "", "Serbian"),
    "swe": ("sv", "", "Swedish"),
    "tha": ("th", "", "Thai"),
    "tur": ("tr", "", "Turkish"),
    "ukr": ("uk", "", "Ukrainian"),
    "vie": ("vi", "", "Vietnamese"),
}

_FROM_ISO1 = {iso1: b for b, (iso1, _t, _n) in _TABLE.items()}
_FROM_ISO1["nb"] = "nor"           # Norwegian Bokmål: discs tag it "nor"
_FROM_ISO1["nn"] = "nor"
_FROM_T = {t: b for b, (_i, t, _n) in _TABLE.items() if t}

DEFAULT = "eng"


def to_iso2(code: str | None) -> str:
    """Any of 'da', 'da-DK', 'da_DK.UTF-8', 'dan', 'deu' -> the 639-2/B code ('dan', 'ger').
    '' when it can't be read as a language."""
    c = (code or "").strip().lower()
    if not c:
        return ""
    c = c.replace("_", "-").split(".")[0].split("@")[0].split("-")[0]
    if len(c) == 2:
        return _FROM_ISO1.get(c, "")
    if len(c) == 3 and c.isalpha():
        return _FROM_T.get(c, c)
    return ""


def iso1(code: str) -> str:
    """'dan' -> 'da'. '' when the language has no 2-letter code here."""
    row = _TABLE.get(to_iso2(code))
    return row[0] if row else ""


def tesseract(code: str) -> str:
    """Tesseract names its language files by 639-2/T: 'ger' -> 'deu', 'dan' -> 'dan'."""
    b = to_iso2(code)
    row = _TABLE.get(b)
    return (row[1] or b) if row else b


def name(code: str) -> str:
    """'dan' -> 'Danish'; the code itself when the name isn't known."""
    row = _TABLE.get(to_iso2(code))
    return row[2] if row else code


def tmdb_language(code: str) -> str:
    """The `language` value TMDB takes for a 639-2 code ('dan' -> 'da'); English is 'en-US'."""
    one = iso1(code)
    return "en-US" if one in ("", "en") else one


def known(code: str) -> bool:
    return to_iso2(code) in _TABLE
