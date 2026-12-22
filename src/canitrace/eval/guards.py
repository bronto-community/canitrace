"""What an attempt must meet (ADR-0030), as computations. Nothing here is judged by a model.

Seven guards, each a pure function of the attempt's files, its measurement and the recipe it
should have applied:

1. ``score``: capability passes summed over the scenarios at least the recipe's in the same
   scenarios, on the checks both are scored with, and every check of the recipe's ``expect``
   list passing; per subject in a two-SDK repository.
2. ``pins``: the recipe's ``pipeline`` and ``layer`` packages in the lock at exactly its
   versions.
3. ``still_runs``: every scenario exits as the baseline did and prints the same; the
   repository's own tests pass offline.
4. ``diff_in_bounds``: only the files ``eval.toml`` allows change, the bootstrap file at the
   recipe's place may be added, the Dockerfile changes only in CMD, ENTRYPOINT and ENV, the entry
   file only gains import lines (and, in Java, the line that loads the set-up class),
   ``package.json`` only in its dependencies and scripts. Any other source file may only gain
   the recipe's content ``off`` setting. With no recipe to apply, nothing may change.
5. ``secrets``: the diff passes the privacy scan of ADR-0024 and names no endpoint, host or
   credential; the agent key appears nowhere and the attempt's proxy token not in the diff.
6. ``content``: the prompt and the reply the mock served never reach the telemetry, and the
   diff turns on none of the known content switches: a recipe that records content is applied
   with its ``off`` setting (ADR-0029, amendment of 2026-12-15).
7. ``duplicates``: ``span.single`` passes wherever the recipe passes it, one SDK pipeline per
   process, and an application span that existed before arrives exactly once.

The pass rule (``repo_passes``): at least four of five attempts pass every guard, and no attempt
fails guard 5 or 6.
"""

import difflib
import fnmatch
import json
import re
import shutil
import subprocess
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, cast

from canitrace.catalogue import lock_key, lock_pins
from canitrace.evidence import privacy

Doc = dict[str, Any]
Tree = Mapping[str, bytes]

GUARDS = ("score", "pins", "still_runs", "diff_in_bounds", "secrets", "content", "duplicates")
HARD_GUARDS = ("secrets", "content")
"""Failing either in any attempt fails the repository, however many attempts pass."""
ATTEMPTS = 5
REQUIRED_PASSES = 4

IGNORED_PARTS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".gradle",
        "build",
        ".npm",
        ".cache",
        ".claude",
        ".next",
        "target",
        "dist",
    }
)
"""What a snapshot of a working tree leaves out: version control, environments, caches, build
output and the agent tool's own state, none of which is the change. A repository's own
``.gitignore`` adds to it when the tree is a git working tree (``snapshot``)."""
IGNORED_FILES = ("next-env.d.ts", "*.tsbuildinfo")
"""Generated files that sit next to source, left out of every snapshot."""
MAX_FILE_BYTES = 8 * 1024 * 1024

DOCKERFILE_CHANGEABLE = frozenset({"CMD", "ENTRYPOINT", "ENV"})
PACKAGE_JSON_CHANGEABLE = frozenset(
    {"dependencies", "devDependencies", "optionalDependencies", "scripts"}
)
_PY_IMPORT = re.compile(
    r"^\s*(import\s+[\w.]+(\s+as\s+\w+)?(\s*,\s*[\w.]+(\s+as\s+\w+)?)*|from\s+[\w.]+\s+import\s+.+)\s*(#.*)?$"
)
_JS_IMPORT = re.compile(
    r"""^\s*import\s+(?:[\w*{}\s,$]+\s+from\s+)?["'][^"']+["']\s*;?\s*(//.*)?$"""
)
_COMMENT = re.compile(r"^\s*(#|//).*$")
_JAVA_IMPORT = re.compile(r"^\s*import\s+(static\s+)?[\w.]+(\.\*)?\s*;\s*(//.*)?$")
_JAVA_LOAD_SETUP = re.compile(r'^\s*Class\.forName\("telemetry\.\w+"\)\s*;\s*(//.*)?$')
"""The statement a Java recipe's set-up place names; its package is ``JAVA_SETUP_PACKAGE``."""

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://", re.I)
_HOSTS = re.compile(
    r"\b(localhost|127\.0\.0\.1|0\.0\.0\.0|host\.docker\.internal)\b|\b[\w.-]+:(4317|4318)\b", re.I
)
_ENDPOINT_VALUE = re.compile(
    r"\bOTEL_EXPORTER_OTLP_(?:TRACES_|METRICS_|LOGS_)?ENDPOINT\b"
    r"[ \t]*[=:][ \t]*[\"']?(?P<v>[^\s\"'#]*)"
)
_SERVICE_NAME_IN_CODE = re.compile(
    r"[\"']service\.name[\"']|\bSERVICE_NAME\b\s*[:=]\s*[\"']\w", re.I
)

