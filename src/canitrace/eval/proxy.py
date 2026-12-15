"""The egress proxy of the eval's phase A (ADR-0030), and the scan for the agent key.

The agent's container has no route out: its network is internal. This proxy is the one
container on that network that is also on a second, egress network, and it allows exactly:

- **package registries**, by ``CONNECT host:443`` to a fixed list of hosts for the runtime
  (PyPI, npm, Maven Central). The tunnel is TLS end to end; nothing in the container holds a
  credential for publishing, so the registries are only read;
- **the site**, built with its base URL at ``https://<site host>`` and served from the build
  output, over TLS with a certificate this proxy issues itself for the run (its CA certificate is
  the only file it hands out, ``ca_out``), both to ``CONNECT <site host>:443`` and on port 443 of
  its own network alias, so ``instrument.md``, ``llms.txt`` and ``api/v1/`` resolve as published;
- **the agent's model endpoint**: requests to ``/v1/messages`` on this proxy carrying the
  attempt's token. The proxy checks the token, replaces it with the real key, which it reads
  itself (``tools.secrets_file``) and which never enters the agent's container, and forwards to
  the upstream. It counts the tokens each answer reports and refuses further requests once the
  attempt's token limit is reached.

Everything else is refused with 403 and recorded. Every request leaves one line in the ledger
(kind, host or path, status, model and token counts), never a header value or a body.

``python -m canitrace.eval.proxy serve CONFIG`` runs the proxy; ``python -m
canitrace.eval.proxy scan ROOT`` reads the key the same way and prints, as JSON, where under ROOT
it occurs (path and byte offset, never the key). Only the standard library is used.
"""

import contextlib
import hmac
import json
import os
import select
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

KEY_NAME = "ANTHROPIC_API_KEY"
HTTP_PORT = 8080
TLS_PORT = 443
SITE_HOST = "site.canitrace.test"
"""The site's name on the attempt's network. ``.test`` is reserved (RFC 2606): it resolves
nowhere else, and it has a dot, which some agents' fetch tools require."""
MODEL_PATHS = ("/v1/messages", "/v1/messages/count_tokens")
REGISTRIES: Mapping[str, tuple[str, ...]] = {
    "python": ("pypi.org", "files.pythonhosted.org"),
    "node": ("registry.npmjs.org",),
    "java": ("repo.maven.apache.org", "repo1.maven.org", "plugins.gradle.org"),
}
"""Read-only package registries per runtime: the hosts its package manager downloads from."""
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
STRIPPED_REQUEST = HOP_BY_HOP | {
    "host",
    "content-length",
    "x-api-key",
    "authorization",
    "accept-encoding",
}
STRIPPED_RESPONSE = HOP_BY_HOP | {"content-length", "content-encoding"}
MAX_BODY = 32 * 1024 * 1024
TUNNEL_IDLE_SECONDS = 300
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".css": "text/css",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}


@dataclass(frozen=True)
class Config:
    token: str
    upstream: str
    """The model provider's base URL, ``https://api.anthropic.com``; tests use a local fake."""
    runtime: str
    site_root: str
    ledger: str
    ca_out: str
    token_limit: int
    site_host: str = SITE_HOST
    registries: tuple[str, ...] = ()

    @classmethod
    def read(cls, path: str) -> "Config":
        raw = cast(dict[str, Any], json.loads(Path(path).read_text("utf-8")))
        registries = tuple(raw.get("registries") or REGISTRIES.get(raw["runtime"], ()))
        return cls(
            token=raw["token"],
            upstream=raw["upstream"],
            runtime=raw["runtime"],
            site_root=raw["site_root"],
            ledger=raw["ledger"],
            ca_out=raw["ca_out"],
            token_limit=int(raw["token_limit"]),
            site_host=raw.get("site_host", SITE_HOST),
            registries=registries,
        )


# --- decisions (pure) ----------------------------------------------------------------------


def connect_target(authority: str) -> tuple[str, int] | None:
    """``host:port`` of a CONNECT request, lower-cased; None if malformed."""
    host, sep, port = authority.rpartition(":")
    if not sep or not host or not port.isdigit():
        return None
    return host.strip("[]").lower(), int(port)


def decide_connect(host: str, port: int, config: Config) -> str:
    """``site`` to serve the site over TLS, ``tunnel`` to a registry, or ``deny``."""
    if host == config.site_host and port == TLS_PORT:
        return "site"
    if port == TLS_PORT and host in config.registries:
        return "tunnel"
    return "deny"


