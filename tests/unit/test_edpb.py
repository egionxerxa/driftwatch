"""The real EDPB source config, run against pages with the same markup as the site."""

import random
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from driftwatch.config import SourceConfig, load_source
from driftwatch.extract.runner import run_extract
from driftwatch.extract.summary import ExtractSummary
from driftwatch.extract.validate import Problem
from driftwatch.fetch.runner import run_fetch
from driftwatch.fetch.summary import FetchSummary
from driftwatch.store.blobs import sha256_hex
from driftwatch.track.diff import ChangeKind
from tests.fakes import FakeClock, InMemoryStore
from tests.pdfs import DRAW_IMAGE, make_pdf, show

SITE = "https://www.edpb.europa.eu"
SOURCES = Path(__file__).parents[2] / "sources"
OPINION = make_pdf(show("Opinion 1/2026"), show("Adopted"))
SCAN = make_pdf(show("Statement"), DRAW_IMAGE)


def file_item(href: str) -> str:
    link = f'<a href="{href}" type="application/pdf">'
    return (
        '<div class="document-full__files-item"><article class="file">'
        f'<div class="file__title">{link}Doc</a></div>'
        f'<div class="file__actions">{link}Download</a></div></article></div>'
    )


def detail(name: str, *main: str, older: tuple[str, ...] = ()) -> str:
    """A document page: main files, a collapsed group of older ones, and related documents."""
    return f"""<html><head><link rel="canonical" href="{SITE}/documents/{name}"></head><body>
    <h1 class="document-full__title"><div class="document-full__title">Title {name}</div></h1>
    <div class="document-full__document-type">Opinion</div>
    <div class="document-full__date"><time datetime="2026-12-15T12:00:00Z">15 December 2026</time>
    </div><div class="document-full__files">{"".join(map(file_item, main))}
    <details><div class="document-full__files-items">{"".join(map(file_item, older))}</div>
    </details></div><ol><li><a href="https://other.example/note.pdf">note</a></li></ol>
    <div class="document-card"><time>10 November 2026</time></div></body></html>"""