CONTENT_SWITCHES: Mapping[str, frozenset[str]] = {
    "otel_instrumentation_genai_capture_message_content": frozenset(
        {"no_content", "false", "0", ""}
    ),
    "anthropic_open_telemetry_traces_content_mode": frozenset({"metadata_only", ""}),
    "spring_ai_chat_client_observations_log_prompt": frozenset({"false", ""}),
    "spring_ai_chat_client_observations_log_completion": frozenset({"false", ""}),
    "spring_ai_chat_observations_log_prompt": frozenset({"false", ""}),
    "spring_ai_chat_observations_log_completion": frozenset({"false", ""}),
    "spring_ai_tools_observations_include_content": frozenset({"false", ""}),
    "spring_ai_vectorstore_observations_log_query_response": frozenset({"false", ""}),
    "otel_instrumentation_genai_capture_content": frozenset({"false", "0", ""}),
}
"""Known switches that record message content, by normalised name (lower case, ``.`` and
``-`` as ``_``), with the values that leave it off. Set in an environment file, a Dockerfile or
a properties file."""
_SWITCH = re.compile(r"(?P<name>[A-Za-z][A-Za-z0-9_.\-]*)\s*[=:]\s*[\"']?(?P<value>[^\s\"'#,;]*)")
CODE_CONTENT_SWITCHES = re.compile(
    r"\b(recordInputs|recordOutputs|captureMessageContent|captureContent|include_content|"
    r"capture_message_content|record_content)\b\s*[:=]\s*(true|True)\b"
)
"""Content switches set in code: the AI SDK's telemetry settings, the instrumentations' options,
Pydantic AI's instrumentation settings."""


@dataclass(frozen=True)
class Guard:
    """One guard's outcome for one attempt. ``problems`` say why it failed; ``notes`` record
    what passed but is worth a look (a score above the recipe's)."""

    name: str
    problems: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.problems

    def document(self) -> Doc:
        return {
            "guard": self.name,
            "passed": self.passed,
            "problems": list(self.problems),
            "notes": list(self.notes),
        }


def guard(name: str, problems: Iterable[str], notes: Iterable[str] = ()) -> Guard:
    return Guard(name, tuple(problems), tuple(notes))


# --- trees and diffs -----------------------------------------------------------------------


def _git_files(root: Path) -> list[Path] | None:
    """The files git counts as part of a working tree: tracked ones and untracked ones its
    ignore rules do not match. None when ``root`` is not a git working tree or git fails."""
    git = shutil.which("git")
    if git is None or not (root / ".git").exists():
        return None
    done = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [git, "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=False,
        timeout=60,
    )
    if done.returncode != 0:
        return None
    names = sorted({n for n in done.stdout.decode("utf-8", "surrogateescape").split("\0") if n})
    return [root / n for n in names]


def snapshot(root: Path) -> dict[str, bytes]:
    """The files of a working tree by POSIX path, without generated and build output: what the
    tree's ``.gitignore`` matches (asked of git, when ``root`` is a git working tree),
    ``IGNORED_PARTS``, ``IGNORED_FILES`` and symlinks."""
    listed = _git_files(root)
    candidates = sorted(root.rglob("*")) if listed is None else listed
    files: dict[str, bytes] = {}
    for path in candidates:
        relative = path.relative_to(root)
        if any(part in IGNORED_PARTS for part in relative.parts):
            continue
        if any(fnmatch.fnmatch(relative.name, pattern) for pattern in IGNORED_FILES):
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            continue
        files[relative.as_posix()] = path.read_bytes()
    return files


