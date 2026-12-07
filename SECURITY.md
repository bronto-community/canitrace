# Security policy

canitrace executes third-party packages (the SDKs and frameworks it measures) inside a sandbox.
We treat the sandbox and the CI pipeline as security boundaries.

## Reporting a vulnerability

Please report vulnerabilities privately through
[GitHub private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
on this repository. Do not open a public issue.

We aim to acknowledge reports within 5 working days.

## Scope

In scope: sandbox escapes, egress that bypasses capture, CI workflows that expose secrets or run
untrusted code with privileges, and injection through measured telemetry into generated pages.

The security model is described in [ADR-0006](docs/adr/0006-security-model.md).
