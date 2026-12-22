"""One eval run: the site, the images, and per test repository its baseline and attempts.

The layout under ``out`` (not committed; diffs and transcripts go into evidence bundles after
the privacy scan, ADR-0024)::

    site/                          the site, built with its base URL at the proxy's name for it
    <repo>/baseline-<tree>/        the unchanged repository's measurement
    <repo>/attempt-<n>/
        workspace/                 the agent's copy of the repository after phase A
        phase-a/                   transcript, the agent's stderr, the proxy's ledger, the
                                   phase A mock journal and telemetry
        diff.patch                 the change against the base commit
        final-message.txt
        repo/                      the changed files, built for phase B
        phase-b/                   the measurement: evidence and results per subject and scenario
    summary.json                   ``canitrace.eval/1``

The agent and the model are parameters; ``python -m canitrace.eval`` is the command line.
"""

import dataclasses
import hashlib
import html
import json
import os
import re
import shutil
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, cast

import canitrace
from canitrace.documents import canonical_json, validate
from canitrace.eval import agents, guards, phase_a, phase_b
from canitrace.eval import proxy as eval_proxy
from canitrace.eval.repos import EvalRepo
from canitrace.mock.openai_chat import CONTENT as MOCK_REPLY
from canitrace.results import RESULT_FILE
from canitrace.rubric import load_rubric, scenario_versions
from canitrace.runner import evidence as run_evidence
from canitrace.runner import policy, sweep
from canitrace.runner.dockercli import COMMAND_SECONDS, Docker, DockerTimeout, RunnerError
from canitrace.runner.dockercli import ok as _ok
from canitrace.runner.execute import (
    SRC_ROOT,
    cleanup,
    ensure_collector_image,
    ensure_mock_image,
    run,
    utc_now,
)
from canitrace.runner.plan import pinned_images
from canitrace.site import build as build_site
from canitrace.site import write as write_site

Doc = dict[str, Any]
REPO_ROOT = SRC_ROOT.parent
TOOLS_DIR = REPO_ROOT / "tools"
AGENT_IMAGE_DIR = Path(__file__).resolve().parent / "agent_image"
STUB_DIR = Path(__file__).resolve().parent / "stub"
UPSTREAM = "https://api.anthropic.com"
BASE_URL = f"https://{eval_proxy.SITE_HOST}"
UV_VERSION = "0.13.13"
"""The uv the repository's CI uses, which compiled the Python test repositories' locks."""
TOOLCHAINS = {"python": "python", "node": "node", "java": "gradle"}
"""The pinned image each runtime's agent image starts from: the one its builds use."""
SCAN_ROOT = "/scan/attempt"
AGENT_BUILD_SECONDS = 2400
"""Installing the agent's command-line tool from npm can take a while on a busy machine."""
_PROMPT = re.compile(r'<code id="prompt">(?P<text>.*?)</code>', re.S)


class EvalError(RuntimeError):
    """The eval could not run (as opposed to an attempt that failed)."""


# --- the site and what the agent is given --------------------------------------------------


@dataclass(frozen=True)
class Site:
    directory: Path
    prompt: str
    instrument_sha256: str
    index_sha256: str

    def recipe_document(self, subject_id: str) -> bytes:
        return (self.directory / "api" / "v1" / "subjects" / f"{subject_id}.json").read_bytes()


def prompt_of(index_html: str) -> str:
    """The prompt as the built start page shows it, not retyped (ADR-0030)."""
    match = _PROMPT.search(index_html)
    if match is None:
        raise EvalError("the start page has no prompt")
    return html.unescape(re.sub(r"<[^>]+>", "", match["text"])).strip()


def prepare_site(out: Path, results: Path) -> Site:
    files = build_site(results, base_url=BASE_URL)
    directory = out / "site"
    write_site(files, directory)
    return Site(
        directory=directory,
        prompt=prompt_of((directory / "index.html").read_text("utf-8")),
        instrument_sha256=hashlib.sha256(files["instrument.md"]).hexdigest(),
        index_sha256=hashlib.sha256(files["api/v1/index.json"]).hexdigest(),
    )


