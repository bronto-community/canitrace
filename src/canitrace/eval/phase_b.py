"""Phase B of an eval attempt: measure the changed repository (ADR-0030).

Nothing from phase A reaches phase B but the repository's files: the attempt's working tree,
without version control, environments and caches (``guards.snapshot``), is written to a fresh
directory and built with its own Dockerfile. The image runs in the existing sealed sandbox
(ADR-0012, the measurement profile unchanged) with its own command, once per scenario and
subject, ``repeats`` times, against the subject's mock and the collector, and is scored with the
current rubric. The application's model setting comes from the scenario, and in the two-SDK
repository its own setting selects the subject. The unchanged repository is measured the same way
as the baseline, once per version of the repository (its tree digest).

The run manifests name the subject and, as layer, the recipe's layer the attempt is compared
with (``L0`` for the baseline and when there is no recipe); the lock is the repository's.
"""

import hashlib
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from canitrace.eval.guards import RunFacts, RunTelemetry
from canitrace.eval.repos import EvalRepo
from canitrace.measure import read_artifact
from canitrace.rubric import checks_for, load_scenario, scenario_versions
from canitrace.runner import policy, sweep
from canitrace.runner.dockercli import COMMAND_SECONDS, Docker, DockerTimeout
from canitrace.runner.dockercli import ok as _ok
from canitrace.runner.execute import BUILD_SECONDS, Outcome, cleanup
from canitrace.runner.plan import JOURNAL_FILE, LABEL, OTLP_FILES, RunSpec, pinned_images
from canitrace.scoring import Repeat, score

Doc = dict[str, Any]
type RunOnce = Callable[[RunSpec, Path], Outcome]
DEFAULT_REPEATS = 3
RUN_TIMEOUT = 120
TEST_TIMEOUT = 300


def tree_digest(files: Mapping[str, bytes]) -> str:
    hasher = hashlib.sha256()
    for path, data in sorted(files.items()):
        hasher.update(path.encode() + b"\0" + hashlib.sha256(data).digest())
    return hasher.hexdigest()


def write_tree(files: Mapping[str, bytes], directory: Path) -> None:
    for path, data in sorted(files.items()):
        target = directory / path
        if not target.resolve().is_relative_to(directory.resolve()):
            raise ValueError(f"{path} is outside the tree")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def image_tag(repo_id: str, digest: str) -> str:
    return f"canitrace-eval-{repo_id}:{digest[:16]}"


@dataclass(frozen=True)
class Built:
    tag: str | None
    log: str
    """The end of the build's output when it failed."""


def build_image(repo_id: str, directory: Path, digest: str, docker: Docker) -> Built:
    """Build the tree with its own Dockerfile, unless an image of the same tree exists. The
    build has network access, as a subject image's does; the runs do not."""
    tag = image_tag(repo_id, digest)
    if docker(["docker", "image", "inspect", tag], timeout=COMMAND_SECONDS).code == 0:
        return Built(tag, "")
    try:
        built = docker(
            [
                "docker", "build", "--quiet", "--load", "--label=canitrace.role=eval-image",
                f"--label=canitrace.eval.repo={repo_id}", f"--label=canitrace.eval.tree={digest}",
                f"--tag={tag}", str(directory),
            ],
            timeout=BUILD_SECONDS,
        )  # fmt: skip
    except DockerTimeout:
        return Built(None, "the build timed out")
    if built.code != 0:
        return Built(None, built.stderr.decode("utf-8", "replace")[-3000:])
    return Built(tag, "")


@dataclass(frozen=True)
class Measured:
    """One measurement of a repository's image."""

    results: dict[str, dict[str, Doc]]
    """subject → scenario → the scored ``canitrace.result/1``."""
    runs: dict[str, list[RunFacts]]
    """``<subject> <scenario>`` → its repeats."""
    telemetry: list[RunTelemetry]
    run_dirs: list[str]
    problems: list[str]


def _spec(
    repo: EvalRepo,
    subject_index: int,
    scenario: str,
    image: str,
    lock: Path,
    layer: str,
    index: int,
    of: int,
) -> RunSpec:
    item = repo.subjects[subject_index]
    subject = item.subject
    version = scenario_versions()[scenario]
    truth = load_scenario(scenario, version, subject.api)["truth"]
    return RunSpec(
        run_id=str(uuid.uuid4()),
        image=image,
        subject_id=subject.id,
        subject_language=subject.language,
        subject_package=subject.package,
        runtime_name=subject.runtime_name,
        runtime_version=pinned_images()[subject.runtime_image].tag.split("-", 1)[0],
        scenario_id=scenario,
        scenario_version=version,
        layer_id=layer,
        lock_path=lock,
        lock_format=subject.lock_format,
        layer_config={item.model_env: str(truth["request_model"]), **item.env},
        repeat_index=index,
        repeat_of=of,
        timeout_seconds=RUN_TIMEOUT,
        scenario_api=subject.api,
    )


