# Before making the repository public

Settings that are free only on public repositories, or exist only there. Turn them on the day the
repository goes public.

- [ ] Secret scanning and push protection.
- [ ] Code scanning with CodeQL (default setup, Python and GitHub Actions).
- [ ] OpenSSF Scorecard workflow and badge.

Before flipping visibility:

- [ ] Run the local denylist check over the full history, not only the working tree.
- [ ] Review every issue, pull request and release asset for content that must not be public.

Go-live. GitHub Pages is retired: the site is built by CI and served from Vercel under the
custom domain held in the repository variable `SITE_BASE_URL`.

- [ ] Make the repository public.
- [ ] Enable private vulnerability reporting (SECURITY.md links to it).
- [ ] Attach the custom domain (`SITE_BASE_URL`) to the Vercel project.
- [ ] Relax Vercel deployment protection for production only; previews stay protected.
- [ ] Verify that the custom domain serves the site, and that the old `*.vercel.app` alias
      behaves as intended (redirects to the custom domain or stays protected).
- [ ] Confirm that the repository variable `SITE_BASE_URL` holds the custom domain's URL, so
      `llms.txt`, `instrument.md` and the evidence links use it.

Format version 1 was frozen on 2026-12-22 (ADR-0037); nothing is left to freeze at publication.