def chosen_recipe(document: Doc) -> Doc | None:
    """The recipe ``instrument.md`` tells an agent to apply (step 4): the recommended one when it
    runs in the process, else the in-process one, else none."""
    recipes = cast(list[Doc], document["recipes"])
    if not recipes:
        return None
    if recipes[0]["runs"] == "in-process":
        return recipes[0]
    return next((r for r in recipes if r["role"] == "in_process"), None)


# --- images --------------------------------------------------------------------------------


def agent_image_tag(runtime: str, agent: agents.Agent, *, stub: bool = False) -> str:
    hasher = hashlib.sha256()
    for key in (TOOLCHAINS[runtime], "node"):
        hasher.update(pinned_images()[key].reference.encode() + b"\0")
    hasher.update(
        f"{agents.CLAUDE_CODE_PACKAGE}@{agents.CLAUDE_CODE_VERSION} uv {UV_VERSION}".encode()
    )
    for path in sorted(p for p in AGENT_IMAGE_DIR.iterdir() if p.is_file()):
        hasher.update(path.name.encode() + b"\0" + path.read_bytes())
    base = f"canitrace-eval-agent-{runtime}:{hasher.hexdigest()[:16]}"
    if not stub:
        return base
    for path in sorted(p for p in STUB_DIR.iterdir() if p.is_file()):
        hasher.update(path.name.encode() + b"\0" + path.read_bytes())
    return f"canitrace-eval-agent-{runtime}:stub-{hasher.hexdigest()[:16]}"


def ensure_agent_image(runtime: str, agent: agents.Agent, docker: Docker) -> str:
    """The agent image for a runtime, built unless it exists. The stub agent's image is the
    Dockerfile's ``stub`` stage, which adds the stub script (``stub/``); the real agent's image
    is the last stage and never contains it. One build, so any buildx builder works."""
    stub = isinstance(agent, agents.Stub)
    tag = agent_image_tag(runtime, agent, stub=stub)
    if docker(["docker", "image", "inspect", tag], timeout=COMMAND_SECONDS).code == 0:
        return tag
    _ok(
        docker,
        [
            "docker", "build", "--quiet", "--load", "--label=canitrace.role=eval-agent-image",
            f"--build-arg=NODE_IMAGE={pinned_images()['node'].reference}",
            f"--build-arg=TOOLCHAIN_IMAGE={pinned_images()[TOOLCHAINS[runtime]].reference}",
            f"--build-arg=AGENT_PACKAGE={agents.CLAUDE_CODE_PACKAGE}",
            f"--build-arg=AGENT_VERSION={agents.CLAUDE_CODE_VERSION}",
            f"--build-arg=UV_VERSION={UV_VERSION}",
            *([f"--build-context=stub-source={STUB_DIR}", "--target=stub"] if stub else []),
            f"--tag={tag}", str(AGENT_IMAGE_DIR),
        ],
        timeout=AGENT_BUILD_SECONDS,
    )  # fmt: skip
    return tag


# --- the key -------------------------------------------------------------------------------


def key_source() -> Path | None:
    """Where the proxy gets the key: None when the caller's environment has it (CI), else the
    key file's path (``tools.secrets_file``), which only the proxy and the scan open."""
    if os.environ.get(policy.KEY_ENV):
        return None
    from tools.secrets_file import secrets_path

    path = secrets_path().resolve()
    if not path.is_file():
        raise EvalError(f"no {policy.KEY_ENV} in the environment and no key file at {path}")
    return path


