"""Content-addressed storage for raw responses, plus a per-source index."""

import hashlib
import os
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Protocol

from pydantic import ValidationError

from driftwatch.errors import StorageError
from driftwatch.models import RawDocument

EXTENSIONS = {
    "text/html": "html",
    "application/xhtml+xml": "html",
    "application/json": "json",
    "application/xml": "xml",
    "text/xml": "xml",
    "application/pdf": "pdf",
    "text/plain": "txt",
}


class BlobStore(Protocol):
    """Anything that can store bytes under a key: local disk now, cloud storage later."""

    def put(self, key: str, data: bytes, content_type: str | None) -> bool:
        """Store data under key; return False if the key already existed."""
        ...

    def get(self, key: str) -> bytes:
        """Return the bytes stored under key."""
        ...

    def exists(self, key: str) -> bool:
        """True if something is stored under key."""
        ...


class LocalBlobStore:
    """A BlobStore that keeps each blob as a file under a root directory."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def put(self, key: str, data: bytes, content_type: str | None) -> bool:
        """Write via a temp file and rename, so a crash never leaves a half-written blob."""
        path = self._path(key)
        if path.exists():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(f"{path.name}.tmp")
        try:
            temp_path.write_bytes(data)
            os.replace(temp_path, path)
        except OSError as exc:
            raise StorageError(f"could not write blob {key}: {exc}") from exc
        return True

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except OSError as exc:
            raise StorageError(f"could not read blob {key}: {exc}") from exc

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def _path(self, key: str) -> Path:
        """Map a key to a file, refusing keys that could escape the root directory."""
        parts = PurePosixPath(key).parts
        if not parts or key.startswith("/") or ".." in parts or "\\" in key or ":" in key:
            raise StorageError(f"invalid blob key {key!r}")
        return self._root.joinpath(*parts)


def sha256_hex(data: bytes) -> str:
    """Hex SHA-256 of the data; this is the blob's identity."""
    return hashlib.sha256(data).hexdigest()


def extension_for(content_type: str | None) -> str:
    """File extension for a Content-Type header, ignoring parameters like charset."""
    if content_type is None:
        return "bin"
    media_type = content_type.split(";")[0].strip().lower()
    return EXTENSIONS.get(media_type, "bin")


def blob_key(source: str, sha256: str, content_type: str | None) -> str:
    """Content-addressed key: raw/{source}/{sha256[:2]}/{sha256}.{ext}."""
    return f"raw/{source}/{sha256[:2]}/{sha256}.{extension_for(content_type)}"


def save_raw(
    store: BlobStore,
    source: str,
    url: str,
    body: bytes,
    content_type: str | None,
    fetched_at: datetime,
    final_url: str | None = None,
    run_id: str | None = None,
) -> tuple[RawDocument, bool]:
    """Store a response body once per unique content; return its record and whether it was new."""
    digest = sha256_hex(body)
    key = blob_key(source, digest, content_type)
    is_new = store.put(key, body, content_type)
    document = RawDocument(
        source=source,
        url=url,
        final_url=final_url,
        content_type=content_type,
        sha256=digest,
        blob_key=key,
        size_bytes=len(body),
        fetched_at=fetched_at,
        run_id=run_id,
    )
    return document, is_new


class RawIndex:
    """Append-only JSON Lines file of every page downloaded or confirmed for one source."""

    def __init__(self, data_dir: Path, source: str) -> None:
        self.path = data_dir / "raw" / source / "index.jsonl"

    def append(self, document: RawDocument) -> None:
        """Add one line for a fetched URL."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open("a", encoding="utf-8") as file:
                file.write(document.model_dump_json() + "\n")
        except OSError as exc:
            raise StorageError(f"could not append to {self.path}: {exc}") from exc

    def read(self) -> list[RawDocument]:
        """All documents in the index, oldest first."""
        if not self.path.exists():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
            return [RawDocument.model_validate_json(line) for line in lines if line]
        except (OSError, ValidationError) as exc:
            raise StorageError(f"could not read raw index {self.path}: {exc}") from exc

    def latest(self) -> dict[str, RawDocument]:
        """The newest document for each URL."""
        return {document.url: document for document in self.read()}
