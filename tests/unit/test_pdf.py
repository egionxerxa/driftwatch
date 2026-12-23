"""Tests for reading PDF text, and for refusing PDFs that can't be read properly."""

import pytest

from driftwatch.errors import ExtractionError
from driftwatch.extract import pdf
from driftwatch.extract.pdf import read_pdf, unreadable_ratio
from tests.pdfs import DRAW_IMAGE, encrypt, make_pdf, show


def test_text_is_read_page_by_page() -> None:
    body = make_pdf(show("Opinion 39/2026\nAdopted on 15 December 2026"), show("Café"))
    assert read_pdf(body) == ["Opinion 39/2026\nAdopted on 15 December 2026", "Café"]


def test_a_blank_page_is_kept_even_if_it_lists_an_unused_image() -> None:
    assert read_pdf(make_pdf(show("one"), "", show("three"))) == ["one", "", "three"]


def test_text_with_a_logo_is_fine() -> None:
    assert read_pdf(make_pdf(f"{DRAW_IMAGE} {show('one')}")) == ["one"]


@pytest.mark.parametrize("drawing", [DRAW_IMAGE, "0 0 10 10 re f", "0 0 m 9 9 l S"])
def test_pages_that_show_something_without_text_are_named(drawing: str) -> None:
    body = make_pdf(show("one"), drawing, show("three"), drawing)
    with pytest.raises(ExtractionError, match="maybe scans: 2, 4"):
        read_pdf(body)


def test_a_pdf_with_only_blank_pages_fails() -> None:
    with pytest.raises(ExtractionError, match="no text"):
        read_pdf(make_pdf("", ""))


@pytest.mark.parametrize("password", ["secret", ""])
def test_encrypted_pdfs_fail(password: str) -> None:
    with pytest.raises(ExtractionError, match="PDF is encrypted"):
        read_pdf(encrypt(make_pdf(show("one")), password))


@pytest.mark.parametrize("body", [b"", b"<html>Access denied</html>", b"PK\x03\x04"])
def test_other_files_are_not_pdfs(body: bytes) -> None:
    with pytest.raises(ExtractionError, match="not a PDF"):
        read_pdf(body)


@pytest.mark.parametrize("share", [0.1, 0.5, 0.9])
def test_a_truncated_download_fails_instead_of_losing_pages(share: float) -> None:
    body = make_pdf(*(show(f"page {n}") for n in range(20)))
    with pytest.raises(ExtractionError, match="damaged"):
        read_pdf(body[: int(len(body) * share)])


def test_too_many_pages_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf, "MAX_PAGES", 2)
    with pytest.raises(ExtractionError, match="3 pages, more than 2"):
        read_pdf(make_pdf(*[show("x")] * 3))


def test_garbled_text_fails() -> None:
    with pytest.raises(ExtractionError, match="garbled"):
        read_pdf(make_pdf(show("ok " + "\\001\\002\\003" * 5)))


def test_unreadable_ratio_ignores_spaces_and_accepts_any_language() -> None:
    assert unreadable_ratio("Žluťoučký Ελλάδα 日本 • §5\n") == 0
    assert unreadable_ratio("ab \ufffd\ue000") == 0.5
    assert unreadable_ratio(" \n") == 0
