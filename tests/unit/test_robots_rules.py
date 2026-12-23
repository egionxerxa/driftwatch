"""Tests for robots.txt parsing and URL matching."""

import pytest

from driftwatch.fetch.robots_rules import matches, normalize, parse_robots, product_token

AGENT = "DriftwatchBot/0.3 (+https://example.com/bot)"
SITE = "https://example.com"


def allowed(robots: str, path: str) -> bool:
    return parse_robots(robots, AGENT).allows(SITE + path)


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("/", "/anything", True),
        ("/fish", "/fishing/rod", True),
        ("/fish", "/Fish", False),
        ("/fish/", "/fish", False),
        ("/*.json$", "/v0/jobs.json", True),
        ("/*.json$", "/v0/jobs.json?x=1", False),
        ("/*.json$", "/v0/a.json/b.json", True),
        ("/*/media/oembed", "/en/media/oembed?url=x", True),
        ("/*/media/oembed", "/media/oembed", False),
        ("*search*", "/en/search/api", True),
        ("/a$", "/a", True),
        ("/a$", "/ab", False),
        ("/ab*b$", "/ab", False),
        ("/a*", "/a", True),
        ("/a$b", "/a$bc", True),
    ],
)
def test_patterns(pattern: str, path: str, expected: bool) -> None:
    assert matches(pattern, path) is expected


def test_hostile_pattern_is_cheap() -> None:
    assert matches("/" + "*a" * 1000 + "$", "/" + "a" * 5000 + "b") is False


def test_hacker_news_rules_allow_only_json() -> None:
    robots = "User-agent: *\nAllow: /*.json$\nAllow: /*.json?*$\nDisallow: /\n"
    assert allowed(robots, "/v0/jobstories.json") is True
    assert allowed(robots, "/v0/jobstories.json?print=pretty") is True
    assert allowed(robots, "/v0/jobstories") is False


def test_longest_rule_wins_in_any_order_and_allow_wins_a_tie() -> None:
    lines = ["Disallow: /docs", "Allow: /docs/public"]
    for ordered in (lines, lines[::-1]):
        robots = "\n".join(["User-agent: *", *ordered])
        assert allowed(robots, "/docs/public/a") is True
        assert allowed(robots, "/docs/private") is False
    assert allowed("User-agent: *\nDisallow: /page\nAllow: /page", "/page") is True


def test_our_group_replaces_the_general_one() -> None:
    robots = "User-agent: *\nDisallow: /\n\nUser-agent: driftwatchbot\nDisallow: /private\n"
    assert allowed(robots, "/jobs") is True
    assert allowed(robots, "/private") is False


def test_an_empty_group_for_us_still_replaces_the_general_one() -> None:
    robots = "User-agent: *\nDisallow: /\nUser-agent: DriftwatchBot\nDisallow:\n"
    assert allowed(robots, "/jobs") is True


def test_agents_can_share_a_group_and_repeated_groups_are_merged() -> None:
    robots = (
        "User-agent: OtherBot\nUser-agent: DriftwatchBot\nDisallow: /a\n"
        "Sitemap: https://example.com/sitemap.xml\n"
        "User-agent: DriftwatchBot\nDisallow: /b\n"
    )
    assert allowed(robots, "/a") is False
    assert allowed(robots, "/b") is False
    assert allowed(robots, "/c") is True


def test_comments_case_and_byte_order_mark_are_handled() -> None:
    robots = "\ufeffUSER-AGENT: *  # everyone\r\n# Disallow: /open\r\ndisallow: /closed # no\r\n"
    assert allowed(robots, "/closed") is False
    assert allowed(robots, "/open") is True


def test_query_is_part_of_the_match() -> None:
    robots = "User-agent: *\nDisallow: /search?\n"
    assert allowed(robots, "/search?q=x") is False
    assert allowed(robots, "/search") is True


def test_encoded_and_plain_paths_match_the_same_rule() -> None:
    assert normalize("/café") == normalize("/caf%c3%a9") == "/caf%C3%A9"
    assert normalize("/%7Eme") == "/~me"
    assert normalize("/a%2fb") == "/a%2Fb"
    assert allowed("User-agent: *\nDisallow: /café\n", "/caf%C3%A9/menu") is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [("5", 5.0), ("0.5", 0.5), ("soon", None), ("-1", None), ("inf", None), ("", None)],
)
def test_crawl_delay(value: str, expected: float | None) -> None:
    assert parse_robots(f"User-agent: *\nCrawl-delay: {value}\n", AGENT).crawl_delay == expected


def test_product_token() -> None:
    assert product_token(AGENT) == "driftwatchbot"
    assert product_token("*") == "*"
