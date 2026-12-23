"""Tests for reading facts from stored PDF texts and scoring them."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from driftwatch import cli
from driftwatch.config import SourceConfig
from driftwatch.errors import ConfigError, ModelError
from driftwatch.extract.validate import FieldRejected, Problem
from driftwatch.facts.answers import AnswerSet, Group
from driftwatch.facts.evaluate import Evaluation, download_config, evaluate
from driftwatch.facts.grounding import Answer
from driftwatch.facts.ollama import OllamaModel
from driftwatch.facts.runner import run_facts
from driftwatch.facts.scoring import Verdict
from driftwatch.facts.summary import FactsSummary
from driftwatch.report import format_evaluation, format_facts_summary
from driftwatch.store.blobs import LocalBlobStore, RawIndex, save_raw, sha256_hex
from driftwatch.store.records import PdfText
from tests.fakes import InMemoryStore
from tests.pdfs import make_pdf, show

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
FACTS: dict[str, Any] = {
    "adopted": {
        "question": "When?",
        "type": "date",
        "date_format": "%d %B %Y",
        "evidence": "Adopted on {value}",
        "rule": r"Adopted on (\d+ \w+ \d+)",
    },
    "group": {"question": "Who?", "required": False, "rule": r"(\w+ Group)"},
}
ONE = "Rules of the CCEP Group\nAdopted on 10 November 2026"
TWO = "Rules of INVEO SRL\nAdopted on 15 December 2026"
ODD = "Template\nAdopted on July 7th 2026"


def config(**changes: Any) -> SourceConfig:
    data: dict[str, Any] = {
        "name": "demo",
        "user_agent": "TestBot/1.0",
        "urls": ["https://example.com/"],
        "extract": {
            "item_selector": "li",
            "key": ["url"],
            "fields": {"url": {"selector": "a", "attr": "href", "type": "url"}},
            "pdf": {"field": "url", "max_files": 5},
        },
        "facts": FACTS,
    }
    return SourceConfig.model_validate(data | changes)


def store_with(*texts: str) -> InMemoryStore:
    store = InMemoryStore()
    add(store, *texts)
    return store


def add(store: InMemoryStore, *texts: str, error: str | None = None) -> None:
    for text in texts:
        sha = sha256_hex(text.encode())
        pages = [] if error else [text]
        store.save_pdf_texts([PdfText("demo", sha, f"https://x/{sha[:4]}", pages, error, NOW)])


class FakeOllamaModel(OllamaModel):
    """Finds INVEO, invents ACME for everything else, or breaks after some answers."""

    def __init__(self, digest: str = "d1", works_for: int = 99) -> None:
        super().__init__("http://localhost:11434", "fake")
        self._digest = digest
        self.works_for = works_for
        self.questions: list[str] = []

    def ask(self, question: str, pages: Sequence[str]) -> Answer:
        if len(self.questions) >= self.works_for:
            raise ModelError("gone")
        self.questions.append(question)
        if "INVEO" in pages[0]:
            return Answer("INVEO SRL", "Rules of INVEO SRL", 1)
        return Answer("ACME", "the ACME", 1)


def test_facts_are_stored_with_their_proof() -> None:
    store = store_with(ONE)
    summary = run_facts(config(), store, now=NOW)
    [facts] = store.pdf_facts.values()
    assert facts.facts["adopted"].value == date(2026, 11, 10)
    assert facts.facts["adopted"].quote == "Adopted on 10 November 2026"
    assert (facts.model, facts.asked, facts.read_at) == (None, (), NOW)
    assert (summary.documents, summary.read_now, summary.found) == (1, 1, 2)
    assert summary.succeeded


def test_second_run_reads_only_new_documents() -> None:
    store = store_with(ONE)
    run_facts(config(), store)
    add(store, TWO)
    summary = run_facts(config(), store)
    assert (summary.documents, summary.read_now, summary.found) == (2, 1, 3)
    assert run_facts(config(), store).read_now == 0


def test_documents_are_read_again_when_the_method_changes() -> None:
    store = store_with(TWO)
    run_facts(config(), store)
    first = FakeOllamaModel("d1")
    assert run_facts(config(), store, first).read_now == 1
    assert run_facts(config(), store, first).read_now == 0
    assert run_facts(config(), store, FakeOllamaModel("d2")).read_now == 1
    edited = config(facts={**FACTS, "group": {**FACTS["group"], "question": "Which?"}})
    assert run_facts(edited, store, first).read_now == 1


def test_model_fills_gaps_and_its_inventions_are_rejected() -> None:
    store = store_with(ONE, TWO, ODD)
    model = FakeOllamaModel()
    summary = run_facts(config(), store, model)
    by_url = {facts.url: facts for facts in store.pdf_facts.values()}
    found = [f.facts["group"].value for f in by_url.values() if "group" in f.facts]
    assert sorted(map(str, found)) == ["CCEP Group", "INVEO SRL"]
    assert summary.asked == 3
    assert sorted(name for _, name, _ in summary.rejected) == ["adopted", "group"]
    assert all("quote_not_found" in reason for _, _, reason in summary.rejected)


def test_unreadable_pdfs_are_left_out() -> None:
    store = store_with(ONE)
    add(store, "scan", error="PDF has no text")
    assert run_facts(config(), store).documents == 1


def test_finished_documents_survive_a_broken_model() -> None:
    store = store_with(TWO, ODD, "Adopted on 1 May 2026")
    with pytest.raises(ModelError):
        run_facts(config(), store, FakeOllamaModel(works_for=2))
    assert 1 <= len(store.pdf_facts) <= 2


def test_one_odd_document_is_fine_but_most_of_them_fail_the_run() -> None:
    assert run_facts(config(), store_with(ONE, TWO, ODD)).succeeded
    summary = run_facts(config(), store_with(ONE, ODD, ODD + "x", ODD + "y"))
    assert summary.broken == ["adopted"]
    assert not summary.succeeded
    assert "adopted was rejected in most documents" in format_facts_summary(summary)


def test_source_without_facts_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="no facts block"):
        run_facts(config(facts=None), InMemoryStore())


def answers(*entries: tuple[str, bytes, dict[str, Any]]) -> AnswerSet:
    documents = [
        {"url": url, "sha256": sha256_hex(body), "group": "tune", "answers": truth}
        for url, body, truth in entries
    ]
    return AnswerSet.model_validate({"source": "demo", "documents": documents})


def truth(day: date, quote: str, group: str | None) -> dict[str, Any]:
    who = group and {"value": group, "quote": group, "page": 1}
    return {"adopted": {"value": day, "quote": quote, "page": 1}, "group": who}


PDF_TWO = make_pdf(show(TWO))
TRUTH_TWO = truth(date(2026, 12, 15), "Adopted on 15 December 2026", "INVEO SRL")
URL = "https://example.com/two.pdf"


def save_pdf(data_dir: Path, body: bytes) -> None:
    document, _ = save_raw(
        LocalBlobStore(data_dir), "demo_evals", URL, body, "application/pdf", NOW
    )
    RawIndex(data_dir, "demo_evals").append(document)


def test_evaluation_shows_what_the_model_adds(tmp_path: Path) -> None:
    save_pdf(tmp_path, PDF_TWO)
    known = answers((URL, PDF_TWO, TRUTH_TWO))
    rules = evaluate(config(), known, tmp_path, Group.TUNE)
    assert rules.scores["group"].counts[Verdict.MISSED] == 1
    assert rules.mistakes == [(URL, "group", "missed")]
    helped = evaluate(config(), known, tmp_path, Group.TUNE, FakeOllamaModel())
    assert (helped.total.found, helped.asked, helped.mistakes) == (1.0, 1, [])
    assert evaluate(config(), known, tmp_path, Group.TEST).documents == 0


def test_changed_pdf_is_skipped_and_wrong_answers_are_an_error(tmp_path: Path) -> None:
    known = answers((URL, PDF_TWO, TRUTH_TWO))
    [skipped] = evaluate(config(), known, tmp_path, Group.TUNE).skipped
    assert "another version" in skipped[1]
    save_pdf(tmp_path, PDF_TWO)
    typo = answers((URL, PDF_TWO, truth(date(2026, 12, 15), "Adopted on 15 Dec", None)))
    with pytest.raises(ConfigError, match="wrong quotes"):
        evaluate(config(), typo, tmp_path, Group.TUNE)


def test_wrong_values_are_named_in_the_report(tmp_path: Path) -> None:
    save_pdf(tmp_path, PDF_TWO)
    known = answers((URL, PDF_TWO, TRUTH_TWO | {"group": None}))
    result = evaluate(config(), known, tmp_path, Group.TUNE, FakeOllamaModel())
    text = format_evaluation(result, "demo")
    assert "wrong INVEO SRL" in text
    assert "found 1 of 1 | wrong 1" in text


def test_pdfs_for_the_evaluation_are_kept_apart_from_the_source() -> None:
    known = answers((URL, PDF_TWO, TRUTH_TWO))
    download = download_config(config(), known.documents)
    assert (download.name, [str(url) for url in download.urls]) == ("demo_evals", [URL])
    assert (download.extract, download.facts) == (None, None)
    assert download.user_agent == "TestBot/1.0"


def test_rejection_keeps_its_reason() -> None:
    class Unusable(FakeOllamaModel):
        def ask(self, question: str, pages: Sequence[str]) -> Answer:
            raise FieldRejected(Problem.INVALID, "cut off")

    [rejected] = run_facts(config(), store_with(TWO), Unusable()).rejected
    assert rejected[1:] == ("group", "invalid: cut off")


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> InMemoryStore:
    memory = store_with(ONE)
    source = config().model_dump(mode="json", exclude_unset=True)
    monkeypatch.setattr(cli, "load_source", lambda *_: SourceConfig.model_validate(source))
    monkeypatch.setattr(cli, "open_store", lambda _: memory)
    monkeypatch.setenv("DRIFTWATCH_DATA_DIR", str(tmp_path))
    return memory


def test_facts_command_prints_and_saves_a_report(store: InMemoryStore) -> None:
    result = CliRunner().invoke(cli.app, ["facts", "demo"])
    assert result.exit_code == 0, result.output
    assert "model=none, rules only" in result.output
    assert "facts found 2 | not stated 0 | rejected 0" in result.output
    [report] = store.reports
    assert report.command == "facts"
    assert isinstance(report.facts, FactsSummary)


def test_use_model_reports_a_missing_ollama(
    store: InMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    broken = OllamaModel("http://localhost:11434", "m", httpx.MockTransport(refuse))
    monkeypatch.setattr(cli, "OllamaModel", lambda *_: broken)
    result = CliRunner().invoke(cli.app, ["facts", "demo", "--use-model"])
    assert result.exit_code == 2
    assert "is it running" in result.output


def test_evaluate_command_downloads_only_missing_pdfs(
    store: InMemoryStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetched = []

    async def fake_fetch(download: SourceConfig, data_dir: Path, _: object) -> None:
        fetched.append(download.name)
        save_pdf(data_dir, PDF_TWO)

    known = answers((URL, PDF_TWO, TRUTH_TWO))
    monkeypatch.setattr(cli, "run_fetch", fake_fetch)
    monkeypatch.setattr(cli, "load_answers", lambda _: known)
    for _ in range(2):
        result = CliRunner().invoke(cli.app, ["evaluate", "demo", "--group", "tune"])
        assert result.exit_code == 0, result.output
        assert "all            found 1 of 2 | wrong 0 | missed 1" in result.output
    assert fetched == ["demo_evals"]


def test_evaluation_without_documents_is_readable() -> None:
    assert format_evaluation(Evaluation(), "demo") == "Driftwatch evaluate  demo  documents=0"
