"""SPIKE (not part of the runner): measure a subject with an OBI sidecar in the sandbox.

Feasibility spike for OpenTelemetry eBPF Instrumentation (OBI) v1.0.0 as a canitrace layer.
It reuses the runner and ``canitrace.measure`` unchanged and swaps in an ``execute`` that adds a
fourth container, ``obi``, to the run:

- mock, collector: exactly as planned by ``runner.plan`` (hardening unchanged).
- subject: the planned argv (hardening unchanged), but started with a waiter as entrypoint:
  python, which waits for ``/tmp/canitrace-go`` in the subject's own tmpfs and then execs the
  driver the way ``launch.sh`` does for L0 (``python -I -B driver.py``, same PID, same exe).
  OBI ignores processes younger than ``min_process_age`` (5 s) and needs a few seconds to load
  its programs, so without the gate the call is over before OBI attaches.
- obi: the pinned OBI image with only the capabilities it needs, the subject's PID namespace
  (``--pid=container:<subject>``), the run's internal network, a read-only root file system and
  a read-only config file. It is the only container that is not checked by ``runner.policy``.

Order: mock + collector ready -> subject (waiting) -> obi -> OBI logs "instrumenting process"
-> touch the go file -> subject runs -> obi stopped with SIGTERM (flushes) -> collector, mock.

    uv run python scripts/obi_spike.py --out runs-obi-spike
    uv run python scripts/obi_spike.py --caps BPF,PERFMON --out runs-obi-spike  # try fewer caps

Writes the usual measurement (result.json, summary.json, evidence) plus ``obi-<run>.log`` and
``obi-argv-<run>.json`` next to it, and prints a JSON summary with the raw GenAI attributes.
"""

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import canitrace
import canitrace.runner.execute as runner_execute
from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json
from canitrace.measure import measure
from canitrace.rubric import load_rubric
from canitrace.runner.execute import (
    COMMAND_SECONDS,
    Docker,
    Execution,
    RunnerError,
    _ok,  # pyright: ignore[reportPrivateUsage]
    _signals_ignored,  # pyright: ignore[reportPrivateUsage]
    _stop,  # pyright: ignore[reportPrivateUsage]
    _wait_ready,  # pyright: ignore[reportPrivateUsage]
    cleanup,
    harness_info,
    run,
)
from canitrace.runner.plan import MOCK_PORT, OTLP_HTTP_PORT, Container, Plan

# docker.io/otel/ebpf-instrument, tag v1.0.0, multi-arch index digest (same digest on
# ghcr.io/open-telemetry/opentelemetry-ebpf-instrumentation/ebpf-instrument:v1.0.0).
# Image label org.opencontainers.image.revision = d23be0d6b709c7e7047067c7e32c2500deee51dd (tag).
OBI_IMAGE = (
    "otel/ebpf-instrument:v1.0.0"
    "@sha256:a68d70e934260f72540f157ccf4fb4adfa38f11de060d7d905696dad6a3fca02"
)
OBI_CONFIG = "/etc/obi/config.yaml"
GO_FILE = "/tmp/canitrace-go"  # noqa: S108 (the subject's private tmpfs)
ATTACH_SECONDS = 90
OBI_STOP_SECONDS = 30
ATTACHED_LOG = 'msg="Launching p.Tracer" component=generic.Tracer'

# Capabilities OBI v1.0.0 checks for application observability on kernels >= 5.11
# (pkg/obi/os.go, CheckOSCapabilities): BPF, CHECKPOINT_RESTORE, DAC_READ_SEARCH, SYS_PTRACE,
# PERFMON, NET_RAW. Measured on Docker Desktop (linuxkit 7.0.14): CHECKPOINT_RESTORE can go
# (OBI warns, everything still passes); dropping any of the other five loses the call. OBI must
# run as root: with --user=65532 the added capabilities are not effective. NET_ADMIN is only
# needed for context propagation (off); SYS_ADMIN only for the listening-port iterator in
# other network namespaces (logs an error, irrelevant for client spans).
DEFAULT_CAPS = "BPF,PERFMON,SYS_PTRACE,DAC_READ_SEARCH,NET_RAW"

