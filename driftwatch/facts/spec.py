"""One fact to look for in a PDF, and what an answer must satisfy."""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from driftwatch.extract.spec import FieldSpec, FieldType, check_date_format, check_pattern

VALUE = "{value}"


class FactSpec(BaseModel):
    """What to ask, and the rules for the answer.

    evidence is text the quote must contain, with {value} standing for the answer.
    rule is a regular expression that finds the answer without a model.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str = Field(min_length=1)
    type: Literal[FieldType.STRING, FieldType.DATE] = FieldType.STRING
    required: bool = True
    last_page: int = Field(default=1, ge=1, le=20)
    pattern: str | None = None
    date_format: str | None = Field(default=None, min_length=1)
    evidence: str | None = None
    rule: str | None = None

    @field_validator("pattern")
    @classmethod
    def _valid_pattern(cls, pattern: str | None) -> str | None:
        return None if pattern is None else check_pattern(pattern)

    @field_validator("date_format")
    @classmethod
    def _valid_date_format(cls, date_format: str | None) -> str | None:
        return None if date_format is None else check_date_format(date_format)

    @field_validator("rule")
    @classmethod
    def _valid_rule(cls, rule: str | None) -> str | None:
        """The group is the value and the whole match is the quote."""
        if rule is not None and re.compile(check_pattern(rule)).groups != 1:
            raise ValueError("rule must have exactly one group, around the value")
        return rule

    @field_validator("evidence")
    @classmethod
    def _evidence_names_the_value(cls, evidence: str | None) -> str | None:
        """Without the value in it, any other value in the quote would pass too."""
        if evidence is not None:
            if evidence.count(VALUE) != 1:
                raise ValueError(f"evidence must contain {VALUE} exactly once")
            if evidence != " ".join(evidence.split()):
                raise ValueError("evidence can never match, check its spaces")
        return evidence

    @model_validator(mode="after")
    def _date_format_only_for_dates(self) -> Self:
        if self.type is not FieldType.DATE and self.date_format is not None:
            raise ValueError("date_format is only allowed for type date")
        return self

    @property
    def field(self) -> FieldSpec:
        """The same rules in the form that check_field understands."""
        return FieldSpec(
            type=self.type,
            required=self.required,
            pattern=self.pattern,
            date_format=self.date_format,
        )