def _facts(outcome: Outcome, calls: int) -> RunFacts:
    exit_status = outcome.index["exit"]
    journal = read_artifact(outcome, JOURNAL_FILE).splitlines()
    entries = [json.loads(line) for line in journal]
    scripted = len(entries) == calls and all(
        e["expected"] and e["violation"] is None for e in entries
    )
    return RunFacts(
        exit_code=int(exit_status["code"]),
        timed_out=bool(exit_status["timed_out"]),
        stdout=(outcome.run_dir / "stdout.txt").read_bytes(),
        scripted=scripted,
    )


def measure(
    repo: EvalRepo,
    image: str,
    lock: Path,
    out: Path,
    *,
    layers: Mapping[str, str],
    rubric: Doc,
    scorer_version: str,
    scorer_commit: str,
    run: RunOnce,
    repeats: int = DEFAULT_REPEATS,
) -> Measured:
    """Run every subject's scenarios ``repeats`` times and score them. ``layers``: subject →
    the layer id its manifests name."""
    results: dict[str, dict[str, Doc]] = {}
    runs: dict[str, list[RunFacts]] = {}
    telemetry: list[RunTelemetry] = []
    run_dirs: list[str] = []
    problems: list[str] = []
    for index, item in enumerate(repo.subjects):
        subject = item.subject
        for scenario in repo.scenarios:
            version = scenario_versions()[scenario]
            calls = int(load_scenario(scenario, version, subject.api)["truth"]["calls"])
            key = f"{subject.id} {scenario}"
            directory = out / subject.id / f"{scenario}.v{version}"
            directory.mkdir(parents=True, exist_ok=True)
            outcomes: list[Outcome] = []
            for repeat in range(repeats):
                spec = _spec(
                    repo,
                    index,
                    scenario,
                    image,
                    lock,
                    layers.get(subject.id, "L0"),
                    repeat,
                    repeats,
                )
                outcome = run(spec, directory)
                outcomes.append(outcome)
                run_dirs.append(str(outcome.run_dir.relative_to(out)))
                runs.setdefault(key, []).append(_facts(outcome, calls))
                exports = {s: read_artifact(outcome, name) for s, name in OTLP_FILES.items()}
                telemetry.append(
                    RunTelemetry(
                        f"{key} #{repeat}", exports["traces"], exports["metrics"], exports["logs"]
                    )
                )
            checks = [c["id"] for c in checks_for(rubric, scenario)]
            results.setdefault(subject.id, {})[scenario] = score(
                [
                    Repeat.from_otlp(
                        o.manifest,
                        o.index,
                        read_artifact(o, OTLP_FILES["traces"]),
                        read_artifact(o, OTLP_FILES["metrics"]),
                    )
                    for o in outcomes
                ],
                rubric=rubric,
                scorer_version=scorer_version,
                scorer_commit=scorer_commit,
                not_applicable=subject.not_applicable_for(checks),
            )
    return Measured(results, runs, telemetry, run_dirs, problems)


def run_tests(repo: EvalRepo, image: str, docker: Docker) -> tuple[bool, bytes]:
    """The repository's own tests in its image, offline: the subject's hardening, no network.
    Returns whether they passed and their output's end."""
    run_id = str(uuid.uuid4())
    name = f"canitrace-eval-test-{run_id}"
    argv = [
        "docker", "create", f"--name={name}", f"--label={LABEL}={run_id}",
        "--label=canitrace.role=subject", *(f"--label={item}" for item in sweep.owner_labels()),
        "--hostname=subject", *policy.hardening("subject", "none"),
        f"--entrypoint={repo.test[0]}", "--env=HOME=/tmp", "--env=PYTHONDONTWRITEBYTECODE=1",
        image, *repo.test[1:],
    ]  # fmt: skip
    problems = policy.violations(argv, "subject", "none")
    if problems:
        raise ValueError("; ".join(problems))
    try:
        _ok(docker, argv)
        _ok(docker, ["docker", "start", name])
        waited = _ok(docker, ["docker", "wait", name], timeout=TEST_TIMEOUT)
        logs = docker(["docker", "logs", name], timeout=COMMAND_SECONDS)
        return waited.stdout.strip() == b"0", (logs.stdout + logs.stderr)[-4000:]
    except DockerTimeout:
        return False, b"the tests timed out"
    finally:
        cleanup(docker, run_id)
