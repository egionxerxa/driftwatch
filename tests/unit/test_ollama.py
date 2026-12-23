"""Tests for the local model client; no model is needed to run them."""

import json
from collections.abc import Callable, Sequence
from typing import Any

import httpx
import pytest

from driftwatch.config import Settings
from driftwatch.errors import ModelError
from driftwatch.extract.validate import FieldRejected, Problem
from driftwatch.facts.grounding import Answer
from driftwatch.facts.ollama import MAX_PROMPT_BYTES, OllamaModel
from driftwatch.facts.reading import read_facts
from driftwatch.facts.spec import FactSpec

URL = "http://localhost:11434"
NAME = "qwen3:1.7b"
LOCAL = {"name": NAME, "digest": "abc"}
GOOD = {"quote": "the CCEP Group", "page": 1, "value": "CCEP Group"}
COVER = "Opinion 30/2026 on the Rules of the CCEP Group"


class FakeOllama:
    """Answers like Ollama and remembers what it was asked."""

    def __init__(self, content: Any = GOOD, **reply: Any) -> None:
        self.models: list[dict[str, Any]] = [LOCAL]
        text = content if isinstance(content, str) else json.dumps(content)
        self.reply = {
            "message": {"role": "assistant", "content": text},
            "done_reason": "stop",
            "prompt_eval_count": 100,
        } | reply
        self.chats: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": self.models})
        self.chats.append(json.loads(request.content))
        return httpx.Response(200, json=self.reply)


def model(handler: Callable[[httpx.Request], httpx.Response], name: str = NAME) -> OllamaModel:
    return OllamaModel(URL, name, httpx.MockTransport(handler))


def test_question_and_pages_are_sent_and_the_answer_is_returned() -> None:
    ollama = FakeOllama()
    with model(ollama) as local:
        assert local.ask("Which company?", ["Cover", "Second"]) == Answer(
            "CCEP Group", "the CCEP Group", 1
        )
        assert local.digest == "abc"
    [chat] = ollama.chats
    assert (chat["model"], chat["stream"], chat["think"]) == (NAME, False, False)
    assert (chat["options"]["temperature"], chat["options"]["seed"]) == (0, 0)
    prompt = chat["messages"][1]["content"]
    assert prompt.index("[Page 1]\nCover") < prompt.index("[Page 2]\nSecond")
    assert prompt.endswith("Question: Which company?")


def test_not_stated_is_an_answer() -> None:
    ollama = FakeOllama({"quote": None, "page": None, "value": None})
    assert model(ollama).ask("?", ["x"]) == Answer(None, None, None)


@pytest.mark.parametrize(
    "url", ["https://ollama.com", "http://192.168.1.5:11434", "http://localhost.evil.example"]
)
def test_only_this_computer_is_allowed(url: str) -> None:
    with pytest.raises(ModelError, match="this computer"):
        OllamaModel(url, NAME)


@pytest.mark.parametrize(
    ("name", "entry"),
    [
        (NAME, LOCAL | {"remote_host": "https://ollama.com:443"}),
        (NAME, LOCAL | {"remote_model": "qwen3"}),
        ("big:120b-cloud", {"name": "big:120b-cloud", "digest": "abc"}),
        ("big:cloud", {"name": "big:cloud", "digest": "abc"}),
    ],
)
def test_cloud_models_are_refused_before_any_text_is_sent(name: str, entry: dict[str, Any]) -> None:
    ollama = FakeOllama()
    ollama.models = [entry]
    with pytest.raises(ModelError, match="cost money"):
        model(ollama, name).ask("?", ["x"])
    assert ollama.chats == []


def test_missing_model_says_how_to_install_it() -> None:
    ollama = FakeOllama()
    with pytest.raises(ModelError, match="ollama pull other:latest"):
        model(ollama, "other").ask("?", ["x"])
    assert ollama.chats == []


