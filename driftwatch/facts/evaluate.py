"""Scoring the rules, with or without a model, on the hand-checked documents."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from driftwatch.config import SourceConfig
from driftwatch.errors import ConfigError, ExtractionError
from driftwatch.extract.pdf import read_pdf
from driftwatch.facts.answers import AnsweredDocument, AnswerSet, Group, wrong_quotes
from driftwatch.facts.reading import Model, read_facts
from driftwatch.facts.runner import fact_specs
from driftwatch.facts.scoring import Score, Verdict, judge, score, total
from driftwatch.store.blobs import LocalBlobStore, RawIndex

GOOD = frozenset({Verdict.RIGHT, Verdict.RIGHT_NOT_STATED})


@dataclass
class Evaluation:
    """The score per fact, everything that wasn't right, and documents that couldn't be scored."""

    documents: int = 0
    asked: int = 0
    scores: dict[str, Score] = field(default_factory=dict)
    mistakes: list[tuple[str, str, str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total(self) -> Score:
        return total(self.scores.values())


def download_config(config: SourceConfig, documents: Sequence[AnsweredDocument]) -> SourceConfig:
    """The same polite settings for these PDFs only, stored apart from the source itself."""
    return SourceConfig.model_validate(
        {
            "name": f"{config.name}_evals",
            "user_agent": config.user_agent,
            "urls": [document.url for document in documents],
            "fetch": config.fetch.model_dump(),
        }
    )


def stored_pdfs(config: SourceConfig, data_dir: Path) -> dict[str, str]:
    """The blob key of every PDF downloaded for an evaluation, by hash."""
    index = RawIndex(data_dir, f"{config.name}_evals")
    return {document.sha256: document.blob_key for document in index.read()}


def evaluate(
    config: SourceConfig,
    answers: AnswerSet,
    data_dir: Path,
    group: Group,
    model: Model | None = None,
) -> Evaluation:
    """Read the facts of one group of documents and compare them with the answers."""
    specs = fact_specs(config)
    answers.check_facts(specs)
    keys = stored_pdfs(config, data_dir)
    blobs = LocalBlobStore(data_dir)
    result = Evaluation()
    checks = []
    for document in answers.documents:
        if document.group is not group:
            continue
        if document.sha256 not in keys:
            result.skipped.append((document.url, "the site now has another version"))
            continue
        try:
            pages = read_pdf(blobs.get(keys[document.sha256]))
        except ExtractionError as exc:
            result.skipped.append((document.url, str(exc)))
            continue
        bad = wrong_quotes(document, pages)
        if bad:
            raise ConfigError(f"{document.url}: wrong quotes in the answers: {', '.join(bad)}")
        reading = read_facts(specs, pages, model)
        result.documents += 1
        result.asked += len(reading.asked)
        checks.append((reading.check, document.answers))
        reasons = {p.field: f" ({p.problem}: {p.detail})" for p in reading.check.problems}
        for name, truth in document.answers.items():
            verdict = judge(name, reading.check, truth)
            if verdict not in GOOD:
                fact = reading.check.facts.get(name)
                found = f" {fact.value}" if fact and fact.value is not None else ""
                detail = f"{verdict}{found}{reasons.get(name, '')}"
                result.mistakes.append((document.url, name, detail))
    result.scores = score(checks)
    return result
