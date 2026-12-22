"""The extract block of a source config: which items to find and which fields to read."""

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from selectolax.lexbor import LexborHTMLParser, SelectolaxError

FIELD_NAME = r"^[a-z][a-z0-9_]*$"
NUMERIC_TYPES = frozenset({"int", "decimal"})

_EMPTY_TREE = LexborHTMLParser("<html></html>")


class FieldType(StrEnum):
    """What a field's text is converted to before validation."""

    STRING = "string"
    INT = "int"
    DECIMAL = "decimal"
    URL = "url"
    DATE = "date"


def check_selector(selector: str) -> str:
    """Reject CSS selectors the parser can't compile, so drift is never a typo."""
    try:
        _EMPTY_TREE.css(selector)
    except SelectolaxError as exc:
        raise ValueError(f"invalid CSS selector {selector!r}") from exc
    return selector


class FieldSpec(BaseModel):
    """How to read, convert and check one field of an item."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selector: str | None = None
    attr: str | None = Field(default=None, min_length=1)
    type: FieldType = FieldType.STRING
    required: bool = True
    pattern: str | None = None
    min: Decimal | None = None
    max: Decimal | None = None
    date_format: str | None = Field(default=None, min_length=1)

    @field_validator("selector")
    @classmethod
    def _valid_selector(cls, selector: str | None) -> str | None:
        return None if selector is None else check_selector(selector)

    @field_validator("pattern")
    @classmethod
    def _valid_pattern(cls, pattern: str | None) -> str | None:
        if pattern is not None:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid regular expression: {exc}") from exc
        return pattern

    @field_validator("date_format")
    @classmethod
    def _valid_date_format(cls, date_format: str | None) -> str | None:
        """strptime accepts almost anything, so round-trip a known date to catch nonsense."""
        if date_format is not None:
            sample = datetime(2001, 2, 3)
            try:
                parsed = datetime.strptime(sample.strftime(date_format), date_format)
            except ValueError as exc:
                raise ValueError(f"invalid date_format {date_format!r}") from exc
            if parsed.date() != sample.date():
                raise ValueError(f"date_format {date_format!r} does not capture a full date")
        return date_format

    @model_validator(mode="after")
    def _options_match_type(self) -> Self:
        """min/max only make sense for numbers and date_format only for dates."""
        if self.type not in NUMERIC_TYPES and (self.min is not None or self.max is not None):
            raise ValueError(f"min and max are only allowed for int and decimal, not {self.type}")
        if self.type is not FieldType.DATE and self.date_format is not None:
            raise ValueError("date_format is only allowed for type date")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"min {self.min} is greater than max {self.max}")
        return self


class ExtractConfig(BaseModel):
    """Find items with item_selector, then read every field relative to each item."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_selector: str
    key: tuple[str, ...] = Field(min_length=1)
    fields: dict[str, FieldSpec] = Field(min_length=1)
    max_quarantine_ratio: float = Field(default=0.1, ge=0, le=1)
    max_changed_ratio: float = Field(default=0.5, ge=0, le=1)
    max_gone_ratio: float = Field(default=0.5, ge=0, le=1)

    @field_validator("item_selector")
    @classmethod
    def _valid_item_selector(cls, selector: str) -> str:
        return check_selector(selector)

    @field_validator("fields")
    @classmethod
    def _valid_field_names(cls, fields: dict[str, FieldSpec]) -> dict[str, FieldSpec]:
        bad = [name for name in fields if not re.fullmatch(FIELD_NAME, name)]
        if bad:
            raise ValueError(f"field names must match {FIELD_NAME}: {', '.join(bad)}")
        return fields

    @model_validator(mode="after")
    def _key_fields_exist_and_are_required(self) -> Self:
        """A record without its full key can't be stored or compared across runs."""
        for name in self.key:
            spec = self.fields.get(name)
            if spec is None:
                raise ValueError(f"key field {name!r} is not defined in fields")
            if not spec.required:
                raise ValueError(f"key field {name!r} must be required")
        if len(set(self.key)) != len(self.key):
            raise ValueError("key lists the same field twice")
        return self

    def fingerprint(self) -> str:
        """A hash of everything that affects extracted values, ignoring order and limits."""
        settings = self.model_dump(
            mode="json", include={"item_selector", "key", "fields"}, exclude_defaults=True
        )
        return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