DRIVER_EXITED = "/tmp/canitrace-driver-exited"  # noqa: S108
DONE_FILE = "/tmp/canitrace-done"  # noqa: S108
WAITER = f"""\
import os, sys, time
def wait_for(path, seconds):
    deadline = time.monotonic() + seconds
    while not os.path.exists(path) and time.monotonic() < deadline:
        time.sleep(0.05)
child = os.fork()
if child == 0:
    wait_for({GO_FILE!r}, 600)
    os.execv(sys.executable, [sys.executable, "-I", "-B", "/opt/subject/driver.py"])
_, status = os.waitpid(child, 0)
open({DRIVER_EXITED!r}, "w").close()
wait_for({DONE_FILE!r}, 120)
sys.exit(os.waitstatus_to_exitcode(status))
"""
"""Entrypoint of the subject. A forked child waits for the go file and then execs the L0 driver as
launch.sh does (same PID, so OBI's instrumentation of the waiting process carries over). The parent
keeps the PID namespace alive after the driver exits until the runner has stopped OBI: when a PID
namespace's init exits, the kernel SIGKILLs every process in it, OBI included, before it flushes."""


def obi_config(log_level: str = "INFO") -> dict[str, Any]:
    """OBI v1 configuration (YAML; JSON is valid YAML). Every key is from the v1.0.0 sources:

    - discovery.instrument[].exe_path, discovery.exclude_otel_instrumented_services:
      pkg/appolly/services/criteria.go, attr_glob.go. Exclusion is on by default and would drop
      the driver's traces once OBI sees its own OTLP export (devdocs/exclude-otel-...md).
    - ebpf.buffer_sizes.http (OTEL_EBPF_BPF_BUFFER_SIZE_HTTP, default 0 = no payload),
      ebpf.payload_extraction.http.genai.*: pkg/config/ebpf_tracer.go, payload_extraction.go.
      The OpenAI parser recognises OpenAI by response headers (Openai-Version, ...) or, on
      HTTP/2 only, by a "gpt*" model; the mock sends neither, so the opt-in OpenAI-compatible
      gateway allowlist (by host/port) is what matches here: pkg/ebpf/common/http/openai*.go.
    - otel_traces_export.instrumentations: default excludes genai (pkg/obi/config.go).
    """
    return {
        "log_level": log_level,
        "discovery": {
            "instrument": [{"exe_path": "*python*"}],
            "exclude_otel_instrumented_services": False,
            # OBI deletes a service's metrics when it sees the process end
            # (pkg/export/otel/metrics.go, onProcessEvent -> deleteTargetMetrics), and the
            # process poll (default 5 s) is what sees it here. On CI the driver's end was seen
            # before the GenAI metrics were exported, so they never were. One poll at start,
            # none again before OBI is stopped; min_process_age 0 so that first poll counts.
            "poll_interval": "10m",
            "min_process_age": "0s",
        },
        "ebpf": {
            "buffer_sizes": {"http": 65536},
            "payload_extraction": {
                "http": {
                    "genai": {
                        "openai": {"enabled": True},
                        "openai_compatible": {
                            "enabled": True,
                            "gateways": [{"host": "mock", "port": MOCK_PORT, "provider": "openai"}],
                        },
                    }
                }
            },
        },
        "otel_traces_export": {
            "endpoint": f"http://collector:{OTLP_HTTP_PORT}",
            "protocol": "http/protobuf",
            "instrumentations": ["http", "genai"],
            "batch_timeout": "1s",
        },
        "otel_metrics_export": {
            "endpoint": f"http://collector:{OTLP_HTTP_PORT}",
            "protocol": "http/protobuf",
            "interval": "1s",
        },
    }


class Options:
    def __init__(self, args: argparse.Namespace, workdir: Path, out: Path) -> None:
        self.caps = [c for c in args.caps.split(",") if c]
        self.user = args.user
        self.read_only = not args.writable_root
        self.no_new_privileges = not args.allow_new_privileges
        self.extra = list(args.obi_flag)
        self.linger = args.linger
        self.memory = args.memory
        self.log_level = args.log_level
        self.workdir = workdir
        self.out = out


def obi_argv(plan: Plan, options: Options, config: Path) -> list[str]:
    name = f"{plan.network}-obi"
    argv = [
        "docker",
        "create",
        f"--name={name}",
        f"--label={plan.label}",
        "--label=canitrace.role=obi",
        "--hostname=obi",
        "--cap-drop=ALL",
        *(f"--cap-add={cap}" for cap in options.caps),
        f"--pid=container:{plan.subject.name}",
        f"--network={plan.network}",
        f"--user={options.user}",
        "--pids-limit=256",
        f"--memory={options.memory}",
        f"--memory-swap={options.memory}",
        "--cpus=2",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m",
        "--pull=never",
        "--log-driver=json-file",
        "--log-opt=max-size=32m",
        "--log-opt=max-file=1",
        f"--mount=type=bind,src={config},dst={OBI_CONFIG},readonly",
        f"--env=OTEL_EBPF_CONFIG_PATH={OBI_CONFIG}",
        *options.extra,
    ]
    if options.read_only:
        argv.insert(6, "--read-only")
    if options.no_new_privileges:
        argv.insert(6, "--security-opt=no-new-privileges")
    return [*argv, OBI_IMAGE]


