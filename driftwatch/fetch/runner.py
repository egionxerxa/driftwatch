"""Runs one fetch of a source: fetch every URL, store raw bodies, report counts."""

import asyncio
import random
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from driftwatch.config import SourceConfig
from driftwatch.fetch.client import HttpFetcher, build_client
from driftwatch.fetch.ratelimit import Clock, Sleep
from driftwatch.models import FetchOutcome, FetchResult, RawDocument
from driftwatch.store.blobs import BlobStore, LocalBlobStore, RawIndex, save_raw
from driftwatch.store.state import FetchState, StateStore, Validators

SUCCESS_OUTCOMES = frozenset({FetchOutcome.OK, FetchOutcome.NOT_MODIFIED, FetchOutcome.NOT_FOUND})


@dataclass
class FetchSummary:
    """Counts for one run, used for the CLI summary and the exit code."""

    source: str
    counts: Counter[FetchOutcome] = field(default_factory=Counter)
    stored_new: int = 0
    duplicates: int = 0

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def succeeded(self) -> bool:
        """True only if every URL ended in ok, not_modified or not_found."""
        return all(outcome in SUCCESS_OUTCOMES for outcome in self.counts)


class _Run:
    """The storage side of one run: blobs, index and validator state."""

    def __init__(
        self, config: SourceConfig, data_dir: Path, state: FetchState, run_id: str
    ) -> None:
        self.config = config
        self.run_id = run_id
        self.store: BlobStore = LocalBlobStore(data_dir)
        self.index = RawIndex(data_dir, config.name)
        self.latest = self.index.latest()
        self.state = state
        self.summary = FetchSummary(config.name)

    def validators_for(self, url: str) -> Validators | None:
        """Previous validators, but only if we still have the raw copy they describe."""
        return self.state.get(url) if self.stored_copy(url) else None

    def stored_copy(self, url: str) -> RawDocument | None:
        """The newest raw copy of a URL, if the saved validators describe exactly that copy."""
        document = self.latest.get(url)
        validators = self.state.get(url)
        if document is None or validators is None or validators.blob_key != document.blob_key:
            return None
        return document if self.store.exists(document.blob_key) else None

    def record(self, result: FetchResult) -> None:
        """Count the outcome, then store a new body or confirm the copy we have."""
        self.summary.counts[result.outcome] += 1
        if result.outcome is FetchOutcome.OK and result.body is not None:
            self.save_body(result, result.body)
        elif result.outcome is FetchOutcome.NOT_MODIFIED:
            self.confirm(result)

    def confirm(self, result: FetchResult) -> None:
        """Index the stored copy again, since a 304 means it is current as of now."""
        document = self.stored_copy(result.url)
        if document is not None:
            update = {
                "final_url": result.final_url,
                "fetched_at": result.fetched_at,
                "run_id": self.run_id,
            }
            self.index.append(document.model_copy(update=update))

    def save_body(self, result: FetchResult, body: bytes) -> None:
        """Store and index a downloaded page and remember its validators."""
        document, is_new = save_raw(
            self.store,
            self.config.name,
            result.url,
            body,
            result.content_type,
            result.fetched_at,
            final_url=result.final_url,
            run_id=self.run_id,
        )
        self.index.append(document)
        self.state.set(
            result.url,
            Validators(
                etag=result.etag,
                last_modified=result.last_modified,
                blob_key=document.blob_key,
            ),
        )
        if is_new:
            self.summary.stored_new += 1
        else:
            self.summary.duplicates += 1


async def run_fetch(
    config: SourceConfig,
    data_dir: Path,
    state_store: StateStore,
    *,
    run_id: str | None = None,
    limit: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = time.monotonic,
    sleep: Sleep = asyncio.sleep,
    rng: random.Random | None = None,
) -> FetchSummary:
    """Fetch the source's URLs concurrently, store results, and save state at the end."""
    state = FetchState(state_store.load_validators(config.name))
    run = _Run(config, data_dir, state, run_id or uuid.uuid4().hex)
    urls = [str(url) for url in config.urls][:limit]
    async with build_client(config, transport) as client:
        fetcher = HttpFetcher(config, client, clock=clock, sleep=sleep, rng=rng)

        async def fetch_and_record(url: str) -> None:
            run.record(await fetcher.fetch(url, run.validators_for(url)))

        await asyncio.gather(*(fetch_and_record(url) for url in urls))
    state_store.save_validators(config.name, run.state.changed)
    return run.summary
