"""Run the eval of the coding-agent prompt (ADR-0030).

    python -m canitrace.eval list
    python -m canitrace.eval check [REPO ...]
    python -m canitrace.eval run --repo openai-python [--repo ...] [--attempts 5] \\
        [--agent claude-code] [--model claude-sonnet-5-5] [--out eval-runs/NAME] [--publish]

``check`` loads every test repository and its eval.toml, without Docker. ``run`` builds the site
and the images, measures each repository unchanged, then runs the attempts: the agent in phase A
behind the egress proxy, the measurement in phase B, the guards. It writes summary.json into the
output directory and, with ``--publish``, a copy under evals/results/. Every attempt calls the
model and costs money: run one repository and one attempt first.

The agent key is read only by the proxy and the key scan, from ANTHROPIC_API_KEY or the key file
of tools/secrets_file.py; on Linux, where a container cannot read another user's 0600 file, pass
it in the environment. Exits 0 when every gating repository passed, 1 when one did not, 2 when
the eval could not run, 130 when interrupted.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from canitrace.catalogue import CatalogueError
from canitrace.documents import DocumentError
from canitrace.eval import agents, guards
from canitrace.eval.repos import RESULTS_DIR, EvalRepoError, load_repo, repo_ids
from canitrace.eval.run import EvalError, check_runner, evaluate, key_source, publish
from canitrace.runner.dockercli import RunnerError, subprocess_docker
from canitrace.runner.execute import harness_info, signals_interrupt
from canitrace.runner.plan import PlanError
from canitrace.scoring import ScoringError
from canitrace.site import SiteError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.eval",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list the test repositories")
    check = commands.add_parser("check", help="load test repositories without Docker")
    check.add_argument("repos", nargs="*")
    run = commands.add_parser("run", help="run the eval")
    add = run.add_argument
    add("--repo", action="append", required=True, help="a test repository id; repeatable, or 'all'")
    add("--attempts", type=int, default=guards.ATTEMPTS)
    add("--agent", default="claude-code", help="claude-code, or stub[:SUBJECT[:MODE]] for tests")
    add("--model", default=agents.DEFAULT_MODEL, help=f"one of {', '.join(agents.MODELS)}")
    add("--repeats", type=int, default=3, help="phase B runs per scenario")
    add("--wall-seconds", type=int, default=agents.Limits.wall_seconds)
    add("--token-limit", type=int, default=agents.Limits.tokens)
    add("--max-turns", type=int, default=agents.Limits.turns)
    add("--budget-usd", type=int, default=agents.Limits.budget_micro_usd // 1_000_000)
    add("--upstream", default="https://api.anthropic.com", help="the model provider's base URL")
    add("--out", type=Path, default=Path("eval-runs"))
    add("--publish", action="store_true", help="also write the summary to evals/results/")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "list":
        print("\n".join(repo_ids()))
        return 0
    if args.command == "check":
        problems = 0
        for repo_id in args.repos or repo_ids():
            try:
                repo = load_repo(repo_id)
                print(f"{repo_id}: ok ({', '.join(s.id for s in repo.subjects)})")
            except EvalRepoError as error:
                problems += 1
                print(f"{repo_id}: {error}", file=sys.stderr)
        return 1 if problems else 0
    with signals_interrupt():
        return _run(args)


def _run(args: argparse.Namespace) -> int:
    try:
        ids = repo_ids() if args.repo == ["all"] else list(args.repo)
        repos = [load_repo(i) for i in ids]
        agent = agents.agent_for(args.agent, args.model)
        limits = agents.Limits(
            wall_seconds=args.wall_seconds,
            tokens=args.token_limit,
            turns=args.max_turns,
            budget_micro_usd=args.budget_usd * 1_000_000,
        )
        check_runner(subprocess_docker)
        summary = evaluate(
            repos,
            agent=agent,
            out=args.out,
            attempts=args.attempts,
            limits=limits,
            upstream=args.upstream,
            repeats=args.repeats,
            docker=subprocess_docker,
            harness=harness_info(),
            key_file=key_source(),
            log=lambda line: print(f"canitrace eval: {line}", file=sys.stderr),
        )
    except (
        CatalogueError,
        DocumentError,
        EvalError,
        EvalRepoError,
        PlanError,
        RunnerError,
        ScoringError,
        SiteError,
        ValueError,
        OSError,
    ) as error:
        print(f"canitrace eval: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("canitrace eval: interrupted; containers removed", file=sys.stderr)
        return 130
    if args.publish:
        print(
            f"canitrace eval: summary published at {publish(summary, RESULTS_DIR)}", file=sys.stderr
        )
    report = {
        r["id"]: {
            "passed": r["verdict"]["passed"],
            "passes": f"{r['verdict']['passes']}/{r['verdict']['attempts']}",
            "asked": r["verdict"].get("asked", 0),
            "failed": r["verdict"].get("failed", 0),
            "reasons": r["verdict"]["reasons"],
        }
        for r in summary["repos"]
    }
    print(json.dumps({"repos": report, "totals": summary["totals"]}, indent=2, sort_keys=True))
    return 0 if all(r["verdict"]["passed"] for r in summary["repos"] if r["gating"]) else 1


if __name__ == "__main__":
    sys.exit(main())
