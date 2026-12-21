"""Tests for the in-run validator state."""

from driftwatch.store.state import FetchState, Validators

URL = "https://a.com/"
V1 = Validators(etag='"v1"', blob_key="raw/demo/ab/x.html")


def test_loaded_validators_are_returned() -> None:
    state = FetchState({URL: V1})
    assert state.get(URL) == V1
    assert state.get("https://b.com/") is None


def test_new_validators_are_changed() -> None:
    state = FetchState({})
    state.set(URL, V1)
    assert state.get(URL) == V1
    assert state.changed == {URL: V1}


def test_identical_validators_are_not_changed() -> None:
    state = FetchState({URL: V1})
    state.set(URL, Validators(etag='"v1"', blob_key="raw/demo/ab/x.html"))
    assert state.changed == {}


def test_changed_is_a_copy() -> None:
    state = FetchState({})
    state.set(URL, V1)
    state.changed.clear()
    assert state.changed == {URL: V1}
