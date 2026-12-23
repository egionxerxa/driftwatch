"""The extract block of a source config: which items to find and which fields to read."""

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from selectolax.lexbor import LexborHTMLParser, SelectolaxError

from driftwatch.extract.json_path import parse_field_path, parse_item_path

FIELD_NAME = r"^[a-z][a-z0-9_]*$"
UNIX = "unix"
PDF_HASH_FIELD = "pdf_sha256"
NUMERIC_TYPES = frozenset({"int", "decimal"})

_EMPTY_TREE = LexborHTMLParser("<html></html>")


class FieldType(StrEnum):
    """What a field's text is converted to before validation."""

    STRING = "string"
    INT = "int"
    DECIMAL = "decimal"
    URL = "url"
    DATE = "date"


class NumberFormat(StrEnum):
    """How a site writes numbers; each value shows 1234.56 in that format."""

    COMMA_POINT = "1,234.56"
    POINT_COMMA = "1.234,56"

    @property
    def group(self) -> str:
        """The thousands separator."""
        return self.value[1]

    @property
    def point(self) -> str:
        """The decimal separator."""
        return self.value[5]


ValueMap = dict[str, StrictStr | StrictInt | Decimal]
MAPPED_TYPES: dict[FieldType, type] = {
    FieldType.STRING: str,
    FieldType.INT: int,
    FieldType.DECIMAL: Decimal,
}


def check_selector(selector: str) -> str:
    """Reject CSS selectors the parser can't compile, so drift is never a typo."""
    try:
        _EMPTY_TREE.css(selector)
    except SelectolaxError as exc:
        raise ValueError(f"invalid CSS selector {selector!r}") from exc
    return selector


def check_pattern(pattern: str) -> str:
    """Reject regular expressions that don't compile."""
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid regular expression: {exc}") from exc
    return pattern


def check_date_format(date_format: str) -> str:
    """strptime accepts almost anything, so round-trip a known date to catch nonsense."""
    if date_format != UNIX:
        sample = datetime(2001, 2, 3)
        try:
            parsed = datetime.strptime(sample.strftime(date_format), date_format)
        except ValueError as exc:
            raise ValueError(f"invalid date_format {date_format!r}") from exc
        if parsed.date() != sample.date():
            raise ValueError(f"date_format {date_format!r} does not capture a full date")
    return date_format


class FieldSpec(BaseModel):
    """How to read, convert and check one field of an item."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selector: str | None = None
    attr: str | None = Field(default=None, min_length=1)
    path: str | None = None
    type: FieldType = FieldType.STRING
    required: bool = True
    pattern: str | None = None
    min: Decimal | None = None
    max: Decimal | None = None
    date_format: str | None = Field(default=None, min_length=1)
    number_format: NumberFormat | None = None
    map: ValueMap | None = Field(default=None, min_length=1)

    @field_validator("selector")
    @classmethod
    def _valid_selector(cls, selector: str | None) -> str | None:
        return None if selector is None else check_selector(selector)

    @field_validator("path")
    @classmethod
    def _valid_path(cls, path: str | None) -> str | None:
        if path is not None:
            parse_field_path(path)
        return path

    @field_validator("pattern")
    @classmethod
    def _valid_pattern(cls, pattern: str | None) -> str | None:
        return None if pattern is None else check_pattern(pattern)

    @field_validator("date_format")
    @classmethod
    def _valid_date_format(cls, date_format: str | None) -> str | None:
        return None if date_format is None else check_date_format(date_format)

    @field_validator("map")
    @classmethod
    def _map_keys_can_match(cls, mapping: ValueMap | None) -> ValueMap | None:
        """Raw text has its whitespace collapsed, so a key with stray spaces is a typo."""
        for text in mapping or {}:
            if not text or text != " ".join(text.split()):
                raise ValueError(f"{text!r} can never match, check its spaces")
        return mapping

    @field_validator("map")
    @classmethod
    def _map_values_fit_type(
        cls, mapping: ValueMap | None, info: ValidationInfo
    ) -> ValueMap | None:
        """A mapped value is final, so it must already have the field's type."""
        field_type = info.data.get("type")
        if mapping is None or field_type is None:
            return mapping
        if field_type not in MAPPED_TYPES:
            raise ValueError(f"map is only allowed for string, int and decimal, not {field_type}")
        values: ValueMap = {}
        for text, value in mapping.items():
            if field_type is FieldType.DECIMAL and isinstance(value, int):
                value = Decimal(value)
            if not isinstance(value, MAPPED_TYPES[field_type]):
                raise ValueError(f"{text!r} maps to {value}, which doesn't fit type {field_type}")
            values[text] = value
        return values

    @model_validator(mode="after")
    def _options_match_type(self) -> Self:
        """Reject options that would have no effect, since they show a misunderstanding."""
        numeric = self._given("min", "max", "number_format")
        if numeric and self.type not in NUMERIC_TYPES:
            names = ", ".join(numeric)
            raise ValueError(f"{names} only allowed for int and decimal, not {self.type}")
        unused = self._given("pattern", "min", "max", "number_format")
        if unused and self.map is not None:
            raise ValueError(f"map can't be combined with {', '.join(unused)}")
        if self.type is not FieldType.DATE and self.date_format is not None:
            raise ValueError("date_format is only allowed for type date")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"min {self.min} is greater than max {self.max}")
        return self

    def _given(self, *options: str) -> list[str]:
        """Which of these options the config sets."""
        return [name for name in options if getattr(self, name) is not None]


