"""Decoding raw HTML and reading raw field values out of it."""

import codecs
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from driftwatch.errors import ExtractionError
from driftwatch.extract.spec import ExtractConfig, FieldSpec

BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
META_SCAN_BYTES = 4096
META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)
HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)
READ_AS_WINDOWS_1252 = frozenset({"iso8859-1", "ascii"})

RawItem = dict[str, list[str]]


@dataclass(frozen=True)
class ParsedPage:
    """Every item found on a page, with the URL relative links resolve against."""

    base_url: str
    items: list[RawItem]


def parse_page(
    body: bytes, content_type: str | None, page_url: str, spec: ExtractConfig
) -> ParsedPage:
    """Decode a page, find its items and read each field's raw text values."""
    tree = LexborHTMLParser(decode_html(body, content_type))
    items = [read_item(node, spec.fields) for node in tree.css(spec.item_selector)]
    return ParsedPage(base_url=base_url(tree, page_url), items=items)


def decode_html(body: bytes, content_type: str | None) -> str:
    """Decode strictly using the BOM, then the header charset, then the meta tag, then utf-8."""
    for bom, encoding in BOMS:
        if body.startswith(bom):
            return _decode(body[len(bom) :], encoding, "byte order mark")
    header = HEADER_CHARSET.search(content_type or "")
    if header:
        return _decode(body, header.group(1), "Content-Type header")
    meta = META_CHARSET.search(body[:META_SCAN_BYTES])
    if meta:
        return _decode(body, meta.group(1).decode("ascii"), "meta tag")
    return _decode(body, "utf-8", "default")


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


def base_url(tree: LexborHTMLParser, page_url: str) -> str:
    """A <base href> overrides the page URL when resolving relative links."""
    base = tree.css_first("base[href]")
    href = base.attributes.get("href") if base is not None else None
    return urljoin(page_url, href.strip()) if href else page_url


def read_item(item: LexborNode, fields: Mapping[str, FieldSpec]) -> RawItem:
    """Raw values for every field of one item."""
    return {name: read_values(item, spec) for name, spec in fields.items()}


def read_values(item: LexborNode, spec: FieldSpec) -> list[str]:
    """Every non-empty value the field's selector finds inside the item.

    All matches are returned so validation can reject ambiguous fields instead of guessing.
    lexbor lets a selector match the item itself, so that node is excluded.
    """
    if spec.selector is None:
        nodes = [item]
    else:
        nodes = [node for node in item.css(spec.selector) if node != item]
    values = [_node_value(node, spec.attr) for node in nodes]
    return [value for value in values if value]


def _node_value(node: LexborNode, attr: str | None) -> str | None:
    """Text content or an attribute, with whitespace collapsed."""
    raw = node.text(deep=True) if attr is None else node.attributes.get(attr)
    return None if raw is None else " ".join(raw.split())
