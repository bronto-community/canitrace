# ADR-0024: Evidence bundles as release assets, one release per measurement day

- Status: accepted
- Date: 2026-12-09

## Context

ADR-0005 decided to store run evidence as GitHub release assets, addressed by SHA-256, and
ADR-0009 made the digest of a run's evidence index the digest of its evidence. ADR-0013 and
ADR-0014 deferred the rest to F6: results commit only `result.json` and each repeat's manifest and
evidence index, the raw evidence (OTLP exports, mock journal, console output, file system diff,
lock file, OBI log) stays in the local measurement directory, and the site says evidence "is not
published yet". A new rubric or semantic conventions version must be able to score stored
evidence again (ADR-0001, ADR-0009), so tooling, not only people, must be able to fetch it.

Measured on the 84 committed results (252 runs, 2026-12-07 to 2026-12-09): 20 MB raw, about
80 KB per run, of which the lock file is about 64 KB. Packed per run as `.tar.gz`, a run is 11 to
67 KB, 34 KB on average, 8.6 MB in all. Stored as unique files instead, the 252 runs hold 1.4 MB
compressed, because lock files, empty exports and journals repeat. At the planned scale (about 10
subjects, 5 layers, 3 scenarios, 3 repeats: 450 runs a week) that is roughly 15 MB a week as
per-run bundles, under 1 GB a year; the committed tree only ever names the latest 450 or so.

Options weighed, at zero extra cost on the organization's plan:

- **Commit to the main branch.** Every clone carries every week's evidence forever. GitHub
  recommends repositories under 10 GB and objects under 1 MB; generated files belong elsewhere.
- **An orphan evidence branch in this repository.** Git would deduplicate the lock files (about
  130 MB a year), but a default clone fetches every branch, so every contributor pays for it.
- **A separate evidence repository.** Deduplicated and out of the main clone, but a second
  repository to create, permit, protect and flip to public, and pushes need write tokens.
- **Git LFS.** Included quota (250 GiB storage and bandwidth on Enterprise Cloud), but every CI
  checkout and clone with LFS spends bandwidth, and overage is metered.
- **OCI artifacts in GHCR (oras).** Container registry storage is free "for now" with a month's
  notice; private packages otherwise count against the Packages quota. It needs another tool,
  package permissions and package visibility managed apart from the repository.
- **Release assets (ADR-0005).** No total size or bandwidth limit and no quota, in this
  repository, with its visibility and permissions. Limits: 2 GiB per asset, 1000 assets per
  release. Downloads through the API count against the API rate limit.

## Decision

Keep ADR-0005 and fix the details.

- **Bundle.** One per run: a gzip-compressed tar of `manifest.json`, `evidence-index.json` and
  every file the index lists, at the path it lists, and nothing else. It is packed
  deterministically (sorted members, no times or owners, mode 0644) and named
  `<digest>.tar.gz`, where `<digest>` is the evidence digest the result names.
- **Verification.** A bundle is accepted only if the index hashes to its name, the manifest to
  the digest the index names, and every file to its size and digest in the index, with no file
  missing or extra and only regular files. Unpacking reads into memory with a size cap and never
  writes a path the index did not list. Since the committed results name the same digests, a
  verified bundle is exactly the evidence its result was scored from.
- **Place.** One release per UTC day a run started, tagged `evidence-YYYY-MM-DD` from the index's
  `started_at`. From 2026-12-19 on, a day is split into 16 releases, `evidence-YYYY-MM-DD-<h>`,
  `<h>` being the first hex character of the bundle's digest, because a full measuring pass
  (about 1070 bundles) no longer fits the 1000-asset cap; earlier days keep their single release.
  Releases are marked pre-release and never latest. Where a bundle lives follows from committed
  documents alone, so results need no new field and no schema changes. A release holds at most 1000
  runs; the upload refuses more, which would need a new ADR.
- **Privacy gate.** Runs are sealed (ADR-0012): dummy keys only, the mock journal keeps header
  names but no values, the containers are called `subject`, `mock` and `obi`. Before a bundle is
  stored or uploaded, `canitrace.evidence.privacy` scans every file for secret-shaped strings
  (private keys, GitHub, AWS, Google and `sk-` keys, bearer tokens, JWTs), `/Users/...` paths, and
  this machine's host name, user name, home directory and the values of its secret-looking
  environment variables, and refuses on any finding without repeating it. The docker tests run
  the same gate on every run they measure. Evidence is never rewritten: what the scan would find
  must be kept out at capture time.
- **Commands.** `python -m canitrace.results add` verifies, scans and packs every repeat into a
  local store (`evidence-store/`, ignored by git) before adding the entry. `python -m
  canitrace.evidence` packs (`pack`, `collect` for runs found under directories), re-hashes
  (`verify`), downloads, verifies and unpacks a run as the runner left it for scoring again
  (`fetch`), and uploads the local bundles of committed results that are not stored yet
  (`upload`, through the GitHub CLI, creating the day's release when needed). Uploading is a
  maintainer's step with write access, never CI's.
- **Checks.** `python -m canitrace.results check --evidence github` requires every committed
  digest to be stored; with `--evidence-listed-only` it lists release assets, otherwise it
  downloads and verifies every bundle. CI's `evidence` job lists on every run and verifies in the
  weekly canary, with the read-only workflow token; `deploy` needs it, so the site never links to
  evidence that is not stored.
- **Site.** Built with `--evidence-url <server>/<repository>/releases/download`, each evidence
  digest on the provenance footer links to its bundle. Those are the only links that leave the
  site; nothing is fetched while building.

Not decided here, still deferred from ADR-0013: keeping subject images by digest (images are
rebuilt from their hashed locks, and each bundle holds the lock file), and the repeat count and
the flaky gate before publication.

## Consequences

- Every committed result can be checked and scored again from stored evidence by digest. All 84
  results committed today re-score byte-identically from their bundles.
- Bundles repeat their lock files, so they add up to about 0.8 GB a year at the planned scale
  instead of about 130 MB deduplicated; release assets have no total size limit, so this is
  accepted for one self-contained file per run.
- A new result cannot reach the site until its evidence is uploaded: measure, `results add`,
  `evidence upload`, then the pull request.
- Anyone with write access can delete a release asset. Tampering is detected (the digests are in
  git) but deletion is not prevented; a tag ruleset for `evidence-*` or immutable releases can
  be added as settings later.
- Private Pages links to private release assets work only for signed-in readers with access to
  the repository; when the repository goes public, the evidence goes public with it, so the
  go-public review covers the releases.
- Downloading every bundle costs one API request per bundle, which is why pull requests only
  list assets and the weekly canary verifies them all.

## Amendment, 2026-12-15: Vercel instead of GitHub Pages

The site now deploys to a Vercel project through the Build Output API, with the `deploy
(vercel)` job described in ADR-0016; its address comes from the `SITE_BASE_URL` repository
variable. The deploy still runs only after the evidence job passed, so the rule that no page
links to unstored evidence holds. The consequence about "Private Pages" links now reads: links
to private release assets work only for signed-in readers with access to the repository,
whatever hosts the site.
