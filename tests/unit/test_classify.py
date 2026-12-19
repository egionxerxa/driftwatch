"""Tests for response classification."""

import httpx
import pytest

from driftwatch.fetch.classify import classify, header_value
from driftwatch.models import FetchOutcome

HTML = {"Content-Type": "text/html; charset=utf-8"}
NORMAL_PAGE = "<html><body><h1>Jobs</h1><p>Backend engineer</p></body></html>"


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (200, FetchOutcome.OK),
        (204, FetchOutcome.OK),
        (304, FetchOutcome.NOT_MODIFIED),
        (403, FetchOutcome.BLOCKED),
        (404, FetchOutcome.NOT_FOUND),
        (410, FetchOutcome.NOT_FOUND),
        (429, FetchOutcome.RATE_LIMITED),
        (500, FetchOutcome.SERVER_ERROR),
        (502, FetchOutcome.SERVER_ERROR),
        (503, FetchOutcome.SERVER_ERROR),
        (504, FetchOutcome.SERVER_ERROR),
        (400, FetchOutcome.UNEXPECTED_STATUS),
        (401, FetchOutcome.UNEXPECTED_STATUS),
        (405, FetchOutcome.UNEXPECTED_STATUS),
        (451, FetchOutcome.UNEXPECTED_STATUS),
        (302, FetchOutcome.UNEXPECTED_STATUS),
    ],
)
def test_status_mapping(status_code: int, expected: FetchOutcome) -> None:
    assert classify(status_code, HTML, NORMAL_PAGE) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<p>Please complete the CAPTCHA to continue</p>", FetchOutcome.CAPTCHA),
        ("<div class='g-recaptcha'></div>", FetchOutcome.CAPTCHA),
        ("<h1>Verify you are human</h1>", FetchOutcome.CAPTCHA),
        ("<h1>Are you a robot?</h1>", FetchOutcome.CAPTCHA),
        ("<h1>Access Denied</h1><p>Reference #18.abc</p>", FetchOutcome.BLOCKED),
        ("<p>Request blocked.</p>", FetchOutcome.BLOCKED),
    ],
)
def test_block_pages_returned_with_200(body: str, expected: FetchOutcome) -> None:
    assert classify(200, HTML, body) == expected


def test_captcha_wins_over_access_denied_when_both_appear() -> None:
    body = "<h1>Access denied</h1><p>Solve the captcha</p>"
    assert classify(200, HTML, body) == FetchOutcome.CAPTCHA


def test_captcha_page_with_403_is_captcha() -> None:
    assert classify(403, HTML, "<p>verify you are human</p>") == FetchOutcome.CAPTCHA


def test_markers_ignored_for_non_text_content() -> None:
    assert classify(200, {"Content-Type": "application/pdf"}, "captcha") == FetchOutcome.OK


def test_markers_ignored_without_content_type() -> None:
    assert classify(200, {}, "access denied") == FetchOutcome.OK


def test_markers_not_checked_on_404() -> None:
    assert classify(404, HTML, "access denied") == FetchOutcome.NOT_FOUND


def test_plain_text_is_scanned() -> None:
    assert classify(200, {"content-type": "text/plain"}, "Access denied") == FetchOutcome.BLOCKED


def test_header_value_is_case_insensitive() -> None:
    assert header_value({"ETag": '"abc"'}, "etag") == '"abc"'
    assert header_value(httpx.Headers({"etag": '"abc"'}), "ETag") == '"abc"'
    assert header_value({}, "etag") is None
