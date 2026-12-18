"""``python -m canitrace.refresh``: see the package's documentation (ADR-0017)."""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from canitrace.catalogue import CatalogueError, load_subject, subject_ids
from canitrace.refresh import (
    DEFAULT_COOLDOWN_DAYS,
    HELD_ROLES,
    REMINDER,
    Drift,
    Registries,
    apply_refresh,
    drift,
)

DOCUMENT_VERSION = 1
MONTHLY_ITEM = (
    "research new first-class / OTel-community GenAI instrumentation for our languages and "
    "frameworks"
)
ISSUE_MARKER = "<!-- canitrace drift report -->"


def _date(drifted: Drift) -> str:
    latest = drifted.latest
    return latest.published.date().isoformat() if latest and latest.published else "?"


def _layers(drifted: Drift) -> str:
    return ",".join(drifted.package.layers)


def format_text(found: Sequence[Drift], cooldown_days: int) -> str:
    """Drift per subject and package: ``pinned -> latest (date)``, held packages marked."""
    lines: list[str] = []
    for subject in dict.fromkeys(d.subject for d in found):
        rows = [d for d in found if d.subject == subject]
        behind = [d for d in rows if d.behind or d.error or d.too_new]
        if not behind:
            lines.append(f"{subject}: current")
        else:
            lines.append(f"{subject}:")
        for drifted in rows:
            package = drifted.package
            if drifted.error:
                lines.append(f"  {package.name}: registry error: {drifted.error}")
                continue
            resolution = drifted.resolution
            if resolution is None:
                continue
            if drifted.behind:
                mark = "" if drifted.proposed else f"  [held: {package.role}]"
                latest = drifted.latest.version if drifted.latest else "?"
                lines.append(
                    f"  {package.name} {package.pinned} -> {latest}"
                    f" ({_date(drifted)}, {_layers(drifted)}){mark}"
                )
            if resolution.too_new:
                published = resolution.too_new.published
                when = published.date().isoformat() if published else "?"
                lines.append(
                    f"  {package.name} {package.pinned} ({when}, {_layers(drifted)}) is a pin "
                    f"inside the {cooldown_days}-day cool-down [too_new]"
                )
            if resolution.held:
                published = resolution.held.published
                when = published.date().isoformat() if published else "?"
                lines.append(
                    f"  {package.name} {resolution.held.version} ({when}) is in the "
                    f"{cooldown_days}-day cool-down"
                )
            lines.extend(f"  {package.name}: {note}" for note in resolution.notes)
    return "\n".join(lines)


def summary(found: Sequence[Drift]) -> dict[str, int]:
    return {
        "subjects": len({d.subject for d in found}),
        "subjects_behind": len({d.subject for d in found if d.behind}),
        "packages_behind": sum(d.behind for d in found),
        "proposed": sum(d.proposed for d in found),
        "held": sum(d.behind and not d.proposed for d in found),
        "too_new": sum(d.too_new for d in found),
        "errors": sum(d.error is not None for d in found),
    }


def document(found: Sequence[Drift], now: datetime, cooldown_days: int) -> dict[str, object]:
    subjects: dict[str, list[dict[str, object]]] = {}
    for drifted in found:
        subjects.setdefault(drifted.subject, []).append(drifted.document())
    return {
        "version": DOCUMENT_VERSION,
        "checked": now.isoformat(),
        "cooldown_days": cooldown_days,
        "summary": summary(found),
        "subjects": [{"id": k, "packages": v} for k, v in subjects.items()],
    }


