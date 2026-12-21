"""Tests for HTML decoding and raw field extraction."""

from pathlib import Path
from typing import Any

import pytest

from driftwatch.errors import ExtractionError
from driftwatch.extract.html import decode_html, parse_page
from driftwatch.extract.spec import ExtractConfig

PRODUCTS = (Path(__file__).parents[1] / "fixtures" / "html" / "products.html").read_bytes()
PAGE_URL = "https://shop.example/index.html"


def spec(**fields: dict[str, Any]) -> ExtractConfig:
    return ExtractConfig.model_validate(
        {"item_selector": "article.product", "key": [next(iter(fields))], "fields": fields}
    )


def test_items_and_fields_are_read_in_document_order() -> None:
    page = parse_page(
        PRODUCTS,
        "text/html",
        PAGE_URL,
        spec(title={"selector": "h3 a", "attr": "title"}, price={"selector": ".price"}),
    )
    assert [item["title"] for item in page.items] == [
        ["A Light in the Attic"],
        ["Tipping the Velvet"],
        ["Soumission"],
    ]
    assert page.items[0]["price"] == ["£51.77"]


def test_every_match_is_kept_so_ambiguity_is_visible() -> None:
    page = parse_page(PRODUCTS, None, PAGE_URL, spec(price={"selector": ".price"}))
    assert page.items[2]["price"] == ["£50.10", "£45.00"]


def test_whitespace_is_collapsed_and_empty_values_dropped() -> None:
    page = parse_page(PRODUCTS, None, PAGE_URL, spec(stock={"selector": ".stock"}))
    assert [item["stock"] for item in page.items] == [["In stock"], [], ["In stock"]]


def test_field_without_selector_reads_the_item_itself() -> None:
    page = parse_page(PRODUCTS, None, PAGE_URL, spec(sku={"attr": "data-sku"}))
    assert [item["sku"] for item in page.items] == [["A-1"], ["B-2"], ["C-3"]]


def test_field_selector_does_not_match_the_item_itself() -> None:
    page = parse_page(
        PRODUCTS, None, PAGE_URL, spec(tag={"selector": "article", "attr": "data-sku"})
    )
    assert page.items[0]["tag"] == []


def test_missing_attribute_gives_no_value() -> None:
    page = parse_page(PRODUCTS, None, PAGE_URL, spec(nope={"selector": "h3 a", "attr": "rel"}))
    assert page.items[0]["nope"] == []


def test_base_href_is_resolved_against_the_page_url() -> None:
    page = parse_page(PRODUCTS, None, PAGE_URL, spec(sku={"attr": "data-sku"}))
    assert page.base_url == "https://shop.example/catalogue/"


def test_page_url_is_the_base_without_a_base_tag() -> None:
    body = b"<ul><li class=product>x</li></ul>"
    config = ExtractConfig.model_validate(
        {"item_selector": "li", "key": ["name"], "fields": {"name": {}}}
    )
    page = parse_page(body, None, PAGE_URL, config)
    assert page.base_url == PAGE_URL
    assert page.items == [{"name": ["x"]}]


def test_no_matching_items_gives_an_empty_list() -> None:
    config = ExtractConfig.model_validate(
        {"item_selector": "div.gone", "key": ["name"], "fields": {"name": {}}}
    )
    assert parse_page(PRODUCTS, None, PAGE_URL, config).items == []


def test_header_charset_wins_over_meta() -> None:
    body = '<meta charset="utf-8"><p>café</p>'.encode("cp1252")
    assert "café" in decode_html(body, "text/html; charset=windows-1252")


def test_meta_charset_is_used_without_a_header_charset() -> None:
    body = '<meta charset="windows-1252"><p>café</p>'.encode("cp1252")
    assert "café" in decode_html(body, "text/html")


def test_http_equiv_meta_charset_is_understood() -> None:
    body = '<meta http-equiv="Content-Type" content="text/html; charset=ISO-8859-1">é'
    assert decode_html(body.encode("latin-1"), None).endswith("é")


def test_latin1_label_is_read_as_windows_1252() -> None:
    assert decode_html(b"\x93quoted\x94", "text/html; charset=iso-8859-1") == "\u201cquoted\u201d"


def test_bom_wins_over_everything() -> None:
    body = "\ufeffcafé".encode("utf-8")
    assert decode_html(body, "text/html; charset=windows-1252") == "café"


def test_utf16_bom_is_detected() -> None:
    assert decode_html("\ufeffhi".encode("utf-16-le"), None) == "hi"


def test_utf8_is_the_default() -> None:
    assert decode_html("naïve".encode(), None) == "naïve"


def test_wrong_charset_fails_instead_of_producing_mojibake() -> None:
    with pytest.raises(ExtractionError, match="not valid utf-8.*default"):
        decode_html("café".encode("cp1252"), None)


def test_unknown_charset_fails() -> None:
    with pytest.raises(ExtractionError, match="unknown charset 'klingon'"):
        decode_html(b"hi", "text/html; charset=klingon")