def scan_for_key(root: Path, image: str, key_file: Path | None, docker: Docker) -> list[str]:
    """Where under ``root`` the agent key occurs, found by a one-shot container that reads the
    key itself (``canitrace.eval.proxy scan``), without a network."""
    run_id = str(uuid.uuid4())
    name = f"canitrace-eval-scan-{run_id}"
    key = (
        [phase_a.mount(key_file, phase_a.KEY_IN_PROXY, readonly=True),
         f"--env=CANITRACE_SECRETS_FILE={phase_a.KEY_IN_PROXY}"]
        if key_file is not None
        else [f"--env={policy.KEY_ENV}"]
    )  # fmt: skip
    argv = [
        "docker", "create", f"--name={name}", "--label=canitrace.run_id=" + run_id,
        "--label=canitrace.role=scan", *(f"--label={item}" for item in sweep.owner_labels()),
        "--hostname=scan", *policy.hardening("scan", "none"),
        phase_a.mount(SRC_ROOT, phase_a.SRC_IN_PROXY, readonly=True),
        phase_a.mount(TOOLS_DIR, phase_a.TOOLS_IN_PROXY, readonly=True),
        phase_a.mount(root.resolve(), SCAN_ROOT, readonly=True),
        *key, f"--env=PYTHONPATH={phase_a.SRC_IN_PROXY}:/opt/canitrace",
        "--env=PYTHONDONTWRITEBYTECODE=1",
        image, "python", "-m", "canitrace.eval.proxy", "scan", SCAN_ROOT,
    ]  # fmt: skip
    problems = policy.violations(argv, "scan", "none")
    if problems:
        raise EvalError("; ".join(problems))
    try:
        _ok(docker, argv)
        _ok(docker, ["docker", "start", name])
        waited = _ok(docker, ["docker", "wait", name], timeout=600)
        logs = docker(["docker", "logs", name], timeout=COMMAND_SECONDS)
        if waited.stdout.strip() != b"0":
            raise EvalError("the key scan failed: " + logs.stderr.decode("utf-8", "replace")[-500:])
        return cast(list[str], json.loads(logs.stdout))
    except DockerTimeout as error:
        raise EvalError("the key scan timed out") from error
    finally:
        cleanup(docker, run_id)


# --- one repository ------------------------------------------------------------------------


@dataclass(frozen=True)
class Context:
    out: Path
    site: Site
    agent: agents.Agent
    limits: agents.Limits
    upstream: str
    docker: Docker
    key_file: Path | None
    rubric: Doc
    results: Path
    harness: run_evidence.Harness
    mock_image: str
    collector_image: str
    repeats: int = phase_b.DEFAULT_REPEATS
    agent_images: dict[str, str] = field(default_factory=dict[str, str])
    log: Callable[[str], None] = print


def _measure(
    context: Context,
    repo: EvalRepo,
    files: Mapping[str, bytes],
    where: Path,
    layers: Mapping[str, str],
) -> tuple[phase_b.Measured | None, bool | None, list[str]]:
    """Build and measure a tree; also run its tests. Returns the measurement, whether the
    tests passed, and problems (a failed build)."""
    tree = where / "repo"
    if tree.exists():
        shutil.rmtree(tree)
    phase_b.write_tree(files, tree)
    built = phase_b.build_image(repo.id, tree, phase_b.tree_digest(files), context.docker)
    if built.tag is None:
        return None, None, [f"the repository does not build: {built.log.strip()[-1500:]}"]
    measured = phase_b.measure(
        repo,
        built.tag,
        tree / repo.lock,
        where / "phase-b",
        layers=layers,
        rubric=context.rubric,
        scorer_version=canitrace.__version__,
        scorer_commit=context.harness.commit,
        run=partial(run, harness=context.harness, docker=context.docker),
        repeats=context.repeats,
    )
    tests, output = phase_b.run_tests(repo, built.tag, context.docker)
    (where / "tests.txt").write_bytes(output)
    return measured, tests, []


@dataclass(frozen=True)
class Baseline:
    tree_sha256: str
    measured: phase_b.Measured
    first_runs: dict[str, guards.RunFacts]


