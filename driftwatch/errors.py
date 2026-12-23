"""Explicit exception types so callers can tell failures apart."""


class DriftwatchError(Exception):
    """Base class for every error Driftwatch raises on purpose."""


class ConfigError(DriftwatchError):
    """A source config or setting is missing or invalid."""


class SourceNotFoundError(ConfigError):
    """No YAML config exists for the requested source name."""


class StorageError(DriftwatchError):
    """Raw data or fetch state could not be read or written."""


class ExtractionError(DriftwatchError):
    """A raw page could not be decoded or parsed."""


class ModelError(DriftwatchError):
    """The local model can't be used at all, so asking it again won't help."""
