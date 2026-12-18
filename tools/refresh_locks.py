"""Refresh the subjects' dependency locks and report what moved (ADR-0013, ADR-0017).

Subject locks are measured inputs, so they are refreshed by a maintainer, not by a bot. This tool
regenerates every lock the way it was made: the ``uv pip compile`` command in each lock's own
header (same resolver, universal, Python version, ``--generate-hashes``) plus ``--upgrade`` and
the cool-down (``--exclude-newer`` seven days back, so transitive packages respect it too; a lock's
pin that is itself newer keeps its own upload time via ``--exclude-newer-package``), L0
first because every other layer is constrained to L0's pins, and L3-auto's ``requirements.in``
regenerated first with ``tools/bootstrap_requirements.py`` (ADR-0019, needs Docker).

Node.js subjects lock with npm (ADR-0026): L0's ``package-lock.json`` is resolved afresh from its
``package.json`` (``npm install --package-lock-only --ignore-scripts``), every other layer starts
from L0's new lock and adds its own packages, so L0's pins stay. npm runs in the pinned Node.js
image (network on, as an image build), so every lock is written by the same npm.

Java subjects lock with Gradle (ADR-0032): each layer's ``gradle.lockfile`` and
``gradle/verification-metadata.xml`` are removed and written afresh by its build's ``resolveAll``
task with ``--write-locks --write-verification-metadata sha256``, L0 first, in the pinned Gradle
image. The BOMs in ``build.gradle.kts`` pin what they manage, so the other layers resolve L0's
versions and add their own packages; the catalogue check after the refresh says if one moved.

Everything is resolved in a scratch copy of ``subjects/``; the checkout is only written without
``--check``. Direct pins in ``requirements.in`` and ``package.json`` (the measured versions,
chosen by dated research) are never moved: only what they pull in changes.

    uv run python -m tools.refresh_locks [--subject ID] [--check] [--no-bootstrap]

``--check`` exits 1 if any lock or generated requirements file would change and 2 if a refresh
fails. A changed lock is a changed measured input: re-measure the subject before publishing.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from canitrace.catalogue import (
    CATALOGUE_DIR,
    GRADLE_VERIFICATION,
    NPM_MANIFEST,
    CatalogueError,
    Subject,
    load_subject,
    lock_pins,
    requirement_pins,
    subject_ids,
)
from canitrace.refresh import DEFAULT_COOLDOWN_DAYS, Registries
from canitrace.refresh.registry import RegistryError
from canitrace.runner.plan import pinned_images
from tools import bootstrap_requirements as bootstrap

REMINDER = (
    "Changed locks change measured inputs: re-measure the affected subjects "
    "(and review results) before publishing. Results are not touched by this tool."
)
_VERSION = re.compile(r"^(?:(?P<epoch>\d+)!)?(?P<release>\d+(?:\.\d+)*)(?P<rest>.*)$")
_PRE = re.compile(r"(?:^|[._-]?)(a|b|c|rc|alpha|beta|pre|preview|dev)\d*", re.IGNORECASE)


@dataclass(frozen=True)
class Change:
    name: str
    old: str | None
    new: str | None

    @property
    def kind(self) -> str:
        return "added" if self.old is None else "removed" if self.new is None else "changed"


def is_prerelease(version: str) -> bool:
    """Whether a PEP 440 version is an alpha, beta, release candidate or dev release."""
    match = _VERSION.match(version)
    return bool(match and _PRE.match(match["rest"]))


def major(version: str) -> int | None:
    match = _VERSION.match(version)
    return int(match["release"].split(".")[0]) if match else None


def is_major_bump(old: str | None, new: str | None) -> bool:
    if old is None or new is None:
        return False
    before, after = major(old), major(new)
    return before is not None and after is not None and after > before


def diff_pins(old: Mapping[str, str], new: Mapping[str, str]) -> list[Change]:
    """Package changes between two ``name -> version`` maps, sorted by name."""
    return [
        Change(name, old.get(name), new.get(name))
        for name in sorted(old.keys() | new.keys())
        if old.get(name) != new.get(name)
    ]


def flags(change: Change) -> list[str]:
    found: list[str] = []
    if change.new is not None and is_prerelease(change.new):
        found.append("pre-release")
    if is_major_bump(change.old, change.new):
        found.append("major")
    return found


@dataclass
class LayerResult:
    layer: str
    changes: list[Change]
    files_changed: list[str]
    """Files (relative to the subject directory) whose bytes differ."""


def format_subject(subject_id: str, results: Sequence[LayerResult]) -> str:
    """A compact report: one line per package change, with the layers it applies to."""
    moved = [r for r in results if r.files_changed]
    if not moved:
        return f"{subject_id}: unchanged"
    grouped: dict[tuple[str, str | None, str | None], list[str]] = defaultdict(list)
    for result in moved:
        for change in result.changes:
            grouped[(change.name, change.old, change.new)].append(result.layer)
    lines = [f"{subject_id}: {len(grouped)} package change(s) in {len(moved)} layer(s)"]
    for (name, old, new), layers in sorted(grouped.items(), key=lambda item: item[0][0]):
        change = Change(name, old, new)
        where = "all layers" if len(layers) == len(moved) and len(moved) > 3 else ",".join(layers)
        flag = "".join(f"  [{f}]" for f in flags(change))
        lines.append(f"  {name} {old or '(new)'} -> {new or '(removed)'}  ({where}){flag}")
    for result in moved:
        if not result.changes:
            lines.append(
                f"  {result.layer}: hashes or file text only ({', '.join(result.files_changed)})"
            )
    return "\n".join(lines)


def without_cooldown(args: Sequence[str]) -> list[str]:
    """``args`` without uv's ``--exclude-newer`` options (uv records them in the header it
    writes; the lock's own command stays free of them, so a rerun uses a fresh cut-off)."""
    kept: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("--exclude-newer", "--exclude-newer-package"):
            skip = True
        elif not arg.startswith(("--exclude-newer=", "--exclude-newer-package=")):
            kept.append(arg)
    return kept


