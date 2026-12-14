"""The OBI layer: OpenTelemetry eBPF Instrumentation next to the subject (ADR-0021).

Layer ``OBI`` runs the subject's L0 image unchanged and adds a fourth container, ``obi``, that
instruments the subject from outside its process with eBPF. This module holds what is specific
to it: the pinned image key, the capabilities, the configuration OBI is given, the gate the
subject is started behind and the signal that OBI is ready. ``runner.plan`` builds the argv,
``runner.policy`` checks it and ``runner.execute`` runs it.

Everything here was checked against the OBI v1.0.0 sources (tag v1.0.0, commit d23be0d6).
"""

from typing import Any, cast

LAYER = "OBI"
IMAGE_KEY = "obi"
"""The key of OBI's pin in ``runner/images.Dockerfile``."""
PACKAGE_ECOSYSTEM = "oci"
"""How the layer names what it adds: the OBI image, as a package of the OCI ecosystem."""
BASE_LAYER = "L0"
"""The layer whose image, lock and configuration the subject runs with under OBI."""

CONFIG_FILE = "/etc/obi/config.yaml"
CAPABILITIES = ("BPF", "DAC_READ_SEARCH", "NET_RAW", "PERFMON", "SYS_PTRACE")
"""What OBI needs for application traces, and nothing more. OBI v1.0.0 checks for these and
CHECKPOINT_RESTORE (pkg/obi/os.go); without CHECKPOINT_RESTORE it warns and works, without any
of these five it misses the call. NET_ADMIN (context propagation) and SYS_ADMIN are not given."""
USER = "0:0"
"""OBI runs as root: as any other user the added capabilities are not effective."""

READY_LOG = 'msg="Launching p.Tracer" component=generic.Tracer'
"""OBI's log line once its generic tracer has its probes attached, the PIDs of the first process
it instrumented in its filter, and reads events (pkg/internal/ebpf/generictracer/generictracer.go:
``Run`` loads the filter the attacher filled before it handed the tracer over,
pkg/appolly/discover/attacher.go). A process found later is added to the running tracer
concurrently, after this line; hence the gate's own process is left out of discovery
(GATE_MARK), so that the first and only process OBI instruments is the one that becomes the
driver. OBI's health endpoint only reports that OBI runs, and its instrumented-processes metric
is counted before the tracer reads events, so neither says that a call made now would be seen."""
READY_SECONDS = 90
LINGER_SECONDS = 10
"""How long OBI keeps running after the driver exited. OBI exports GenAI metrics 3 to 6 seconds
after the call; its shutdown flush does not reliably include them."""
STOP_SECONDS = 30

EXECUTABLES = {"java": "*java*", "node": "*node*", "python": "*python*"}
"""The executable OBI instruments, by subject runtime: a glob on the executable path."""

