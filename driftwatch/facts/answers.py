"""Hand-checked answers: what a person found in each document."""

from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from driftwatch.config import format_validation_error, read_yaml_mapping
from driftwatch.errors import ConfigError
from driftwatch.extract.spec import FieldType
from driftwatch.facts.grounding import contains, one_line
from driftwatch.facts.spec import FactSpec


class Group(StrEnum):
    """Tune documents may be looked at while improving; test documents only give the score."""

    TUNE = "tune"
    TEST = "test"


class Truth(BaseModel):
    """The right value, other spellings that count as right, and where a person saw it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: date | StrictStr
    also: tuple[StrictStr, ...] = ()
    quote: str = Field(min_length=1)
    page: int = Field(ge=1)


class AnsweredDocument(BaseModel):
    """One document, identified by its content; a truth of None means 'not stated'."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    group: Group
    answers: dict[str, Truth | None]


class AnswerSet(BaseModel):
    """Every hand-checked document of one source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    documents: tuple[AnsweredDocument, ...] = Field(min_length=1)

    @field_validator("documents")
    @classmethod
    def _each_document_once(
        cls, documents: tuple[AnsweredDocument, ...]
    ) -> tuple[AnsweredDocument, ...]:
        """The same content in both groups would leak test answers into tuning."""
        if len({document.sha256 for document in documents}) != len(documents):
            raise ValueError("the same document is listed twice")
        return documents

    @model_validator(mode="after")
    def _same_facts_everywhere(self) -> Self:
        names = set(self.documents[0].answers)
        for document in self.documents:
            if set(document.answers) != names:
                raise ValueError(f"{document.url} doesn't answer the same facts as the others")
        return self

    def check_facts(self, specs: Mapping[str, FactSpec]) -> None:
        """Raise ConfigError unless the answers cover exactly these facts, with fitting types."""
        for document in self.documents:
            if set(document.answers) != set(specs):
                raise ConfigError(f"{document.url}: answers don't match the facts of the source")
            for name, truth in document.answers.items():
                is_date = truth is not None and isinstance(truth.value, date)
                if truth is not None and is_date != (specs[name].type is FieldType.DATE):
                    raise ConfigError(f"{document.url}: {name} has the wrong type")


def load_answers(path: Path) -> AnswerSet:
    """Load and validate a file of hand-checked answers."""
    try:
        return AnswerSet.model_validate(read_yaml_mapping(path))
    except ValidationError as exc:
        raise ConfigError(format_validation_error(str(path), exc)) from exc


def wrong_quotes(document: AnsweredDocument, pages: Sequence[str]) -> list[str]:
    """The facts whose quote isn't on its page, meaning the answer file has a mistake."""
    return [
        name
        for name, truth in document.answers.items()
        if truth is not None
        and (
            truth.page > len(pages)
            or not contains(one_line(pages[truth.page - 1]), one_line(truth.quote))
        )
    ]
