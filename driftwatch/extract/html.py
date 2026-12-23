"""Decoding raw HTML and reading raw field values out of it."""

import re
from collections.abc import Mapping
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from driftwatch.extract.page import ParsedPage, RawItem, decode_body
from driftwatch.extract.spec import ExtractConfig, FieldSpec

META_SCAN_BYTES = 4096
META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)


def parse_page(
    body: bytes, content_type: str | None, page_url: str, spec: ExtractConfig
) -> ParsedPage:
    """Decode a page, find its items and read each field's raw text values."""
    tree = LexborHTMLParser(decode_html(body, content_type))
    items = [read_item(node, spec.fields) for node in tree.css(spec.item_locator)]
    return ParsedPage(base_url=base_url(tree, page_url), items=items)


def decode_html(body: bytes, content_type: str | None) -> str:
    """Decode strictly using the BOM, then the header charset, then the meta tag, then utf-8."""
    meta = META_CHARSET.search(body[:META_SCAN_BYTES])
    if meta:
        return decode_body(body, content_type, meta.group(1).decode("ascii"), "meta tag")
    return decode_body(body, content_type)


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
