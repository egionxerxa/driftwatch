"""Tests for the per-URL validator state file."""

from pathlib import Path

import pytest

from driftwatch.errors import StorageError
from driftwatch.store.state import FetchState, Validators


def test_missing_file_means_empty_state(tmp_path: Path) -> None:
    state = FetchState.load(tmp_path, "demo")
    assert state.get("https://a.com/") is None
    assert state.path == tmp_path / "state" / "demo.json"


def test_saved_state_loads_back(tmp_path: Path) -> None:
    state = FetchState.load(tmp_path, "demo")
    validators = Validators(etag='"v1"', last_modified=None, blob_key="raw/demo/ab/x.html")
    state.set("https://a.com/", validators)
    state.save()
    assert FetchState.load(tmp_path, "demo").get("https://a.com/") == validators


def test_save_leaves_no_temp_file(tmp_path: Path) -> None:
    state = FetchState.load(tmp_path, "demo")
    state.set("https://a.com/", Validators(etag='"v1"'))
    state.save()
    assert [p.name for p in (tmp_path / "state").iterdir()] == ["demo.json"]


def test_corrupt_state_file_fails_loudly(tmp_path: Path) -> None:
    path = tmp_path / "state" / "demo.json"
    path.parent.mkdir()
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(StorageError, match="could not read fetch state"):
        FetchState.load(tmp_path, "demo")
