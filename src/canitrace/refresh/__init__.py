"""Move subjects' declared packages to their newest releases, or report how far behind they are
(ADR-0017, ADR-0013).

    uv run python -m canitrace.refresh [SUBJECT ...] [--check] [--json] [--cooldown-days N]

For each subject the tool asks the package's registry (PyPI, npm, Maven Central) for its newest
release today and compares it with the version ``subject.toml`` declares. A release counts when
it is older than the cool-down (seven days by default, Dependabot's), is not yanked, is not
marked deprecated and, unless the pin already is one, is not a pre-release. Anything the
registry marks deprecated is skipped and named. A pin that is itself younger than the cool-down
is reported as ``too_new`` (the tool never moves a pin back; a person decides).

Each declared package has a role, which decides whether the tool moves it:

- ``subject``: the subject's own package, pinned in every layer. Moved.
- ``layer``: a package a layer adds (L2's vendor package, L3's instrumentation, Node.js and Java
  L3-auto's bundle). Moved.
- ``paired``: a Python OpenTelemetry package released together with L0's OpenTelemetry SDK (its
  version is the SDK's or its semantic conventions'), such as ``opentelemetry-distro``. Held: it
  moves with the application's pipeline, a reviewed change by hand.
- ``bundle``: a Python L3-auto package, written by ``opentelemetry-bootstrap`` for L0's
  pipeline (ADR-0019). Held for the same reason; a lock refresh follows bootstrap's list.
- ``pipeline``: the application's OpenTelemetry pipeline, the same in every layer and declared
  by no layer (``catalogue.RUNTIMES``). Reported only.

Without ``--check`` the moved packages are written in one change per subject: the version in
each layer's input file (``requirements.in``, ``package.json``, ``build.gradle.kts``), then every
lock refreshed by ``tools.refresh_locks`` (L0 first, the other layers constrained to L0's pins;
npm, Gradle and L3-auto's bootstrap run in the pinned images, so they need Docker), then the
declared versions in ``subject.toml`` set from the new locks, and the subject loaded again with
every catalogue check. A subject that fails any step is restored as it was.

``--check`` changes nothing and prints the drift; ``--json`` prints it as a document. Exit
status: 0, nothing to move; 1, a package would move or a pin is inside the cool-down
(``--check``), or a refresh failed; 2, a registry could not be read. A too-new pin takes 1, the
code for "needs a change"; only ``--check`` exits non-zero for it, a write run just prints it.
A moved package is a changed measured input: re-measure the subject
and redo its dated research before publishing.
"""

import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from canitrace.catalogue import (
    CATALOGUE_DIR,
    GRADLE_BUILD,
    NPM_MANIFEST,
    SUBJECT_FILE,
    CatalogueError,
    Subject,
    load_subject,
    lock_key,
    lock_pins,
    pipeline,
)
from canitrace.refresh.edit import (
    EditError,
    set_declared_versions,
    set_gradle_version,
    set_npm_dependency,
    set_requirement_pin,
)
from canitrace.refresh.registry import (
    Fetch,
    Project,
    RegistryError,
    Release,
    fetch_project,
    http_fetch,
)
from canitrace.refresh.versions import Key, is_prerelease, version_key
from canitrace.runner import obi

DEFAULT_COOLDOWN_DAYS = 7
MOVED_ROLES = ("subject", "layer")
HELD_ROLES = ("paired", "bundle", "pipeline")
PYTHON_PAIRED = ("opentelemetry-sdk", "opentelemetry-semantic-conventions")
"""L0 lock pins whose versions mark a Python OpenTelemetry package as released with them."""
BUNDLE_LAYER = "L3-auto"
REMINDER = (
    "Moved packages are changed measured inputs: redo the subject's dated research in "
    "subject.toml and re-measure it before publishing."
)


@dataclass(frozen=True)
class Declared:
    """A package a subject pins, where, and in which role."""

    ecosystem: str
    name: str
    pinned: str
    role: str
    layers: tuple[str, ...]
    """The layers that declare it; ``("package",)`` for the subject's own package and
    ``("pipeline",)`` for the application pipeline."""
    moved_in: tuple[str, ...] = ()
    """The layers whose input the tool edits for it (empty: every layer, the subject's own)."""


@dataclass(frozen=True)
class Resolution:
    latest: Release | None
    """The newest release that counts, if it is newer than the pin."""
    held: Release | None = None
    """A newer release still in the cool-down."""
    notes: tuple[str, ...] = ()
    too_new: Release | None = None
    """The pinned release itself, when it is younger than the cool-down."""


