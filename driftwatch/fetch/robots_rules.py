"""Parsing robots.txt and matching URLs against it, following RFC 9309."""

import math
import re
import string
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

PERCENT_ENCODED = re.compile(r"%[0-9A-Fa-f]{2}")
UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
ANY_AGENT = "*"


@dataclass(frozen=True)
class Rule:
    """One Allow or Disallow line."""

    allow: bool
    pattern: str


@dataclass
class RobotsRules:
    """The rules and Crawl-delay that apply to one user agent."""

    rules: list[Rule] = field(default_factory=list)
    crawl_delay: float | None = None

    def allows(self, url: str) -> bool:
        """The longest matching pattern decides; Allow wins a tie, and no match means allowed."""
        parts = urlsplit(url)
        path = normalize((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        matching = [rule for rule in self.rules if matches(rule.pattern, path)]
        if not matching:
            return True
        return max(matching, key=lambda rule: (len(rule.pattern), rule.allow)).allow


def parse_robots(text: str, user_agent: str) -> RobotsRules:
    """The groups naming our agent, merged; the '*' groups only if none does."""
    groups: dict[str, RobotsRules] = {}
    agents: list[str] = []
    in_rules = False
    for name, value in _read_lines(text):
        if name == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(product_token(value))
            groups.setdefault(agents[-1], RobotsRules())
        elif name in ("allow", "disallow", "crawl-delay"):
            in_rules = True
            for agent in agents:
                _add_line(groups[agent], name, value)
    ours = groups.get(product_token(user_agent))
    return ours or groups.get(ANY_AGENT) or RobotsRules()


def product_token(user_agent: str) -> str:
    """The name rules are matched on: 'DriftwatchBot/0.3 (+https://...)' -> 'driftwatchbot'."""
    return re.split(r"[/\s]", user_agent.strip(), maxsplit=1)[0].lower()


def matches(pattern: str, path: str) -> bool:
    """Match from the start of the path; '*' is any text and a final '$' is the end.

    Searching piece by piece instead of building a regex keeps hostile patterns cheap.
    """
    anchored = pattern.endswith("$")
    first, *rest = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not anchored or position == len(path)
    *middle, last = rest
    for piece in middle:
        found = path.find(piece, position)
        if found == -1:
            return False
        position = found + len(piece)
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= position
    return path.find(last, position) != -1


def normalize(path: str) -> str:
    """One spelling per path, so '/caf\u00e9' equals '/caf%C3%A9' and '/%7Eme' equals '/~me'."""
    encoded = quote(path, safe=string.punctuation)
    return PERCENT_ENCODED.sub(_decode_unreserved, encoded)


def _decode_unreserved(match: re.Match[str]) -> str:
    """Decode characters that never need encoding; others, like %2F, keep their meaning."""
    char = chr(int(match.group()[1:], 16))
    return char if char in UNRESERVED else match.group().upper()


def _read_lines(text: str) -> list[tuple[str, str]]:
    """Every 'name: value' line, without comments."""
    lines = []
    for line in text.removeprefix("\ufeff").splitlines():
        name, separator, value = line.partition("#")[0].partition(":")
        if separator:
            lines.append((name.strip().lower(), value.strip()))
    return lines


def _add_line(group: RobotsRules, name: str, value: str) -> None:
    """Add one line to a group; an empty Allow or Disallow has no effect."""
    if name == "crawl-delay":
        delay = _parse_delay(value)
        if delay is not None:
            group.crawl_delay = max(delay, group.crawl_delay or 0.0)
    elif value:
        group.rules.append(Rule(name == "allow", normalize(value)))


def _parse_delay(value: str) -> float | None:
    """Seconds as a finite, non-negative number, or None if the line makes no sense."""
    try:
        delay = float(value)
    except ValueError:
        return None
    return delay if math.isfinite(delay) and delay >= 0 else None
