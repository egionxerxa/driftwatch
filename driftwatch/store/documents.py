"""Converting between Driftwatch objects and MongoDB documents."""

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

from bson.decimal128 import Decimal128
from pydantic import TypeAdapter

from driftwatch.extract.summary import ExtractSummary
from driftwatch.extract.validate import FieldProblem, Problem, Value
from driftwatch.facts.grounding import Fact
from driftwatch.facts.summary import FactsSummary
from driftwatch.fetch.summary import FetchSummary
from driftwatch.report import RunReport
from driftwatch.store.records import HistoryEntry, PdfFacts, PdfText, Record, RecordVersion
from driftwatch.track.diff import Change, ChangeKind, FieldChange

Document = dict[str, Any]

FETCH_SUMMARY = TypeAdapter[FetchSummary | None](FetchSummary | None)
EXTRACT_SUMMARY = TypeAdapter[ExtractSummary | None](ExtractSummary | None)
FACTS_SUMMARY = TypeAdapter[FactsSummary | None](FactsSummary | None)


def version_fields(version: RecordVersion) -> Document:
    """The fields a current record and a history entry have in common."""
    record = version.record
    return {
        "url": record.url,
        "values": {name: to_bson(value) for name, value in record.values.items()},
        "config_hash": record.config_hash,
        "raw_sha256": record.raw_sha256,
        "fetched_at": record.fetched_at,
        "extracted_at": record.extracted_at,
        "gone_at": version.gone_at,
    }


def to_record(doc: Document) -> Record:
    """Rebuild a record from its document in the records collection."""
    return Record(
        source=doc["source"],
        key=doc["key"],
        url=doc["url"],
        values={name: from_bson(value) for name, value in doc["values"].items()},
        config_hash=doc["config_hash"],
        raw_sha256=doc["raw_sha256"],
        fetched_at=doc["fetched_at"],
        extracted_at=doc["extracted_at"],
    )


def change_fields(change: Change) -> Document:
    """Why a history entry exists, with old and new values per field."""
    return {
        "kind": str(change.kind),
        "changes": [
            {"field": c.field, "old": to_bson(c.old), "new": to_bson(c.new)} for c in change.fields
        ],
    }


def to_bson(value: Value | None) -> Any:
    """Decimals keep their exact digits as Decimal128; dates become midnight UTC."""
    if isinstance(value, Decimal):
        return Decimal128(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    return value


def from_bson(value: Any) -> Value | None:
    """The reverse of to_bson, so stored and extracted values compare equal."""
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, datetime):
        return value.date()
    return cast(Value | None, value)


def to_history_entry(doc: Document) -> HistoryEntry:
    """Rebuild a history entry from its document in the record_versions collection."""
    fields = tuple(
        FieldChange(c["field"], from_bson(c["old"]), from_bson(c["new"])) for c in doc["changes"]
    )
    return HistoryEntry(
        key=doc["key"],
        version=doc["version"],
        change=Change(ChangeKind(doc["kind"]), fields),
        run_id=doc["run_id"],
        recorded_at=doc["recorded_at"],
    )


def to_pdf_text(doc: Document) -> PdfText:
    """Rebuild a PDF text from its document in the pdf_texts collection."""
    names = ("source", "sha256", "url", "pages", "error", "extracted_at")
    return PdfText(**{name: doc[name] for name in names})


def problem_fields(problems: Iterable[FieldProblem]) -> list[Document]:
    """Rejected fields with the reason, as plain data."""
    return [{"field": p.field, "problem": str(p.problem), "detail": p.detail} for p in problems]


def pdf_facts_fields(facts: PdfFacts) -> Document:
    """Everything about a PDF's facts except the source and hash that identify them."""
    return {
        "url": facts.url,
        "facts": {
            name: {"value": to_bson(fact.value), "quote": fact.quote, "page": fact.page}
            for name, fact in facts.facts.items()
        },
        "problems": problem_fields(facts.problems),
        "asked": list(facts.asked),
        "model": facts.model,
        "method": facts.method,
        "read_at": facts.read_at,
    }


def to_pdf_facts(doc: Document) -> PdfFacts:
    """Rebuild facts from their document in the pdf_facts collection."""
    return PdfFacts(
        source=doc["source"],
        sha256=doc["sha256"],
        url=doc["url"],
        facts={
            name: Fact(from_bson(fact["value"]), fact["quote"], fact["page"])
            for name, fact in doc["facts"].items()
        },
        problems=tuple(
            FieldProblem(p["field"], Problem(p["problem"]), p["detail"]) for p in doc["problems"]
        ),
        asked=tuple(doc["asked"]),
        model=doc["model"],
        method=doc["method"],
        read_at=doc["read_at"],
    )


def report_fields(report: RunReport) -> Document:
    """A report as plain data; succeeded is stored so runs can be filtered by it."""
    return {
        "source": report.source,
        "command": report.command,
        "started_at": report.started_at,
        "finished_at": report.finished_at,
        "succeeded": report.succeeded,
        "fetch": FETCH_SUMMARY.dump_python(report.fetch, mode="json"),
        "extract": EXTRACT_SUMMARY.dump_python(report.extract, mode="json"),
        "facts": FACTS_SUMMARY.dump_python(report.facts, mode="json"),
    }


def to_report(doc: Document) -> RunReport:
    """Rebuild a report from its document in the runs collection."""
    return RunReport(
        run_id=doc["run_id"],
        source=doc["source"],
        command=doc["command"],
        started_at=doc["started_at"],
        finished_at=doc["finished_at"],
        fetch=FETCH_SUMMARY.validate_python(doc["fetch"]),
        extract=EXTRACT_SUMMARY.validate_python(doc["extract"]),
        facts=FACTS_SUMMARY.validate_python(doc.get("facts")),
    )
