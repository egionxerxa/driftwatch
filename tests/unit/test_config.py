"""Tests for source config loading, validation and settings."""

from pathlib import Path

import pytest

from driftwatch.config import Settings, list_sources, load_source
from driftwatch.errors import ConfigError, SourceNotFoundError

REPO_SOURCES = Path(__file__).parents[2] / "sources"

VALID_YAML = """\
name: demo
user_agent: "TestBot/1.0"
urls:
  - https://example.com/a
"""


def write_source(directory: Path, name: str, text: str) -> None:
    (directory / f"{name}.yaml").write_text(text, encoding="utf-8")


def test_example_source_loads() -> None:
    config = load_source("example_site", REPO_SOURCES)
    assert config.name == "example_site"
    assert config.fetch.respect_robots is True


def test_defaults_are_applied(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", VALID_YAML)
    config = load_source("demo", tmp_path)
    assert config.fetch.min_interval_seconds == 1.0
    assert config.fetch.max_retries == 4
    assert str(config.urls[0]) == "https://example.com/a"


def test_missing_source_raises_not_found(tmp_path: Path) -> None:
    with pytest.raises(SourceNotFoundError, match="nope"):
        load_source("nope", tmp_path)


def test_invalid_yaml_names_the_file(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", "name: demo\nurls: [unclosed\n")
    with pytest.raises(ConfigError, match=r"demo\.yaml: invalid YAML"):
        load_source("demo", tmp_path)


def test_repeated_key_is_rejected_instead_of_keeping_the_last(tmp_path: Path) -> None:
    text = "extract:\n  fields:\n    rating:\n      map:\n        Three: 3\n        Three: 4\n"
    write_source(tmp_path, "demo", text)
    with pytest.raises(ConfigError, match=r"duplicate key 'Three'[\s\S]*line 6"):
        load_source("demo", tmp_path)


def test_top_level_must_be_a_mapping(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", "- just\n- a list\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_source("demo", tmp_path)


def test_bad_field_is_named_in_the_error(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", VALID_YAML + "fetch:\n  max_concurrency: 0\n")
    with pytest.raises(ConfigError, match=r"fetch\.max_concurrency"):
        load_source("demo", tmp_path)


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", VALID_YAML + "fetch:\n  max_retry: 3\n")
    with pytest.raises(ConfigError, match=r"fetch\.max_retry"):
        load_source("demo", tmp_path)


def test_invalid_url_is_rejected(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", 'name: demo\nuser_agent: "T"\nurls:\n  - not-a-url\n')
    with pytest.raises(ConfigError, match=r"urls\.0"):
        load_source("demo", tmp_path)


def test_duplicate_urls_are_rejected(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", VALID_YAML + "  - https://example.com/a\n")
    with pytest.raises(ConfigError, match="duplicate URL"):
        load_source("demo", tmp_path)


def test_name_must_match_file_name(tmp_path: Path) -> None:
    write_source(tmp_path, "other", VALID_YAML)
    with pytest.raises(ConfigError, match="name is 'demo'"):
        load_source("other", tmp_path)


def test_robots_off_rejected_for_remote_hosts(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", VALID_YAML + "fetch:\n  respect_robots: false\n")
    with pytest.raises(ConfigError, match="respect_robots"):
        load_source("demo", tmp_path)


def test_robots_off_allowed_for_local_hosts(tmp_path: Path) -> None:
    text = (
        'name: demo\nuser_agent: "T"\nurls:\n'
        "  - http://localhost:8000/\n  - http://127.0.0.1/page\n"
        "fetch:\n  respect_robots: false\n"
    )
    write_source(tmp_path, "demo", text)
    assert load_source("demo", tmp_path).fetch.respect_robots is False


def test_extract_block_is_optional(tmp_path: Path) -> None:
    write_source(tmp_path, "demo", VALID_YAML)
    assert load_source("demo", tmp_path).extract is None


def test_extract_block_errors_name_the_field(tmp_path: Path) -> None:
    text = VALID_YAML + (
        "extract:\n"
        "  item_selector: li\n"
        "  key: [title]\n"
        "  fields:\n"
        "    title:\n"
        "      selector: 'a['\n"
    )
    write_source(tmp_path, "demo", text)
    with pytest.raises(ConfigError, match=r"extract\.fields\.title\.selector"):
        load_source("demo", tmp_path)


def test_list_sources_is_sorted(tmp_path: Path) -> None:
    write_source(tmp_path, "zeta", VALID_YAML.replace("demo", "zeta"))
    write_source(tmp_path, "alpha", VALID_YAML.replace("demo", "alpha"))
    assert [config.name for config in list_sources(tmp_path)] == ["alpha", "zeta"]


def test_settings_defaults() -> None:
    settings = Settings.from_env({})
    assert settings.data_dir == Path("data")
    assert settings.log_level == "INFO"


def test_settings_read_from_env() -> None:
    env = {"DRIFTWATCH_DATA_DIR": "/tmp/dw", "DRIFTWATCH_LOG_LEVEL": "debug"}
    settings = Settings.from_env(env)
    assert settings.data_dir == Path("/tmp/dw")
    assert settings.log_level == "DEBUG"


def test_settings_reject_unknown_log_level() -> None:
    with pytest.raises(ConfigError, match="log_level"):
        Settings.from_env({"DRIFTWATCH_LOG_LEVEL": "loud"})


def test_mongo_settings_default_to_localhost() -> None:
    settings = Settings.from_env({})
    assert settings.mongo_uri == "mongodb://localhost:27017"
    assert settings.mongo_db == "driftwatch"


def test_mongo_settings_read_from_env() -> None:
    env = {"DRIFTWATCH_MONGO_URI": "mongodb://db:27017", "DRIFTWATCH_MONGO_DB": "dw_test"}
    settings = Settings.from_env(env)
    assert (settings.mongo_uri, settings.mongo_db) == ("mongodb://db:27017", "dw_test")


def test_mongo_db_name_is_checked() -> None:
    with pytest.raises(ConfigError, match="mongo_db"):
        Settings.from_env({"DRIFTWATCH_MONGO_DB": "bad name"})