class PdfConfig(BaseModel):
    """Which field links to a PDF whose text is wanted, and how many to download per run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: str
    max_files: int = Field(ge=1, le=1000)
    max_unreadable_ratio: float = Field(default=0.5, ge=0, le=1)


class ExtractConfig(BaseModel):
    """Find the items, then read every field relative to each item.

    HTML pages use item_selector with selector and attr, JSON pages item_path with path.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_selector: str | None = None
    item_path: str | None = None
    key: tuple[str, ...] = Field(min_length=1)
    fields: dict[str, FieldSpec] = Field(min_length=1)
    max_quarantine_ratio: float = Field(default=0.1, ge=0, le=1)
    max_changed_ratio: float = Field(default=0.5, ge=0, le=1)
    max_gone_ratio: float = Field(default=0.5, ge=0, le=1)
    track_gone: bool = True
    pdf: PdfConfig | None = None

    @field_validator("item_selector")
    @classmethod
    def _valid_item_selector(cls, selector: str | None) -> str | None:
        return None if selector is None else check_selector(selector)

    @field_validator("item_path")
    @classmethod
    def _valid_item_path(cls, path: str | None) -> str | None:
        if path is not None:
            parse_item_path(path)
        return path

    @field_validator("fields")
    @classmethod
    def _valid_field_names(cls, fields: dict[str, FieldSpec]) -> dict[str, FieldSpec]:
        bad = [name for name in fields if not re.fullmatch(FIELD_NAME, name)]
        if bad:
            raise ValueError(f"field names must match {FIELD_NAME}: {', '.join(bad)}")
        return fields

    @model_validator(mode="after")
    def _one_page_format(self) -> Self:
        """CSS selectors can't read JSON and paths can't read HTML."""
        if (self.item_selector is None) == (self.item_path is None):
            raise ValueError("set either item_selector (HTML) or item_path (JSON)")
        for name, spec in self.fields.items():
            if self.is_json and (spec.selector is not None or spec.attr is not None):
                raise ValueError(f"field {name!r} uses selector or attr, but JSON needs path")
            if not self.is_json and spec.path is not None:
                raise ValueError(f"field {name!r} uses path, but HTML needs selector")
        return self

    @model_validator(mode="after")
    def _pdf_field_is_a_link(self) -> Self:
        """The PDF's hash is stored next to the fields, so its name must be free."""
        if self.pdf is not None:
            spec = self.fields.get(self.pdf.field)
            if spec is None or spec.type is not FieldType.URL:
                raise ValueError(f"pdf.field {self.pdf.field!r} must be a field of type url")
            if PDF_HASH_FIELD in self.fields:
                raise ValueError(f"{PDF_HASH_FIELD!r} is filled in from the PDF, rename the field")
        return self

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

    @property
    def is_json(self) -> bool:
        """Whether the pages are JSON instead of HTML."""
        return self.item_path is not None

    @property
    def item_locator(self) -> str:
        """The selector or path that finds the items."""
        return self.item_selector or self.item_path or ""

    def fingerprint(self) -> str:
        """A hash of everything that affects extracted values, ignoring order and limits."""
        settings = self.model_dump(
            mode="json",
            include={"item_selector", "item_path", "key", "fields"},
            exclude_defaults=True,
        )
        if self.pdf is not None:
            settings["pdf"] = self.pdf.field
        return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
