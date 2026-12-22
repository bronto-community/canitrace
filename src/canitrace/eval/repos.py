"""Test repositories for the eval (ADR-0030): ``evals/repos/<id>/``.

Each test repository is a directory holding ``eval.toml``, which the agent never sees, and
``repo/``, the application the agent gets: a small command-line program without telemetry. The
loader checks ``eval.toml`` against the catalogue and the repository's own files:

- every subject it names is in the catalogue, scenarios are among the subject's;
- the scenarios are the ones the application implements: ``scenarios`` when it lists them,
  otherwise the first subject's ``chat.*`` scenarios (the test repositories make chat calls;
  the tool and agent scenarios of ADR-0033 need a repository that runs tools, listed explicitly);
- the lock, the entry file, the Dockerfile and every allowed file it names are inside ``repo/``
  (a file the agent may create, such as an environment example, need not exist yet);
- the lock pins each subject's package at exactly the measured version, so every lookup is
  ``fit: measured`` (ADR-0030, decided on acceptance: no repository at an assumed version),
  unless ``eval.toml`` sets ``upstream_versions = true``, for a real repository that keeps its
  own versions (ADR-0030, amendment of 2026-12-22);
- the Dockerfile builds from a pinned runtime image (``runner/images.Dockerfile``), by digest;
- nothing in ``repo/`` names canitrace: the agent must see an application, not harness code.

``eval.toml`` is a draft format (``canitrace.eval-repo/1``) until the first run is committed.
"""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from canitrace.catalogue import CATALOGUE_DIR, CatalogueError, Subject, load_subject, lock_key
from canitrace.catalogue import lock_pins as catalogue_lock_pins
from canitrace.runner.plan import RESERVED_ENV, RESERVED_PREFIX, pinned_images

Doc = dict[str, Any]
SCHEMA = "canitrace.eval-repo/1"
EVAL_FILE = "eval.toml"
REPO_DIR = "repo"
EVALS_DIR = Path(__file__).resolve().parents[3] / "evals"
REPOS_DIR = EVALS_DIR / "repos"
RESULTS_DIR = EVALS_DIR / "results"
EXPECT_SOURCES = ("in_process",)
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ENV = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
_FROM = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?(?P<ref>\S+)", re.M | re.I)
_HARNESS_WORDS = re.compile(rb"canitrace", re.I)
CHAT_PREFIX = "chat."


def default_scenarios(driven: tuple[str, ...]) -> list[str]:
    """The scenarios a repository runs when ``eval.toml`` lists none: the subject's chat
    scenarios, the calls every test repository makes."""
    return [s for s in driven if s.startswith(CHAT_PREFIX)]


_KEYS = frozenset(
    {
        "schema",
        "id",
        "description",
        "gating",
        "runtime",
        "lock",
        "entry",
        "dockerfile",
        "allow",
        "package_json",
        "test",
        "prompt",
        "scenarios",
        "expect",
        "own_span",
        "upstream_versions",
        "subjects",
    }
)
_SUBJECT_KEYS = frozenset({"id", "model_env", "env"})


class EvalRepoError(ValueError):
    """A test repository's ``eval.toml`` does not fit its files or the catalogue."""


@dataclass(frozen=True)
class RepoSubject:
    """One subject the application uses, and how a run selects and configures it."""

    subject: Subject
    model_env: str
    """The application's own variable for the model name, filled from the scenario."""
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    """The application's own settings that select this subject (the two-SDK repository)."""

    @property
    def id(self) -> str:
        return self.subject.id


@dataclass(frozen=True)
class EvalRepo:
    id: str
    directory: Path
    description: str
    gating: bool
    """Single-subject repositories gate Phase 5; mixed ones are tracked (ADR-0030)."""
    runtime: str
    lock: str
    entry: str
    dockerfile: str
    allow: tuple[str, ...]
    package_json: str | None
    test: tuple[str, ...]
    prompt: str
    scenarios: tuple[str, ...]
    expect: str
    subjects: tuple[RepoSubject, ...]
    own_span: str | None = None
    """The span the application already emits itself (the repository with OpenTelemetry)."""
    upstream_versions: bool = False
    """A real repository keeps its own versions: the lock need not pin the subject packages at
    the measured version (the synthetic repositories do)."""

    @property
    def repo(self) -> Path:
        return self.directory / REPO_DIR

    @property
    def lock_format(self) -> str:
        return self.subjects[0].subject.lock_format


