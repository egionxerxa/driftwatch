"""Runs one fetch of a source: fetch every URL, store raw bodies, report counts."""

import asyncio
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from driftwatch.config import SourceConfig
from driftwatch.fetch.client import HttpFetcher, build_client
from driftwatch.fetch.ratelimit import Clock, Sleep
from driftwatch.models import FetchOutcome, FetchResult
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

    def __init__(self, config: SourceConfig, data_dir: Path, state: FetchState) -> None:
        self.config = config
        self.store: BlobStore = LocalBlobStore(data_dir)
        self.index = RawIndex(data_dir, config.name)
        self.state = state
        self.summary = FetchSummary(config.name)

    def validators_for(self, url: str) -> Validators | None:
        """Previous validators, but only if we still have the raw copy they describe."""
        validators = self.state.get(url)
        if validators is None or validators.blob_key is None:
            return None
        return validators if self.store.exists(validators.blob_key) else None

    def record(self, result: FetchResult) -> None:
        """Count the outcome and store the body of every ok response."""
        self.summary.counts[result.outcome] += 1
        if result.outcome is not FetchOutcome.OK or result.body is None:
            return
        document, is_new = save_raw(
            self.store,
            self.config.name,
            result.url,
            result.body,
            result.content_type,
            result.fetched_at,
            final_url=result.final_url,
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
    limit: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = time.monotonic,
    sleep: Sleep = asyncio.sleep,
    rng: random.Random | None = None,
) -> FetchSummary:
    """Fetch the source's URLs concurrently, store results, and save state at the end."""
    run = _Run(config, data_dir, FetchState(state_store.load_validators(config.name)))
    urls = [str(url) for url in config.urls][:limit]
    async with build_client(config, transport) as client:
        fetcher = HttpFetcher(config, client, clock=clock, sleep=sleep, rng=rng)

        async def fetch_and_record(url: str) -> None:
            run.record(await fetcher.fetch(url, run.validators_for(url)))

        await asyncio.gather(*(fetch_and_record(url) for url in urls))
    state_store.save_validators(config.name, run.state.changed)
    return run.summary