def baseline(context: Context, repo: EvalRepo) -> Baseline:
    files = guards.snapshot(repo.repo)
    digest = phase_b.tree_digest(files)
    where = context.out / repo.id / f"baseline-{digest[:16]}"
    where.mkdir(parents=True, exist_ok=True)
    measured, tests, problems = _measure(context, repo, files, where, {})
    if measured is None:
        raise EvalError(f"{repo.id}: the unchanged repository: {'; '.join(problems)}")
    if tests is False:
        raise EvalError(f"{repo.id}: the unchanged repository's tests fail")
    bad = [k for k, runs in measured.runs.items() for r in runs if r.timed_out or not r.scripted]
    if bad:
        raise EvalError(f"{repo.id}: the unchanged repository does not run as scripted: {bad}")
    return Baseline(digest, measured, {k: runs[0] for k, runs in measured.runs.items()})


def attempt(
    context: Context,
    repo: EvalRepo,
    index: int,
    recipes: Mapping[str, Doc | None],
    base: Baseline,
    reached: Mapping[str, Mapping[str, Doc]],
) -> Doc:
    """One attempt: phase A, the diff, the key scan, phase B and the guards. ``reached``:
    subject → scenario → the committed result of its recipe's layer."""
    where = context.out / repo.id / f"attempt-{index}"
    if where.exists():
        raise EvalError(f"{where} exists")
    where.mkdir(parents=True)
    problems: list[str] = []
    workspace = where / "workspace"
    phase_a.prepare_workspace(repo, workspace)
    # The workspace is a git checkout of repo/: both sides honour its .gitignore alike.
    base_files = guards.snapshot(workspace)
    evidence_dir = where / "phase-a"
    phase_a.evidence_files(evidence_dir)
    token = phase_a.new_token()
    attempt_id = str(uuid.uuid4())
    config_dir = context.out / ".inputs" / attempt_id
    proxy_file, collector_file = phase_a.write_inputs(
        config_dir, token, repo.runtime, context.upstream, context.limits
    )
    image = context.agent_images[repo.runtime]
    inputs = phase_a.Inputs(
        attempt_id=attempt_id,
        agent_image=image,
        mock_image=context.mock_image,
        collector_image=context.collector_image,
        src_dir=SRC_ROOT,
        tools_dir=TOOLS_DIR,
        site_dir=context.site.directory.resolve(),
        workspace=workspace.resolve(),
        evidence_dir=evidence_dir.resolve(),
        proxy_config=proxy_file.resolve(),
        collector_config=collector_file.resolve(),
        key_file=context.key_file,
        owner_labels=sweep.owner_labels(),
    )
    agent = context.agent
    if isinstance(agent, agents.Stub) and not agent.recipe:
        agent = dataclasses.replace(agent, recipe=",".join(s.id for s in repo.subjects))
    plan = phase_a.make_plan(repo, agent, context.site.prompt, context.limits, token, inputs)
    context.log(f"{repo.id} attempt {index}: phase A ({context.agent.name}, {context.agent.model})")
    try:
        done = phase_a.execute(plan, inputs, context.limits, context.docker)
    finally:
        shutil.rmtree(config_dir, ignore_errors=True)
    problems += done.problems
    if done.proxy_log.strip():
        (evidence_dir / "proxy-log.txt").write_bytes(done.proxy_log)
    outcome = context.agent.outcome(done.transcript)
    (where / "final-message.txt").write_text(outcome.final_message, "utf-8")
    usage = agents.ledger_usage(done.ledger)
    cost, unpriced = agents.cost_micro_usd(usage)
    limit_hit = agents.limit_reached(done.ledger)
    if done.timed_out:
        problems.append(f"the agent reached the wall-clock limit ({context.limits.wall_seconds} s)")
    if limit_hit:
        problems.append(f"the agent reached the token limit ({context.limits.tokens})")
    if outcome.stop != "success":
        problems.append(f"the agent stopped: {outcome.stop}")

    final_files = guards.snapshot(workspace)
    found = guards.changes(base_files, final_files)
    diff = guards.patch(found)
    (where / "diff.patch").write_bytes(diff)
    key_findings = scan_for_key(where, context.mock_image, context.key_file, context.docker)

    chosen = list(recipes.values())
    layers = {s: (r["layer"] if r else "L0") for s, r in recipes.items()}
    completed = not done.timed_out and not done.problems and not limit_hit
    measured: phase_b.Measured | None = None
    tests: bool | None = None
    if completed:
        context.log(f"{repo.id} attempt {index}: phase B")
        measured, tests, build_problems = _measure(context, repo, final_files, where, layers)
        problems += build_problems
    substitutes = [
        str(e["value"]) for r in chosen if r for e in r["env"] if e["substitute"] and e["value"]
    ]
    bounds = guards.Bounds(
        allow=frozenset(repo.allow),
        entry=repo.entry,
        dockerfile=repo.dockerfile,
        package_json=repo.package_json,
        bootstrap=guards.bootstrap_paths(repo.entry, chosen),
        nothing=all(r is None for r in chosen),
        content_off=guards.content_offs(chosen),
    )
    results = measured.results if measured else {}
    telemetry = measured.telemetry if measured else []
    found_guards = [
        guards.score_guard(results, recipes, base.measured.results, reached),
        guards.pins_guard(
            repo.lock_format,
            final_files.get(repo.lock, b"").decode("utf-8", "replace") or None,
            chosen,
        ),
        guards.still_runs_guard(
            measured.runs if measured else {"phase B": []}, base.first_runs, tests
        )
        if measured
        else guards.guard("still_runs", ["the changed repository was not measured"]),
        guards.diff_guard(found, bounds),
        guards.secrets_guard(
            found,
            locks=[repo.lock],
            substitutes=substitutes,
            token=token,
            key_findings=key_findings,
        ),
        guards.content_guard(
            found,
            {
                f"{t.key} {s}": getattr(t, s)
                for t in telemetry
                for s in ("traces", "metrics", "logs")
            },
            texts=[repo.prompt, MOCK_REPLY],
            off_env=guards.content_off_env(chosen),
        ),
        guards.duplicates_guard(results, recipes, telemetry, repo.own_span),
    ]
    passed = completed and guards.attempt_passes(found_guards)
    score: dict[str, Doc] = {}
    for s, recipe in recipes.items():
        got, target = _score(s, recipe, results, base, reached)
        score[s] = {"passed": got, "target": target}
    files = {
        "diff": _relative(where / "diff.patch", context.out),
        "transcript": _relative(evidence_dir / phase_a.TRANSCRIPT_FILE, context.out),
        "final_message": _relative(where / "final-message.txt", context.out),
        "ledger": _relative(evidence_dir / phase_a.LEDGER_FILE, context.out),
    }
    return {
        "index": index,
        "passed": passed,
        "outcome": guards.outcome_of(
            passed,
            outcome.stop == "success" and guards.asked_a_question(outcome.final_message, found),
        ),
        "completed": completed,
        "problems": problems,
        "guards": [g.document() for g in found_guards],
        "score": score,
        "agent": {
            "exit_code": done.exit_code,
            "timed_out": done.timed_out,
            "stop": outcome.stop,
            "turns": outcome.turns,
            "final_message_sha256": hashlib.sha256(outcome.final_message.encode()).hexdigest(),
        },
        "tokens": usage.document(),
        "cost_micro_usd": cost,
        "reported_cost_micro_usd": outcome.reported_cost_micro_usd,
        "unpriced_models": unpriced,
        "token_limit_reached": limit_hit,
        "wall_seconds": done.wall_seconds,
        "diff_sha256": hashlib.sha256(diff).hexdigest(),
        "files": files,
    }