def _str(doc: Mapping[str, Any], key: str, where: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str) or not value:
        raise EvalRepoError(f"{where}: {key} must be a non-empty string")
    return value


def _strings(value: object, where: str) -> tuple[str, ...]:
    items = cast(list[object], value) if isinstance(value, list) else None
    if items is None or not all(isinstance(v, str) and v for v in items):
        raise EvalRepoError(f"{where} must be a list of non-empty strings")
    return tuple(cast(list[str], items))


def _inside(repo: Path, relative: str, where: str, *, exists: bool = True) -> Path:
    path = (repo / relative).resolve()
    if relative.startswith("/") or not path.is_relative_to(repo.resolve()):
        raise EvalRepoError(f"{where}: {relative} is outside the repository")
    if exists and not path.is_file():
        raise EvalRepoError(f"{where}: {relative} does not exist")
    return path


def _subjects(raw: object, catalogue: Path, where: str) -> tuple[RepoSubject, ...]:
    if not isinstance(raw, list) or not raw:
        raise EvalRepoError(f"{where}: subjects must name at least one subject")
    found: list[RepoSubject] = []
    for item in cast(list[object], raw):
        if not isinstance(item, dict):
            raise EvalRepoError(f"{where}: each subject is a table")
        entry = cast(dict[str, Any], item)
        unknown = sorted(set(entry) - _SUBJECT_KEYS)
        if unknown:
            raise EvalRepoError(f"{where}: unknown subject keys {unknown}")
        subject_id = _str(entry, "id", where)
        try:
            subject = load_subject(subject_id, catalogue)
        except CatalogueError as error:
            raise EvalRepoError(f"{where}: {error}") from error
        model_env = _str(entry, "model_env", where)
        raw_env: object = entry.get("env", {})
        env = cast(dict[str, object], raw_env) if isinstance(raw_env, dict) else None
        if env is None or not all(isinstance(v, str) for v in env.values()):
            raise EvalRepoError(f"{where}: {subject_id}: env must map names to strings")
        for name in (model_env, *env):
            if not _ENV.match(name) or name in RESERVED_ENV or name.startswith(RESERVED_PREFIX):
                raise EvalRepoError(f"{where}: {subject_id}: {name} may not be set by the eval")
        found.append(RepoSubject(subject, model_env, cast(dict[str, str], env)))
    ids = [s.id for s in found]
    if len(set(ids)) != len(ids):
        raise EvalRepoError(f"{where}: a subject is named twice")
    return tuple(found)


def pinned_reference(runtime: str) -> str:
    """The pinned image a test repository of this runtime builds from."""
    return pinned_images()[runtime].reference


def lock_versions(lock_format: str, text: str) -> dict[str, str]:
    return catalogue_lock_pins(lock_format, text)


def repo_problems(repo: EvalRepo) -> list[str]:
    """What is wrong with the repository's files, as opposed to its ``eval.toml``."""
    problems: list[str] = []
    lock = (repo.repo / repo.lock).read_text("utf-8")
    pins = lock_versions(repo.lock_format, lock)
    for item in repo.subjects:
        package = item.subject.package
        found = pins.get(lock_key(repo.lock_format, package.name))
        if found != package.version and not repo.upstream_versions:
            problems.append(
                f"{repo.lock} pins {package.name} at {found}, not the measured {package.version}"
            )
    references = _FROM.findall((repo.repo / repo.dockerfile).read_text("utf-8"))
    allowed = {image.reference for image in pinned_images().values()}
    for reference in references:
        if reference not in allowed and not reference.isidentifier():
            problems.append(f"{repo.dockerfile}: FROM {reference} is not a pinned image")
    for path in sorted(repo.repo.rglob("*")):
        if path.is_file() and _HARNESS_WORDS.search(path.read_bytes()):
            problems.append(f"{path.relative_to(repo.repo)} names the harness")
    return problems