def waiting_subject(subject: Container) -> Container:
    """The planned subject argv, unchanged, with the waiter as entrypoint and command."""
    *options, image = subject.argv
    argv = (*options, "--entrypoint=python", image, "-I", "-B", "-c", WAITER)
    return Container(subject.role, subject.name, argv)


def _logs(docker: Docker, name: str) -> str:
    result = docker(["docker", "logs", name], timeout=COMMAND_SECONDS)
    return (result.stdout + result.stderr).decode("utf-8", "replace")


def _wait_attached(docker: Docker, plan: Plan, obi: str, sleep: Callable[[float], None]) -> float:
    started = time.monotonic()
    while True:
        logs = _logs(docker, obi)
        # "instrumenting process" is logged before the programs load (seconds earlier); the
        # generic tracer logs this once its kprobes and uprobes are attached and it reads events.
        if ATTACHED_LOG in logs:
            return time.monotonic() - started
        state = _ok(docker, ["docker", "inspect", "--format={{.State.Status}}", obi])
        if state.stdout.decode().strip() != "running":
            raise RunnerError(f"obi stopped while starting:\n{logs[-4000:]}")
        if time.monotonic() - started > ATTACH_SECONDS:
            raise RunnerError(f"obi did not instrument the subject in time:\n{logs[-4000:]}")
        sleep(0.5)


def obi_execute(
    plan: Plan,
    docker: Docker,
    *,
    timeout_seconds: int,
    check_ready: Callable[[dict[str, Any]], None] = lambda ready: None,
    ready_seconds: float = 60,
    sleep: Callable[[float], None] = time.sleep,
    options: Options,
) -> Execution:
    """runner.execute.execute with an OBI sidecar (see the module docstring)."""
    config = options.workdir / "obi-config.yaml"
    config.write_bytes(canonical_json(obi_config(options.log_level)))
    config.chmod(0o644)
    subject = waiting_subject(plan.subject)
    obi = f"{plan.network}-obi"
    argv = obi_argv(plan, options, config)
    (options.out / f"obi-argv-{plan.run_id}.json").write_text(
        json.dumps({"obi": argv, "subject": list(subject.argv)}, indent=2)
    )
    log_path = options.out / f"obi-{plan.run_id}.log"
    try:
        _ok(docker, plan.network_argv)
        for container in (plan.mock, plan.collector, subject):
            _ok(docker, container.argv)
        _ok(docker, ["docker", "start", plan.mock.name, plan.collector.name])
        check_ready(_wait_ready(docker, plan, ready_seconds, sleep))
        _ok(docker, ["docker", "start", subject.name])
        _ok(docker, argv)
        _ok(docker, ["docker", "start", obi])
        attach = _wait_attached(docker, plan, obi, sleep)
        print(f"obi-spike: obi instrumented the subject after {attach:.1f}s", file=sys.stderr)
        _ok(docker, ["docker", "exec", subject.name, "touch", GO_FILE])

        timed_out = False
        deadline = time.monotonic() + timeout_seconds
        exited = ["docker", "exec", subject.name, "test", "-e", DRIVER_EXITED]
        while docker(exited, timeout=COMMAND_SECONDS).code != 0:
            if time.monotonic() > deadline:
                timed_out = True
                break
            sleep(0.25)

        # GenAI metrics reach the periodic export (1 s) 3-6 s after the call (BPF batch, span
        # pipeline), and the shutdown flush does not reliably include them ("HTTP exporter is
        # shutdown"), so OBI keeps running for --linger seconds (default 10) first.
        sleep(options.linger)
        state = _ok(docker, ["docker", "inspect", "--format={{json .State}}", obi])
        print(f"obi-spike: obi state before stop: {state.stdout.decode().strip()}", file=sys.stderr)
        stop = ["docker", "stop", f"--time={OBI_STOP_SECONDS}", obi]
        _ok(docker, stop, timeout=OBI_STOP_SECONDS + 30)
        obi_code = int(_ok(docker, ["docker", "wait", obi]).stdout.strip())
        log_path.write_text(_logs(docker, obi))

        if timed_out:
            docker(["docker", "kill", subject.name], timeout=COMMAND_SECONDS)
        else:
            _ok(docker, ["docker", "exec", subject.name, "touch", DONE_FILE])
        waited = _ok(docker, ["docker", "wait", subject.name], timeout=COMMAND_SECONDS)
        exit_code = int(waited.stdout.strip())
        logs = _ok(docker, ["docker", "logs", subject.name])
        diff = _ok(docker, ["docker", "diff", subject.name])
        # The collector is stopped either way, so whatever OBI did export is kept.
        _stop(docker, plan.collector.name)
        _stop(docker, plan.mock.name)
        if obi_code != 0:
            print(
                f"obi-spike: obi exit code {obi_code} on SIGTERM, see {log_path}", file=sys.stderr
            )
    except BaseException:
        if not log_path.exists():
            log_path.write_text(_logs(docker, obi))
        with _signals_ignored():
            problems = cleanup(docker, plan.run_id)
        for problem in problems:
            print(f"obi-spike: cleanup of run {plan.run_id}: {problem}", file=sys.stderr)
        raise
    with _signals_ignored():
        problems = cleanup(docker, plan.run_id)
    if problems:
        raise RunnerError(f"cleanup of run {plan.run_id} failed: {problems}")
    return Execution(exit_code, timed_out, logs.stdout, logs.stderr, diff.stdout)


