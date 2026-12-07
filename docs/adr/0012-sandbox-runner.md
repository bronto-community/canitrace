# ADR-0012: The sandbox runner

- Status: accepted
- Date: 2026-12-07

## Context

ADR-0006 makes the sandbox a security boundary and ADR-0009 fixes what a run must leave behind:
a run manifest written before it starts and an evidence index over everything it produced. The
mock (ADR-0011) and the OTLP reader exist; something has to put a subject, the mock and a
collector together, seal them off, run them and collect the files.

## Decision

### Topology

Each run gets its own Docker network, created with `--internal`, so it has no route out. Three
containers join it:

- **mock**: the mock image (below), running `python -m canitrace.mock` for the run's scenario on
  port 8080. canitrace's `src/` is bind-mounted read-only; the journal is the only writable file.
- **collector**: `otel/opentelemetry-collector-contrib` with a configuration we generate: the
  OTLP receiver on 4317 (gRPC) and 4318 (HTTP), one `file` exporter per signal writing JSON lines,
  the `health_check` extension, and nothing else. No batch processor.
- **subject**: the image under test, by its image id, with `OTEL_EXPORTER_OTLP_ENDPOINT`,
  `OPENAI_BASE_URL`, an obviously fake `OPENAI_API_KEY`, `HOME=/tmp` and the layer's
  configuration as environment variables. The layer may not override the wiring. It gets no
  mounts at all.

Containers reach each other by network alias (`mock`, `collector`). Hostnames are fixed to the
role, so a container id never leaks into telemetry as `host.name`.

### Hardening

Every container gets the same flags from one function, `runner.policy.hardening`: read-only root
file system, `--cap-drop=ALL`, `no-new-privileges`, user `65532:65532`, a PID limit, memory with
equal memory-swap, a CPU limit, a size-limited `/tmp` tmpfs with `noexec,nosuid,nodev`, `--init`,
the run's internal network only, `--pull=never`, and a size-capped `json-file` log. The default
seccomp profile stays on. The subject has the largest limits but is otherwise the strictest: no
mounts.

`runner.policy.violations` checks a finished argv against that policy: every required flag
present exactly once, only allow-listed options, only long options, no root user, no
`security-opt` other than `no-new-privileges`, bind mounts read-only unless under `/evidence/`,
none for the subject, and the Docker socket nowhere. The planner refuses a plan with any
violation, and a test removes each required flag and adds each forbidden one to every container
to prove the check catches it. Loosening the sandbox therefore means editing the policy on
purpose.

The probe subject (`tests/sandbox/probe`) checks the result from the inside: non-root, no
capabilities, no-new-privileges, a seccomp filter, a read-only root, a writable but
non-executable `/tmp`, no TCP to a public address, no public DNS, no Docker socket, and that it
can still reach the mock and the collector.

### The docker CLI

The runner drives the `docker` CLI with argument lists, never a shell. A plan is plain data, the
exact argv of every step, so it can be reviewed, logged and unit-tested without Docker. The CLI
is already on every developer machine and CI runner, so there is no SDK dependency to lock and
audit. Execution goes through one callable, which tests replace with a fake.

### Readiness and shutdown

The mock writes its ready file to its own `/tmp`. The collector image has no shell, and the host
cannot reach an internal network. So the runner polls with `docker exec` into the mock, which has
Python: one small script reads the ready file and requests the collector's `health_check`
endpoint, which answers only after every pipeline has started. A documented endpoint is sturdier
than matching a log line. If either container stops while starting, the run fails at once. The
ready file's script digest and mock version must match the manifest.

The subject then runs against a wall-clock timeout. On timeout it is killed and the run records
`timed_out: true` with the exit code Docker reports. Its stdout and stderr come from `docker logs`,
kept apart, and `docker diff` gives the file-system diff.

The file exporter buffers writes and flushes them on shutdown. The runner therefore stops the
collector, then the mock, with SIGTERM (`docker stop`) and requires a clean exit before it reads
any file. A collector that does not exit cleanly fails the run.

### Cleanup

Every container and the network carry the label `canitrace.run_id=<run id>`. Whatever happens
(an error, a timeout, Ctrl-C or SIGTERM), the runner removes everything with that label before
it returns; further signals are ignored while it does. docker commands run in their own session,
so a terminal Ctrl-C reaches only the runner.

### Permissions of the evidence files

Sandbox containers run as a user that owns nothing on the host. The runner creates the four
files they write (three OTLP files and the journal) before the run, world-writable, and
bind-mounts each file on its own. No directory of the host is writable from a container. After
the run the files go back to `0644` and stay owned by the user who ran the harness.

### Evidence layout

`<out>/<run_id>/` holds `manifest.json`, written before the sandbox starts, and, once the run
completes, `evidence-index.json`, both validated and canonical. Next to them:
`otlp-traces.jsonl`, `otlp-metrics.jsonl`, `otlp-logs.jsonl`, `mock-journal.jsonl`,
`stdout.txt`, `stderr.txt`, `filesystem-diff.txt` and `lock/<lock file name>`. Every file is
listed even when empty: "nothing emitted" is evidence. If the sandbox fails, the manifest stays
and there is no index; a run without an index is not evidence. `image_digest` is the subject's
image id from `docker image inspect`, and the subject is started by that id.

`docker diff` also reports the `--init` binary that Docker adds; the line is identical in every
run and is kept, like everything else, as captured.

### Images

The collector and the mock's Python image are pinned in `runner/images.json` as `name:tag@digest`,
where the digest is the multi-arch index, so the same pin runs on arm64 laptops and amd64 CI.
Current pins: collector-contrib 0.166.0 and Python 3.14.10-slim, the newest Python the unit
tests cover.

The mock needs canitrace's runtime dependencies (jsonschema validates the scenario). The runner
builds a small mock image from the pinned Python image, installing `mock_image/requirements.txt`
with `--require-hashes`; a test keeps that file equal to `uv.lock`. The image tag is derived from
everything it is built from, so it is rebuilt only when one of them changes. canitrace's own
code is not copied in, so the image does not change with every commit; the manifest's harness
commit and dirty flag say which code ran. The runner therefore runs from a git checkout.

### CI

A separate `sandbox` job runs the tests marked `docker` (the probe and the timeout case) on a
GitHub-hosted runner, with `CANITRACE_REQUIRE_DOCKER=1` so a missing daemon fails rather than
skips. The `check` job runs everything else.

### Deferred

- **Egress and DNS logs** (`egress-log`, `dns-log`): isolation comes from the internal network
  for now, so blocked attempts are prevented but not recorded. A logging resolver and a sink for
  outbound connections come later.
- **Stronger isolation**: gVisor (`--runtime=runsc`) and rootless Docker. Both change the
  policy's allow-list deliberately when they come.
- **Digest updates**: Dependabot does not see `images.json` or the `PYTHON_IMAGE` build argument.
  Automated, reviewed updates of these pins come with F8.
- **Disk quotas** for the OTLP files: the run's timeout bounds them today, a size cap does not.
- **Mock and collector digests in the manifest**: run-manifest v1 has no field for them; they
  follow from the harness commit.

## Consequences

- A run is one command, and its plan can be inspected without Docker.
- The policy lives in one place and a test guards it, so weakening the sandbox shows up in
  review.
- Every run needs Docker, network access once to pull and build the pinned images, and a git
  checkout of the harness.
- Each run costs a few seconds of setup (network, three containers, readiness), which repeats
  multiply.