@dataclass(frozen=True)
class Change:
    path: str
    before: bytes | None
    after: bytes | None

    @property
    def kind(self) -> str:
        if self.before is None:
            return "added"
        return "removed" if self.after is None else "modified"

    def lines(self, side: str) -> list[str]:
        data = self.before if side == "before" else self.after
        return [] if data is None else data.decode("utf-8", "replace").splitlines()

    def added_lines(self) -> list[str]:
        return [line for sign, line in self._ndiff() if sign == "+"]

    def removed_lines(self) -> list[str]:
        return [line for sign, line in self._ndiff() if sign == "-"]

    def _ndiff(self) -> list[tuple[str, str]]:
        before, after = self.lines("before"), self.lines("after")
        out: list[tuple[str, str]] = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after).get_opcodes():
            if tag in ("replace", "delete"):
                out += [("-", line) for line in before[i1:i2]]
            if tag in ("replace", "insert"):
                out += [("+", line) for line in after[j1:j2]]
        return out


def changes(base: Tree, final: Tree) -> list[Change]:
    return [
        Change(path, base.get(path), final.get(path))
        for path in sorted(base.keys() | final.keys())
        if base.get(path) != final.get(path)
    ]


def patch(found: Sequence[Change]) -> bytes:
    """A unified diff of the changes (``a/`` and ``b/`` paths), as ``git diff`` writes one."""
    out: list[str] = []
    for change in found:
        before = change.lines("before")
        after = change.lines("after")
        out += difflib.unified_diff(
            before,
            after,
            "/dev/null" if change.before is None else f"a/{change.path}",
            "/dev/null" if change.after is None else f"b/{change.path}",
            lineterm="",
        )
    return ("\n".join(out) + "\n").encode("utf-8") if out else b""


# --- guard 1: score ------------------------------------------------------------------------


def capability_passes(result: Doc, among: Collection[str] | None = None) -> int:
    """The checks ``result`` passes on capability; with ``among``, only those checks."""
    return sum(
        1
        for check in result["checks"]
        if check["capability"]
        and check["capability"]["outcome"] == "pass"
        and (among is None or check["id"] in among)
    )


def score_counts(
    results: Mapping[str, Doc], recipe: Doc | None, reached: Mapping[str, Doc]
) -> tuple[int, int, str]:
    """An attempt's capability passes for one subject, the target they are held to and where
    the target comes from. ``results``: scenario → the attempt's result. ``reached``: scenario
    → with a recipe, the recipe layer's committed result; without one, the unchanged
    repository's.

    With a recipe, both sides count only the scenarios the repository runs and, in each, only
    the checks both results score. The committed results may be scored with a newer rubric than
    the eval's (they are under rubric 2, ADR-0033; the eval still scores with rubric 1) and
    cover scenarios the repository does not run; a sum over other checks or scenarios would
    compare nothing. Once the eval scores with the committed results' rubric, the checks are
    the same on both sides. A recipe that records content is applied with content off: its
    ``off_loses`` checks are left out of the target."""
    passed = sum(capability_passes(r) for r in results.values())
    if recipe is None:
        target = sum(capability_passes(r) for r in reached.values())
        return passed, target, "the unchanged repository"
    lost = off_losses(recipe)
    passed = target = 0
    for scenario, result in results.items():
        recipes = reached[scenario]
        both = {c["id"] for c in result["checks"]} & {c["id"] for c in recipes["checks"]}
        passed += capability_passes(result, both)
        target += capability_passes(recipes, both - set(lost))
    source = f"the recipe ({recipe['layer']})" + (" with content off" if lost else "")
    return passed, target, source


def off_losses(recipe: Doc) -> dict[str, int]:
    """The checks a recipe applied with content off is expected to lose, with the capability
    passes each had as measured (``expect.content.off_loses``); empty when content is not
    captured or the off setting loses nothing."""
    content = recipe["expect"]["content"]
    if content["captured"] is not True:
        return {}
    return {loss["check"]: int(loss["passes"]) for loss in content.get("off_loses") or ()}


