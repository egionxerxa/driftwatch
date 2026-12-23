"""What every page format is read into, and the charset decoding they share."""

import codecs
import re
from dataclasses import dataclass, field

from driftwatch.errors import ExtractionError

BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)
READ_AS_WINDOWS_1252 = frozenset({"iso8859-1", "ascii"})

RawItem = dict[str, list[str]]


@dataclass(frozen=True)
class ParsedPage:
    """Every item found on a page, with the URL relative links resolve against.

    unreadable gives a reason for each (item position, field) that held no single value.
    """

    base_url: str
    items: list[RawItem]
    unreadable: dict[tuple[int, str], str] = field(default_factory=dict)


def decode_body(
    body: bytes, content_type: str | None, default: str = "utf-8", origin: str = "default"
) -> str:
    """Decode strictly using the BOM, then the header charset, then the default."""
    for bom, encoding in BOMS:
        if body.startswith(bom):
            return _decode(body[len(bom) :], encoding, "byte order mark")
    header = HEADER_CHARSET.search(content_type or "")
    if header:
        return _decode(body, header.group(1), "Content-Type header")
    return _decode(body, default, origin)


def _decode(body: bytes, charset: str, origin: str) -> str:
    """Strict decoding: a wrong charset must fail, not turn text into mojibake."""
    try:
        encoding = codecs.lookup(charset).name
    except LookupError as exc:
        raise ExtractionError(f"unknown charset {charset!r} from {origin}") from exc
    if encoding in READ_AS_WINDOWS_1252:
        encoding = "cp1252"
    try:
        return body.decode(encoding)
    except UnicodeDecodeError as exc:
        detail = f"{exc.reason} at byte {exc.start}"
        raise ExtractionError(
            f"body is not valid {encoding} (charset from {origin}): {detail}"
        ) from exc
