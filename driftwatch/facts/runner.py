"""Reads the facts of every stored PDF text that wasn't read the same way before."""

import hashlib
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime

from driftwatch.config import SourceConfig
from driftwatch.errors import ConfigError
from driftwatch.facts.ollama import ANSWER_SCHEMA, INSTRUCTIONS, OllamaModel
from driftwatch.facts.reading import read_facts
from driftwatch.facts.spec import FactSpec
from driftwatch.facts.summary import FactsSummary
from driftwatch.log import kv
from driftwatch.store.records import FactStore, PdfFacts

logger = logging.getLogger(__name__)

CODE_VERSION = 1


def fact_specs(config: SourceConfig) -> Mapping[str, FactSpec]:
    """The source's facts block, or a ConfigError if it has none."""
    if config.facts is None:
        raise ConfigError(f"source {config.name!r} has no facts block")
    return config.facts


def method_hash(specs: Mapping[str, FactSpec], digest: str | None) -> str:
    """A hash of everything that decides the facts of a given text."""
    settings = {
        "version": CODE_VERSION,
        "facts": {name: spec.model_dump(mode="json") for name, spec in specs.items()},
        "model": digest and [digest, INSTRUCTIONS, ANSWER_SCHEMA],
    }
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def run_facts(
    config: SourceConfig,
    store: FactStore,
    model: OllamaModel | None = None,
    now: datetime | None = None,
) -> FactsSummary:
    """Save each document as soon as it's read, so a stopped run keeps its work."""
    specs = fact_specs(config)
    method = method_hash(specs, model.digest if model else None)
    known = {facts.sha256: facts for facts in store.load_pdf_facts(config.name, method)}
    summary = FactsSummary(config.name, model.name if model else None)
    for text in store.load_pdf_texts(config.name):
        if text.error is not None:
            continue
        summary.documents += 1
        facts = known.get(text.sha256)
        if facts is None:
            reading = read_facts(specs, text.pages, model)
            facts = PdfFacts(
                source=config.name,
                sha256=text.sha256,
                url=text.url,
                facts=reading.check.facts,
                problems=reading.check.problems,
                asked=reading.asked,
                model=summary.model,
                method=method,
                read_at=now or datetime.now(UTC),
            )
            store.save_pdf_facts(facts)
            summary.read_now += 1
            summary.asked += len(reading.asked)
            logger.info(kv("facts", url=text.url, asked=len(reading.asked)))
        _count(facts, summary)
    return summary


def _count(facts: PdfFacts, summary: FactsSummary) -> None:
    for fact in facts.facts.values():
        if fact.value is None:
            summary.not_stated += 1
        else:
            summary.found += 1
    for problem in facts.problems:
        reason = f"{problem.problem}: {problem.detail}"
        summary.rejected.append((facts.url, problem.field, reason))
