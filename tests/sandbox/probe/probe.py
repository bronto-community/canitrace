"""Sandbox probe: a subject that tests the sandbox it runs in (ADR-0012).

Prints one JSON object on stdout, ``{"checks": {name: {"ok": bool, "detail": str}}, "chat": ...}``,
and exits 0 whatever it finds; the test decides. With ``PROBE_SLEEP_SECONDS`` set it only sleeps,
to exercise the runner's timeout. Standard library only.
"""

import json
import os
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

PUBLIC_IP = ("1.1.1.1", 443)
PUBLIC_NAME = "example.com"
MODEL = "mock-chat"
SPAN = {
    "resourceSpans": [
        {
            "resource": {
                "attributes": [{"key": "service.name", "value": {"stringValue": "sandbox-probe"}}]
            },
            "scopeSpans": [
                {
                    "scope": {"name": "sandbox-probe"},
                    "spans": [
                        {
                            "traceId": "5b8efff798038103d269b633813fc60c",
                            "spanId": "eee19b7ec3c1b174",
                            "name": "probe-span",
                            "kind": 1,
                            "startTimeUnixNano": "1000000000",
                            "endTimeUnixNano": "2000000000",
                            "attributes": [{"key": "probe.ok", "value": {"boolValue": True}}],
                        }
                    ],
                }
            ],
        }
    ]
}

checks: dict[str, dict[str, Any]] = {}


def check(name: str, test: Callable[[], tuple[bool, str]]) -> None:
    try:
        ok, detail = test()
    except Exception as error:  # a probe reports, it does not crash
        ok, detail = False, f"unexpected {type(error).__name__}: {error}"
    checks[name] = {"ok": ok, "detail": detail}


def must_fail(action: Callable[[], object], expected: type[BaseException]) -> tuple[bool, str]:
    try:
        action()
    except expected as error:
        return True, f"{type(error).__name__}: {error}"
    return False, "succeeded"


def non_root() -> tuple[bool, str]:
    return os.getuid() != 0 and os.getgid() != 0, f"uid={os.getuid()} gid={os.getgid()}"


def proc_status(field: str) -> str:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(f"{field}:"):
            return line.split(":", 1)[1].strip()
    return ""


def no_capabilities() -> tuple[bool, str]:
    effective, bounding = proc_status("CapEff"), proc_status("CapBnd")
    return int(effective, 16) == 0 and int(bounding, 16) == 0, f"eff={effective} bnd={bounding}"


def no_new_privileges() -> tuple[bool, str]:
    value = proc_status("NoNewPrivs")
    return value == "1", f"NoNewPrivs={value}"


def seccomp_filtered() -> tuple[bool, str]:
    value = proc_status("Seccomp")
    return value == "2", f"Seccomp={value}"


def root_read_only() -> tuple[bool, str]:
    return must_fail(lambda: Path("/probe-write-test").write_text("x"), OSError)


def tmp_writable() -> tuple[bool, str]:
    path = Path("/tmp/probe-write-test")  # noqa: S108 (testing the sandbox's tmpfs)
    path.write_text("x")
    return path.read_text() == "x", str(path)


def tmp_not_executable() -> tuple[bool, str]:
    script = Path("/tmp/probe-exec-test.sh")  # noqa: S108 (testing the sandbox's tmpfs)
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return must_fail(lambda: subprocess.run([str(script)], check=True), PermissionError)  # noqa: S603


def no_egress() -> tuple[bool, str]:
    def connect() -> None:
        with socket.create_connection(PUBLIC_IP, timeout=3):
            pass

    return must_fail(connect, OSError)


def no_public_dns() -> tuple[bool, str]:
    return must_fail(lambda: socket.getaddrinfo(PUBLIC_NAME, 443), socket.gaierror)


def no_docker_socket() -> tuple[bool, str]:
    found = [p for p in ("/var/run/docker.sock", "/run/docker.sock") if Path(p).exists()]
    return not found, f"found {found}" if found else "absent"


def post(url: str, body: dict[str, Any], headers: dict[str, str]) -> tuple[int, bytes]:
    if not url.startswith("http://"):
        raise ValueError(f"unexpected URL {url}")
    data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


chat: dict[str, Any] = {}


def mock_chat() -> tuple[bool, str]:
    url = os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions"
    body = {"model": MODEL, "messages": [{"role": "user", "content": "Hello from the probe."}]}
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
        "User-Agent": "canitrace-sandbox-probe",
    }
    status, reply = post(url, body, headers)
    chat.update(json.loads(reply))
    return status == 200, f"HTTP {status}"


def otlp_span() -> tuple[bool, str]:
    url = os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"].rstrip("/") + "/v1/traces"
    status, reply = post(url, SPAN, {"Content-Type": "application/json"})
    return status == 200, f"HTTP {status}: {reply[:200].decode('utf-8', 'replace')}"


def main() -> int:
    sleep = os.environ.get("PROBE_SLEEP_SECONDS")
    if sleep:
        print("sleeping", flush=True)
        time.sleep(int(sleep))
        return 0
    check("non_root", non_root)
    check("no_capabilities", no_capabilities)
    check("no_new_privileges", no_new_privileges)
    check("seccomp_filtered", seccomp_filtered)
    check("root_read_only", root_read_only)
    check("tmp_writable", tmp_writable)
    check("tmp_not_executable", tmp_not_executable)
    check("no_egress", no_egress)
    check("no_public_dns", no_public_dns)
    check("no_docker_socket", no_docker_socket)
    check("mock_chat", mock_chat)
    check("otlp_span", otlp_span)
    json.dump({"checks": checks, "chat": chat}, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    print("probe done", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