GATE_EXIT = "/tmp/canitrace-driver-exit"  # noqa: S108 (the subject's private tmpfs)
GO_SIGNAL = "SIGUSR1"
RELEASE_SIGNAL = "SIGUSR2"
GATE_MARK = "canitrace-obi-gate"
"""A word in each gate's own program and in none of the programs it runs. OBI's discovery leaves
out every process whose command line has it (``exclude_instrument``, ``cmd_args``), so the gate
itself is never instrumented and the waiting process, which becomes the driver, is the only
process OBI instruments: READY_LOG then covers it. Were the gate instrumented too, OBI would add
the waiting process to the running tracer after READY_LOG, racing the go signal and the exec, and
sometimes miss it, and with it the call."""
WAITER = """\
import os, signal, sys
r = int(sys.argv[1])
if os.read(r, 1) != b"g":
    os._exit(125)
os.close(r)
for ignored in (signal.SIGPIPE, signal.SIGXFSZ):
    signal.signal(ignored, signal.SIG_DFL)
signal.pthread_sigmask(signal.SIG_SETMASK, set())
os.execvp(sys.argv[2], sys.argv[2:])
"""
"""The process GATE holds the image's command in: it waits for the go on the pipe whose read end
is its first argument, then restores the signal state and execs the command (same PID)."""
GATE = f"""\
# {GATE_MARK}
import os, signal, sys
blocked = {{signal.{GO_SIGNAL}, signal.{RELEASE_SIGNAL}}}
signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
os.mkfifo({GATE_EXIT!r}, 0o600)
r, w = os.pipe()
child = os.fork()
if child == 0:
    os.close(w)
    os.set_inheritable(r, True)
    waiter = [sys.executable, "-I", "-B", "-c", {WAITER!r}, str(r)]
    os.execv(sys.executable, [*waiter, *sys.argv[1:]])
os.close(r)
signal.sigwait({{signal.{GO_SIGNAL}}})
os.write(w, b"g")
os.close(w)
_, status = os.waitpid(child, 0)
code = os.waitstatus_to_exitcode(status)
code = 128 - code if code < 0 else code
with open({GATE_EXIT!r}, "w") as f:
    f.write(f"{{code}}\\n")
signal.sigwait({{signal.{RELEASE_SIGNAL}}})
sys.exit(code)
"""
"""The subject's command under OBI, given by the runner, run by the image's Python with the
image's own entrypoint and command as arguments.

A forked child replaces itself with WAITER, a Python program of its own (so its command line
lacks GATE_MARK and OBI instruments it, not the gate), which waits on a pipe and then execs the
image's command (same PID, so OBI's instrumentation of the waiting process carries over). The
parent passes the go on when the
runner sends GO_SIGNAL, which docker-init forwards; after the child exits it writes the exit code
to the FIFO GATE_EXIT, which the runner reads, and waits for RELEASE_SIGNAL before it exits with
the same code. The PID namespace OBI joins dies with the subject's init, killing OBI before it
can flush, so the subject must outlive the driver until OBI is stopped. No polling, no files but
the FIFO in the subject's own tmpfs, nothing in the image changes."""

NODE_GATE = f"""\
// {GATE_MARK}
const {{ execFileSync, spawn }} = require("node:child_process");
const {{ writeFileSync }} = require("node:fs");
const {{ constants }} = require("node:os");
const command = process.argv.slice(1);
const child = `
const env = {{ ...process.env }};
delete env.NODE_CHANNEL_FD;
delete env.NODE_CHANNEL_SERIALIZATION_MODE;
const command = ["env", "--default-signal=PIPE,XFSZ", ...process.argv.slice(1)];
process.on("{GO_SIGNAL}", () => process.execve("/usr/bin/env", command, env));
process.once("disconnect", () => setInterval(() => {{}}, 2 ** 30));
process.send("ready");
`;
const alive = setInterval(() => {{}}, 2 ** 30);
let ready = false, go = false, released = false, code = null;
const finish = () => {{ if (code !== null && released) process.exit(code); }};
process.on("{GO_SIGNAL}", () => {{ go = true; if (ready) waiting.kill("{GO_SIGNAL}"); }});
process.on("{RELEASE_SIGNAL}", () => {{ released = true; finish(); }});
execFileSync("mkfifo", ["-m", "600", {GATE_EXIT!r}]);
const waiting = spawn(process.execPath, ["-e", child, ...command], {{
  stdio: ["inherit", "inherit", "inherit", "ipc"],
}});
waiting.once("message", () => {{
  waiting.disconnect();
  ready = true;
  if (go) waiting.kill("{GO_SIGNAL}");
}});
waiting.on("exit", (status, signal) => {{
  code = signal ? 128 + constants.signals[signal] : status;
  writeFileSync({GATE_EXIT!r}, `${{code}}\\n`);
  finish();
}});
"""
"""The gate of a Node.js subject, the same protocol as GATE in the image's ``node``.

Node.js cannot fork, so the parent spawns a second ``node`` that waits (OBI's one poll finds
it, and leaves out the parent by GATE_MARK, which the waiting program lacks) and reports over IPC
that its handler is in place. The parent forwards GO_SIGNAL to it, and the waiting process
replaces itself (``process.execve``, same PID) with the image's command through ``env
--default-signal=PIPE,XFSZ``, which resets the two signals Node.js ignores to their defaults, as
GATE does, and leaves the IPC channel out of the environment (its socket is closed
on disconnect). The parent writes the exit code to the FIFO (``mkfifo`` from coreutils) and
exits with it on RELEASE_SIGNAL; a timer keeps it alive until then, as Node.js would otherwise
exit with nothing left to do."""