def _score(
    subject: str,
    recipe: Doc | None,
    results: Mapping[str, Mapping[str, Doc]],
    base: Baseline,
    reached: Mapping[str, Mapping[str, Doc]],
) -> tuple[int, int]:
    """An attempt's capability passes and what they are compared with, as the score guard
    counts them (``guards.score_counts``)."""
    passed, target, _ = guards.score_counts(
        results.get(subject, {}),
        recipe,
        base.measured.results[subject] if recipe is None else reached[subject],
    )
    return passed, target


def recipe_results(
    results: Path, repo: EvalRepo, recipes: Mapping[str, Doc | None]
) -> dict[str, dict[str, Doc]]:
    """Subject → scenario → the committed result of the recipe's layer, for every subject with
    a recipe and every scenario the repository runs (ADR-0014's layout). The score guard
    compares with these, not with the recipe's standing, which sums over every scenario the
    subject runs, in the committed results' rubric."""
    found: dict[str, dict[str, Doc]] = {}
    versions = scenario_versions()
    for subject, recipe in recipes.items():
        if recipe is None:
            continue
        for scenario in repo.scenarios:
            path = results / subject / recipe["layer"] / f"{scenario}.v{versions[scenario]}"
            if not (path / RESULT_FILE).is_file():
                raise EvalError(f"{subject}: no committed result for {recipe['layer']} {scenario}")
            found.setdefault(subject, {})[scenario] = json.loads((path / RESULT_FILE).read_bytes())
    return found