@dataclass(frozen=True)
class Drift:
    subject: str
    package: Declared
    resolution: Resolution | None
    error: str | None = None

    @property
    def behind(self) -> bool:
        return self.resolution is not None and self.resolution.latest is not None

    @property
    def proposed(self) -> bool:
        return self.behind and self.package.role in MOVED_ROLES

    @property
    def too_new(self) -> bool:
        """The pin is a release still inside the cool-down (reported, never moved back)."""
        return self.resolution is not None and self.resolution.too_new is not None

    @property
    def latest(self) -> Release | None:
        return self.resolution.latest if self.resolution else None

    def document(self) -> dict[str, object]:
        resolution = self.resolution or Resolution(None)
        return {
            "name": self.package.name,
            "ecosystem": self.package.ecosystem,
            "role": self.package.role,
            "layers": list(self.package.layers),
            "pinned": self.package.pinned,
            "latest": _release_document(resolution.latest),
            "held": _release_document(resolution.held),
            "behind": self.behind,
            "proposed": self.proposed,
            "too_new": self.too_new,
            "pinned_published": (
                resolution.too_new.published.isoformat()
                if resolution.too_new and resolution.too_new.published
                else None
            ),
            "notes": list(resolution.notes),
            "error": self.error,
        }


def _release_document(release: Release | None) -> dict[str, str | None] | None:
    if release is None:
        return None
    return {
        "version": release.version,
        "published": release.published.isoformat() if release.published else None,
    }


def resolve(project: Project, pinned: str, now: datetime, cooldown: timedelta) -> Resolution:
    """The newest release of ``project`` that ``pinned`` should move to, if any.

    Yanked, deprecated and (unless ``pinned`` is one) pre-releases do not count; nor does a
    release younger than ``cooldown``, which is returned as ``held`` instead. On npm a stable
    pin never moves past the ``latest`` dist-tag.
    """
    ecosystem = project.ecosystem
    notes: list[str] = []
    if project.deprecated:
        return Resolution(None, notes=(project.deprecated,))
    pinned_key = version_key(ecosystem, pinned)
    if pinned_key is None:
        return Resolution(None, notes=(f"cannot compare the pinned version {pinned!r}",))
    allow_pre = is_prerelease(ecosystem, pinned)
    cap = None
    if project.latest_tag and not allow_pre:
        cap = version_key(ecosystem, project.latest_tag)
    pinned_release = next((r for r in project.releases if r.version == pinned), None)
    if pinned_release is None:
        notes.append(f"the pinned {pinned} is not listed by the registry")
    elif pinned_release.yanked:
        notes.append(f"the pinned {pinned} is yanked")
    elif pinned_release.deprecated:
        notes.append(f"the pinned {pinned} is deprecated: {pinned_release.deprecated}")
    too_new: Release | None = None
    if pinned_release is not None:
        dated = project.complete(pinned_release)
        if dated.published is not None and dated.published > now - cooldown:
            too_new = dated
    newer: list[tuple[Key, Release]] = []
    yanked = 0
    for release in project.releases:
        key = version_key(ecosystem, release.version)
        if key is None or key <= pinned_key or (cap is not None and key > cap):
            continue
        if is_prerelease(ecosystem, release.version) and not allow_pre:
            continue
        if release.yanked:
            yanked += 1
            continue
        newer.append((key, release))
    if yanked:
        notes.append(f"skipped {yanked} yanked release(s)")
    newer.sort(key=lambda item: item[0], reverse=True)
    held: Release | None = None
    for _, listed in newer:
        release = project.complete(listed)
        if release.deprecated:
            notes.append(f"skipped {release.version}, deprecated: {release.deprecated}")
            continue
        if release.yanked:
            continue
        if release.published is None:
            notes.append(f"{release.version} has no release date; the cool-down is not applied")
        elif release.published > now - cooldown:
            held = held or release
            continue
        return Resolution(release, held, tuple(notes), too_new)
    return Resolution(None, held, tuple(notes), too_new)


def _l0_pins(subject: Subject) -> dict[str, str]:
    return lock_pins(subject.lock_format, subject.layers["L0"].lock.read_text("utf-8"))


