import http.client
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import canitrace
from canitrace.mock.openai_chat import MAX_BODY_BYTES, respond, script_sha256
from canitrace.mock.server import MockServer
from tests.mock_helpers import SECRET, chat_body, journal, request, running, scenario

SECRET_HEADERS = {
    "Authorization": f"Bearer {SECRET}",
    "api-key": SECRET,
    "Cookie": f"session={SECRET}",
    "OpenAI-Organization": SECRET,
    "OpenAI-Project": SECRET,
    "X-Api-Key": SECRET,
}


def connect(server: MockServer) -> http.client.HTTPConnection:
    parts = urlsplit(server.url)
    assert parts.hostname is not None
    assert parts.port is not None
    return http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)


def post(
    server: MockServer,
    body: bytes,
    path: str = "/v1/chat/completions",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = connect(server)
    try:
        conn.request("POST", path, body, {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def test_serves_the_core_reply_over_a_socket(tmp_path: Path) -> None:
    body = json.dumps(chat_body()).encode()
    with running("chat.basic", tmp_path / "journal.jsonl") as server:
        status, headers, served = post(server, body, headers=SECRET_HEADERS)
    expected, _ = respond(scenario("chat.basic"), request(body))
    assert status == 200
    assert served == expected.body
    assert headers["content-type"] == "application/json"
    assert headers["x-request-id"] == "req_canitrace_1"
    assert headers["content-length"] == str(len(served))


def test_journal_records_each_request_without_secrets(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        post(server, json.dumps(chat_body()).encode(), headers=SECRET_HEADERS)
    raw = path.read_bytes()
    assert SECRET.encode() not in raw
    assert b"session=" not in raw
    [entry] = journal(path)
    assert entry["seq"] == 1
    assert entry["expected"] is True
    names = entry["request"]["header_names"]
    assert names == sorted(names)
    assert {"authorization", "api-key", "cookie", "x-api-key"} <= set(names)


def test_seq_is_strictly_ordered_and_extra_calls_are_violations(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    body = json.dumps(chat_body()).encode()
    with running("chat.basic", path) as server:
        statuses = [post(server, body)[0] for _ in range(3)]
    assert statuses == [200, 400, 400]
    entries = journal(path)
    assert [e["seq"] for e in entries] == [1, 2, 3]
    assert [e["violation"] for e in entries] == [None, "too_many_requests", "too_many_requests"]


def test_journal_is_flushed_per_request(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        post(server, json.dumps(chat_body()).encode())
        assert len(journal(path)) == 1


def test_journals_are_deterministic(tmp_path: Path) -> None:
    def run(name: str) -> bytes:
        path = tmp_path / name
        with running("chat.cached", path) as server:
            post(server, json.dumps(chat_body()).encode(), headers=SECRET_HEADERS)
            post(server, b"not json")
            post(server, b"{}", path="/v1/models")
        return path.read_bytes()

    assert run("a.jsonl") == run("b.jsonl")


def test_query_string_is_dropped_from_route_and_journal(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        status, _, _ = post(server, json.dumps(chat_body()).encode(), "/v1/chat/completions?k=v")
    assert status == 200
    assert journal(path)[0]["path"] == "/v1/chat/completions"
    assert b"k=v" not in path.read_bytes()


def test_unknown_route_is_404_in_openai_shape(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        conn = connect(server)
        conn.request("GET", "/v1/models")
        response = conn.getresponse()
        error = json.loads(response.read())["error"]
        conn.close()
    assert response.status == 404
    assert error["type"] == "invalid_request_error"
    assert journal(path)[0]["violation"] == "unknown_route"


def test_oversized_body_is_refused_unread(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        conn = connect(server)
        conn.putrequest("POST", "/v1/chat/completions")
        conn.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
        conn.endheaders()
        response = conn.getresponse()
        response.read()
        conn.close()
    assert response.status == 413
    assert response.getheader("connection") == "close"
    [entry] = journal(path)
    assert entry["violation"] == "body_too_large"
    assert entry["request"]["sha256"] is None


def test_chunked_body_is_read(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    body = json.dumps(chat_body()).encode()
    with running("chat.basic", path) as server:
        conn = connect(server)
        conn.request(
            "POST", "/v1/chat/completions", iter([body[:10], body[10:]]), encode_chunked=True
        )
        response = conn.getresponse()
        response.read()
        conn.close()
    assert response.status == 200
    assert journal(path)[0]["request"]["message_count"] == 1


def test_keep_alive_serves_several_requests_on_one_connection(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    body = json.dumps(chat_body()).encode()
    with running("chat.basic", path) as server:
        conn = connect(server)
        statuses: list[int] = []
        for _ in range(2):
            conn.request("POST", "/v1/chat/completions", body)
            response = conn.getresponse()
            response.read()
            statuses.append(response.status)
        conn.close()
    assert statuses == [200, 400]


def _wait_for(path: Path, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} did not appear"
        time.sleep(0.02)


def test_cli_writes_ready_file_and_stops_on_sigterm(tmp_path: Path) -> None:
    ready, path = tmp_path / "ready.json", tmp_path / "journal.jsonl"
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    command = [sys.executable, "-m", "canitrace.mock", "--scenario", "chat.error", "--version", "1"]
    command += ["--journal", str(path), "--ready-file", str(ready)]
    process = subprocess.Popen(command, env=env, stderr=subprocess.PIPE)  # noqa: S603
    try:
        _wait_for(ready)
        info = json.loads(ready.read_text("utf-8"))
        assert info["script_sha256"] == script_sha256(scenario("chat.error"))
        assert info["mock_version"] == canitrace.__version__
        parts = urlsplit(str(info["url"]))
        assert parts.hostname == "127.0.0.1"
        assert parts.port
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
        conn.request("POST", "/v1/chat/completions", json.dumps(chat_body()).encode())
        assert conn.getresponse().status == 429
        conn.close()
    finally:
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr
    assert stderr == b""
    assert [e["response"]["status"] for e in journal(path)] == [429]
    assert not list(tmp_path.glob(".ready.json.*"))


def test_a_probe_on_another_path_does_not_use_up_the_script(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        conn = connect(server)
        conn.request("GET", "/v1/models")
        conn.getresponse().read()
        conn.request("POST", "/v1/chat/completions", json.dumps(chat_body()).encode())
        response = conn.getresponse()
        response.read()
        conn.close()
    assert response.status == 200
    entries = journal(path)
    assert [(e["seq"], e["response"]["status"]) for e in entries] == [(1, 404), (2, 200)]
    assert [e["violation"] for e in entries] == ["unknown_route", None]
