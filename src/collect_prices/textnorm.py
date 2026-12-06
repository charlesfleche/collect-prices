"""Text normalization shared by the parsers of sizes and prices."""

import re
import unicodedata

_SPACES = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Return a lower-case form of ``text`` without accents and with single spaces.

    NFKC turns the no-break spaces of French typography (U+00A0, U+202F) into plain
    spaces. The multiplication sign becomes ``x``, and the typographic apostrophe
    (U+2019, "l\u2019unit\u00e9") the plain one.
    """
    text = unicodedata.normalize("NFKC", text).replace("\u00d7", "x").replace("\u2019", "'")
    decomposed = unicodedata.normalize("NFD", text.casefold())
    without_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _SPACES.sub(" ", without_accents).strip()
