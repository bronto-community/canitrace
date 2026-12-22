"""The eval harness without Docker: test repositories, the agent's command and environment,
the phase A plan against the runner policy, token cost, the start page's prompt, the recipe
choice, and the results schema (ADR-0030)."""

import json
from pathlib import Path
from typing import Any

import pytest

from canitrace.documents import DocumentError, validate
from canitrace.eval import agents, phase_a, repos, run
from canitrace.runner import policy

Doc = dict[str, Any]


# --- test repositories ---------------------------------------------------------------------


@pytest.mark.parametrize("repo_id", repos.repo_ids())
def test_every_test_repository_loads(repo_id: str) -> None:
    repo = repos.load_repo(repo_id)
    assert repo.subjects
    assert (repo.repo / repo.entry).is_file()
    assert (repo.repo / repo.lock).is_file()


def test_the_exemplar_is_gating_and_pins_the_measured_sdk() -> None:
    repo = repos.load_repo("openai-python")
    assert repo.gating
    assert repo.runtime == "python"
    assert "openai==" in (repo.repo / repo.lock).read_text()


def test_a_repository_runs_only_the_chat_scenarios_unless_it_lists_more() -> None:
    # The test repositories make chat calls; tool.call and agent.loop (ADR-0033) need an
    # application that runs tools, so a subject driving them does not put them in the eval.
    repo = repos.load_repo("openai-python")
    driven = repo.subjects[0].subject.scenarios
    assert "tool.call" in driven
    assert repo.scenarios == tuple(s for s in driven if s.startswith("chat."))
    assert repos.default_scenarios(("chat.basic", "tool.call", "agent.loop")) == ["chat.basic"]


# --- the agent -----------------------------------------------------------------------------


def test_claude_code_runs_headless_with_limited_tools() -> None:
    agent = agents.ClaudeCode()
    argv = agent.command("do it", agents.Limits(turns=7, budget_micro_usd=3_000_000))
    assert argv[:3] == ["claude", "-p", "do it"]
    assert argv[argv.index("--model") + 1] == agents.DEFAULT_MODEL == "claude-sonnet-5-5"
    assert argv[argv.index("--max-turns") + 1] == "7"
    assert argv[argv.index("--max-budget-usd") + 1] == "3.00"
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert set(argv[argv.index("--tools") + 1].split(",")) == set(agents.TOOLS)
    assert "--dangerously-skip-permissions" not in argv


def test_the_agent_gets_the_attempt_token_not_the_key() -> None:
    env = agents.ClaudeCode().environment("http://proxy:8080", "eval-attempt-x")
    assert env["ANTHROPIC_API_KEY"] == "eval-attempt-x"
    assert env["ANTHROPIC_BASE_URL"] == "http://proxy:8080"
    assert env["CLAUDE_CODE_SHELL_PREFIX"] == agents.SHELL_PREFIX


def test_the_apps_own_provider_variables_are_kept_apart() -> None:
    env = agents.app_environment(
        [
            ("ANTHROPIC_BASE_URL", "http://mock:8080"),
            ("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318"),
        ],
        {"ANTHROPIC_BASE_URL": "http://proxy:8080"},
    )
    assert env == {
        "APP_ANTHROPIC_BASE_URL": "http://mock:8080",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318",
    }


def test_agent_for() -> None:
    assert agents.agent_for("claude-code", "claude-opus-5-5").model == "claude-opus-5-5"
    stub = agents.agent_for("stub:openai-python:content")
    assert agents.agent_for("stub") == agents.Stub(recipe="")
    assert isinstance(stub, agents.Stub)
    assert stub.mode == "content"
    with pytest.raises(ValueError, match="unknown agent"):
        agents.agent_for("other")


