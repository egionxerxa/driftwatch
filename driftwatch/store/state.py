"""Per-URL HTTP validators (ETag, Last-Modified) remembered between runs.

Sprint 1 keeps them in data/state/{source}.json; Sprint 2 moves them to MongoDB.
"""

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from driftwatch.errors import StorageError


class Validators(BaseModel):
    """What we know about the last stored version of a URL."""

    model_config = ConfigDict(frozen=True)

    etag: str | None = None
    last_modified: str | None = None
    blob_key: str | None = None


ENTRIES = TypeAdapter(dict[str, Validators])


class FetchState:
    """A small JSON file mapping each URL to its last validators."""

    def __init__(self, path: Path, entries: dict[str, Validators]) -> None:
        self.path = path
        self._entries = entries

    @classmethod
    def load(cls, data_dir: Path, source: str) -> "FetchState":
        """Read data/state/{source}.json; a missing file means a first run."""
        path = data_dir / "state" / f"{source}.json"
        if not path.exists():
            return cls(path, {})
        try:
            entries = ENTRIES.validate_json(path.read_bytes())
        except (OSError, ValidationError) as exc:
            raise StorageError(f"could not read fetch state {path}: {exc}") from exc
        return cls(path, entries)

    def get(self, url: str) -> Validators | None:
        """Validators from the last run for this URL, if any."""
        return self._entries.get(url)

    def set(self, url: str, validators: Validators) -> None:
        """Remember validators for this URL; written on save()."""
        self._entries[url] = validators

    def save(self) -> None:
        """Write the whole file via a temp file, so a crash never leaves it half-written."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(f"{self.path.name}.tmp")
        try:
            temp_path.write_bytes(ENTRIES.dump_json(self._entries, indent=2))
            os.replace(temp_path, self.path)
        except OSError as exc:
            raise StorageError(f"could not write fetch state {self.path}: {exc}") from exc