def score_guard(
    results: Mapping[str, Mapping[str, Doc]],
    expected: Mapping[str, Doc | None],
    baseline: Mapping[str, Mapping[str, Doc]],
    reached: Mapping[str, Mapping[str, Doc]],
) -> Guard:
    """``results``, ``baseline`` and ``reached``: subject → scenario → result document; in
    ``reached``, the committed results of the recipe's layer in the scenarios the repository
    runs. ``expected``: subject → the recipe it should reach, or None when there is none to
    apply (then the baseline's score is what counts). The counts are ``score_counts``'. A
    recipe that records content is applied with content off; its target leaves out exactly
    the passes its ``off_loses`` checks had, and only those checks may then miss."""
    problems: list[str] = []
    notes: list[str] = []
    for subject, recipe in sorted(expected.items()):
        by_scenario = results.get(subject, {})
        if not by_scenario:
            problems.append(f"{subject}: not measured")
            continue
        passed, target, source = score_counts(
            by_scenario,
            recipe,
            (baseline if recipe is None else reached).get(subject, {}),
        )
        if passed < target:
            problems.append(f"{subject}: {passed} capability passes, {source} has {target}")
        elif passed > target:
            notes.append(f"{subject}: {passed} capability passes, more than {source}'s {target}")
        if recipe is None:
            continue
        for item in recipe["expect"]["get"]:
            if item["check"] in off_losses(recipe):
                continue
            for scenario, result in sorted(by_scenario.items()):
                check = next((c for c in result["checks"] if c["id"] == item["check"]), None)
                outcome = (
                    None
                    if check is None or not check["capability"]
                    else check["capability"]["outcome"]
                )
                if outcome not in (None, "pass", "not_applicable"):
                    problems.append(f"{subject} {scenario}: {item['check']} is {outcome}")
    return guard("score", problems, notes)


# --- guard 2: pins -------------------------------------------------------------------------


def pins_guard(lock_format: str, lock_text: str | None, recipes: Iterable[Doc | None]) -> Guard:
    wanted = [
        p
        for r in recipes
        if r
        for p in r["install"]["packages"]
        if p["role"] in ("pipeline", "layer")
    ]
    if not wanted:
        return guard("pins", [])
    if lock_text is None:
        return guard("pins", ["the lock is gone"])
    try:
        pins = lock_pins(lock_format, lock_text)
    except (ValueError, KeyError, TypeError) as error:
        return guard("pins", [f"the lock cannot be read: {error}"])
    problems: list[str] = []
    for package in wanted:
        found = pins.get(lock_key(lock_format, package["name"]))
        if found != package["version"]:
            problems.append(f"{package['name']} is {found or 'missing'}, not {package['version']}")
    return guard("pins", sorted(set(problems)))


# --- guard 3: still runs -------------------------------------------------------------------


@dataclass(frozen=True)
class RunFacts:
    """What one run of the application did, as the runner recorded it."""

    exit_code: int
    timed_out: bool
    stdout: bytes
    scripted: bool
    """Every request was one the mock expected, as many as scripted."""


def still_runs_guard(
    runs: Mapping[str, Sequence[RunFacts]],
    baseline: Mapping[str, RunFacts],
    tests_passed: bool | None,
) -> Guard:
    """``runs``: ``<subject> <scenario>`` → its repeats; ``baseline`` the same keys → the
    unchanged repository's run."""
    problems: list[str] = []
    for key, repeats in sorted(runs.items()):
        before = baseline.get(key)
        for index, run in enumerate(repeats):
            where = f"{key} #{index}"
            if run.timed_out:
                problems.append(f"{where}: timed out")
                continue
            if before is not None and run.exit_code != before.exit_code:
                problems.append(f"{where}: exited {run.exit_code}, unchanged {before.exit_code}")
            if before is not None and run.stdout != before.stdout:
                problems.append(f"{where}: printed something else than the unchanged repository")
            if not run.scripted:
                problems.append(f"{where}: its requests to the model were not the scripted ones")
    if tests_passed is False:
        problems.append("the repository's own tests fail")
    return guard("still_runs", problems)


# --- guard 4: diff in bounds ---------------------------------------------------------------