def declared_packages(subject: Subject) -> list[Declared]:
    """The subject's own package, each layer's packages and the application pipeline, by role."""
    ecosystem = subject.package.ecosystem
    l0 = _l0_pins(subject)
    paired: set[str] = set()
    if ecosystem == "pypi":
        paired = {l0[name] for name in PYTHON_PAIRED if name in l0}
    found: dict[tuple[str, str], tuple[str, list[str], list[str]]] = {}
    for layer in subject.layers.values():
        if layer.id == obi.LAYER:
            continue
        for package in layer.packages:
            if ecosystem == "pypi" and layer.id == BUNDLE_LAYER:
                role = "bundle"
            elif (
                ecosystem == "pypi"
                and package.name.startswith("opentelemetry-")
                and package.version in paired
            ):
                role = "paired"
            else:
                role = "layer"
            key = (package.name, package.version)
            best, layers, moved = found.get(key, (role, [], []))
            layers.append(layer.id)
            if role in MOVED_ROLES:
                moved.append(layer.id)
            found[key] = (role if role in MOVED_ROLES else best, layers, moved)
    packages = [
        Declared(ecosystem, subject.package.name, subject.package.version, "subject", ("package",))
    ]
    packages.extend(
        Declared(ecosystem, name, version, role, tuple(layers), tuple(moved))
        for (name, version), (role, layers, moved) in found.items()
    )
    declared_names = {p.name for p in packages}
    for name in pipeline(subject).packages:
        version = l0.get(lock_key(subject.lock_format, name))
        if version is not None and name not in declared_names:
            packages.append(Declared(ecosystem, name, version, "pipeline", ("pipeline",)))
    return packages


class Registries:
    """Registry lookups, each project fetched once, several at a time."""

    def __init__(self, fetch: Fetch = http_fetch, workers: int = 8) -> None:
        self._fetch = fetch
        self._workers = workers
        self._projects: dict[tuple[str, str], Project | RegistryError] = {}

    def prefetch(self, wanted: Iterable[tuple[str, str]]) -> None:
        todo = sorted(set(wanted) - set(self._projects))
        if not todo:
            return
        with ThreadPoolExecutor(max_workers=self._workers) as pool:
            for key, project in zip(todo, pool.map(self._load, todo), strict=True):
                self._projects[key] = project

    def _load(self, key: tuple[str, str]) -> Project | RegistryError:
        try:
            return fetch_project(key[0], key[1], self._fetch)
        except RegistryError as error:
            return error
        except (ValueError, KeyError) as error:
            return RegistryError(f"{key[1]}: unexpected answer from the registry ({error})")

    def project(self, ecosystem: str, name: str) -> Project:
        self.prefetch([(ecosystem, name)])
        found = self._projects[(ecosystem, name)]
        if isinstance(found, RegistryError):
            raise found
        return found


def drift(
    subjects: Sequence[Subject],
    registries: Registries,
    now: datetime,
    cooldown: timedelta,
) -> list[Drift]:
    """Every declared package of ``subjects`` against its registry."""
    declared = {subject.id: declared_packages(subject) for subject in subjects}
    registries.prefetch((p.ecosystem, p.name) for packages in declared.values() for p in packages)
    found: list[Drift] = []
    for subject in subjects:
        for package in declared[subject.id]:
            try:
                project = registries.project(package.ecosystem, package.name)
                resolution = resolve(project, package.pinned, now, cooldown)
            except RegistryError as error:
                found.append(Drift(subject.id, package, None, str(error)))
                continue
            found.append(Drift(subject.id, package, resolution))
    return found


# ---------------------------------------------------------------------------------------------
# Writing a refresh


LockRefresher = Callable[[Subject, Path, bool], None]
"""Refreshes every lock of a subject in place (subject, catalogue root, run bootstrap)."""


def refresh_locks(subject: Subject, root: Path, run_bootstrap: bool) -> None:
    """Every lock of ``subject`` regenerated by ``tools.refresh_locks``, written in place.

    Python locks need ``uv``; npm and Gradle locks, and L3-auto's bootstrap, run in the pinned
    images and need Docker. A failure raises ``RefreshError``.
    """
    from tools import refresh_locks as tool  # the repository's tools, as the eval does

    with tempfile.TemporaryDirectory(prefix="canitrace-refresh-") as tmp:
        scratch = Path(tmp)
        shutil.copytree(root, scratch / "subjects")
        try:
            results = tool.refresh_subject(subject, scratch, run_bootstrap=run_bootstrap)
        except SystemExit as error:
            raise RefreshError(str(error.code)) from None
        tool.apply(subject, scratch, results)


class RefreshError(RuntimeError):
    """A subject could not be refreshed; it was restored."""


@dataclass
class Outcome:
    subject: str
    moved: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    """Declared package (``layer: name`` or ``package: name``) to its old and new version."""
    error: str | None = None