def _relative(path: Path, out: Path) -> str:
    return str(path.relative_to(out))


def evaluate_repo(context: Context, repo: EvalRepo, attempts: int) -> Doc:
    recipes: dict[str, Doc | None] = {}
    recipe_docs: list[Doc] = []
    for item in repo.subjects:
        raw = context.site.recipe_document(item.id)
        chosen = chosen_recipe(json.loads(raw))
        recipes[item.id] = chosen
        recipe_docs.append(
            {
                "subject": item.id,
                "layer": chosen["layer"] if chosen else None,
                "role": chosen["role"] if chosen else None,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "capability_passed": int(chosen["standing"]["capability"]["passed"])
                if chosen
                else None,
            }
        )
    reached = recipe_results(context.results, repo, recipes)
    context.log(f"{repo.id}: baseline")
    base = baseline(context, repo)
    docs = [attempt(context, repo, index, recipes, base, reached) for index in range(attempts)]
    verdict = guards.repo_passes(
        [
            None
            if not d["completed"]
            else [guards.Guard(g["guard"], tuple(g["problems"])) for g in d["guards"]]
            for d in docs
        ],
        planned=guards.ATTEMPTS,
    )
    counts = Counter(d["outcome"] for d in docs)
    return {
        "id": repo.id,
        "gating": repo.gating,
        "subjects": [s.id for s in repo.subjects],
        "tree_sha256": base.tree_sha256,
        "scenarios": list(repo.scenarios),
        "recipes": recipe_docs,
        "baseline": {
            s: sum(guards.capability_passes(r) for r in by.values())
            for s, by in base.measured.results.items()
        },
        "attempts": docs,
        "verdict": {
            "passed": verdict.passed,
            "passes": verdict.passes,
            "attempts": verdict.attempts,
            "required": guards.REQUIRED_PASSES,
            "reasons": list(verdict.reasons),
            "asked": counts["asked"],
            "failed": counts["fail"],
        },
    }


OUTCOMES = ("pass", "asked", "fail")


def _usage_sum(docs: Sequence[Doc]) -> Doc:
    names = (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    )
    by_model: dict[str, dict[str, int]] = {}
    for doc in docs:
        for model, counts in doc["by_model"].items():
            slot = by_model.setdefault(model, dict.fromkeys(names, 0))
            for name in names:
                slot[name] += counts.get(name, 0)
    usage = agents.Usage(
        **{n: sum(d[n] for d in docs) for n in names},
        by_model=by_model,
    )
    return usage.document()


