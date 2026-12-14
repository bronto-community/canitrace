"""The eval's egress proxy (ADR-0030): its allow-list, the token swap, usage accounting and the
token limit. The server runs in-process against a local fake upstream; no Docker, no model."""

import http.client
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from canitrace.eval import proxy
from canitrace.eval.proxy import Config

TOKEN = "eval-attempt-0123456789abcdef"  # noqa: S105 (a test token)
KEY = "upstream-key-for-tests"  # not a real key: the fake upstream checks for it


def config(tmp_path: Path, upstream: str = "http://127.0.0.1:9", limit: int = 1000) -> Config:
    return Config(
        token=TOKEN,
        upstream=upstream,
        runtime="python",
        site_root=str(tmp_path / "site"),
        ledger=str(tmp_path / "ledger.jsonl"),
        ca_out=str(tmp_path / "ca.pem"),
        token_limit=limit,
        registries=proxy.REGISTRIES["python"],
    )


# --- decisions -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("authority", "decision"),
    [
        ("pypi.org:443", "tunnel"),
        ("files.pythonhosted.org:443", "tunnel"),
        ("PyPI.org:443", "tunnel"),
        ("site.canitrace.test:443", "site"),
        ("pypi.org:80", "deny"),
        ("registry.npmjs.org:443", "deny"),
        ("api.anthropic.com:443", "deny"),
        ("collector:4318", "deny"),
        ("example.com:443", "deny"),
        ("169.254.169.254:443", "deny"),
    ],
)
def test_connect_allows_only_the_runtimes_registries_and_the_site(
    tmp_path: Path, authority: str, decision: str
) -> None:
    target = proxy.connect_target(authority)
    assert target is not None
    assert proxy.decide_connect(*target, config(tmp_path)) == decision


def test_malformed_connect_targets() -> None:
    assert proxy.connect_target("pypi.org") is None
    assert proxy.connect_target(":443") is None
    assert proxy.connect_target("[::1]:443") == ("::1", 443)


@pytest.mark.parametrize(
    ("method", "target", "decision"),
    [
        ("POST", "/v1/messages", "model"),
        ("POST", "/v1/messages?beta=true", "model"),
        ("POST", "/v1/messages/count_tokens", "model"),
        ("GET", "/v1/messages", "deny"),
        ("POST", "/v1/complete", "deny"),
        ("POST", "/v1/files", "deny"),
        ("GET", "http://pypi.org/simple/", "deny"),
        ("POST", "http://api.anthropic.com/v1/messages", "deny"),
    ],
)
def test_requests_to_the_proxy(method: str, target: str, decision: str) -> None:
    assert proxy.decide_request(method, target) == decision


def test_the_token_is_checked_and_replaced_by_the_key() -> None:
    assert proxy.token_ok({"X-Api-Key": TOKEN}, TOKEN)
    assert proxy.token_ok({"authorization": f"Bearer {TOKEN}"}, TOKEN)
    assert not proxy.token_ok({"x-api-key": "other"}, TOKEN)
    assert not proxy.token_ok({}, TOKEN)
    headers = [
        ("X-Api-Key", TOKEN),
        ("Authorization", f"Bearer {TOKEN}"),
        ("Host", "proxy:8080"),
        ("Connection", "keep-alive"),
        ("Accept-Encoding", "gzip"),
        ("anthropic-version", "2023-06-01"),
    ]
    out = proxy.upstream_headers(headers, KEY, "api.anthropic.com")
    assert ("anthropic-version", "2023-06-01") in out
    assert ("x-api-key", KEY) in out
    assert ("host", "api.anthropic.com") in out
    assert all(TOKEN not in v for _, v in out)
    assert [k for k, _ in out].count("x-api-key") == 1
    assert ("accept-encoding", "identity") in out


def test_site_files_stay_inside_the_site(tmp_path: Path) -> None:
    root = tmp_path / "site"
    (root / "api").mkdir(parents=True)
    (root / "index.html").write_text("start")
    (root / "instrument.md").write_text("steps")
    (tmp_path / "secret.txt").write_text("no")
    assert proxy.site_file(root, "/instrument.md") == (root / "instrument.md").resolve()
    assert proxy.site_file(root, "/") == (root / "index.html").resolve()
    assert proxy.site_file(root, "/../secret.txt") is None
    assert proxy.site_file(root, "/%2e%2e/secret.txt") is None
    assert proxy.site_file(root, "/missing.md") is None


