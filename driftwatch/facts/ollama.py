"""Asking a model that runs on this computer, through Ollama; paid cloud models are refused."""

import json
from collections.abc import Sequence
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from driftwatch.config import LOCAL_HOSTS
from driftwatch.errors import ModelError
from driftwatch.extract.validate import FieldRejected, Problem
from driftwatch.facts.grounding import Answer

CONTEXT_TOKENS = 4096
ANSWER_TOKENS = 400
MIN_BYTES_PER_TOKEN = 2
MAX_PROMPT_BYTES = (CONTEXT_TOKENS - ANSWER_TOKENS) * MIN_BYTES_PER_TOKEN
TIMEOUT_SECONDS = 300.0
KEEP_LOADED = "5m"

INSTRUCTIONS = (
    "You read a document and answer one question about it. "
    "quote: copy the shortest passage that answers the question, exactly as written. "
    "page: the number of the page the quote is on. "
    "value: the answer only, copied exactly from the quote. "
    "Use only the document, not what you know. "
    "If the document does not answer the question, set quote, page and value to null."
)
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "quote": {"type": ["string", "null"]},
        "page": {"type": ["integer", "null"]},
        "value": {"type": ["string", "null"]},
    },
    "required": ["quote", "page", "value"],
}


class _LocalModel(BaseModel):
    """One entry of /api/tags; the remote fields are only set for cloud models."""

    name: str
    digest: str = ""
    remote_model: str | None = None
    remote_host: str | None = None


class _ModelList(BaseModel):
    models: list[_LocalModel]


class _Message(BaseModel):
    content: str


class _Reply(BaseModel):
    message: _Message
    done_reason: str
    prompt_eval_count: int


class _AnswerJson(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quote: str | None
    page: int | None
    value: str | None


class OllamaModel:
    """A local model that answers one question about a few pages at a time."""

    def __init__(self, url: str, name: str, transport: httpx.BaseTransport | None = None) -> None:
        if urlsplit(url).hostname not in LOCAL_HOSTS:
            raise ModelError(f"Ollama must run on this computer, but the address is {url}")
        self.name = name
        self._client = httpx.Client(
            base_url=url, timeout=TIMEOUT_SECONDS, transport=transport, trust_env=False
        )
        self._digest: str | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._client.close()

    @property
    def digest(self) -> str:
        """The hash of the installed model, after checking that it's really local."""
        if self._digest is None:
            self._digest = self._find_local_model()
        return self._digest

    def ask(self, question: str, pages: Sequence[str]) -> Answer:
        """The model's claim, still unchecked; an unusable reply raises FieldRejected."""
        prompt = build_prompt(question, pages)
        size = len((INSTRUCTIONS + prompt).encode())
        if size > MAX_PROMPT_BYTES:
            raise FieldRejected(
                Problem.INVALID, f"the pages are too long for the model: {size} bytes"
            )
        _ = self.digest
        data = self._request(
            "POST",
            "/api/chat",
            {
                "model": self.name,
                "messages": [
                    {"role": "system", "content": INSTRUCTIONS},
                    {"role": "user", "content": prompt},
                ],
                "format": ANSWER_SCHEMA,
                "stream": False,
                "think": False,
                "keep_alive": KEEP_LOADED,
                "options": {
                    "temperature": 0,
                    "seed": 0,
                    "num_ctx": CONTEXT_TOKENS,
                    "num_predict": ANSWER_TOKENS,
                },
            },
        )
        return parse_reply(data)

    def _find_local_model(self) -> str:
        """Ollama offers paid cloud models under the same address, so check every time."""
        try:
            installed = _ModelList.model_validate(self._request("GET", "/api/tags")).models
        except ValidationError as exc:
            raise ModelError("Ollama sent a model list that can't be read") from exc
        wanted = self.name if ":" in self.name else f"{self.name}:latest"
        for model in installed:
            if model.name != wanted:
                continue
            if model.remote_model or model.remote_host or "cloud" in wanted.split(":")[-1]:
                raise ModelError(f"{wanted} runs in the cloud and may cost money, use a local one")
            if not model.digest:
                raise ModelError(f"Ollama gives no digest for {wanted}")
            return model.digest
        raise ModelError(f"model {wanted} is not installed, run: ollama pull {wanted}")

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        try:
            response = self._client.request(method, path, json=body)
        except httpx.TimeoutException as exc:
            raise ModelError(f"the model took longer than {TIMEOUT_SECONDS:.0f} seconds") from exc
        except httpx.HTTPError as exc:
            raise ModelError(f"can't reach Ollama, is it running? ({exc})") from exc
        if response.status_code != 200:
            raise ModelError(f"Ollama answered {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError as exc:
            raise ModelError("Ollama's reply is not JSON") from exc


def build_prompt(question: str, pages: Sequence[str]) -> str:
    """The pages come first, so Ollama can reuse them for the next question."""
    text = "\n\n".join(f"[Page {number}]\n{page}" for number, page in enumerate(pages, start=1))
    return f"<document>\n{text}\n</document>\n\nQuestion: {question}"


def parse_reply(data: Any) -> Answer:
    """Accept only a complete answer to a prompt that was read in full."""
    try:
        reply = _Reply.model_validate(data)
    except ValidationError as exc:
        raise ModelError("Ollama's reply has an unexpected form") from exc
    if reply.prompt_eval_count > CONTEXT_TOKENS - ANSWER_TOKENS:
        raise FieldRejected(Problem.INVALID, "the model may not have read all of the pages")
    if reply.done_reason != "stop":
        raise FieldRejected(Problem.INVALID, f"the answer is incomplete: {reply.done_reason}")
    try:
        answer = _AnswerJson.model_validate(json.loads(reply.message.content))
    except ValueError as exc:
        raise FieldRejected(Problem.INVALID, "the answer doesn't have the asked form") from exc
    return Answer(answer.value, answer.quote, answer.page)
