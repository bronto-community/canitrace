"""HTTP server around the pure mock core (ADR-0004, ADR-0011).

Requests are handled one at a time under a lock, so sequence numbers and journal lines are
strictly ordered. Each journal line is flushed before the reply is sent.
"""

import contextlib
import socket
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BufferedIOBase
from typing import Any, BinaryIO, cast, override
from urllib.parse import urlsplit

from canitrace.mock import (
    anthropic_messages,
    azure_openai_chat,
    bedrock_converse,
    gemini_generate_content,
    openai_chat,
    openai_responses,
)
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Reply, Request, journal_line

Doc = dict[str, Any]

type Respond = Callable[[Doc, Request], tuple[Reply, Doc]]
type Served = Callable[[str, str], bool]


def _route(route: tuple[str, str]) -> Served:
    return lambda method, path: (method, path) == route


PROTOCOLS: dict[str, tuple[Served, Respond]] = {
    openai_chat.API: (_route(openai_chat.ROUTE), openai_chat.respond),
    openai_responses.API: (_route(openai_responses.ROUTE), openai_responses.respond),
    anthropic_messages.API: (_route(anthropic_messages.ROUTE), anthropic_messages.respond),
    azure_openai_chat.API: (_route(azure_openai_chat.ROUTE), azure_openai_chat.respond),
    bedrock_converse.API: (bedrock_converse.served, bedrock_converse.respond),
    gemini_generate_content.API: (
        gemini_generate_content.served,
        gemini_generate_content.respond,
    ),
}
"""Each API the mock speaks: which requests are for its one operation, and its pure core
(ADR-0011, ADR-0018). Bedrock's and Gemini's routes have the model in their path (ADR-0022,
ADR-0023); Azure OpenAI's is OpenAI's under the prefix /openai (ADR-0025). OpenAI's Responses API
shares the Chat Completions mock's base URL; a streamed response is sent whole."""

SOCKET_TIMEOUT_SECONDS = 10


class BodyError(ValueError):
    """The request body could not be read according to its framing headers."""


class MockServer(ThreadingHTTPServer):
    """Serves one scenario and appends one journal line per request.

    Closing it shuts down open connections and waits for their threads, so no request is cut
    off half-way through its journal line.
    """

    daemon_threads = False
    block_on_close = True

    def __init__(self, scenario: Doc, journal: BinaryIO, host: str = "127.0.0.1", port: int = 0):
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        if scenario.get("api") not in PROTOCOLS:
            raise ValueError(f"the mock does not speak {scenario.get('api')!r}")
        self.scenario = scenario
        self._served, self._respond = PROTOCOLS[scenario["api"]]
        self.journal = journal
        self._lock = threading.Lock()
        self._seq = 0
        self._calls = 0
        self._closed = False
        self._connections: set[socket.socket] = set()
        super().__init__((host, port), _Handler)

    @property
    def url(self) -> str:
        """Base URL of the server, without a path. OpenAI clients take ``url + "/v1"``, Azure
        OpenAI clients ``url + "/openai/v1/"``, Anthropic, Bedrock and Gemini clients the URL
        itself."""
        host, port = self.server_address[:2]
        host = str(host)
        return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"

    @override
    def process_request(self, request: Any, client_address: Any) -> None:
        with self._lock:
            self._connections.add(request)
        super().process_request(request, client_address)

    @override
    def shutdown_request(self, request: Any) -> None:
        with self._lock:
            self._connections.discard(request)
        super().shutdown_request(request)

    @override
    def handle_error(self, request: Any, client_address: Any) -> None:
        """Stay quiet when a peer resets or times out a connection; report anything else."""
        if isinstance(sys.exc_info()[1], ConnectionError | TimeoutError):
            return
        super().handle_error(request, client_address)

    @override
    def server_close(self) -> None:
        """Stop serving, end open connections, then wait for their threads."""
        with self._lock:
            self._closed = True
            for connection in self._connections:
                with contextlib.suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
        super().server_close()

    def handle_one(
        self, method: str, path: str, headers: list[tuple[str, str]], body: bytes | None
    ) -> Reply | None:
        """Number the request, compute the reply and append its journal line, in one step.

        Returns None once the server is closing; such a request is neither served nor journaled.
        """
        with self._lock:
            if self._closed:
                return None
            self._seq += 1
            if self._served(method, path):
                self._calls += 1
            request = Request(self._seq, method, path, headers, body, self._calls)
            reply, entry = self._respond(self.scenario, request)
            self.journal.write(journal_line(entry))
            self.journal.flush()
        return reply


def _read_chunked(rfile: BufferedIOBase) -> bytes | None:
    """Decode a chunked body; None if it grows past MAX_BODY_BYTES."""
    body = bytearray()
    while True:
        line = rfile.readline(1024)
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError as e:
            raise BodyError("bad chunk size") from e
        if size == 0:
            while rfile.readline(1024).strip():
                pass  # trailers
            return bytes(body)
        if len(body) + size > MAX_BODY_BYTES:
            return None
        body += rfile.read(size)
        rfile.readline(1024)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_SECONDS

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Silence the default stderr access log; the journal is the record."""

    @override
    def version_string(self) -> str:
        return "canitrace-mock"

    def _read_body(self) -> bytes | None:
        """The body, or None if it is larger than MAX_BODY_BYTES (and then left unread)."""
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            body = _read_chunked(self.rfile)
        else:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as e:
                raise BodyError("bad content-length") from e
            if length < 0:
                raise BodyError("negative content-length")
            body = None if length > MAX_BODY_BYTES else self.rfile.read(length)
        if body is None:
            self.close_connection = True
        return body

    def _serve(self) -> None:
        try:
            body = self._read_body()
        except BodyError:
            # Recorded like any other body that is not JSON; the stream is unusable after it.
            body = b""
            self.close_connection = True
        path = urlsplit(self.path).path
        reply = cast(MockServer, self.server).handle_one(
            self.command, path, list(self.headers.items()), body
        )
        if reply is None:
            self.close_connection = True
            return
        self.send_response_only(reply.status)
        for name, value in reply.headers:
            self.send_header(name, value)
        self.send_header("content-length", str(len(reply.body)))
        if self.close_connection:
            self.send_header("connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(reply.body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _serve
