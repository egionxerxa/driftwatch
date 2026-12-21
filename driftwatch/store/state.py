"""Per-URL HTTP validators (ETag, Last-Modified) remembered between runs."""

from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class Validators(BaseModel):
    """What we know about the last stored version of a URL."""

    model_config = ConfigDict(frozen=True)

    etag: str | None = None
    last_modified: str | None = None
    blob_key: str | None = None


class StateStore(Protocol):
    """Where validators live between runs."""

    def load_validators(self, source: str) -> dict[str, Validators]:
        """Validators for every URL of the source that has any."""
        ...

    def save_validators(self, source: str, validators: Mapping[str, Validators]) -> None:
        """Insert or replace validators for the given URLs."""
        ...


class FetchState:
    """Validators for one source during a run; only the changed ones are written back."""

    def __init__(self, entries: dict[str, Validators]) -> None:
        self._entries = entries
        self._changed: dict[str, Validators] = {}

    def get(self, url: str) -> Validators | None:
        """Validators from the last run for this URL, if any."""
        return self._entries.get(url)

    def set(self, url: str, validators: Validators) -> None:
        """Remember validators for this URL until they are saved."""
        if self._entries.get(url) != validators:
            self._changed[url] = validators
        self._entries[url] = validators

    @property
    def changed(self) -> dict[str, Validators]:
        """Validators set during this run that differ from what was loaded."""
        return dict(self._changed)
