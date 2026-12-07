# Before making the repository public

Settings that are free only on public repositories, or exist only there. Turn them on the day the
repository goes public.

- [ ] Secret scanning and push protection.
- [ ] Code scanning with CodeQL (default setup, Python and GitHub Actions).
- [ ] Private vulnerability reporting (SECURITY.md already points to it).
- [ ] OpenSSF Scorecard workflow and badge.

Before flipping visibility:

- [ ] Run the local denylist check over the full history, not only the working tree.
- [ ] Review every issue, pull request and release asset for content that must not be public.

With the first publication (ADR-0014):

- [ ] Deploy the site to GitHub Pages from the `site` CI job's build.
- [ ] Freeze the result, run-manifest and evidence-index schemas in `src/canitrace/schemas/FROZEN`
      (ADR-0009).
