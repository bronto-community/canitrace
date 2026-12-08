# ADR-0016: Publishing the site

- Status: accepted
- Date: 2026-12-08

## Context

ADR-0014 builds the static site in CI and keeps it as a workflow artifact, and defers publishing
until the repository is public. The repository is private in a GitHub Enterprise Cloud
organization, and reviewers want to read the pages in a browser without downloading an artifact.
GitHub Pages on that plan can restrict a site to organization members. ADR-0006 requires
read-only workflows, actions pinned by commit and no credentials persisted.

## Decision

- **Private Pages.** The site is published to GitHub Pages with access control on, so only
  members of the organization can read it. Making it public is a later, separate decision that
  goes with making the repository public and freezing the schemas (ADR-0014, Deferred).
- **Source is a workflow.** The Pages site is created with `build_type=workflow`; no branch is
  published.
- **Deploy on main only.** The `deploy` job in `ci.yml` runs only on a push to `refs/heads/main`,
  never on pull requests, schedules or manual runs, and needs `check`, `sandbox` and `site`, so a
  failing tree is never published. Pull request CI is unchanged: the job is skipped, and the
  `site` job adds the Pages artifact only on that push.
- **Least privilege.** The workflow stays `contents: read`. Only `deploy` gets `pages: write`
  and `id-token: write`. It runs no repository code, only `actions/configure-pages`,
  `actions/deploy-pages` and (in `site`) `actions/upload-pages-artifact`, all pinned by commit.
- **One deployment at a time.** The `pages` concurrency group queues deployments without
  cancelling one in progress, and the `github-pages` environment records them.

## Consequences

- Every merge to main updates the site; the URL is shown on the environment.
- Readers need an organization account; the page is not indexable or linkable from outside.
- The Pages site and its visibility are repository settings, not code: they are created once
  once by an organization admin, and a change of visibility is a settings change, not a commit.
- Going public later means changing the visibility setting and writing a superseding ADR.