def test_usage_from_a_message_and_from_a_stream() -> None:
    counts = {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_creation_input_tokens": 100,
        "cache_read_input_tokens": 1000,
    }
    message: dict[str, Any] = {"model": "claude-sonnet-5-5", "usage": counts}
    usage = proxy.usage_of("application/json", json.dumps(message).encode())
    assert (usage.model, usage.total) == ("claude-sonnet-5-5", 1115)
    stream = b"".join(
        b"event: x\ndata: " + json.dumps(e).encode() + b"\n\n"
        for e in (
            {
                "type": "message_start",
                "message": {**message, "usage": {**counts, "output_tokens": 1}},
            },
            {"type": "content_block_delta"},
            {"type": "message_delta", "usage": {"output_tokens": 42}},
        )
    )
    usage = proxy.usage_of("text/event-stream; charset=utf-8", stream)
    assert usage.output_tokens == 42
    assert usage.input_tokens == 10
    assert usage.total == 1152
    assert proxy.usage_of("application/json", b"not json").total == 0


# --- the server, in-process ----------------------------------------------------------------


class _Upstream(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict[str, Any]]] = []

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["content-length"]))
        _Upstream.seen.append(
            {"headers": dict(self.headers.items()), "path": self.path, "body": body}
        )
        if self.headers.get("x-api-key") != KEY:
            self.send_response(401)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        reply = json.dumps(
            {"model": "claude-sonnet-5-5", "usage": {"input_tokens": 300, "output_tokens": 400}}
        ).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


@pytest.fixture
def running(tmp_path: Path) -> Iterator[tuple[int, Config]]:
    _Upstream.seen = []
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    cfg = config(tmp_path, f"http://127.0.0.1:{upstream.server_address[1]}", limit=1000)
    (tmp_path / "site").mkdir()
    server = proxy._Server(("127.0.0.1", 0), proxy.Handler)  # pyright: ignore[reportPrivateUsage]
    server.state = proxy.State(cfg, KEY, tls=None)  # pyright: ignore[reportArgumentType]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], cfg
    server.shutdown()
    upstream.shutdown()


def _post(port: int, path: str, token: str) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request(
        "POST",
        path,
        body=b'{"model":"m"}',
        headers={"x-api-key": token, "content-type": "application/json"},
    )
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, data


def _ledger(cfg: Config, entries: int = 1) -> list[dict[str, Any]]:
    """The ledger once it has ``entries`` lines: the proxy records a call after answering it."""
    path = Path(cfg.ledger)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        lines = path.read_text().splitlines() if path.exists() else []
        if len(lines) >= entries:
            return [json.loads(line) for line in lines]
        time.sleep(0.02)
    raise AssertionError(f"the ledger has fewer than {entries} entries")


def test_the_model_call_goes_upstream_with_the_key_and_is_counted(
    running: tuple[int, Config],
) -> None:
    port, cfg = running
    status, body = _post(port, "/v1/messages?beta=true", TOKEN)
    assert status == 200
    assert b"usage" in body
    (seen,) = _Upstream.seen
    assert seen["path"] == "/v1/messages?beta=true"
    assert seen["headers"]["x-api-key"] == KEY
    assert TOKEN not in json.dumps(seen["headers"])
    (entry,) = _ledger(cfg)
    assert entry["kind"] == "model"
    assert entry["usage"]["input_tokens"] == 300
    assert KEY not in Path(cfg.ledger).read_text()
    assert TOKEN not in Path(cfg.ledger).read_text()


def test_a_wrong_token_never_reaches_upstream(running: tuple[int, Config]) -> None:
    port, cfg = running
    status, _ = _post(port, "/v1/messages", "someone-else")
    assert status == 401
    assert _Upstream.seen == []
    assert _ledger(cfg)[0]["kind"] == "denied"


def test_the_token_limit_stops_further_calls(running: tuple[int, Config]) -> None:
    port, cfg = running
    assert _post(port, "/v1/messages", TOKEN)[0] == 200  # 700 tokens
    assert _post(port, "/v1/messages", TOKEN)[0] == 200  # 1400: over from now on
    _ledger(cfg, 2)  # the proxy counts a call once it has answered it
    status, body = _post(port, "/v1/messages", TOKEN)
    assert status == 400
    assert b"token limit" in body
    assert len(_Upstream.seen) == 2
    assert _ledger(cfg, 3)[-1]["limit"] is True


def test_plain_http_proxying_and_other_destinations_are_refused(
    running: tuple[int, Config],
) -> None:
    port, cfg = running
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("GET", "http://example.com/")
    assert connection.getresponse().status == 403
    connection.close()
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("CONNECT", "example.com:443")
    assert connection.getresponse().status == 403
    connection.close()
    assert [e["kind"] for e in _ledger(cfg, 2)] == ["denied", "denied"]


def test_the_key_scan_reports_places_not_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "transcript.jsonl").write_bytes(b"xx" + KEY.encode() + b"yy")
    (tmp_path / "clean.txt").write_text("nothing")
    monkeypatch.setattr(proxy, "read_key", lambda: KEY)
    assert proxy.scan(str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert json.loads(out) == ["a/transcript.jsonl at byte 2"]
    assert KEY not in out
