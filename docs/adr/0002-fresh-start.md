# ADR-0002: Start fresh; the prototype is reference only

- Status: accepted
- Date: 2026-12-07

## Context

A prototype harness measured eight agent frameworks in November 2026. It showed the approach works
(sealed sandbox, mock model as ground truth, analyser), but it had no tests, no version control of
its code, incomplete pinning, no repeated runs and no record of which code produced which result.
Its results could not be reproduced with confidence.

## Decision

This repository starts from an empty tree. The prototype is kept outside this repository as
reference. Its lessons are carried over; its code is not copied. Any behaviour taken from it is
re-implemented test-first.

## Consequences

Slower start. In return, every part of the harness has tests and a recorded reason from the
beginning. No prototype result is published.