JAVA_PAUSE = "/tmp/canitrace-driver-pause"  # noqa: S108 (the subject's private tmpfs)
JAVA_GATE = f"""\
# {GATE_MARK}
go=0 released=0 code=125
trap 'go=1' {GO_SIGNAL.removeprefix("SIG")}
trap 'released=1' {RELEASE_SIGNAL.removeprefix("SIG")}
mkfifo -m 600 {GATE_EXIT} || exit 125
java=$1
shift
"$java" -XX:+UnlockDiagnosticVMOptions -XX:+PauseAtStartup \\
  -XX:PauseAtStartupFile={JAVA_PAUSE} "$@" &
child=$!
while [ "$go" = 0 ]; do sleep 0.2 & wait $!; done
tries=0
until [ -e {JAVA_PAUSE} ] || [ "$tries" -ge 600 ]; do sleep 0.05; tries=$((tries + 1)); done
rm -f {JAVA_PAUSE}
while :; do
  wait "$child"
  code=$?
  kill -0 "$child" 2>/dev/null || break
done
echo "$code" > {GATE_EXIT}
while [ "$released" = 0 ]; do sleep 0.2 & wait $!; done
exit "$code"
"""
"""The gate of a Java subject, the same protocol as GATE in the image's POSIX shell.

A JVM can neither fork nor exec, and the image has neither Python nor Node.js. The gate starts
the image's command at once, with HotSpot's diagnostic option ``PauseAtStartup``, which makes the
JVM create ``PauseAtStartupFile`` early in its start-up and wait until the file is removed (the
java executable, so OBI's one poll finds it; its command line lacks GATE_MARK). On GO_SIGNAL the
gate removes the file and the same process goes on to become the driver; nothing else of the
command changes. The JVM pauses before it installs its signal handlers, which is why OBI's Java
agent injection is turned off for Java subjects (``config``). The parent writes the exit code to
the FIFO and exits with it on RELEASE_SIGNAL. The shell polls for the go and the release (short
sleeps, which run no java), since a POSIX shell can only wait for a signal by waiting for a
child; the JVM polls for its pause file every 100 ms."""

GATES = {
    "java": ("sh", "-c", JAVA_GATE, "canitrace-gate"),
    "node": ("node", "-e", NODE_GATE),
    "python": ("python", "-I", "-B", "-c", GATE),
}
"""The command each runtime's gate runs as, before the image's command."""


def gate_command(runtime: str, image_command: tuple[str, ...]) -> tuple[str, ...]:
    """``--entrypoint`` value and arguments that run ``image_command`` behind the gate."""
    if runtime not in GATES:
        raise ValueError(f"the OBI gate has no program for runtime {runtime!r}")
    if not image_command:
        raise ValueError("the subject image has no entrypoint or command to run")
    return (*GATES[runtime], *image_command)


HARNESS_KEYS = (
    "discovery.exclude_instrument",
    "discovery.min_process_age",
    "discovery.poll_interval",
    "javaagent.enabled",
    "log_level",
    "otel_metrics_export.interval",
    "otel_traces_export.batch_timeout",
)
"""Keys of `config` that serve the harness, not the instrumentation a deployment would run: the
one poll that finds the subject behind the gate, leaving the gate itself out, short export
intervals so nothing waits for shutdown, the log level the runner reads OBI's readiness
from (ADR-0029), and, for Java, OBI's Java agent injection turned off because of the gate, which a
deployment keeps on (ADR-0032)."""
WIRING_KEYS = ("otel_metrics_export.endpoint", "otel_traces_export.endpoint")
"""Keys of `config` that point OBI at the sandbox's collector; a deployment supplies its own."""