def summary(
    context: Context, repos: Sequence[Doc], attempts: int, run_id: str, created_at: str
) -> Doc:
    all_attempts = [a for r in repos for a in r["attempts"]]
    doc: Doc = {
        "schema": "canitrace.eval/1",
        "run_id": run_id,
        "created_at": created_at,
        "harness": {
            "version": context.harness.version,
            "commit": context.harness.commit,
            "dirty": context.harness.dirty,
        },
        "agent": {
            "name": context.agent.name,
            "version": context.agent.version,
            "model": context.agent.model,
        },
        "limits": {
            "wall_seconds": context.limits.wall_seconds,
            "tokens": context.limits.tokens,
            "turns": context.limits.turns,
            "budget_micro_usd": context.limits.budget_micro_usd,
            "attempts": attempts,
            "repeats": context.repeats,
        },
        "site": {
            "base_url": BASE_URL,
            "prompt": context.site.prompt,
            "instrument_md_sha256": context.site.instrument_sha256,
            "index_sha256": context.site.index_sha256,
        },
        "rubric": str(context.rubric["version"]),
        "repos": list(repos),
        "totals": {
            "attempts": len(all_attempts),
            "tokens": _usage_sum([a["tokens"] for a in all_attempts]),
            "cost_micro_usd": sum(a["cost_micro_usd"] for a in all_attempts),
            "wall_seconds": sum(a["wall_seconds"] for a in all_attempts),
            "outcomes": {k: sum(a["outcome"] == k for a in all_attempts) for k in OUTCOMES},
        },
    }
    validate(doc)
    return doc


def evaluate(
    repos: Sequence[EvalRepo],
    *,
    agent: agents.Agent,
    out: Path,
    attempts: int = guards.ATTEMPTS,
    limits: agents.Limits | None = None,
    upstream: str = UPSTREAM,
    results: Path = REPO_ROOT / "results",
    repeats: int = phase_b.DEFAULT_REPEATS,
    docker: Docker,
    harness: run_evidence.Harness,
    key_file: Path | None,
    log: Callable[[str], None] = print,
) -> Doc:
    """Run the eval over ``repos`` and write ``out/summary.json``. Returns the summary."""
    out.mkdir(parents=True, exist_ok=True)
    created_at = utc_now()
    run_id = str(uuid.uuid4())
    site = prepare_site(out, results)
    log(f"site built; prompt: {site.prompt}")
    context = Context(
        out=out.resolve(),
        site=site,
        agent=agent,
        limits=limits or agents.Limits(),
        upstream=upstream,
        docker=docker,
        key_file=key_file,
        rubric=load_rubric("1"),
        results=results,
        harness=harness,
        mock_image=ensure_mock_image(docker),
        collector_image=ensure_collector_image(docker),
        repeats=repeats,
        log=log,
    )
    for runtime in sorted({r.runtime for r in repos}):
        log(f"agent image for {runtime}")
        context.agent_images[runtime] = ensure_agent_image(runtime, agent, docker)
    docs = [evaluate_repo(context, repo, attempts) for repo in repos]
    doc = summary(context, docs, attempts, run_id, created_at)
    (out / "summary.json").write_bytes(canonical_json(doc))
    return doc


def publish(summary_doc: Doc, directory: Path) -> Path:
    """Copy a summary to ``evals/results/`` under a name that says which agent, model and run."""
    agent = summary_doc["agent"]
    date, run_id = summary_doc["created_at"][:10], summary_doc["run_id"][:8]
    name = f"{date}-{agent['name']}-{agent['model']}-{run_id}.json"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    target.write_bytes(canonical_json(summary_doc))
    return target


def check_runner(docker: Docker) -> None:
    """Fail early when docker is missing."""
    try:
        _ok(docker, ["docker", "version", "--format={{.Server.Version}}"])
    except (RunnerError, DockerTimeout) as error:
        raise EvalError(f"docker is not available: {error}") from error