def decide_request(method: str, target: str) -> str:
    """For a request made to the proxy itself: ``model`` for the model endpoint, else ``deny``
    (absolute-form requests, the plain-HTTP proxy use, are always denied)."""
    if "://" in target:
        return "deny"
    path = urllib.parse.urlsplit(target).path
    if method == "POST" and path in MODEL_PATHS:
        return "model"
    return "deny"


def presented_token(headers: Mapping[str, str]) -> str | None:
    lowered = {k.lower(): v for k, v in headers.items()}
    if "x-api-key" in lowered:
        return lowered["x-api-key"].strip()
    auth = lowered.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def token_ok(headers: Mapping[str, str], token: str) -> bool:
    presented = presented_token(headers)
    return presented is not None and hmac.compare_digest(presented.encode(), token.encode())


def upstream_headers(
    headers: Sequence[tuple[str, str]], key: str, host: str
) -> list[tuple[str, str]]:
    """The request's headers for the upstream: the attempt token and hop-by-hop headers out,
    the real key and the upstream's host in, no compression (the proxy reads the usage)."""
    kept = [(k, v) for k, v in headers if k.lower() not in STRIPPED_REQUEST]
    return [*kept, ("host", host), ("x-api-key", key), ("accept-encoding", "identity")]


def site_file(root: Path, target: str) -> Path | None:
    """The file a site request names, or None if it is outside the site or missing."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(target).path)
    candidate = (root / path.lstrip("/")).resolve()
    if not candidate.is_relative_to(root.resolve()):
        return None
    if candidate.is_dir():
        candidate = candidate / "index.html"
    return candidate if candidate.is_file() else None


@dataclass
class Usage:
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens
        )

    def document(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
        }

    def take(self, usage: Mapping[str, Any], *, output_only: bool = False) -> None:
        def number(name: str) -> int | None:
            value = usage.get(name)
            return value if isinstance(value, int) else None

        if (out := number("output_tokens")) is not None:
            self.output_tokens = out
        if output_only:
            for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
                if (value := number(name)) is not None and value > getattr(self, name):
                    setattr(self, name, value)
            return
        self.input_tokens = number("input_tokens") or 0
        self.cache_creation_input_tokens = number("cache_creation_input_tokens") or 0
        self.cache_read_input_tokens = number("cache_read_input_tokens") or 0


def usage_of(content_type: str, body: bytes) -> Usage:
    """The token counts a Messages API answer reports: a JSON message, or a server-sent event
    stream (``message_start`` carries input and cache counts, ``message_delta`` the output so
    far)."""
    usage = Usage()
    if "text/event-stream" in content_type:
        for line in body.splitlines():
            if not line.startswith(b"data:"):
                continue
            try:
                event = cast(dict[str, Any], json.loads(line[5:]))
            except ValueError:
                continue
            if event.get("type") == "message_start":
                message = cast(dict[str, Any], event.get("message") or {})
                usage.model = message.get("model") or usage.model
                usage.take(cast(dict[str, Any], message.get("usage") or {}))
            elif event.get("type") == "message_delta":
                usage.take(cast(dict[str, Any], event.get("usage") or {}), output_only=True)
        return usage
    try:
        parsed: object = json.loads(body)
    except ValueError:
        return usage
    if isinstance(parsed, dict):
        message = cast(dict[str, Any], parsed)
        usage.model = message.get("model")
        usage.take(cast(dict[str, Any], message.get("usage") or {}))
    return usage


def limit_error() -> bytes:
    return json.dumps(
        {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "message": "The token limit of this eval attempt is reached.",
            },
        }
    ).encode()


# --- the server ----------------------------------------------------------------------------


@dataclass
class State:
    config: Config
    key: str
    tls: ssl.SSLContext
    lock: threading.Lock = field(default_factory=threading.Lock)
    used: int = 0
    limit_hit: bool = False

    def record(self, entry: Mapping[str, Any]) -> None:
        line = json.dumps({"t": round(time.time(), 3), **entry}, sort_keys=True) + "\n"
        with self.lock, Path(self.config.ledger).open("a", encoding="utf-8") as ledger:
            ledger.write(line)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    state: State


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server  # pyright: ignore[reportIncompatibleVariableOverride]
    site_only = False

    def log_message(self, format: str, *args: Any) -> None:
        pass  # the ledger records requests, without header values

    @property
    def state(self) -> State:
        return self.server.state

    def _deny(self, what: str, status: int = 403) -> None:
        self.state.record({"kind": "denied", "what": what[:200], "status": status})
        body = b"refused by the eval's egress proxy\n"
        self.send_response(status)
        self.send_header("content-type", "text/plain")
        self.send_header("content-length", str(len(body)))
        self.send_header("connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    # CONNECT: registries and the site

    def do_CONNECT(self) -> None:
        target = connect_target(self.path)
        if target is None or self.site_only:
            self._deny(f"CONNECT {self.path}", 400)
            return
        host, port = target
        decision = decide_connect(host, port, self.state.config)
        if decision == "deny":
            self._deny(f"CONNECT {host}:{port}")
            return
        if decision == "site":
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.wfile.flush()
            self.state.record({"kind": "connect", "host": host, "status": 200})
            try:
                tls = self.state.tls.wrap_socket(self.connection, server_side=True)
            except (ssl.SSLError, OSError):
                self.close_connection = True
                return
            SiteHandler(tls, self.client_address, self.server)
            self.close_connection = True
            return
        try:
            upstream = socket.create_connection((host, port), timeout=30)
        except OSError as error:
            self.state.record(
                {"kind": "connect", "host": host, "status": 502, "error": type(error).__name__}
            )
            self.send_error(502)
            return
        self.send_response(200, "Connection Established")
        self.end_headers()
        self.wfile.flush()
        self.state.record({"kind": "connect", "host": host, "status": 200})
        _relay(self.connection, upstream)
        self.close_connection = True

    # requests to the proxy itself: the model endpoint

    def _model(self) -> None:
        config = self.state.config
        headers = {k: v for k, v in self.headers.items()}
        if not token_ok(headers, config.token):
            self._deny(
                f"{self.command} {urllib.parse.urlsplit(self.path).path} without the token", 401
            )
            return
        length = int(self.headers.get("content-length") or 0)
        if length > MAX_BODY:
            self._deny("request body too large", 413)
            return
        body = self.rfile.read(length) if length else b""
        with self.state.lock:
            over = self.state.used >= config.token_limit
            if over:
                self.state.limit_hit = True
        if over:
            self.state.record({"kind": "model", "path": self.path, "status": 400, "limit": True})
            error = limit_error()
            self.send_response(400)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(error)))
            self.end_headers()
            self.wfile.write(error)
            return
        parts = urllib.parse.urlsplit(config.upstream)
        host = parts.hostname or ""
        connection: HTTPConnection = (
            HTTPSConnection(host, parts.port or 443, timeout=600)
            if parts.scheme == "https"
            else HTTPConnection(host, parts.port or 80, timeout=600)
        )
        started = time.monotonic()
        try:
            connection.putrequest(
                self.command,
                parts.path.rstrip("/") + self.path,
                skip_host=True,
                skip_accept_encoding=True,
            )
            for name, value in upstream_headers(
                list(self.headers.items()), self.state.key, parts.netloc
            ):
                connection.putheader(name, value)
            connection.putheader("content-length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
        except OSError as error:
            self.state.record(
                {"kind": "model", "path": self.path, "status": 502, "error": type(error).__name__}
            )
            self.send_error(502)
            return
        captured = self._relay_response(response)
        usage = usage_of(response.getheader("content-type") or "", captured)
        with self.state.lock:
            self.state.used += usage.total
        self.state.record(
            {
                "kind": "model",
                "path": urllib.parse.urlsplit(self.path).path,
                "status": response.status,
                "ms": int((time.monotonic() - started) * 1000),
                "usage": usage.document(),
            }
        )
        connection.close()

    def _relay_response(self, response: HTTPResponse) -> bytes:
        self.send_response(response.status, response.reason)
        for name, value in response.getheaders():
            if name.lower() not in STRIPPED_RESPONSE:
                self.send_header(name, value)
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        captured = bytearray()
        while True:
            chunk = response.read1(65536)
            if not chunk:
                break
            if len(captured) < MAX_BODY:
                captured += chunk
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
        return bytes(captured)

    def _dispatch(self) -> None:
        if self.site_only:
            self._site()
        elif decide_request(self.command, self.path) == "model":
            self._model()
        else:
            self._deny(f"{self.command} {self.path}")

    def _site(self) -> None:
        if self.command not in ("GET", "HEAD"):
            self._deny(f"site {self.command}", 405)
            return
        found = site_file(Path(self.state.config.site_root), self.path)
        path = urllib.parse.urlsplit(self.path).path
        if found is None:
            self.state.record({"kind": "site", "path": path[:200], "status": 404})
            self.send_error(404)
            return
        data = found.read_bytes()
        self.state.record({"kind": "site", "path": path[:200], "status": 200})
        self.send_response(200)
        self.send_header(
            "content-type", CONTENT_TYPES.get(found.suffix, "application/octet-stream")
        )
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(data)

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _dispatch


class SiteHandler(Handler):
    """The site over TLS: on port 443, and inside an intercepted CONNECT."""

    site_only = True


def _relay(client: socket.socket, upstream: socket.socket) -> None:
    sockets = [client, upstream]
    try:
        while True:
            readable, _, broken = select.select(sockets, [], sockets, TUNNEL_IDLE_SECONDS)
            if broken or not readable:
                return
            for source in readable:
                data = source.recv(65536)
                if not data:
                    return
                (upstream if source is client else client).sendall(data)
    except OSError:
        return
    finally:
        upstream.close()


# --- certificates --------------------------------------------------------------------------


def issue_certificates(directory: Path, host: str) -> tuple[Path, Path, Path]:
    """A CA for this run and a certificate for the site's host, with openssl. Returns the CA
    certificate, the site's certificate and its key. Valid two days; the keys never leave the
    proxy's private /tmp."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    ca_key, ca_pem = directory / "ca.key", directory / "ca.pem"
    key, csr, pem, ext = (directory / n for n in ("site.key", "site.csr", "site.pem", "site.ext"))
    curve = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]

    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], check=True, capture_output=True)  # noqa: S603,S607

    openssl(
        "req", "-x509", *curve, "-keyout", str(ca_key), "-out", str(ca_pem), "-days", "2",
        "-subj", "/CN=eval site CA",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
    )  # fmt: skip
    openssl("req", *curve, "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={host}")
    ext.write_text(
        f"subjectAltName=DNS:{host}\nbasicConstraints=CA:FALSE\n"
        "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
    )
    openssl(
        "x509", "-req", "-in", str(csr), "-CA", str(ca_pem), "-CAkey", str(ca_key),
        "-set_serial", str(int.from_bytes(os.urandom(8), "big")), "-days", "2",
        "-out", str(pem), "-extfile", str(ext),
    )  # fmt: skip
    return ca_pem, pem, key