def compile_command(lock: Path, cooldown_args: Sequence[str] = ()) -> list[str]:
    """The ``uv pip compile`` command a lock's header records, with ``--upgrade`` and, for the
    cool-down, ``cooldown_args`` (``--exclude-newer`` and the per-package exceptions)."""
    for line in lock.read_text("utf-8").splitlines():
        text = line.lstrip("# ").strip()
        if text.startswith("uv pip compile "):
            args = without_cooldown(text.split()[3:])
            return ["uv", "pip", "compile", "--upgrade", *cooldown_args, *args]
    raise SystemExit(f"{lock}: no 'uv pip compile' command in its header")


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cooldown_args(
    pins: Mapping[str, str],
    published: Mapping[str, datetime | None],
    now: datetime,
    cooldown: timedelta,
) -> list[str]:
    """uv's cool-down: ``--exclude-newer`` at now minus ``cooldown`` for everything the resolver
    picks, so no package younger than the cool-down is chosen, transitive ones included.
    ``pins`` are the packages the locks already hold; those published after the cut-off (a pin a
    person chose on purpose) get ``--exclude-newer-package NAME=<their upload time + 1 h>``, so
    they stay as they are instead of being downgraded or failing to resolve."""
    cutoff = now - cooldown
    args = ["--exclude-newer", _timestamp(cutoff)]
    for name in sorted(pins):
        when = published.get(name)
        if when is not None and when > cutoff:
            args += ["--exclude-newer-package", f"{name}={_timestamp(when + timedelta(hours=1))}"]
    return args


def _python_cooldown_args(subject: Subject, now: datetime, cooldown: timedelta) -> list[str]:
    """``cooldown_args`` for a Python subject, with upload times read from PyPI."""
    pins: dict[str, str] = {}
    for layer in subject.layers.values():
        pins |= lock_pins(subject.lock_format, layer.lock.read_text("utf-8"))
    registries = Registries()
    registries.prefetch(("pypi", name) for name in pins)
    published: dict[str, datetime | None] = {}
    for name, version in pins.items():
        try:
            project = registries.project("pypi", name)
        except RegistryError as error:
            raise SystemExit(f"cannot read the upload time of {name}: {error}") from None
        release = next((r for r in project.releases if r.version == version), None)
        published[name] = release.published if release else None
    return cooldown_args(pins, published, now, cooldown)


def _run_compile(root: Path, lock_relative: Path, extra: Sequence[str] = ()) -> None:
    command = compile_command(root / lock_relative, extra)
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is not installed")
    done = subprocess.run(  # noqa: S603 (arguments come from our own lock headers)
        [uv, *command[1:]], cwd=root, capture_output=True, text=True, check=False, timeout=900
    )
    if done.returncode != 0:
        raise SystemExit(f"{' '.join(command)} failed:\n{done.stderr[-3000:]}")
    _drop_cooldown_from_header(root / lock_relative)


def _drop_cooldown_from_header(lock: Path) -> None:
    """Rewrite the ``uv pip compile`` line uv wrote into ``lock`` without the cool-down options."""
    lines = lock.read_text("utf-8").splitlines(keepends=True)
    for number, line in enumerate(lines):
        text = line.lstrip("# ").strip()
        if text.startswith("uv pip compile "):
            args = without_cooldown(text.split()[3:])
            lines[number] = f"#    uv pip compile {' '.join(args)}\n"
            break
    lock.write_text("".join(lines), "utf-8")