def issue_body(found: Sequence[Drift], now: datetime, cooldown_days: int) -> str:
    """The tracking issue's body: a table of what is behind, notes, and the monthly item."""
    counts = summary(found)
    lines = [
        ISSUE_MARKER,
        f"Drift of the subjects' declared packages on {now.date().isoformat()}, from "
        f"`python -m canitrace.refresh --check` (cool-down {cooldown_days} days, ADR-0017). "
        "The weekly ci run rewrites this body.",
        "",
        f"{counts['subjects_behind']} of {counts['subjects']} subjects are behind: "
        f"{counts['proposed']} package(s) the tool would move, {counts['held']} held.",
        "",
    ]
    behind = [d for d in found if d.behind]
    if behind:
        lines += [
            "| Subject | Package | Role | Layers | Pinned | Latest | Released |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for drifted in behind:
            latest = drifted.latest.version if drifted.latest else "?"
            lines.append(
                f"| {drifted.subject} | `{drifted.package.name}` | {drifted.package.role} | "
                f"{_layers(drifted)} | {drifted.package.pinned} | {latest} | {_date(drifted)} |"
            )
        lines += [
            "",
            "Roles `subject` and `layer` move with `uv run python -m canitrace.refresh <subject>`; "
            f"{', '.join(f'`{r}`' for r in HELD_ROLES)} move with the application pipeline, "
            "by hand. Either way, redo the subject's research and re-measure it.",
        ]
    else:
        lines.append("No subject is behind.")
    notes = [
        f"- {d.subject}, `{d.package.name}`: {note}"
        for d in found
        for note in (
            ([f"registry error: {d.error}"] if d.error else [])
            + (list(d.resolution.notes) if d.resolution else [])
            + (
                [f"the pinned {d.package.pinned} is inside the cool-down (too_new)"]
                if d.too_new
                else []
            )
            + (
                [f"{d.resolution.held.version} is in the cool-down"]
                if d.resolution and d.resolution.held
                else []
            )
        )
    ]
    if notes:
        lines += ["", "<details><summary>Notes</summary>", "", *notes, "", "</details>"]
    lines += ["", f"### Monthly, {now:%B %Y}", "", f"- [ ] {MONTHLY_ITEM}", ""]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.refresh",
        description="Move subjects' declared packages to their newest releases (ADR-0017).",
    )
    parser.add_argument("subjects", nargs="*", metavar="SUBJECT", help="default: all")
    parser.add_argument("--check", action="store_true", help="change nothing, print the drift")
    parser.add_argument("--json", action="store_true", help="print the drift as JSON")
    parser.add_argument(
        "--cooldown-days",
        type=int,
        default=DEFAULT_COOLDOWN_DAYS,
        help=f"ignore releases younger than this (default {DEFAULT_COOLDOWN_DAYS})",
    )
    parser.add_argument(
        "--no-bootstrap",
        action="store_true",
        help="keep Python L3-auto's requirements.in (skips its Docker step)",
    )
    parser.add_argument(
        "--issue-body", type=Path, help="with --check: also write the tracking issue's body here"
    )
    args = parser.parse_args(argv)
    if args.cooldown_days < 0:
        parser.error("--cooldown-days must not be negative")
    if args.issue_body and not args.check:
        parser.error("--issue-body needs --check")
    known = subject_ids()
    ids: list[str] = args.subjects or known
    unknown = sorted(set(ids) - set(known))
    if unknown:
        parser.error(f"unknown subject(s) {unknown}; known: {known}")
    try:
        subjects = [load_subject(subject_id) for subject_id in ids]
    except CatalogueError as error:
        print(f"the catalogue does not load: {error}", file=sys.stderr)
        return 2
    now = datetime.now(UTC)
    found = drift(subjects, Registries(), now, timedelta(days=args.cooldown_days))
    errors = any(d.error for d in found)
    if args.json:
        print(json.dumps(document(found, now, args.cooldown_days), indent=2))
    else:
        print(format_text(found, args.cooldown_days))
    if args.check:
        if args.issue_body:
            args.issue_body.write_text(issue_body(found, now, args.cooldown_days), "utf-8")
        return 2 if errors else 1 if any(d.proposed or d.too_new for d in found) else 0
    failed = False
    out = sys.stderr if args.json else sys.stdout
    for subject in subjects:
        proposals = [d for d in found if d.subject == subject.id and d.proposed]
        if not proposals:
            continue
        outcome = apply_refresh(subject, proposals, run_bootstrap=not args.no_bootstrap)
        if outcome.error:
            failed = True
            print(f"{subject.id}: not refreshed, restored: {outcome.error}", file=out)
            continue
        print(f"{subject.id}: refreshed", file=out)
        for where, (old, new) in sorted(outcome.moved.items()):
            print(f"  {where} {old} -> {new}", file=out)
    if any(d.proposed for d in found):
        print(f"\n{REMINDER}", file=out)
    return 2 if errors else 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