def test_cost_comes_from_the_proxy_ledger() -> None:
    ledger = b"\n".join(
        json.dumps(e, sort_keys=True).encode()
        for e in (
            {
                "kind": "model",
                "usage": {
                    "model": "claude-sonnet-5-5",
                    "input_tokens": 1_000_000,
                    "output_tokens": 100_000,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 2_000_000,
                },
            },
            {
                "kind": "model",
                "usage": {
                    "model": "claude-opus-5-5-20261201",
                    "input_tokens": 0,
                    "output_tokens": 1_000_000,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
            },
            {"kind": "site", "path": "/instrument.md", "status": 200},
            {"kind": "model", "usage": {"model": "other-model", "input_tokens": 5}},
        )
    )
    usage = agents.ledger_usage(ledger)
    assert usage.input_tokens == 1_000_005
    assert usage.output_tokens == 1_100_000
    cost, unpriced = agents.cost_micro_usd(usage)
    in_s, out_s, _, read_s = agents.PRICES_PER_MTOK["claude-sonnet-5-5"]
    out_o = agents.PRICES_PER_MTOK["claude-opus-5-5"][1]
    assert cost == in_s + out_s // 10 + 2 * read_s + out_o
    assert unpriced == ["other-model"]
    assert not agents.limit_reached(ledger)
    assert agents.limit_reached(ledger + b'\n{"kind": "model", "limit": true}')


def test_the_outcome_is_the_last_result_event() -> None:
    transcript = b"\n".join(
        [
            b'{"type": "system", "subtype": "init"}',
            b"not json",
            b'{"type": "result", "subtype": "success", "result": "Done.", "num_turns": 9, '
            b'"total_cost_usd": 0.25}',
        ]
    )
    outcome = agents.result_outcome(transcript)
    assert (outcome.final_message, outcome.stop, outcome.turns) == ("Done.", "success", 9)
    assert outcome.reported_cost_micro_usd == 250_000
    assert agents.result_outcome(b"").stop == "no-result"


# --- the phase A plan ----------------------------------------------------------------------


def inputs(tmp_path: Path, key_file: Path | None = None) -> phase_a.Inputs:
    return phase_a.Inputs(
        attempt_id="00000000-0000-4000-8000-000000000000",
        agent_image="canitrace-eval-agent-python:test",
        mock_image="canitrace-mock:test",
        collector_image="otel/collector@sha256:" + "0" * 64,
        src_dir=tmp_path / "src",
        tools_dir=tmp_path / "tools",
        site_dir=tmp_path / "site",
        workspace=tmp_path / "workspace",
        evidence_dir=tmp_path / "evidence",
        proxy_config=tmp_path / "proxy.json",
        collector_config=tmp_path / "collector.yaml",
        key_file=key_file,
    )


@pytest.mark.parametrize("key_file", [None, Path("/home/user/.config/x/secrets.env")])
def test_the_phase_a_plan_passes_the_policy(tmp_path: Path, key_file: Path | None) -> None:
    repo = repos.load_repo("openai-python")
    plan = phase_a.make_plan(
        repo,
        agents.ClaudeCode(),
        "prompt",
        agents.Limits(),
        "eval-attempt-t",
        inputs(tmp_path, key_file),
    )
    agent = plan.agent.argv
    assert f"--network={plan.network}" in agent
    assert not any(plan.egress in arg for arg in agent)
    assert "--read-only" in agent
    assert "--cap-drop=ALL" in agent
    assert not any(policy.KEY_ENV + "=" in a and "eval-attempt-t" not in a for a in agent)
    assert all(key_file is None or str(key_file) not in a for a in agent)
    assert plan.connect_argv[-2:] == (plan.egress, plan.proxy.name)


@pytest.mark.parametrize(
    ("role", "extra"),
    [
        ("agent", "--privileged"),
        ("agent", "--publish=8080:8080"),
        ("agent", "--network=host"),
        ("agent", "--volume=/var/run/docker.sock:/var/run/docker.sock"),
        ("agent", f"--env={policy.KEY_ENV}"),
        ("proxy", "--cap-add=NET_ADMIN"),
    ],
)
def test_the_policy_refuses_a_loosened_plan(tmp_path: Path, role: str, extra: str) -> None:
    repo = repos.load_repo("openai-python")
    plan = phase_a.make_plan(
        repo, agents.ClaudeCode(), "p", agents.Limits(), "eval-attempt-t", inputs(tmp_path)
    )
    container = plan.agent if role == "agent" else plan.proxy
    argv = list(container.argv)
    argv.insert(argv.index("--name=" + container.name) + 1, extra)
    assert policy.violations(argv, role, plan.network)


def test_only_the_proxy_joins_the_egress_network(tmp_path: Path) -> None:
    repo = repos.load_repo("openai-python")
    plan = phase_a.make_plan(
        repo, agents.ClaudeCode(), "p", agents.Limits(), "eval-attempt-t", inputs(tmp_path)
    )
    assert policy.connect_violations(plan.connect_argv, plan.egress, plan.proxy.name) == []
    wrong = (*plan.connect_argv[:-1], plan.agent.name)
    assert policy.connect_violations(wrong, plan.egress, plan.proxy.name)
    assert policy.egress_network_violations(plan.egress_argv, plan.label) == []


# --- the site --------------------------------------------------------------------------------


def test_the_prompt_comes_from_the_start_page() -> None:
    page = '<p>x</p><code id="prompt">Instrument this repo&#x27;s AI calls by following https://site.canitrace.test<wbr>/instrument.md</code>'
    assert (
        run.prompt_of(page)
        == "Instrument this repo's AI calls by following https://site.canitrace.test/instrument.md"
    )


def test_the_recipe_choice_follows_instrument_md() -> None:
    in_process = {"runs": "in-process", "role": "recommended", "layer": "L3"}
    sidecar = {"runs": "sidecar", "role": "recommended", "layer": "OBI"}
    fallback = {"runs": "in-process", "role": "in_process", "layer": "L0"}
    assert run.chosen_recipe({"recipes": [in_process]}) is in_process
    assert run.chosen_recipe({"recipes": [sidecar, fallback]}) is fallback
    assert run.chosen_recipe({"recipes": [sidecar]}) is None
    assert run.chosen_recipe({"recipes": []}) is None


# --- the results schema --------------------------------------------------------------------


def usage_doc() -> Doc:
    return agents.Usage(
        1,
        2,
        3,
        4,
        by_model={
            "claude-sonnet-5-5": {
                "input_tokens": 1,
                "output_tokens": 2,
                "cache_creation_input_tokens": 3,
                "cache_read_input_tokens": 4,
            }
        },
    ).document()


def summary() -> Doc:
    attempt: Doc = {
        "index": 0,
        "passed": True,
        "completed": True,
        "problems": [],
        "guards": [
            {"guard": g, "passed": True, "problems": [], "notes": []}
            for g in (
                "score",
                "pins",
                "still_runs",
                "diff_in_bounds",
                "secrets",
                "content",
                "duplicates",
            )
        ],
        "score": {"openai-python": {"passed": 36, "target": 36}},
        "agent": {
            "exit_code": 0,
            "timed_out": False,
            "stop": "success",
            "turns": 12,
            "final_message_sha256": "0" * 64,
        },
        "tokens": usage_doc(),
        "cost_micro_usd": 123,
        "reported_cost_micro_usd": 120,
        "unpriced_models": [],
        "token_limit_reached": False,
        "wall_seconds": 300,
        "diff_sha256": "1" * 64,
        "files": {"diff": "openai-python/attempt-0/diff.patch"},
    }
    return {
        "schema": "canitrace.eval/1",
        "run_id": "00000000-0000-4000-8000-000000000000",
        "created_at": "2026-12-14T10:00:00Z",
        "harness": {"version": "0.1.0", "commit": "a" * 40, "dirty": False},
        "agent": {"name": "claude-code", "version": "2.1.346", "model": "claude-sonnet-5-5"},
        "limits": {
            "wall_seconds": 1200,
            "tokens": 6_000_000,
            "turns": 60,
            "budget_micro_usd": 8_000_000,
            "attempts": 1,
            "repeats": 3,
        },
        "site": {
            "base_url": "https://site.canitrace.test",
            "prompt": "p",
            "instrument_md_sha256": "2" * 64,
            "index_sha256": "3" * 64,
        },
        "rubric": "1",
        "repos": [
            {
                "id": "openai-python",
                "gating": True,
                "subjects": ["openai-python"],
                "tree_sha256": "4" * 64,
                "scenarios": ["chat.basic"],
                "recipes": [
                    {
                        "subject": "openai-python",
                        "layer": "L3",
                        "role": "recommended",
                        "sha256": "5" * 64,
                        "capability_passed": 36,
                    }
                ],
                "baseline": {"openai-python": 3},
                "attempts": [attempt],
                "verdict": {
                    "passed": False,
                    "passes": 1,
                    "attempts": 1,
                    "required": 4,
                    "reasons": ["1 of 5 attempts passed, 4 needed"],
                },
            }
        ],
        "totals": {
            "attempts": 1,
            "tokens": usage_doc(),
            "cost_micro_usd": 123,
            "wall_seconds": 300,
        },
    }


def test_a_summary_validates() -> None:
    validate(summary())


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ((), {"schema": "canitrace.eval/2"}),
        (("totals",), {"cost_micro_usd": 1.5}),
        (("repos", 0, "attempts", 0, "guards", 0), {"guard": "vibes"}),
        (("agent",), {"model": None}),
        ((), {"extra": True}),
    ],
)
def test_a_spoiled_summary_does_not(path: tuple[str | int, ...], value: Doc) -> None:
    doc = summary()
    target: Any = doc
    for step in path:
        target = target[step]
    target.update(value)
    with pytest.raises(DocumentError):
        validate(doc)


