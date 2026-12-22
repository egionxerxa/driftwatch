"""Data models shared across fetching and storage."""

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class FetchOutcome(StrEnum):
    """What happened when we tried to fetch one URL."""

    OK = "ok"
    NOT_MODIFIED = "not_modified"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    BLOCKED = "blocked"
    CAPTCHA = "captcha"
    SERVER_ERROR = "server_error"
    NETWORK_ERROR = "network_error"
    DISALLOWED_BY_ROBOTS = "disallowed_by_robots"
    SKIPPED = "skipped"
    UNEXPECTED_STATUS = "unexpected_status"


class FetchResult(BaseModel):
    """The full record of one fetch attempt sequence for one URL.

    attempt_count is 0 when the URL was never requested (robots or skipped domain).
    """

    model_config = ConfigDict(frozen=True)

    url: str
    final_url: str
    status_code: int | None = None
    outcome: FetchOutcome
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    retry_after_seconds: float | None = Field(default=None, ge=0)
    attempt_count: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)
    fetched_at: AwareDatetime
    body: bytes | None = None


class RawDocument(BaseModel):
    """One raw page as seen by one fetch run, as written to index.jsonl.

    fetched_at is when the server last sent or confirmed this content, and final_url is
    where redirects ended. Lines written before final_url or run_id existed load as None.
    """

    model_config = ConfigDict(frozen=True)

    source: str
    url: str
    final_url: str | None = None
    content_type: str | None
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    blob_key: str
    size_bytes: int = Field(ge=0)
    fetched_at: AwareDatetime
    run_id: str | None = None

    @property
    def page_url(self) -> str:
        """The URL relative links on this page resolve against."""
        return self.final_url or self.url
