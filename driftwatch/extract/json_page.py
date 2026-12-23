"""Reading raw field values out of a JSON page."""

import json
from typing import Any, NoReturn

from driftwatch.errors import ExtractionError
from driftwatch.extract.json_path import find, kind, parse_field_path, parse_item_path
from driftwatch.extract.page import ParsedPage, RawItem, decode_body
from driftwatch.extract.spec import ExtractConfig, FieldSpec, NumberFormat

SHOWN_CHARS = 200


class JsonNumber(str):
    """A number exactly as written in the JSON, so 0.10 doesn't become 0.1."""


def parse_json_page(
    body: bytes, content_type: str | None, page_url: str, spec: ExtractConfig
) -> ParsedPage:
    """Decode a JSON page, find its items and read each field's raw text values."""
    data = load_json(decode_body(body, content_type))
    try:
        found = find(data, parse_item_path(spec.item_locator))
    except ValueError as exc:
        raise ExtractionError(f"item_path {spec.item_locator!r}: {exc}") from exc
    page = ParsedPage(base_url=page_url, items=[])
    for position, item in enumerate(found):
        raw: RawItem = {}
        for name, field in spec.fields.items():
            raw[name], problem = read_values(item, field)
            if problem:
                page.unreadable[(position, name)] = problem
        page.items.append(raw)
    return page


def load_json(text: str) -> Any:
    """Strict JSON: no NaN, no repeated names, and numbers kept as they were written."""
    try:
        return json.loads(
            text,
            parse_int=JsonNumber,
            parse_float=JsonNumber,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_names,
        )
    except (ValueError, RecursionError) as exc:
        raise ExtractionError(f"body is not valid JSON: {exc}") from exc


def read_values(item: Any, spec: FieldSpec) -> tuple[list[str], str | None]:
    """Every non-empty value at the field's path, and why they can't be trusted, if so."""
    try:
        found = find(item, parse_field_path(spec.path) if spec.path else ())
    except ValueError as exc:
        return [_shorten(item)], str(exc)
    values = []
    for value in found:
        if isinstance(value, dict | list):
            return [_shorten(value)], f"expected a single value, found {kind(value)}"
        if isinstance(value, JsonNumber) and spec.number_format is NumberFormat.POINT_COMMA:
            return [str(value)], "number_format is for text, but this is a JSON number"
        try:
            values.append(_to_text(value))
        except UnicodeEncodeError:
            return [_shorten(value)], "text contains a broken unicode character"
    return [value for value in values if value], None


def _to_text(value: str | bool | None) -> str:
    """JSON spelling for true and false, nothing for null, and text with whitespace collapsed."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    value.encode("utf-8")
    return " ".join(value.split())


def _shorten(value: Any) -> str:
    """The start of a value as JSON, safe to store and print."""
    text = json.dumps(value, ensure_ascii=False)[:SHOWN_CHARS]
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not allowed")


def _unique_names(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """With a repeated name we can't tell which value is right."""
    result = dict(pairs)
    if len(result) != len(pairs):
        names = [name for name, _ in pairs]
        repeated = next(name for name in names if names.count(name) > 1)
        raise ValueError(f"name {repeated!r} appears twice in one object")
    return result
