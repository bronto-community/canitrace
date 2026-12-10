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

The tests marked `docker` run on GitHub-hosted runners with `CANITRACE_REQUIRE_DOCKER=1`, so a
missing daemon fails rather than skips. The `check` jobs run everything else.

### CI layout

A single `sandbox` job took about 6.5 minutes with three subjects (December 2026): 6¼ minutes of
it were the docker tests, about 1½ minutes for openai-python and 2¼ for each framework subject,
and 10 seconds for the runner and probe. Nearly all of a subject's time is its sandbox runs (3
layers × 3 scenarios × 2 repeats, a few seconds each) plus three cold image builds. The time
grew linearly with the catalogue, so the docker tests are split:

- `subjects` prints the catalogue's subject ids (`canitrace.catalogue.subject_ids()`) as JSON.
- `sandbox (runner)` runs the docker tests of no subject (`pytest --without-subjects`).
- `sandbox (<subject>)` is a matrix over that list, one job per subject
  (`pytest --subject <id>`), with `fail-fast: false`. A test belongs to a subject when it is
  parametrized with `subject` (`tests/conftest.py`); a subject that selects no tests fails with
  pytest's exit code 5, so a new subject cannot pass CI untested. Adding a subject needs no
  workflow edit.
- `sandbox` needs all of them, runs `if: always()` and fails unless every one succeeded, so a
  required check can name it whatever the matrix holds.

The wall-clock time is now that of the slowest subject plus the listing job, about 3½ minutes,
until the matrix outgrows the account's concurrent-job limit.

Rejected for now:

- **Caching subject images or build layers** (`actions/cache`, buildx `type=gha`). Cache
  entries written by a pull request are scoped to its merge ref, and main reads only its own, so
  a pull request could not poison main's runs; but the gain is small (builds are a minor part of
  a subject's job; the images are 300–400 MB each, so saving and restoring them costs about what
  the hash-checked install does) and a cache would hide registry rot from the weekly run, which
  exists to catch it. If builds come to dominate, the safe shape is: restore everywhere, save only
  on pushes to main, keyed by the image's content tag.
- **Skipping unaffected subjects on pull requests.** With the matrix it saves runner minutes,
  not wall-clock time, and a wrong mapping from changed files to subjects (the shared context,
  the helpers, the rubric) would pass a pull request that breaks main. Worth revisiting when the
  matrix outgrows the concurrent-job limit.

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

## Amendment, 2026-12-09: leftovers of interrupted runs

Killed measurement runs left mock and collector containers and their networks running for hours
(issue #31). The cleanup above runs only while the runner's process does; a SIGKILL, a crash of
the interpreter or a closed terminal skipped it. Three additions:

- **Signals.** The command-line entry points (`canitrace.runner`, `canitrace.measure`) turn
  SIGTERM and SIGHUP, like SIGINT, into `KeyboardInterrupt` (`execute.signals_interrupt`), so
  every context manager and the run's cleanup run on the way out. Each docker command of the
  teardown gets 60 seconds, so an interrupted run exits in bounded time, and removing what is
  already gone is not an error.
- **Owner labels.** Every container and the network also carry `canitrace.owner.host`,
  `canitrace.owner.pid` and `canitrace.owner.started` (the process start time as `ps -o lstart`
  reports it, so a reused PID is not mistaken for the owner). They are plan inputs, checked like
  the rest of the argv; they do not reach the subject or the evidence.
- **Sweep** (`runner.sweep`). Before every run, and by
  `python -m canitrace.runner cleanup [--dry-run] [--run-id ID] [--stale-after SECONDS]`, the
  runner groups everything labelled `canitrace.run_id` by run and removes a run when its owner is
  on this host and that process is gone or has another start time. A run whose owner is alive is
  never touched, however old. Runs without owner labels (an older harness) or from another host
  sharing the daemon cannot be judged that way; they count as gone once their newest resource is
  older than six hours, far beyond the longest possible run (a one-hour timeout plus bounded
  steps). Anything without a `canitrace.run_id` label is never looked at. When in doubt (no `ps`,
  an unparsable creation time) a run counts as alive. A failing sweep is reported and does not
  stop the run.

Rejected: a heartbeat label or file, which needs a writer thread and a clock threshold and still
guesses; and removing every canitrace resource at start-up, which would break concurrent runs on
a shared daemon.

## Amendment, 2026-12-09: an Azure-shaped name for the mock

For the Azure OpenAI API (ADR-0025) the mock also answers to `canitrace.openai.azure.com`, a
second `--network-alias` next to `mock`, so that the subject calls a host shaped like an Azure
OpenAI resource's. The alias exists only on the run's `--internal` network; nothing resolves it
outside the sandbox and no request leaves it. Every other API keeps `mock` alone
(`runner.plan.mock_aliases`).

## Amendment, 2026-12-09: the Node.js pin

Node.js subjects (ADR-0026) build on `node:26.14.0-trixie-slim`, pinned by its multi-arch index
digest in `runner/images.Dockerfile` under the key `node`, next to the collector, Python and OBI.
The mock and the probe stay on Python.