def _bootstrap(subject: Subject, scratch: Path) -> None:
    """Regenerate L3-auto's requirements.in in the scratch tree from the refreshed L0."""
    l0 = scratch / "subjects" / subject.id / "L0" / "requirements.txt"
    pins = bootstrap.bundle_pins(requirement_pins(l0.read_text("utf-8")))
    image = pinned_images()[subject.runtime_image].reference
    lines, version = bootstrap.run_bootstrap(l0, image, pins)
    out = scratch / "subjects" / subject.id / bootstrap.LAYER / "requirements.in"
    out.write_text(bootstrap.render(subject.id, pins, lines, version), "utf-8")


NPM_INSTALL = (
    "npm",
    "install",
    "--package-lock-only",
    "--ignore-scripts",
    "--no-audit",
    "--no-fund",
    "--lockfile-version=3",
)
"""How a Node.js layer's lock is resolved from its package.json: the lock only, no install, no
lifecycle scripts (ADR-0026)."""


def npm_command(directory: Path, image: str, before: str | None = None) -> list[str]:
    """`NPM_INSTALL` in ``directory``, run by the npm of the pinned Node.js ``image``; with
    ``before`` (a timestamp), npm picks nothing published after it (the cool-down)."""
    owner = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "1000:1000"
    return [
        "docker", "run", "--rm", f"--user={owner}", "--tmpfs=/tmp",
        f"--mount=type=bind,src={directory},dst=/work", "--workdir=/work",
        "--env=HOME=/tmp", "--env=npm_config_update_notifier=false",
        "--entrypoint=npm", image, *NPM_INSTALL[1:], *([f"--before={before}"] if before else []),
    ]  # fmt: skip


def _run_npm(directory: Path, image: str, before: str | None = None) -> None:
    command = npm_command(directory, image, before)
    done = subprocess.run(  # noqa: S603 (a fixed command on our own scratch directory)
        command, capture_output=True, text=True, check=False, timeout=900
    )
    if done.returncode != 0:
        raise SystemExit(f"npm in {directory} failed:\n{done.stderr[-3000:]}")


def _layer_order(subject: Subject) -> list[str]:
    return ["L0", *(k for k in subject.layers if k not in ("L0", "OBI"))]


def _resolve_npm(subject: Subject, scratch: Path, before: str | None = None) -> None:
    """L0's lock afresh, then every other layer from L0's new lock plus its own packages. With
    ``before``, npm takes nothing newer (``--before``); an exact pin in a package.json that is
    itself newer then fails to resolve, which is the cool-down's message."""
    image = pinned_images()[subject.runtime_image].reference
    root = scratch / "subjects" / subject.id
    base = root / subject.layers["L0"].lock.relative_to(subject.directory)
    for layer in _layer_order(subject):
        lock = root / subject.layers[layer].lock.relative_to(subject.directory)
        if layer == "L0":
            lock.unlink(missing_ok=True)
        else:
            shutil.copyfile(base, lock)
        _run_npm(lock.parent, image, before)


GRADLE_IMAGE_KEY = "gradle"
GRADLE_LOCK = (
    "gradle",
    "--no-daemon",
    "--quiet",
    "--write-locks",
    "--write-verification-metadata",
    "sha256",
    "resolveAll",
)
"""How a Java layer's lock and verification metadata are written from its build.gradle.kts: every
configuration the build uses resolved, nothing built (ADR-0032)."""


def gradle_command(directory: Path, image: str) -> list[str]:
    """`GRADLE_LOCK` in ``directory``, run by the Gradle of the pinned ``image`` with an empty
    Gradle home. A warm cache would leave parent POMs out of the verification metadata, which a
    cold image build then refuses."""
    owner = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "1000:1000"
    return [
        "docker", "run", "--rm", f"--user={owner}", "--tmpfs=/tmp",
        f"--mount=type=bind,src={directory},dst=/work", "--workdir=/work",
        "--env=HOME=/tmp", "--env=GRADLE_USER_HOME=/tmp/gradle-home",
        "--entrypoint=gradle", image, *GRADLE_LOCK[1:],
    ]  # fmt: skip


def _run_gradle(directory: Path, image: str) -> None:
    command = gradle_command(directory, image)
    done = subprocess.run(  # noqa: S603 (a fixed command on our own scratch directory)
        command, capture_output=True, text=True, check=False, timeout=900
    )
    if done.returncode != 0:
        raise SystemExit(f"gradle in {directory} failed:\n{done.stderr[-3000:]}")


def _resolve_gradle(subject: Subject, scratch: Path) -> None:
    """Every layer's lock and verification metadata afresh, L0 first."""
    image = pinned_images()[GRADLE_IMAGE_KEY].reference
    root = scratch / "subjects" / subject.id
    for layer in _layer_order(subject):
        lock = root / subject.layers[layer].lock.relative_to(subject.directory)
        lock.unlink(missing_ok=True)
        (lock.parent / GRADLE_VERIFICATION).unlink(missing_ok=True)
        _run_gradle(lock.parent, image)
        shutil.rmtree(lock.parent / ".gradle", ignore_errors=True)


