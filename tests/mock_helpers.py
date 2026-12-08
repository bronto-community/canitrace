"""Helpers for the mock tests: requests for the pure core, and a mock server in a thread."""

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from canitrace.mock.openai_chat import Request
from canitrace.mock.server import MockServer
from canitrace.rubric import DEFAULT_API, load_scenario

Doc = dict[str, Any]

SCENARIOS = ("chat.basic", "chat.cached", "chat.error")
SECRET = "sk-canitrace-must-never-be-journaled"  # noqa: S105 (a canary, not a secret)


def scenario(scenario_id: str, api: str = DEFAULT_API) -> Doc:
    return load_scenario(scenario_id, 1, api)


def chat_body(**overrides: object) -> Doc:
    body: Doc = {"model": "mock-chat", "messages": [{"role": "user", "content": "Hello."}]}
    body.update(overrides)
    return body


def request(
    body: bytes | None = None,
    *,
    seq: int = 1,
    method: str = "POST",
    path: str = "/v1/chat/completions",
    headers: list[tuple[str, str]] | None = None,
) -> Request:
    if body is None:
        body = json.dumps(chat_body()).encode()
    default = [("Content-Type", "application/json"), ("Authorization", f"Bearer {SECRET}")]
    return Request(seq, method, path, default if headers is None else headers, body)


def journal(path: Path) -> list[Doc]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


@contextmanager
def running(scenario_id: str, journal_path: Path, api: str = DEFAULT_API) -> Generator[MockServer]:
    with journal_path.open("ab") as f, MockServer(scenario(scenario_id, api), f) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
