# Security policy

canitrace builds and runs third-party packages (the SDKs, frameworks and instrumentations it
measures) inside a sandbox, and renders what they emit into a public site. The sandbox, the CI
pipeline and the site are treated as security boundaries.

## Reporting a vulnerability

Please report vulnerabilities privately, through GitHub's
[private vulnerability reporting](../../security/advisories/new): on the repository's
**Security** tab, choose **Report a vulnerability**. GitHub's
[guide](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
explains the form.

Do not open a public issue, pull request or discussion for a vulnerability.

Please include what is affected (file, workflow or command, and the commit), how to reproduce it,
and what an attacker could do with it. A proof of concept helps but is not required.

We aim to acknowledge a report within 5 working days and to keep you updated until it is fixed.

## Supported versions

canitrace is pre-1.0 and has no releases besides evidence. Only the latest commit on `main` is
supported.

## Scope

In scope:

- **Sandbox escapes.** A subject reaching the host, the Docker socket, another run, or the
  network outside the run's internal network.
- **Egress that bypasses capture.** Anything a subject sends that is not recorded as evidence.
- **The prompt eval.** The agent under test reaching the model API key or the network beyond its
  proxy.
- **CI.** Workflows that expose secrets or tokens, grant more permissions than they declare, or
  run pull request code with privileges.
- **Injection into generated output.** Measured telemetry, console output or file contents that
  are not escaped in the site, `llms.txt`, `instrument.md` or the `api/v1/` documents.
- **Evidence integrity.** A bundle that verifies but differs from what was scored, or unpacking
  that writes outside its target.
- **Leaks into evidence.** Secrets or machine details that pass the privacy scan into a stored
  bundle.

Out of scope:

- Vulnerabilities in the measured packages themselves. Report those to their maintainers. Being
  measured here says nothing about their security.
- Findings that need a maintainer's own machine or credentials to be compromised first.

## How the project protects itself

- Each run gets its own Docker network with no route out. The subject runs as non-root, with a
  read-only root file system, all capabilities dropped, the default seccomp profile, resource
  limits and no mounts. Only the OBI layer adds a sidecar with the few capabilities eBPF needs;
  the code under test never gets them.
- Measuring uses dummy API keys; the mock answers every call.
- Workflows default to read-only permissions, pin every action by commit SHA, do not persist
  checkout credentials and never use `pull_request_target`. Pull requests from forks run without
  secrets.
- The model API key used by the manual eval of the coding-agent prompt (ADR-0030) lives in a
  protected environment and is read only by an egress proxy and a key scan, never by the agent.
- The harness's dependencies are locked with hashes, images are pinned by digest, and updates go
  through review after a seven-day cool-down.
- Evidence is scanned for secret-shaped strings and machine details before it is stored or
  uploaded, and uploading is a maintainer's step, never CI's.

The security model is described in [ADR-0006](docs/adr/0006-security-model.md), the sandbox in
[ADR-0012](docs/adr/0012-sandbox-runner.md) and the OBI sidecar in
[ADR-0021](docs/adr/0021-obi-layer.md).