def _inputs(subject: Subject, lock: Path) -> list[Path]:
    """A lock and the file it is resolved from (for Gradle: and its verification metadata),
    relative to the subject directory."""
    relative = lock.relative_to(subject.directory)
    if subject.lock_format == "npm-package-lock":
        return [relative, relative.with_name(NPM_MANIFEST)]
    if subject.lock_format == "gradle-lockfile":
        return [relative, relative.parent / GRADLE_VERIFICATION]
    return [relative, relative.with_suffix(".in")]


def refresh_subject(
    subject: Subject,
    scratch: Path,
    *,
    run_bootstrap: bool,
    cooldown_days: int = DEFAULT_COOLDOWN_DAYS,
    now: datetime | None = None,
) -> list[LayerResult]:
    """Refresh one subject's layers inside ``scratch``; returns what differs from the checkout.

    Python locks take nothing published within ``cooldown_days`` (ADR-0017)."""
    order = _layer_order(subject)
    locks = {k: subject.layers[k].lock for k in order}
    if subject.lock_format == "npm-package-lock":
        _resolve_npm(
            subject, scratch, _timestamp((now or datetime.now(UTC)) - timedelta(days=cooldown_days))
        )
    elif subject.lock_format == "gradle-lockfile":
        _resolve_gradle(subject, scratch)
    else:
        extra = _python_cooldown_args(
            subject, now or datetime.now(UTC), timedelta(days=cooldown_days)
        )
        for layer in order:
            if layer == bootstrap.LAYER and run_bootstrap:
                _bootstrap(subject, scratch)
            relative = Path("subjects") / subject.id / locks[layer].relative_to(subject.directory)
            _run_compile(scratch, relative, extra)
    results: list[LayerResult] = []
    for layer in order:
        lock = locks[layer]
        relative = lock.relative_to(subject.directory)
        changed = [
            str(path)
            for path in _inputs(subject, lock)
            if (subject.directory / path).read_bytes()
            != (scratch / "subjects" / subject.id / path).read_bytes()
        ]
        new_text = (scratch / "subjects" / subject.id / relative).read_text("utf-8")
        old = lock_pins(subject.lock_format, lock.read_text("utf-8"))
        new = lock_pins(subject.lock_format, new_text)
        results.append(LayerResult(layer, diff_pins(old, new), changed))
    return results


def apply(subject: Subject, scratch: Path, results: Sequence[LayerResult]) -> None:
    for result in results:
        for path in result.files_changed:
            shutil.copyfile(scratch / "subjects" / subject.id / path, subject.directory / path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--subject", action="append", help="a subject id (default: all)")
    parser.add_argument("--check", action="store_true", help="exit 1 if a lock would change")
    parser.add_argument(
        "--no-bootstrap",
        action="store_true",
        help="keep L3-auto's requirements.in (skips the Docker step)",
    )
    parser.add_argument(
        "--cooldown-days",
        type=int,
        default=DEFAULT_COOLDOWN_DAYS,
        help=f"Python locks: skip releases younger than this (default {DEFAULT_COOLDOWN_DAYS})",
    )
    args = parser.parse_args(argv)
    known = subject_ids()
    ids = args.subject or known
    unknown = sorted(set(ids) - set(known))
    if unknown:
        parser.error(f"unknown subject(s) {unknown}; known: {known}")
    changed_any = False
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix="canitrace-locks-") as tmp:
        scratch = Path(tmp)
        shutil.copytree(CATALOGUE_DIR, scratch / "subjects")
        for subject_id in ids:
            subject = load_subject(subject_id)
            results = refresh_subject(
                subject,
                scratch,
                run_bootstrap=not args.no_bootstrap,
                cooldown_days=args.cooldown_days,
            )
            print(format_subject(subject_id, results))
            if any(r.files_changed for r in results):
                changed_any = True
                if not args.check:
                    apply(subject, scratch, results)
                    try:
                        load_subject(subject_id)
                    except CatalogueError as error:
                        problems.extend(f"{subject_id}: {p}" for p in error.problems)
    if problems:
        print("\nsubject.toml no longer matches the new locks, update the declared versions:")
        print("\n".join(f"  {p}" for p in problems))
    if changed_any:
        verb = "would change" if args.check else "updated"
        print(f"\nLocks {verb}. {REMINDER}")
    else:
        print("\nAll locks are current.")
    return 1 if (args.check and changed_any) or problems else 0


if __name__ == "__main__":
    sys.exit(main())
