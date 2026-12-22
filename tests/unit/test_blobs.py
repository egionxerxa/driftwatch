"""Tests for raw blob storage and the raw index."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from driftwatch.errors import StorageError
from driftwatch.store.blobs import (
    LocalBlobStore,
    RawIndex,
    blob_key,
    extension_for,
    save_raw,
    sha256_hex,
)

FETCHED_AT = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
PAGE = b"<html><body>hello</body></html>"


def test_put_get_exists_roundtrip(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path)
    assert store.exists("raw/demo/ab/file.html") is False
    assert store.put("raw/demo/ab/file.html", PAGE, "text/html") is True
    assert store.exists("raw/demo/ab/file.html") is True
    assert store.get("raw/demo/ab/file.html") == PAGE


def test_put_existing_key_returns_false_and_keeps_original(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path)
    store.put("raw/demo/x.html", PAGE, "text/html")
    assert store.put("raw/demo/x.html", b"different", "text/html") is False
    assert store.get("raw/demo/x.html") == PAGE


def test_no_temp_files_left_behind(tmp_path: Path) -> None:
    LocalBlobStore(tmp_path).put("raw/demo/x.html", PAGE, "text/html")
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["x.html"]


def test_get_missing_key_raises_storage_error(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="could not read"):
        LocalBlobStore(tmp_path).get("raw/demo/missing.html")


@pytest.mark.parametrize("key", ["../escape.html", "raw/../../x", "/abs/path", "C:\\x", ""])
def test_unsafe_keys_are_rejected(tmp_path: Path, key: str) -> None:
    with pytest.raises(StorageError, match="invalid blob key"):
        LocalBlobStore(tmp_path).exists(key)


def test_key_is_content_addressed() -> None:
    digest = sha256_hex(PAGE)
    assert len(digest) == 64
    assert blob_key("demo", digest, "text/html; charset=utf-8") == (
        f"raw/demo/{digest[:2]}/{digest}.html"
    )
    assert blob_key("demo", sha256_hex(b"other"), "text/html") != blob_key(
        "demo", digest, "text/html"
    )


@pytest.mark.parametrize(
    ("content_type", "extension"),
    [
        ("text/html", "html"),
        ("TEXT/HTML; charset=UTF-8", "html"),
        ("application/json", "json"),
        ("application/pdf", "pdf"),
        ("image/png", "bin"),
        (None, "bin"),
    ],
)
def test_extension_for(content_type: str | None, extension: str) -> None:
    assert extension_for(content_type) == extension


def test_same_content_is_stored_once(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path)
    first, first_new = save_raw(store, "demo", "https://a.com/1", PAGE, "text/html", FETCHED_AT)
    second, second_new = save_raw(store, "demo", "https://a.com/2", PAGE, "text/html", FETCHED_AT)
    assert (first_new, second_new) == (True, False)
    assert first.blob_key == second.blob_key
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 1


def test_save_raw_fills_the_record(tmp_path: Path) -> None:
    document, _ = save_raw(
        LocalBlobStore(tmp_path), "demo", "https://a.com/", PAGE, "text/html", FETCHED_AT
    )
    assert document.sha256 == sha256_hex(PAGE)
    assert document.size_bytes == len(PAGE)
    assert document.url == "https://a.com/"
    assert (tmp_path / document.blob_key).read_bytes() == PAGE


def test_index_appends_one_line_per_document(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path)
    index = RawIndex(tmp_path, "demo")
    for url in ("https://a.com/1", "https://a.com/2"):
        document, _ = save_raw(store, "demo", url, PAGE, "text/html", FETCHED_AT)
        index.append(document)
    assert index.path == tmp_path / "raw" / "demo" / "index.jsonl"
    assert len(index.path.read_text(encoding="utf-8").splitlines()) == 2
    assert [d.url for d in index.read()] == ["https://a.com/1", "https://a.com/2"]
    assert index.read()[0].fetched_at == FETCHED_AT


def test_reading_missing_index_returns_empty(tmp_path: Path) -> None:
    assert RawIndex(tmp_path, "demo").read() == []


def test_final_url_is_kept_and_used_as_page_url(tmp_path: Path) -> None:
    document, _ = save_raw(
        LocalBlobStore(tmp_path),
        "demo",
        "https://a.com/old",
        PAGE,
        "text/html",
        FETCHED_AT,
        final_url="https://a.com/new",
    )
    assert document.final_url == "https://a.com/new"
    assert document.page_url == "https://a.com/new"


def test_index_lines_without_final_url_or_run_id_still_load(tmp_path: Path) -> None:
    document, _ = save_raw(
        LocalBlobStore(tmp_path), "demo", "https://a.com/", PAGE, "text/html", FETCHED_AT
    )
    index = RawIndex(tmp_path, "demo")
    index.path.parent.mkdir(parents=True, exist_ok=True)
    index.path.write_text(document.model_dump_json(exclude={"final_url", "run_id"}) + "\n", "utf-8")
    [loaded] = index.read()
    assert loaded.final_url is None
    assert loaded.run_id is None
    assert loaded.page_url == "https://a.com/"


def test_latest_keeps_the_newest_document_per_url(tmp_path: Path) -> None:
    index = RawIndex(tmp_path, "demo")
    for body in (b"old", b"new"):
        document, _ = save_raw(
            LocalBlobStore(tmp_path), "demo", "https://a.com/", body, "text/html", FETCHED_AT
        )
        index.append(document)
    assert index.latest() == {"https://a.com/": document}


def test_corrupt_index_line_fails_loudly(tmp_path: Path) -> None:
    index = RawIndex(tmp_path, "demo")
    index.path.parent.mkdir(parents=True)
    index.path.write_text("{not json\n", encoding="utf-8")
    with pytest.raises(StorageError, match="could not read raw index"):
        index.read()
