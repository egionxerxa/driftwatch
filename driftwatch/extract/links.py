"""Finding the pages a list links to, for sources with a follow block."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Self
from urllib.parse import quote, urldefrag, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from selectolax.lexbor import LexborHTMLParser

from driftwatch.errors import ExtractionError
from driftwatch.extract.html import base_url, decode_html
from driftwatch.extract.json_page import load_json
from driftwatch.extract.json_path import find, kind, parse_item_path
from driftwatch.extract.page import check_content_type, decode_body
from driftwatch.extract.spec import check_selector
from driftwatch.extract.validate import parse_url
from driftwatch.models import RawDocument
from driftwatch.store.blobs import BlobStore

PLACEHOLDER = "{}"


class FollowConfig(BaseModel):
    """Where a list page keeps its links, and how many of them to fetch.

    HTML lists use selector and attr, JSON lists use path. url builds the link from an ID.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    selector: str | None = None
    attr: str = Field(default="href", min_length=1)
    path: str | None = None
    url: str | None = None
    max_pages: int = Field(ge=1, le=1000)

    @field_validator("selector")
    @classmethod
    def _valid_selector(cls, selector: str | None) -> str | None:
        return None if selector is None else check_selector(selector)

    @field_validator("path")
    @classmethod
    def _valid_path(cls, path: str | None) -> str | None:
        if path is not None:
            parse_item_path(path)
        return path

    @field_validator("url")
    @classmethod
    def _valid_url_template(cls, url: str | None) -> str | None:
        if url is not None:
            if url.count(PLACEHOLDER) != 1:
                raise ValueError("must contain {} exactly once, where the ID goes")
            host = urlsplit(url).netloc
            if not url.startswith(("http://", "https://")) or not host or PLACEHOLDER in host:
                raise ValueError("must be a full http(s) URL with {} after the host")
        return url

    @model_validator(mode="after")
    def _one_page_format(self) -> Self:
        if (self.selector is None) == (self.path is None):
            raise ValueError("set either selector (HTML list) or path (JSON list)")
        if self.is_json and "attr" in self.model_fields_set:
            raise ValueError("attr is only for HTML lists")
        return self

    @property
    def is_json(self) -> bool:
        """Whether the list pages are JSON instead of HTML."""
        return self.path is not None


@dataclass
class Links:
    """The pages to fetch, in list order, and what was left out or went wrong."""

    urls: list[str] = field(default_factory=list)
    over_limit: int = 0
    offsite: int = 0
    problems: list[tuple[str, str]] = field(default_factory=list)


def collect_links(lists: Iterable[RawDocument], blobs: BlobStore, follow: FollowConfig) -> Links:
    """Unique links to the list's own host, cut off at max_pages across all lists."""
    links = Links()
    documents = list(lists)
    list_urls = {document.url for document in documents}
    found: dict[str, None] = {}
    offsite: set[str] = set()
    for document in documents:
        try:
            values, base = _read_values(document, blobs.get(document.blob_key), follow)
        except ExtractionError as exc:
            links.problems.append((document.url, str(exc)))
            continue
        usable = 0
        for value in values:
            try:
                url = _build_url(value, base, follow)
            except ValueError as exc:
                links.problems.append((document.url, f"unusable link: {exc}"))
                continue
            if urlsplit(url).hostname != urlsplit(document.url).hostname:
                offsite.add(url)
            elif url not in list_urls:
                usable += 1
                found[url] = None
        if not usable:
            links.problems.append((document.url, "no links to follow were found"))
    links.urls = list(found)[: follow.max_pages]
    links.over_limit = len(found) - len(links.urls)
    links.offsite = len(offsite)
    return links


def _read_values(
    document: RawDocument, body: bytes, follow: FollowConfig
) -> tuple[list[object], str]:
    """Every raw link or ID on a list page, and the URL relative links resolve against."""
    check_content_type(document.content_type, follow.is_json)
    if follow.path is not None:
        data = load_json(decode_body(body, document.content_type))
        try:
            return find(data, parse_item_path(follow.path)), document.page_url
        except ValueError as exc:
            raise ExtractionError(f"follow path {follow.path!r}: {exc}") from exc
    tree = LexborHTMLParser(decode_html(body, document.content_type))
    nodes = tree.css(follow.selector or "")
    return [node.attributes.get(follow.attr) for node in nodes], base_url(tree, document.page_url)


def _build_url(value: object, base: str, follow: FollowConfig) -> str:
    """Resolve a link, or put an ID into the template, encoded so it can't change the path."""
    if not isinstance(value, str):
        raise ValueError(f"expected text or a number, found {kind(value)}")
    text = " ".join(value.split())
    if not text or text in (".", ".."):
        raise ValueError(f"{text!r} is not a link")
    if follow.url is not None:
        text = follow.url.replace(PLACEHOLDER, quote(text, safe=""))
    url = urldefrag(parse_url(text, base)).url
    try:
        httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise ValueError(f"{text!r} is not a valid URL: {exc}") from exc
    return url