def test_text_that_might_not_fit_is_refused_not_cut() -> None:
    ollama = FakeOllama()
    with pytest.raises(FieldRejected, match="too long"):
        model(ollama).ask("?", ["x" * MAX_PROMPT_BYTES])
    assert ollama.chats == []


@pytest.mark.parametrize(
    "ollama",
    [
        FakeOllama(done_reason="length"),
        FakeOllama(prompt_eval_count=4000),
        FakeOllama("not json"),
        FakeOllama("[]"),
        FakeOllama({"value": "CCEP Group"}),
        FakeOllama(GOOD | {"page": "1"}),
        FakeOllama(GOOD | {"extra": 1}),
    ],
)
def test_unusable_replies_cost_one_fact(ollama: FakeOllama) -> None:
    with pytest.raises(FieldRejected) as info:
        model(ollama).ask("?", ["x"])
    assert info.value.problem is Problem.INVALID


def raise_error(error: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (raise_error(httpx.ConnectError("refused")), "is it running"),
        (raise_error(httpx.ReadTimeout("slow")), "longer than"),
        (lambda _: httpx.Response(500, json={"error": "out of memory"}), "out of memory"),
        (lambda _: httpx.Response(302, headers={"Location": "https://ollama.com"}), "302"),
        (lambda _: httpx.Response(200, text="hi"), "not JSON"),
        (lambda _: httpx.Response(200, json={"models": None}), "can't be read"),
    ],
)
def test_broken_ollama_stops_the_work(
    handler: Callable[[httpx.Request], httpx.Response], message: str
) -> None:
    with pytest.raises(ModelError, match=message):
        model(handler).ask("?", ["x"])


def test_reply_of_another_shape_stops_the_work() -> None:
    with pytest.raises(ModelError, match="unexpected form"):
        model(FakeOllama(message=None)).ask("?", ["x"])


def test_settings_have_free_local_defaults() -> None:
    settings = Settings.from_env({})
    assert (settings.ollama_url, settings.ollama_model) == (URL, NAME)
    assert Settings.from_env({"DRIFTWATCH_OLLAMA_MODEL": "qwen3:4b"}).ollama_model == "qwen3:4b"


class FakeModel:
    """A model with fixed answers per question."""

    def __init__(self, answers: dict[str, Answer]) -> None:
        self.answers = answers
        self.asked: list[tuple[str, list[str]]] = []

    def ask(self, question: str, pages: Sequence[str]) -> Answer:
        self.asked.append((question, list(pages)))
        if question not in self.answers:
            raise FieldRejected(Problem.INVALID, "unusable")
        return self.answers[question]


SPECS = {
    "number": FactSpec(question="number?", rule=r"Opinion (\d+/\d+)"),
    "group": FactSpec(question="group?", required=False, rule=r"(\w+ Holding)"),
    "city": FactSpec(question="city?", required=False),
    "country": FactSpec(question="country?", required=False),
}


def test_model_is_only_asked_what_the_rules_could_not_prove() -> None:
    fake = FakeModel(
        {
            "group?": Answer("CCEP Group", "the CCEP Group", 1),
            "city?": Answer("Paris", "Paris", 1),
        }
    )
    reading = read_facts(SPECS, [COVER, "Second page"], fake)
    assert reading.asked == ("group", "city", "country")
    assert [pages for _, pages in fake.asked] == [[COVER]] * 3
    values = {name: fact.value for name, fact in reading.check.facts.items()}
    assert values == {"number": "30/2026", "group": "CCEP Group"}
    assert [(p.field, p.problem) for p in reading.check.problems] == [
        ("city", Problem.QUOTE_NOT_FOUND),
        ("country", Problem.INVALID),
    ]


def test_without_a_model_only_the_rules_are_used() -> None:
    reading = read_facts(SPECS, [COVER])
    assert reading.asked == ()
    assert reading.check.facts["number"].value == "30/2026"
