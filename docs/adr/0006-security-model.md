# ADR-0006: Security model

- Status: accepted
- Date: 2026-12-07

## Context

canitrace's purpose is to run other people's code: SDKs, frameworks and, later, subject
definitions contributed from outside. It renders their output into public pages. It also needs at
least one real model API key for fidelity checks.

## Decision

**The sandbox is a security boundary.** Subject containers have no network egress (every request is
captured and answered locally), run as non-root with a read-only root filesystem, all capabilities
dropped, the default seccomp profile and resource limits, and never get the Docker socket.

**CI assumes pull requests are hostile.** A pull request that changes a subject or adapter is
arbitrary code execution. Workflows default to `contents: read`, pin every action by commit SHA,
do not persist checkout credentials and never use `pull_request_target`. Fork pull requests run
without secrets. Real API keys live only in a protected environment used by scheduled and manually
approved jobs.

**Our own supply chain is locked.** Python dependencies are locked with hashes; container images
are referenced by digest; updates come through Dependabot with a cool-down period and review.
Released images and evidence are signed once publishing starts.

**Measured output is untrusted input.** Telemetry, console output and file contents from subjects
are escaped wherever they are rendered.

Vulnerabilities are reported privately (see `SECURITY.md`).

## Consequences

Some conveniences are off the table (no auto-merge of updates, no secrets in fork pull requests,
no running contributed subjects with privileges). Each new workflow and each sandbox change is
reviewed against this ADR.