class Edpb:
    """A small copy of the site whose pages and PDFs can change between runs."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.store = InMemoryStore()
        self.pages = {"one": detail("one", "/one.pdf", older=("/v1.pdf",)), "two": detail("two")}
        self.pdfs = {"/one.pdf": OPINION}
        self.requested: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requested.append(path)
        if path in self.pdfs:
            headers = {"Content-Type": "application/pdf"}
            return httpx.Response(200, content=self.pdfs[path], headers=headers)
        html = self.pages.get(path.removeprefix("/documents/"))
        if path == "/documents_en":
            html = "".join(
                f'<div class="document-card__content"><a href="/documents/{name}">x</a></div>'
                for name in self.pages
            )
        if html is None:
            return httpx.Response(404)
        return httpx.Response(200, text=html, headers={"Content-Type": "text/html"})

    async def fetch(self, limit: int | None = None, **pdf: Any) -> FetchSummary:
        clock = FakeClock()
        self.requested.clear()
        return await run_fetch(
            config(**pdf),
            self.data_dir,
            self.store,
            limit=limit,
            transport=httpx.MockTransport(self.handler),
            clock=clock,
            sleep=clock.sleep,
            rng=random.Random(0),
        )

    async def run(self, **pdf: Any) -> ExtractSummary:
        assert (await self.fetch(**pdf)).succeeded
        return run_extract(config(**pdf), self.data_dir, self.store)

    def values(self, name: str) -> dict[str, Any]:
        return self.store.records[("edpb_documents", (("url", f"{SITE}/documents/{name}"),))].values


def config(**pdf: Any) -> SourceConfig:
    source = load_source("edpb_documents", SOURCES).model_dump(mode="json", exclude_unset=True)
    source["extract"]["pdf"].update(pdf)
    return SourceConfig.model_validate(source)


@pytest.fixture
def edpb(tmp_path: Path) -> Edpb:
    return Edpb(tmp_path)


async def test_main_pdf_is_downloaded_and_its_text_kept_by_hash(edpb: Edpb) -> None:
    summary = await edpb.run()
    assert summary.succeeded
    assert edpb.values("one") == {
        "url": f"{SITE}/documents/one",
        "title": "Title one",
        "type": "Opinion",
        "published": date(2026, 12, 15),
        "pdf_url": f"{SITE}/one.pdf",
        "pdf_sha256": sha256_hex(OPINION),
    }
    text = edpb.store.pdf_texts[("edpb_documents", sha256_hex(OPINION))]
    assert (text.pages, text.error) == (["Opinion 1/2026", "Adopted"], None)
    assert "/v1.pdf" not in edpb.requested
    assert "/note.pdf" not in edpb.requested


async def test_document_without_a_pdf_is_still_a_record(edpb: Edpb) -> None:
    summary = await edpb.run()
    values = edpb.values("two")
    assert (values["pdf_url"], values["pdf_sha256"]) == (None, None)
    assert (summary.pdfs_read, summary.pdfs_missing) == (1, 0)


async def test_two_main_pdfs_are_ambiguous_and_neither_is_downloaded(edpb: Edpb) -> None:
    edpb.pages["one"] = detail("one", "/one.pdf", "/other.pdf")
    await edpb.fetch()
    summary = run_extract(config(), edpb.data_dir, edpb.store)
    [item] = edpb.store.quarantine.values()
    assert [(p.field, p.problem) for p in item.problems] == [("pdf_url", Problem.AMBIGUOUS)]
    assert summary.quarantined == 1
    assert "/one.pdf" not in edpb.requested


async def test_unreadable_pdf_keeps_the_record_and_the_reason(edpb: Edpb) -> None:
    edpb.pages["two"] = detail("two", "/two.pdf")
    edpb.pdfs["/two.pdf"] = SCAN
    summary = await edpb.run()
    assert summary.succeeded
    [(url, reason)] = summary.pdfs_unreadable
    assert url == f"{SITE}/two.pdf"
    assert edpb.values("two")["pdf_sha256"] == sha256_hex(SCAN)
    text = edpb.store.pdf_texts[("edpb_documents", sha256_hex(SCAN))]
    assert (text.pages, text.error) == ([], reason)
    assert reason.endswith("maybe scans: 2")


async def test_too_many_unreadable_pdfs_fail_the_run(edpb: Edpb) -> None:
    edpb.pdfs["/one.pdf"] = SCAN
    assert (await edpb.run()).succeeded is False


async def test_replaced_pdf_is_a_change_and_the_old_text_stays(edpb: Edpb) -> None:
    await edpb.run()
    edpb.pdfs["/one.pdf"] = make_pdf(show("Corrected"))
    summary = run_extract(config(), edpb.data_dir, edpb.store)
    assert summary.changes == {ChangeKind.UNCHANGED: 2}
    summary = await edpb.run()
    assert summary.changes == {ChangeKind.CHANGED: 1, ChangeKind.UNCHANGED: 1}
    [change] = edpb.store.history[-1].change.fields
    assert (change.field, change.old) == ("pdf_sha256", sha256_hex(OPINION))
    assert len(edpb.store.pdf_texts) == 2


async def test_missing_pdf_is_counted(edpb: Edpb) -> None:
    edpb.pdfs.clear()
    assert (await edpb.run()).pdfs_missing == 1


async def test_pdf_on_another_site_is_not_downloaded(edpb: Edpb) -> None:
    edpb.pages["one"] = detail("one", "https://other.example/one.pdf")
    fetched = await edpb.fetch()
    assert fetched.links_offsite == 1
    assert "/one.pdf" not in edpb.requested


async def test_max_files_and_limit_cap_the_downloads(edpb: Edpb) -> None:
    edpb.pages["two"] = detail("two", "/two.pdf")
    edpb.pdfs["/two.pdf"] = SCAN
    fetched = await edpb.fetch(max_files=1)
    assert (fetched.total, fetched.pdfs_over_limit) == (4, 1)
    assert (await edpb.fetch(limit=3)).total == 3
    assert not any(path.endswith(".pdf") for path in edpb.requested)
    assert (await edpb.fetch(limit=4)).total == 4


@pytest.mark.parametrize("field", ["title", "nope"])
def test_pdf_field_must_be_a_url(field: str) -> None:
    with pytest.raises(ValidationError, match="must be a field of type url"):
        config(field=field)


def test_pdf_limits_do_not_change_the_fingerprint() -> None:
    first, second = config().extract, config(max_files=3).extract
    assert first is not None and second is not None
    assert first.fingerprint() == second.fingerprint()
    assert first.fingerprint() != first.model_copy(update={"pdf": None}).fingerprint()