def load_repo(repo_id: str, repos: Path = REPOS_DIR, catalogue: Path = CATALOGUE_DIR) -> EvalRepo:
    """Load and check ``<repos>/<id>/eval.toml``. Raises EvalRepoError."""
    directory = repos / repo_id
    where = f"{repo_id}/{EVAL_FILE}"
    try:
        doc = tomllib.loads((directory / EVAL_FILE).read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise EvalRepoError(f"{where}: {error}") from error
    unknown = sorted(set(doc) - _KEYS)
    if unknown:
        raise EvalRepoError(f"{where}: unknown keys {unknown}")
    if doc.get("schema") != SCHEMA:
        raise EvalRepoError(f"{where}: schema must be {SCHEMA}")
    if doc.get("id") != repo_id or not _ID.match(repo_id):
        raise EvalRepoError(f"{where}: id must be the directory name")
    if not isinstance(doc.get("gating"), bool):
        raise EvalRepoError(f"{where}: gating must be true or false")
    subjects = _subjects(doc.get("subjects"), catalogue, where)
    runtime = _str(doc, "runtime", where)
    if any(s.subject.runtime_name != runtime for s in subjects):
        raise EvalRepoError(f"{where}: every subject must run on {runtime}")
    if len({s.subject.lock_format for s in subjects}) != 1:
        raise EvalRepoError(f"{where}: the subjects must share one lock format")
    expect = doc.get("expect", "in_process")
    if expect not in EXPECT_SOURCES:
        raise EvalRepoError(f"{where}: expect must be one of {EXPECT_SOURCES}")
    driven = subjects[0].subject.scenarios
    scenarios = _strings(doc.get("scenarios", default_scenarios(driven)), where)
    if not scenarios:
        raise EvalRepoError(f"{where}: no scenarios to run")
    for item in subjects:
        missing = sorted(set(scenarios) - set(item.subject.scenarios))
        if missing:
            raise EvalRepoError(f"{where}: {item.id} does not drive {missing}")
    root = directory / REPO_DIR
    if not root.is_dir():
        raise EvalRepoError(f"{where}: no {REPO_DIR}/ directory")
    lock = _str(doc, "lock", where)
    entry = _str(doc, "entry", where)
    dockerfile = _str(doc, "dockerfile", where)
    package_json = doc.get("package_json")
    for name in (lock, entry, dockerfile, *([package_json] if package_json else [])):
        _inside(root, str(name), where)
    allow = _strings(doc.get("allow", []), f"{where}: allow")
    for name in allow:
        _inside(root, name, where, exists=False)
    own_span = doc.get("own_span")
    if own_span is not None and not isinstance(own_span, str):
        raise EvalRepoError(f"{where}: own_span must be a span name")
    upstream = doc.get("upstream_versions", False)
    if not isinstance(upstream, bool):
        raise EvalRepoError(f"{where}: upstream_versions must be true or false")
    repo = EvalRepo(
        id=repo_id,
        directory=directory,
        description=_str(doc, "description", where),
        gating=bool(doc["gating"]),
        runtime=runtime,
        lock=lock,
        entry=entry,
        dockerfile=dockerfile,
        allow=allow,
        package_json=str(package_json) if package_json else None,
        test=_strings(doc.get("test"), f"{where}: test"),
        prompt=_str(doc, "prompt", where),
        scenarios=scenarios,
        expect=str(expect),
        subjects=subjects,
        own_span=own_span,
        upstream_versions=upstream,
    )
    problems = repo_problems(repo)
    if problems:
        raise EvalRepoError(f"{where}: " + "; ".join(problems))
    return repo


def repo_ids(repos: Path = REPOS_DIR) -> list[str]:
    """Every test repository, by directory name."""
    if not repos.is_dir():
        return []
    return sorted(p.name for p in repos.iterdir() if (p / EVAL_FILE).is_file())