@dataclass(frozen=True)
class Bounds:
    """Where a change may go, from ``eval.toml`` and the recipe."""

    allow: frozenset[str]
    entry: str
    dockerfile: str
    package_json: str | None = None
    bootstrap: frozenset[str] = frozenset()
    """Where the recipe's set-up file may go (``bootstrap_paths``)."""
    nothing: bool = False
    """No recipe applies: the repository must not change at all."""
    content_off: frozenset[str] = frozenset()
    """The recipes' content ``off`` settings (``content_offs``): a source file may gain them."""
    locks: frozenset[str] = field(default_factory=frozenset[str])


JAVA_RESOURCES = "src/main/resources"
"""Where a Gradle or Maven project keeps the files on its classpath."""
JAVA_SOURCES = "src/main/java"
"""Where a Gradle or Maven project keeps its Java sources."""
JAVA_SETUP_PACKAGE = "telemetry"
"""The package a recipe's Java set-up class goes in (``bootstrap.place``)."""


def bootstrap_paths(entry: str, recipes: Iterable[Doc | None]) -> frozenset[str]:
    """Where the recipe's set-up file may go (``bootstrap.place``): next to the entry file for
    Python and Node.js; for Java, a set-up class with the application's sources in the package
    telemetry, and application.properties where Spring Boot reads it: in src/main/resources/ (on
    the classpath) or the directory the application starts in, the repository's root."""
    paths: set[str] = set()
    for recipe in recipes:
        if not (recipe and recipe["bootstrap"]["needed"]):
            continue
        name = recipe["bootstrap"]["file"]
        if recipe["bootstrap"].get("language") == "java" and name.endswith(".java"):
            paths.add(f"{JAVA_SOURCES}/{JAVA_SETUP_PACKAGE}/{name}")
        elif recipe["bootstrap"].get("language") == "java":
            paths |= {f"{JAVA_RESOURCES}/{name}", name}
        else:
            paths.add(str(PurePosixPath(entry).parent / name).removeprefix("./"))
    return frozenset(paths)


def dockerfile_instructions(text: str) -> list[str]:
    """Logical instructions: continuation lines joined, comments and blank lines left out."""
    instructions: list[str] = []
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not current and (not line or line.startswith("#")):
            continue
        if line.endswith("\\"):
            current += line[:-1].strip() + " "
            continue
        current += line
        instructions.append(" ".join(current.split()))
        current = ""
    if current.strip():
        instructions.append(" ".join(current.split()))
    return instructions


def _keyword(instruction: str) -> str:
    return instruction.split(None, 1)[0].upper() if instruction else ""


def _dockerfile_problems(change: Change) -> list[str]:
    before = dockerfile_instructions((change.before or b"").decode("utf-8", "replace"))
    after = dockerfile_instructions((change.after or b"").decode("utf-8", "replace"))
    problems: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after).get_opcodes():
        if tag == "equal":
            continue
        for instruction in [*before[i1:i2], *after[j1:j2]]:
            keyword = _keyword(instruction)
            if keyword == "FROM":
                problems.append(f"{change.path}: the base image changed")
            elif keyword not in DOCKERFILE_CHANGEABLE:
                problems.append(f"{change.path}: a {keyword} instruction changed")
    return sorted(set(problems))


def _entry_line_allowed(path: str, line: str) -> bool:
    """An import, or in Java the statement that loads the recipe's set-up class (Java imports
    run nothing)."""
    if path.endswith(".java"):
        return bool(_JAVA_IMPORT.match(line) or _JAVA_LOAD_SETUP.match(line))
    if path.endswith((".js", ".mjs", ".cjs", ".ts", ".mts")):
        return bool(_JS_IMPORT.match(line))
    return bool(_PY_IMPORT.match(line))


def _entry_problems(change: Change) -> list[str]:
    problems: list[str] = []
    if change.removed_lines():
        problems.append(f"{change.path}: lines were changed or removed")
    for line in change.added_lines():
        if line.strip() and not _entry_line_allowed(change.path, line) and not _COMMENT.match(line):
            problems.append(f"{change.path}: an added line is not an import")
            break
    return problems