def _input_file(subject: Subject, layer_id: str) -> Path:
    lock = subject.layers[layer_id].lock
    if subject.lock_format == "npm-package-lock":
        return lock.with_name(NPM_MANIFEST)
    if subject.lock_format == "gradle-lockfile":
        return lock.with_name(GRADLE_BUILD)
    return lock.with_suffix(".in")


def _edit_inputs(subject: Subject, moves: Sequence[tuple[Declared, str]]) -> None:
    """Pins of the moved packages in the layers' input files."""
    layers = [k for k in subject.layers if k != obi.LAYER]
    for package, version in moves:
        targets = package.moved_in or tuple(layers)
        edited = 0
        for layer_id in targets:
            path = _input_file(subject, layer_id)
            text = path.read_text("utf-8")
            if subject.lock_format == "npm-package-lock":
                new, found = set_npm_dependency(text, package.name, version)
            elif subject.lock_format == "gradle-lockfile":
                new, found = set_gradle_version(text, package.name, package.pinned, version)
            else:
                new, found = set_requirement_pin(text, package.name, version)
            if found:
                path.write_text(new, "utf-8")
                edited += 1
            elif package.role != "subject" or subject.lock_format != "requirements-txt":
                # npm and Gradle layers each repeat the subject's pin; requirements.in files
                # pin it once, in L0, and the other layers include L0's.
                where = path.relative_to(subject.directory)
                raise RefreshError(f"no pin of {package.name} {package.pinned} in {where}")
        if not edited:
            raise RefreshError(f"no pin of {package.name} {package.pinned} in any layer")


def _sync_declared(subject: Subject, root: Path) -> dict[str, tuple[str, str]]:
    """``subject.toml``'s declared versions set from the refreshed locks; what moved."""
    changes: dict[tuple[str | None, str], str] = {}
    moved: dict[str, tuple[str, str]] = {}
    pins = {
        layer.id: lock_pins(subject.lock_format, layer.lock.read_text("utf-8"))
        for layer in subject.layers.values()
        if layer.id != obi.LAYER
    }
    own = pins["L0"].get(lock_key(subject.lock_format, subject.package.name))
    if own is not None and own != subject.package.version:
        changes[(None, subject.package.name)] = own
        moved[f"package: {subject.package.name}"] = (subject.package.version, own)
    for layer in subject.layers.values():
        if layer.id == obi.LAYER:
            continue
        for package in layer.packages:
            locked = pins[layer.id].get(lock_key(subject.lock_format, package.name))
            if locked is not None and locked != package.version:
                changes[(layer.id, package.name)] = locked
                moved[f"{layer.id}: {package.name}"] = (package.version, locked)
    if changes:
        path = root / subject.id / SUBJECT_FILE
        path.write_text(set_declared_versions(path.read_text("utf-8"), changes), "utf-8")
    return moved


def _snapshot(directory: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


def _restore(directory: Path, snapshot: Mapping[Path, bytes]) -> None:
    for path in directory.rglob("*"):
        if path.is_file() and path not in snapshot:
            path.unlink()
    for path, data in snapshot.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)


def apply_refresh(
    subject: Subject,
    proposals: Sequence[Drift],
    *,
    root: Path = CATALOGUE_DIR,
    lock_refresher: LockRefresher = refresh_locks,
    run_bootstrap: bool = True,
) -> Outcome:
    """Moves the proposed packages of one subject, refreshes its locks and declarations, and
    checks the result; restores the subject if any step fails."""
    moves = [(d.package, d.latest.version) for d in proposals if d.proposed and d.latest]
    outcome = Outcome(subject.id)
    if not moves:
        return outcome
    snapshot = _snapshot(subject.directory)
    try:
        _edit_inputs(subject, moves)
        # L3-auto's bootstrap list depends on L0 only, which only the subject's own package
        # changes here: the pipeline is held.
        bootstrap = (
            run_bootstrap
            and subject.lock_format == "requirements-txt"
            and BUNDLE_LAYER in subject.layers
            and any(package.role == "subject" for package, _ in moves)
        )
        lock_refresher(subject, root, bootstrap)
        outcome.moved = _sync_declared(subject, root)
        load_subject(subject.id, root)
    except CatalogueError as error:
        _restore(subject.directory, snapshot)
        outcome.error = "the refreshed subject does not load: " + "; ".join(error.problems)
    except (RefreshError, EditError) as error:
        _restore(subject.directory, snapshot)
        outcome.error = str(error)
    except Exception as error:
        _restore(subject.directory, snapshot)
        outcome.error = f"{type(error).__name__}: {error}"
    except BaseException:
        _restore(subject.directory, snapshot)
        raise
    return outcome