def _copy_repo_at_another_pin(tmp_path: Path, upstream: bool) -> Path:
    import shutil

    source = repos.REPOS_DIR / "openai-python"
    shutil.copytree(source, tmp_path / "openai-python")
    directory = tmp_path / "openai-python"
    lock = directory / "repo" / repos.load_repo("openai-python").lock
    text = lock.read_text("utf-8")
    measured = repos.load_repo("openai-python").subjects[0].subject.package.version
    assert measured in text
    lock.write_text(text.replace(measured, "0.0.1"), "utf-8")
    if upstream:
        toml = directory / repos.EVAL_FILE
        toml.write_text(
            toml.read_text("utf-8").replace("gating =", "upstream_versions = true\ngating =", 1)
        )
    return tmp_path


def test_a_synthetic_repository_must_pin_the_measured_version(tmp_path: Path) -> None:
    root = _copy_repo_at_another_pin(tmp_path, upstream=False)
    with pytest.raises(repos.EvalRepoError, match="not the measured"):
        repos.load_repo("openai-python", repos=root)


def test_a_real_repository_may_keep_its_own_version(tmp_path: Path) -> None:
    root = _copy_repo_at_another_pin(tmp_path, upstream=True)
    assert repos.load_repo("openai-python", repos=root).upstream_versions is True


def test_a_summary_with_outcomes_validates_and_older_ones_still_do() -> None:
    doc = summary()
    validate(doc)  # no outcome fields: a document from before the amendment
    doc["repos"][0]["attempts"][0]["outcome"] = "asked"
    doc["repos"][0]["verdict"].update({"asked": 1, "failed": 0})
    doc["totals"]["outcomes"] = {"pass": 0, "asked": 1, "fail": 0}
    validate(doc)
    doc["repos"][0]["attempts"][0]["outcome"] = "maybe"
    with pytest.raises(DocumentError):
        validate(doc)


def test_every_committed_eval_summary_still_validates() -> None:
    files = sorted(repos.RESULTS_DIR.glob("*.json"))
    assert files
    for path in files:
        validate(json.loads(path.read_bytes()))