def deployment_config(measured: dict[str, Any]) -> dict[str, Any]:
    """A measured configuration without the harness's keys and the wiring: what a deployment
    would give OBI to instrument as measured (ADR-0029)."""
    dropped = set(HARNESS_KEYS) | set(WIRING_KEYS)

    def strip(value: dict[str, Any], prefix: str) -> dict[str, Any]:
        kept: dict[str, Any] = {}
        for key, item in value.items():
            path = f"{prefix}{key}"
            if path in dropped:
                continue
            nested = cast(dict[str, Any], item) if isinstance(item, dict) else None
            if nested is None:
                kept[key] = item
            elif stripped := strip(nested, f"{path}."):
                kept[key] = stripped
        return kept

    return strip(measured, "")


def config(*, runtime: str, collector: str) -> dict[str, Any]:
    """OBI's configuration for one run (YAML; JSON is valid YAML). Every key is from v1.0.0.

    - Discovery: instrument the subject's runtime executable. OBI skips processes that export
      OTLP themselves by default (``exclude_otel_instrumented_services``), and every driver sets
      up the OpenTelemetry SDK, so that is off. One poll when OBI starts, which finds the subject
      waiting behind the gate (``min_process_age`` 0), and none until OBI is stopped: OBI deletes
      a process's metrics when a poll sees it gone, before they are exported. The gate's own
      process is left out (GATE_MARK), so the waiting process is the only one instrumented and
      in the tracer's filter when READY_LOG is logged.
    - GenAI: OBI reads request and response bodies only with an HTTP buffer size (default 0) and
      only for the providers turned on. It recognises OpenAI by its ``openai-*`` response
      headers and Anthropic by its ``anthropic-ratelimit-*`` headers, which the mock sends as the
      real APIs do. Bedrock it recognises by an InvokeModel response header or an AWS host
      (ADR-0022), neither of which a Converse call to the mock has. Gemini it recognises by the
      ``x-gemini-service-tier`` response header, which the mock sends on a success as the real
      API does, or a Google API host (ADR-0023). All four are on whatever the subject calls, as
      one deployment would have them. Azure OpenAI has no switch of its own: OBI would see it as
      OpenAI by the same headers, which Azure's API does not document (ADR-0025).
      The trace export leaves ``genai`` out by default.
    - Export: OTLP/HTTP to the sandbox's collector, short batches so nothing waits for shutdown.
    - Java: OBI injects a Java agent of its own into every JVM by default (``javaagent``, for TLS
      inside the JVM, virtual-thread context and JVM runtime metrics) through the JVM's dynamic
      attach, which needs the JVM's SIGQUIT handler. The gate holds the JVM before it installs
      that handler, so the injection would be refused after OBI's two-second wait, or race the go;
      it is turned off, and the call, plain HTTP to the mock, is read from the socket as for every
      runtime (ADR-0032).
    """
    if runtime not in EXECUTABLES:
        raise ValueError(f"OBI has no executable to instrument for runtime {runtime!r}")
    java = {"javaagent": {"enabled": False}} if runtime == "java" else {}
    return {
        **java,
        "log_level": "INFO",
        "discovery": {
            "instrument": [{"exe_path": EXECUTABLES[runtime]}],
            "exclude_otel_instrumented_services": False,
            "exclude_instrument": [{"cmd_args": f"*{GATE_MARK}*"}],
            "poll_interval": "10m",
            "min_process_age": "0s",
        },
        "ebpf": {
            "buffer_sizes": {"http": 65536},
            "payload_extraction": {
                "http": {
                    "genai": {
                        "openai": {"enabled": True},
                        "anthropic": {"enabled": True},
                        "bedrock": {"enabled": True},
                        "gemini": {"enabled": True},
                    }
                }
            },
        },
        "otel_traces_export": {
            "endpoint": collector,
            "protocol": "http/protobuf",
            "instrumentations": ["http", "genai"],
            "batch_timeout": "1s",
        },
        "otel_metrics_export": {
            "endpoint": collector,
            "protocol": "http/protobuf",
            "interval": "1s",
        },
    }