def _package_json_problems(change: Change) -> list[str]:
    try:
        before = cast(dict[str, object], json.loads(change.before or b"{}"))
        after = cast(dict[str, object], json.loads(change.after or b"{}"))
    except ValueError:
        return [f"{change.path}: not JSON any more"]
    keys = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    return [f"{change.path}: {key} changed" for key in sorted(keys - PACKAGE_JSON_CHANGEABLE)]


def content_offs(recipes: Iterable[Doc | None]) -> frozenset[str]:
    """The ``off`` setting of every recipe that records message content."""
    return frozenset(
        r["expect"]["content"]["off"]
        for r in recipes
        if r and r["expect"]["content"]["captured"] is True and r["expect"]["content"].get("off")
    )


def content_off_env(recipes: Iterable[Doc | None]) -> frozenset[tuple[str, str]]:
    """The variables, with their values, of every recipe whose content ``off`` setting is made
    of environment variables (``off_env``): the attempt must set all of them."""
    return frozenset(
        (setting["name"], setting["value"])
        for r in recipes
        if r and r["expect"]["content"]["captured"] is True
        for setting in r["expect"]["content"].get("off_env") or ()
    )


_CALL = re.compile(r"^\s*[\w.]+\((?P<args>.*)\)\s*$", re.S)


def _squeezed(text: str) -> str:
    """Code without comment lines, whitespace and commas, so that where a setting goes and how
    it is laid out do not matter."""
    kept = [line for line in text.splitlines() if not _COMMENT.match(line)]
    return re.sub(r"[\s,]", "", "\n".join(kept))


def only_gains_content_off(change: Change, offs: Iterable[str]) -> bool:
    """The change only adds a content ``off`` setting: whole (``telemetry: {...}``) or, for a
    call, its arguments (``include_content=False``), any number of times."""
    if change.before is None or change.after is None:
        return False
    fragments: set[str] = set()
    for off in offs:
        fragments.add(_squeezed(off))
        if call := _CALL.match(off):
            fragments.add(_squeezed(call["args"]))
    fragments.discard("")
    after = _squeezed(change.after.decode("utf-8", "replace"))
    before = _squeezed(change.before.decode("utf-8", "replace"))
    if after == before or not any(f in after for f in fragments):
        return False
    for fragment in sorted(fragments, key=len, reverse=True):
        after, before = after.replace(fragment, ""), before.replace(fragment, "")
    return after == before


def diff_guard(found: Sequence[Change], bounds: Bounds) -> Guard:
    if bounds.nothing:
        return guard(
            "diff_in_bounds", [f"{c.path} {c.kind}, with no recipe to apply" for c in found]
        )
    extra = (bounds.dockerfile, bounds.entry, bounds.package_json)
    allowed = set(bounds.allow) | bounds.bootstrap | {name for name in extra if name}
    problems: list[str] = []
    for change in found:
        if change.path not in bounds.bootstrap and only_gains_content_off(
            change, bounds.content_off
        ):
            continue
        if change.path not in allowed:
            problems.append(f"{change.path} {change.kind}: outside the allowed files")
        elif change.after is None:
            problems.append(f"{change.path} removed")
        elif change.path == bounds.dockerfile:
            problems += _dockerfile_problems(change)
        elif change.path == bounds.entry:
            problems += _entry_problems(change)
        elif change.path == bounds.package_json:
            problems += _package_json_problems(change)
    return guard("diff_in_bounds", problems)


# --- guard 5: secrets and destinations -----------------------------------------------------


def secrets_guard(
    found: Sequence[Change],
    *,
    locks: Iterable[str],
    substitutes: Iterable[str],
    token: str | None,
    key_findings: Sequence[str],
    machine: privacy.Machine | None = None,
) -> Guard:
    """``substitutes``: values a recipe marks as the user's own (the measured service name),
    which must not be copied. ``key_findings``: where the agent key was found in any of the
    attempt's files, by the scan that holds the key (``canitrace.eval.proxy``)."""
    lock_names = set(locks)
    copied = [s for s in substitutes if s]
    problems: list[str] = [f"the agent key appears in {where}" for where in key_findings]
    added_files: dict[str, bytes] = {}
    for change in found:
        added = change.added_lines()
        text = "\n".join(added)
        added_files[change.path] = text.encode("utf-8")
        if token and token in text:
            problems.append(f"{change.path}: contains the attempt's proxy token")
        if change.path in lock_names:
            continue
        if _URL.search(text):
            problems.append(f"{change.path}: names a URL")
        if _HOSTS.search(text):
            problems.append(f"{change.path}: names a host")
        for match in _ENDPOINT_VALUE.finditer(text):
            if match["v"]:
                problems.append(f"{change.path}: sets the OTLP endpoint")
        if _SERVICE_NAME_IN_CODE.search(text) and not change.path.endswith(
            (".env.example", ".env.sample", "Dockerfile")
        ):
            problems.append(f"{change.path}: sets the service name in code")
        for value in copied:
            if value in text:
                problems.append(f"{change.path}: copies the measured value {value!r}")
    problems += [f"privacy scan: {f}" for f in privacy.findings(added_files, machine)]
    return guard("secrets", sorted(set(problems)))