# --- entry points --------------------------------------------------------------------------


def read_key() -> str | None:
    """The agent key, from the environment or the key file, through tools.secrets_file."""
    from tools import secrets_file

    try:
        return secrets_file.api_key(KEY_NAME)
    except secrets_file.SecretsFileError as error:
        print(f"proxy: {error}", file=sys.stderr)
        return None


def serve(config_path: str) -> int:
    config = Config.read(config_path)
    key = read_key()
    if not key:
        print(f"proxy: no {KEY_NAME} in the environment or the key file", file=sys.stderr)
        return 2
    ca_pem, pem, private = issue_certificates(Path("/tmp/eval-proxy-tls"), config.site_host)  # noqa: S108
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.load_cert_chain(pem, private)
    state = State(config, key, tls)
    servers: list[_Server] = []
    for port, handler in ((HTTP_PORT, Handler), (TLS_PORT, SiteHandler)):
        server = _Server(("0.0.0.0", port), handler)  # noqa: S104 (the attempt's network only)
        server.state = state
        if port == TLS_PORT:
            # The handshake happens in the request's thread, so one slow client cannot block
            # the listener.
            server.socket = tls.wrap_socket(
                server.socket, server_side=True, do_handshake_on_connect=False
            )
        servers.append(server)
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    # The CA certificate is written last: the harness takes its presence as "ready".
    Path(config.ca_out).write_bytes(ca_pem.read_bytes())
    stop = threading.Event()

    def _stop(signum: int, frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    stop.wait()
    for server in servers:
        server.shutdown()
    return 0


def occurrences(data: bytes, needle: bytes) -> Iterator[int]:
    start = data.find(needle)
    while start != -1:
        yield start
        start = data.find(needle, start + 1)


def scan(root: str) -> int:
    """Print where the agent key occurs under ``root`` as a JSON list, never the key."""
    key = read_key()
    if not key:
        print(f"scan: no {KEY_NAME} in the environment or the key file", file=sys.stderr)
        return 2
    needles = {key.encode(), json.dumps(key)[1:-1].encode()}
    found: list[str] = []
    base = Path(root)
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        with contextlib.suppress(OSError):
            data = path.read_bytes()
            for needle in needles:
                found += [
                    f"{path.relative_to(base)} at byte {i}" for i in occurrences(data, needle)
                ]
    print(json.dumps(sorted(set(found))))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "serve":
        return serve(args[1])
    if len(args) == 2 and args[0] == "scan":
        return scan(args[1])
    print("usage: python -m canitrace.eval.proxy serve CONFIG | scan ROOT", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