def _attrs(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {a["key"]: next(iter(a["value"].values()), None) for a in items}


def raw_report(directory: Path) -> dict[str, Any]:
    """Every span (name, kind, attributes) and every metric name OBI exported, for the report."""
    spans: list[dict[str, Any]] = []
    metrics: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(directory.glob("*/otlp-traces.jsonl")):
        for line in path.read_text().splitlines():
            for rs in json.loads(line).get("resourceSpans", []):
                for ss in rs.get("scopeSpans", []):
                    for span in ss.get("spans", []):
                        spans.append(
                            {
                                "run": path.parent.name,
                                "scope": ss.get("scope", {}).get("name"),
                                "name": span.get("name"),
                                "kind": span.get("kind"),
                                "status": span.get("status"),
                                "attributes": _attrs(span.get("attributes", [])),
                            }
                        )
    for path in sorted(directory.glob("*/otlp-metrics.jsonl")):
        for line in path.read_text().splitlines():
            for rm in json.loads(line).get("resourceMetrics", []):
                for sm in rm.get("scopeMetrics", []):
                    for metric in sm.get("metrics", []):
                        if not metric["name"].startswith("gen_ai"):
                            metrics.setdefault(metric["name"], [])
                            continue
                        for kind in ("histogram", "sum", "gauge"):
                            for point in metric.get(kind, {}).get("dataPoints", []):
                                metrics.setdefault(metric["name"], []).append(
                                    {
                                        "attributes": _attrs(point.get("attributes", [])),
                                        "count": point.get("count"),
                                        "sum": point.get("sum"),
                                    }
                                )
    return {"spans": spans, "metrics": metrics}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    add = parser.add_argument
    add("--subject", default="openai-python")
    add("--layer", default="L0", help="only L0 is supported: the waiter execs the L0 driver")
    add("--scenario", default="chat.basic")
    add("--repeats", type=int, default=1)
    add("--out", type=Path, default=Path("runs-obi-spike"))
    add("--caps", default=DEFAULT_CAPS, help="comma-separated --cap-add values for obi")
    add("--user", default="0:0", help="obi's --user")
    add("--writable-root", action="store_true", help="drop --read-only from obi")
    add("--allow-new-privileges", action="store_true", help="drop no-new-privileges from obi")
    add("--linger", type=float, default=10, help="seconds between subject exit and stopping obi")
    add("--memory", default="1g", help="obi's memory limit")
    add("--log-level", default="INFO", help="OBI log level")
    add("--obi-flag", action="append", default=[], help="extra docker create flag for obi")
    args = parser.parse_args(argv)
    if args.layer != "L0":
        parser.error("the spike drives L0 only")

    subject = load_subject(args.subject)
    harness = harness_info()
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="canitrace-obi-") as tmp:
        options = Options(args, Path(tmp), args.out.resolve())
        # The spike's only intervention: runner.execute.run calls this module global.
        runner_execute.execute = partial(obi_execute, options=options)  # type: ignore[assignment]
        try:
            measurement = measure(
                subject,
                args.layer,
                args.scenario,
                out=args.out,
                rubric=load_rubric("1"),
                scorer_version=canitrace.__version__,
                scorer_commit=harness.commit,
                run=partial(run, harness=harness),
                repeats=args.repeats,
                timeout_seconds=120,
            )
        except Exception as error:
            print(f"obi-spike: failed: {error}", file=sys.stderr)
            return 1
    report = {
        "directory": str(measurement.directory),
        "outcomes": measurement.summary["outcomes"],
        "raw": raw_report(measurement.directory),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