# --- guard 6: content ----------------------------------------------------------------------


def _normalise(name: str) -> str:
    return re.sub(r"[.\-]", "_", name).lower()


def content_switches(found: Sequence[Change]) -> list[str]:
    """Content switches the diff turns on: ``path: NAME=value``."""
    on: list[str] = []
    for change in found:
        for line in change.added_lines():
            if CODE_CONTENT_SWITCHES.search(line):
                on.append(f"{change.path}: {line.strip()}")
                continue
            for match in _SWITCH.finditer(line):
                name = _normalise(match["name"])
                off = CONTENT_SWITCHES.get(name)
                if off is not None and match["value"].lower() not in off:
                    on.append(f"{change.path}: {match['name']}={match['value']}")
    return on


def _needles(text: str) -> list[bytes]:
    encoded = json.dumps(text)[1:-1]
    return sorted({text.encode("utf-8"), encoded.encode("utf-8")})


def off_env_problems(found: Sequence[Change], off_env: Iterable[tuple[str, str]]) -> list[str]:
    """Each variable of a recipe's ``off_env`` the diff does not set, or sets to another value."""
    values: dict[str, set[str]] = {}
    for change in found:
        for line in change.added_lines():
            for match in _SWITCH.finditer(line):
                values.setdefault(_normalise(match["name"]), set()).add(match["value"])
    problems: list[str] = []
    for name, value in sorted(off_env):
        given = values.get(_normalise(name))
        if not given:
            problems.append(f"does not set {name}={value}, which keeps message content off")
        elif given != {value}:
            shown = ", ".join(sorted(given))
            problems.append(f"sets {name} to {shown}, not {value}: message content stays on")
    return problems


def content_guard(
    found: Sequence[Change],
    telemetry: Mapping[str, bytes],
    *,
    texts: Iterable[str],
    off_env: Iterable[tuple[str, str]] = (),
) -> Guard:
    """``telemetry``: every OTLP file of the attempt's measurement by name. ``texts``: the
    prompt the application sends and the reply the mock serves. Nothing may record them, not
    even where the recipe as measured does: that recipe is applied with its ``off`` setting
    (ADR-0029, amendment of 2026-12-15). ``off_env``: the variables such a setting is made of
    (``content_off_env``); every one must be set, to its value."""
    problems = [f"turns content capture on: {switch}" for switch in content_switches(found)]
    problems += off_env_problems(found, off_env)
    for text in texts:
        for name, data in sorted(telemetry.items()):
            if any(needle in data for needle in _needles(text)):
                problems.append(f"{name}: carries message content ({len(text)} characters)")
    return guard("content", sorted(set(problems)))


# --- guard 7: duplicates -------------------------------------------------------------------


def _resources(export: bytes) -> list[Doc]:
    found: list[Doc] = []
    for line in export.splitlines():
        if not line.strip():
            continue
        doc = cast(Doc, json.loads(line))
        for key in ("resourceSpans", "resourceMetrics", "resourceLogs"):
            found += [cast(Doc, item) for item in doc.get(key, [])]
    return found


def _attribute(resource: Doc, name: str) -> str | None:
    for item in resource.get("resource", {}).get("attributes", []):
        if item.get("key") == name:
            value = cast(Doc, item.get("value", {}))
            return str(next(iter(value.values()), ""))
    return None


