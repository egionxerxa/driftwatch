"""Logging setup that writes one key=value line per event."""

import logging
import sys

from driftwatch.errors import ConfigError

LOG_FORMAT = "%(asctime)s level=%(levelname)s logger=%(name)s %(message)s"


def setup_logging(level: str = "INFO") -> None:
    """Send Driftwatch logs to stderr, keeping stdout free for the CLI summary."""
    numeric_level = logging.getLevelNamesMapping().get(level.upper())
    if numeric_level is None:
        raise ConfigError(f"DRIFTWATCH_LOG_LEVEL: unknown log level {level!r}")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logger = logging.getLogger("driftwatch")
    logger.handlers = [handler]
    logger.setLevel(numeric_level)


def kv(event: str, **fields: object) -> str:
    """Render an event and its fields as 'event=name key=value ...'."""
    parts = [f"event={event}"]
    parts.extend(f"{key}={_format_value(value)}" for key, value in fields.items())
    return " ".join(parts)


def _format_value(value: object) -> str:
    """Quote values containing spaces, quotes or '=' so each line stays parseable."""
    text = str(value)
    if text and not any(char in text for char in ' "='):
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'
