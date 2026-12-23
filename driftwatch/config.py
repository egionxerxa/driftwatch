"""Source configs and runtime settings, validated with pydantic."""

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationError,
    field_validator,
    model_validator,
)
from yaml.composer import ComposerError

from driftwatch.errors import ConfigError, SourceNotFoundError
from driftwatch.extract.links import FollowConfig
from driftwatch.extract.spec import FIELD_NAME, ExtractConfig
from driftwatch.facts.spec import FactSpec

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})


class UniqueKeyLoader(yaml.SafeLoader):
    """Rejects repeated keys, because PyYAML would silently keep only the last one."""

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        node = super().compose_mapping_node(anchor)
        seen: set[tuple[str, str]] = set()
        for key, _ in node.value:
            if isinstance(key, yaml.ScalarNode):
                if (key.tag, key.value) in seen:
                    raise ComposerError(
                        None, None, f"found duplicate key {key.value!r}", key.start_mark
                    )
                seen.add((key.tag, key.value))
        return node


class FetchConfig(BaseModel):
    """How politely and persistently to fetch a source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_interval_seconds: float = Field(default=1.0, ge=0)
    max_concurrency: int = Field(default=4, ge=1, le=32)
    timeout_seconds: float = Field(default=20.0, gt=0)
    max_retries: int = Field(default=4, ge=0, le=10)
    respect_robots: bool = True


class SourceConfig(BaseModel):
    """One website described in a YAML file under sources/."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9_]+$")
    description: str = ""
    user_agent: str = Field(min_length=1)
    urls: tuple[HttpUrl, ...] = Field(min_length=1)
    fetch: FetchConfig = FetchConfig()
    follow: FollowConfig | None = None
    extract: ExtractConfig | None = None
    facts: dict[str, FactSpec] | None = Field(default=None, min_length=1)

    @field_validator("urls")
    @classmethod
    def _reject_duplicate_urls(cls, urls: tuple[HttpUrl, ...]) -> tuple[HttpUrl, ...]:
        """Duplicates would be fetched twice and skew the run counts."""
        seen: set[str] = set()
        for url in urls:
            if str(url) in seen:
                raise ValueError(f"duplicate URL {url}")
            seen.add(str(url))
        return urls

    @field_validator("facts")
    @classmethod
    def _valid_fact_names(cls, facts: dict[str, FactSpec] | None) -> dict[str, FactSpec] | None:
        bad = [name for name in facts or {} if not re.fullmatch(FIELD_NAME, name)]
        if bad:
            raise ValueError(f"fact names must match {FIELD_NAME}: {', '.join(bad)}")
        return facts

    @model_validator(mode="after")
    def _facts_need_pdf_text(self) -> Self:
        """Facts are read from PDFs, so without extract.pdf there is nothing to read."""
        if self.facts is not None and (self.extract is None or self.extract.pdf is None):
            raise ValueError("facts needs extract.pdf")
        return self

    @model_validator(mode="after")
    def _robots_off_only_for_local_hosts(self) -> Self:
        """Ignoring robots.txt is only acceptable against our own local test servers."""
        if self.fetch.respect_robots:
            return self
        remote = [str(url) for url in self.urls if url.host not in LOCAL_HOSTS]
        if remote:
            raise ValueError(
                "fetch.respect_robots: false is only allowed for localhost or 127.0.0.1, "
                f"but these URLs are remote: {', '.join(remote)}"
            )
        return self


class Settings(BaseModel):
    """Runtime settings read from DRIFTWATCH_* environment variables."""

    model_config = ConfigDict(frozen=True)

    data_dir: Path = Path("data")
    log_level: str = "INFO"
    mongo_uri: str = Field(default="mongodb://localhost:27017", min_length=1)
    mongo_db: str = Field(default="driftwatch", pattern=r"^[A-Za-z0-9_-]+$")
    ollama_url: str = Field(default="http://localhost:11434", min_length=1)
    ollama_model: str = Field(default="qwen3:1.7b", min_length=1)

    @field_validator("log_level")
    @classmethod
    def _known_log_level(cls, value: str) -> str:
        if value.upper() not in logging.getLevelNamesMapping():
            raise ValueError(f"unknown log level {value!r}")
        return value.upper()

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        """Build settings from an environment mapping, usually os.environ."""
        values = {
            name: environ[f"DRIFTWATCH_{name.upper()}"]
            for name in cls.model_fields
            if f"DRIFTWATCH_{name.upper()}" in environ
        }
        try:
            return cls.model_validate(values)
        except ValidationError as exc:
            raise ConfigError(format_validation_error("environment", exc)) from exc


def load_source(name: str, sources_dir: Path) -> SourceConfig:
    """Load and validate sources/{name}.yaml."""
    path = sources_dir / f"{name}.yaml"
    if not path.is_file():
        raise SourceNotFoundError(f"no source named {name!r} (looked for {path})")
    config = load_source_file(path)
    if config.name != name:
        raise ConfigError(f"{path}: name is {config.name!r} but the file is named {name!r}")
    return config


def list_sources(sources_dir: Path) -> list[SourceConfig]:
    """Load every YAML config in sources_dir, sorted by file name."""
    return [load_source_file(path) for path in sorted(sources_dir.glob("*.yaml"))]


def load_source_file(path: Path) -> SourceConfig:
    """Parse one YAML file into a SourceConfig, or raise ConfigError naming the problem."""
    data = read_yaml_mapping(path)
    try:
        return SourceConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(str(path), exc)) from exc


def read_yaml_mapping(path: Path) -> dict[str, Any]:
    """Read a YAML file whose top level must be a mapping."""
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping of fields at the top level")
    return data


def format_validation_error(origin: str, exc: ValidationError) -> str:
    """Turn a pydantic error into lines like 'origin: fetch.max_retries: <reason>'."""
    lines = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"]) or "(config)"
        lines.append(f"{origin}: {field}: {error['msg']}")
    return "\n".join(lines)