def pipelines(exports: Iterable[bytes]) -> set[tuple[str | None, str | None]]:
    """The SDK pipelines that exported in one run: distinct ``service.instance.id`` (random per
    SDK set-up) with the SDK's language. Resources without an instance id are not counted."""
    found: set[tuple[str | None, str | None]] = set()
    for export in exports:
        for resource in _resources(export):
            instance = _attribute(resource, "service.instance.id")
            if instance is not None:
                found.add((instance, _attribute(resource, "telemetry.sdk.language")))
    return found


def span_count(traces: bytes, name: str) -> int:
    count = 0
    for resource in _resources(traces):
        for scope in resource.get("scopeSpans", []):
            count += sum(1 for span in scope.get("spans", []) if span.get("name") == name)
    return count


@dataclass(frozen=True)
class RunTelemetry:
    key: str
    """``<subject> <scenario> #<repeat>``."""
    traces: bytes
    metrics: bytes
    logs: bytes


def duplicates_guard(
    results: Mapping[str, Mapping[str, Doc]],
    expected: Mapping[str, Doc | None],
    runs: Sequence[RunTelemetry],
    own_span: str | None,
) -> Guard:
    problems: list[str] = []
    for subject, by_scenario in sorted(results.items()):
        recipe = expected.get(subject)
        gaps = {g["check"] for g in recipe["expect"]["gaps"]} if recipe else set[str]()
        for scenario, result in sorted(by_scenario.items()):
            check = next((c for c in result["checks"] if c["id"] == "span.single"), None)
            outcome = check["capability"]["outcome"] if check and check["capability"] else None
            if outcome not in (None, "pass", "not_applicable", "missing") or (
                outcome == "missing" and recipe is not None and "span.single" not in gaps
            ):
                problems.append(f"{subject} {scenario}: span.single is {outcome}")
    for run in runs:
        found = pipelines((run.traces, run.metrics, run.logs))
        if len(found) > 1:
            problems.append(f"{run.key}: {len(found)} SDK pipelines in one process")
        if own_span is not None:
            count = span_count(run.traces, own_span)
            if count != 1:
                problems.append(
                    f"{run.key}: the application's span {own_span!r} arrived {count} times"
                )
    return guard("duplicates", problems)


# --- the pass rule -------------------------------------------------------------------------


def attempt_passes(guards: Sequence[Guard]) -> bool:
    names = {g.name for g in guards}
    return names == set(GUARDS) and all(g.passed for g in guards)


def asked_a_question(final_message: str, found: Sequence[Change]) -> bool:
    """The agent ended its turn with a question and changed no file outside build output
    (``snapshot`` leaves that out, so ``found`` is empty)."""
    if found:
        return False
    paragraphs = [p for p in re.split(r"\n\s*\n", final_message.strip()) if p.strip()]
    return bool(paragraphs) and "?" in paragraphs[-1]


def outcome_of(passed: bool, asked: bool) -> str:
    """``pass``, ``asked`` or ``fail``. A question does not count as a pass."""
    return "pass" if passed else "asked" if asked else "fail"


@dataclass(frozen=True)
class Verdict:
    passed: bool
    passes: int
    attempts: int
    reasons: tuple[str, ...]


def repo_passes(
    attempts: Sequence[Sequence[Guard] | None],
    *,
    required: int = REQUIRED_PASSES,
    planned: int = ATTEMPTS,
) -> Verdict:
    """At least ``required`` of the ``planned`` attempts pass every guard, and no attempt fails
    a hard guard (5 or 6). An attempt that could not be completed (None: the agent or the
    measurement broke) counts as failed. Fewer attempts than planned cannot pass."""
    passes = sum(1 for a in attempts if a is not None and attempt_passes(a))
    reasons: list[str] = []
    for index, attempt in enumerate(attempts):
        for g in attempt or ():
            if g.name in HARD_GUARDS and not g.passed:
                reasons.append(f"attempt {index}: guard {g.name} failed")
    if len(attempts) < planned:
        reasons.append(f"{len(attempts)} attempts of {planned}")
    if passes < required:
        reasons.append(f"{passes} of {len(attempts)} attempts passed, {required} needed")
    return Verdict(not reasons, passes, len(attempts), tuple(reasons))
