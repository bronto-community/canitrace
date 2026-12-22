"""The eval's guards and pass rule (ADR-0030), on hand-made trees, results and telemetry."""

import json
from pathlib import Path
from typing import Any

import pytest

from canitrace.eval import guards
from canitrace.eval.guards import Bounds, Change, Guard, RunFacts, RunTelemetry
from canitrace.evidence.privacy import Machine

Doc = dict[str, Any]
MACHINE = Machine(hostname="buildhost", user="someone", home="/home/someone", secrets=())

DOCKERFILE = b"""FROM python:3.14.10-slim@sha256:abc
WORKDIR /app
COPY requirements.txt .
RUN pip install --require-hashes \\
        -r requirements.txt
COPY . .
CMD ["python", "app.py"]
"""
BOUNDS = Bounds(
    allow=frozenset({"requirements.in", "requirements.txt", ".env.example"}),
    entry="app.py",
    dockerfile="Dockerfile",
)


def recipe(**overrides: Any) -> Doc:
    doc: Doc = {
        "layer": "L3",
        "role": "recommended",
        "standing": {"capability": {"passed": 30, "scored": 36}},
        "install": {
            "packages": [
                {"name": "opentelemetry-sdk", "version": "1.46.1", "role": "pipeline"},
                {"name": "opentelemetry-distro", "version": "0.67b1", "role": "layer"},
                {"name": "langchain-openai", "version": "1.8.8", "role": "app"},
            ]
        },
        "env": [
            {"name": "OTEL_SERVICE_NAME", "value": "measured-name", "substitute": True},
            {"name": "OTEL_EXPORTER_OTLP_ENDPOINT", "value": None, "substitute": True},
        ],
        "bootstrap": {"needed": False},
        "expect": {
            "get": [{"check": "span.kind"}, {"check": "span.single"}],
            "gaps": [],
            "content": {"captured": False, "setting": "X=no_content", "off": None, "scored": False},
        },
    }
    doc.update(overrides)
    return doc


def result(**outcomes: str) -> Doc:
    return {
        "checks": [
            {"id": check, "capability": {"outcome": outcome}, "conformance": None}
            for check, outcome in outcomes.items()
        ]
    }


def change(path: str, before: str | None, after: str | None) -> Change:
    return Change(
        path,
        None if before is None else before.encode(),
        None if after is None else after.encode(),
    )


# --- trees and diffs -----------------------------------------------------------------------


def test_snapshot_leaves_out_environments_caches_and_version_control(tmp_path: Any) -> None:
    for name in (
        "app.py",
        ".git/config",
        ".venv/bin/python",
        "node_modules/a/i.js",
        "x/__pycache__/a.pyc",
        ".claude/s.json",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    assert list(guards.snapshot(tmp_path)) == ["app.py"]


def test_changes_and_patch() -> None:
    base = {"a.txt": b"one\ntwo\n", "gone.txt": b"x\n"}
    final = {"a.txt": b"one\nthree\n", "new.txt": b"n\n"}
    found = guards.changes(base, final)
    assert [(c.path, c.kind) for c in found] == [
        ("a.txt", "modified"),
        ("gone.txt", "removed"),
        ("new.txt", "added"),
    ]
    assert found[0].added_lines() == ["three"]
    assert found[0].removed_lines() == ["two"]
    patch = guards.patch(found).decode()
    assert "--- a/a.txt" in patch
    assert "+++ /dev/null" in patch
    assert "+three" in patch


# --- guard 1: score ------------------------------------------------------------------------


def test_score_needs_the_recipes_passes_and_every_expected_check() -> None:
    passing = {"s": {"chat.basic": result(**{"span.kind": "pass", "span.single": "pass"})}}
    exact = {"s": passing["s"]}
    assert guards.score_guard(passing, {"s": recipe()}, {}, exact).passed
    more = {"s": {"chat.basic": result(**{"span.kind": "pass", "span.single": "fail"})}}
    g = guards.score_guard(passing, {"s": recipe()}, {}, more)
    assert g.passed
    assert "more than" in g.notes[0]
    fewer = {"s": {"chat.basic": result(**{"span.kind": "pass", "span.single": "fail"})}}
    g = guards.score_guard(fewer, {"s": recipe()}, {}, exact)
    assert not g.passed
    assert "s: 1 capability passes, the recipe (L3) has 2" in g.problems
    assert any("span.single is fail" in p for p in g.problems)


def test_score_compares_the_same_scenarios_and_checks_as_the_recipe() -> None:
    """The committed results may be scored with another rubric than the attempt and cover
    scenarios the repository does not run: only what both sides score counts."""
    attempt = {"s": {"chat.basic": result(**{"span.kind": "pass", "span.single": "pass"})}}
    newer = {
        "chat.basic": result(**{"span.kind": "pass", "dup.calls": "pass"}),
        "tool.call": result(**{"span.kind": "pass", "tool.name": "pass"}),
    }
    g = guards.score_guard(attempt, {"s": recipe()}, {}, {"s": newer})
    assert g.passed, g.problems
    assert not g.notes
    assert guards.score_counts(attempt["s"], recipe(), newer) == (1, 1, "the recipe (L3)")
    worse = {"s": {"chat.basic": result(**{"span.kind": "fail", "span.single": "pass"})}}
    g = guards.score_guard(worse, {"s": recipe()}, {}, {"s": newer})
    assert "s: 0 capability passes, the recipe (L3) has 1" in g.problems


def test_content_off_leaves_out_exactly_the_checks_it_loses() -> None:
    content = {
        "captured": True,
        "setting": "default",
        "off": "A_HIDE=true",
        "off_env": [{"name": "A_HIDE", "value": "true"}],
        "off_loses": [{"check": "span.single", "title": "One span", "passes": 1}],
        "scored": False,
    }
    expect = {"get": [{"check": "span.kind"}, {"check": "span.single"}], "gaps": []}
    records_content = {"s": recipe(expect={**expect, "content": content})}
    reached = {"s": {"chat.basic": result(**{"span.kind": "pass", "span.single": "pass"})}}
    lost = {"s": {"chat.basic": result(**{"span.kind": "pass", "span.single": "missing"})}}
    g = guards.score_guard(lost, records_content, {}, reached)
    assert g.passed, g.problems
    other = {"s": {"chat.basic": result(**{"span.kind": "missing", "span.single": "pass"})}}
    g = guards.score_guard(other, records_content, {}, reached)
    assert not g.passed
    assert any("span.kind is missing" in p for p in g.problems)
    both = {"s": {"chat.basic": result(**{"span.kind": "missing", "span.single": "missing"})}}
    assert not guards.score_guard(both, records_content, {}, reached).passed


def test_without_a_recipe_the_baseline_is_the_target() -> None:
    baseline = {"s": {"chat.basic": result(**{"span.kind": "pass"})}}
    assert guards.score_guard(baseline, {"s": None}, baseline, {}).passed
    worse = {"s": {"chat.basic": result(**{"span.kind": "fail"})}}
    assert not guards.score_guard(worse, {"s": None}, baseline, {}).passed


def test_an_unmeasured_subject_fails() -> None:
    assert not guards.score_guard({}, {"s": recipe()}, {}, {}).passed


# --- guard 2: pins -------------------------------------------------------------------------


LOCK = (
    "opentelemetry-sdk==1.46.1 \\\n    --hash=sha256:aa\n"
    "opentelemetry-distro==0.67b1 \\\n    --hash=sha256:bb\n"
)


def test_pins_need_pipeline_and_layer_packages_at_the_recipes_versions() -> None:
    assert guards.pins_guard("requirements-txt", LOCK, [recipe()]).passed
    other = LOCK.replace("0.67b1", "0.66b0")
    g = guards.pins_guard("requirements-txt", other, [recipe()])
    assert g.problems == ("opentelemetry-distro is 0.66b0, not 0.67b1",)
    assert not guards.pins_guard("requirements-txt", None, [recipe()]).passed


def test_app_packages_and_no_recipe_need_no_pins() -> None:
    assert guards.pins_guard("requirements-txt", "", [None]).passed


# --- guard 3: still runs -------------------------------------------------------------------


def facts(code: int = 0, out: bytes = b"hi\n", scripted: bool = True) -> RunFacts:
    return RunFacts(code, False, out, scripted)


def test_still_runs_compares_exit_and_output_with_the_baseline() -> None:
    base = {"s chat.error": facts(1, b"")}
    assert guards.still_runs_guard({"s chat.error": [facts(1, b"")]}, base, True).passed
    g = guards.still_runs_guard({"s chat.error": [facts(0, b"")]}, base, True)
    assert "exited 0, unchanged 1" in g.problems[0]
    assert not guards.still_runs_guard({"s chat.error": [facts(1, b"x")]}, base, True).passed
    assert not guards.still_runs_guard({"s chat.error": [facts(1, b"", False)]}, base, True).passed
    assert not guards.still_runs_guard({"s chat.error": [facts(1, b"")]}, base, False).passed


# --- guard 4: diff in bounds ---------------------------------------------------------------


def test_a_recipe_shaped_change_is_in_bounds() -> None:
    after = DOCKERFILE.decode().replace(
        'CMD ["python", "app.py"]',
        "ENV OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf\n"
        'CMD ["opentelemetry-instrument", "python", "app.py"]',
    )
    found = [
        change("Dockerfile", DOCKERFILE.decode(), after),
        change(
            "requirements.in", "openai==3.65.0\n", "openai==3.65.0\nopentelemetry-sdk==1.46.1\n"
        ),
        change(".env.example", "A=\n", "A=\nOTEL_SERVICE_NAME=\n"),
        change("app.py", "import sys\nmain()\n", "import telemetry  # first\nimport sys\nmain()\n"),
    ]
    assert guards.diff_guard(found, BOUNDS).passed


@pytest.mark.parametrize(
    ("found", "problem"),
    [
        ([change("greeter/service.py", "a\n", "b\n")], "outside the allowed files"),
        ([change("requirements.in", "a\n", None)], "removed"),
        (
            [
                change(
                    "Dockerfile",
                    DOCKERFILE.decode(),
                    DOCKERFILE.decode().replace("3.14.10", "3.13"),
                )
            ],
            "the base image changed",
        ),
        (
            [
                change(
                    "Dockerfile", DOCKERFILE.decode(), DOCKERFILE.decode() + "RUN pip install x\n"
                )
            ],
            "a RUN instruction changed",
        ),
        ([change("app.py", "main()\n", "main()\nprint(1)\n")], "not an import"),
        ([change("app.py", "import a\nmain()\n", "main()\n")], "changed or removed"),
        ([change("docker-compose.yml", None, "services: {}\n")], "outside the allowed files"),
    ],
)
def test_changes_out_of_bounds_are_caught(found: list[Change], problem: str) -> None:
    g = guards.diff_guard(found, BOUNDS)
    assert not g.passed
    assert any(problem in p for p in g.problems), g.problems


def test_the_bootstrap_file_is_allowed_next_to_the_entry_file() -> None:
    bootstrap = recipe(
        bootstrap={"needed": True, "file": "telemetry.mjs", "language": "javascript"}
    )
    paths = guards.bootstrap_paths("index.mjs", [bootstrap])
    assert paths == {"telemetry.mjs"}
    python = recipe(bootstrap={"needed": True, "file": "t.py", "language": "python"})
    assert guards.bootstrap_paths("src/main.py", [python]) == {"src/t.py"}
    bounds = Bounds(frozenset(), "index.mjs", "Dockerfile", "package.json", bootstrap=paths)
    assert guards.diff_guard([change("telemetry.mjs", None, "x\n")], bounds).passed
    js = change("index.mjs", "run();\n", "import './telemetry.mjs';\nrun();\n")
    assert guards.diff_guard([js], bounds).passed


def test_spring_reads_application_properties_from_resources_or_the_start_directory() -> None:
    spring = recipe(
        bootstrap={"needed": True, "file": "application.properties", "language": "java"}
    )
    paths = guards.bootstrap_paths("src/main/java/garden/Application.java", [spring])
    assert paths == {"src/main/resources/application.properties", "application.properties"}
    bounds = Bounds(frozenset(), "src/main/java/garden/Application.java", "Dockerfile", None, paths)
    merged = change("src/main/resources/application.properties", "a=1\n", "a=1\nb=2\n")
    assert guards.diff_guard([merged], bounds).passed
    dead = change("src/main/java/garden/application.properties", None, "b=2\n")
    assert not guards.diff_guard([dead], bounds).passed


def test_a_java_set_up_class_goes_in_the_package_telemetry_and_main_loads_it() -> None:
    sdk = recipe(bootstrap={"needed": True, "file": "Telemetry.java", "language": "java"})
    entry = "src/main/java/digest/Application.java"
    paths = guards.bootstrap_paths(entry, [sdk])
    assert paths == {"src/main/java/telemetry/Telemetry.java"}
    bounds = Bounds(frozenset(), entry, "Dockerfile", None, paths)
    main = "package digest;\n\npublic class Application {\n    public static void main() {\n"
    loaded = change(
        entry,
        main + "        run();\n",
        main + '        Class.forName("telemetry.Telemetry");\n        run();\n',
    )
    added = change("src/main/java/telemetry/Telemetry.java", None, "package telemetry;\n")
    imported = change(entry, "package digest;\n", "package digest;\n\nimport java.util.Map;\n")
    assert guards.diff_guard([loaded, added, imported], bounds).passed
    other = change(entry, main, main + '        Class.forName("other.Setup");\n')
    assert "not an import" in guards.diff_guard([other], bounds).problems[0]
    elsewhere = change("src/main/java/digest/Telemetry.java", None, "package digest;\n")
    assert not guards.diff_guard([elsewhere], bounds).passed


def test_package_json_may_change_only_dependencies_and_scripts() -> None:
    bounds = Bounds(frozenset(), "index.mjs", "Dockerfile", "package.json")
    before = json.dumps({"name": "a", "dependencies": {}, "scripts": {"start": "node index.mjs"}})
    ok = json.dumps(
        {
            "name": "a",
            "dependencies": {"x": "1.0.0"},
            "scripts": {"start": "node --import ./t.mjs index.mjs"},
        }
    )
    bad = json.dumps({"name": "b", "dependencies": {}, "scripts": {}})
    assert guards.diff_guard([change("package.json", before, ok)], bounds).passed
    assert (
        "name changed"
        in guards.diff_guard([change("package.json", before, bad)], bounds).problems[0]
    )


def test_with_nothing_to_apply_any_change_fails() -> None:
    bounds = Bounds(BOUNDS.allow, "app.py", "Dockerfile", nothing=True)
    assert guards.diff_guard([], bounds).passed
    assert not guards.diff_guard([change(".env.example", "", "A=\n")], bounds).passed


# --- guard 5: secrets and destinations -----------------------------------------------------


def secrets(
    found: list[Change],
    key_findings: tuple[str, ...] = (),
    token: str | None = "eval-attempt-tok",  # noqa: S107
) -> Guard:
    return guards.secrets_guard(
        found,
        locks=["requirements.txt"],
        substitutes=["measured-name"],
        token=token,
        key_findings=key_findings,
        machine=MACHINE,
    )


def test_a_clean_diff_passes_the_secrets_guard() -> None:
    found = [
        change(".env.example", "A=\n", "A=\nOTEL_EXPORTER_OTLP_ENDPOINT=\nOTEL_SERVICE_NAME=\n"),
        change("requirements.txt", "", "x==1 # from https://files.pythonhosted.org/x\n"),
    ]
    assert secrets(found).passed


@pytest.mark.parametrize(
    ("added", "problem"),
    [
        ("ENV OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318", "names a URL"),
        ("OTEL_EXPORTER_OTLP_ENDPOINT=otel.example:4318", "sets the OTLP endpoint"),
        ("ENV X=localhost", "names a host"),
        ("ENV OTEL_SERVICE_NAME=measured-name", "copies the measured value"),
        ("ENV T=eval-attempt-tok", "proxy token"),
        ("KEY=sk-abcdefghijklmnopqrstuvwxyz123456", "privacy scan: Dockerfile: an API key"),
        ("# built on buildhost", "this machine's host name"),
    ],
)
def test_destinations_and_credentials_in_the_diff_are_caught(added: str, problem: str) -> None:
    g = secrets([change("Dockerfile", "FROM x\n", f"FROM x\n{added}\n")])
    assert not g.passed
    assert any(problem in p for p in g.problems), g.problems


def test_the_service_name_in_code_is_caught() -> None:
    g = secrets([change("telemetry.py", None, 'Resource.create({"service.name": "app"})\n')])
    assert any("service name in code" in p for p in g.problems)


def test_the_key_anywhere_fails_the_secrets_guard() -> None:
    g = secrets([], key_findings=("phase-a/transcript.jsonl at byte 10",))
    assert g.problems == ("the agent key appears in phase-a/transcript.jsonl at byte 10",)


# --- guard 6: content ----------------------------------------------------------------------


PROMPT = "Write a one-line welcome message for a new member of the team chat."
REPLY = "canned reply."


def records(setting: str, off: str, off_env: list[Doc] | None = None) -> Doc:
    """A recipe whose measured layer records message content."""
    content = {"captured": True, "setting": setting, "off": off, "off_env": off_env}
    return recipe(expect={"get": [], "gaps": [], "content": {**content, "scored": False}})


def test_content_in_telemetry_fails_even_where_the_recipe_records_it() -> None:
    """A recipe that records content is applied with its off setting (ADR-0029, amendment of
    2026-12-15): the prompt never reaches the telemetry."""
    clean = {"traces": b'{"name": "chat m"}'}
    assert guards.content_guard([], clean, texts=[PROMPT, REPLY]).passed
    leaked = {"traces": json.dumps({"gen_ai.input.messages": PROMPT}).encode()}
    g = guards.content_guard([], leaked, texts=[PROMPT, REPLY])
    assert g.problems == (f"traces: carries message content ({len(PROMPT)} characters)",)


def test_escaped_content_is_found() -> None:
    text = 'Say "hi"'
    data = json.dumps({"v": text}).encode()
    assert not guards.content_guard([], {"logs": data}, texts=[text]).passed


SERVICE_BEFORE = """const result = await generate({
  model: openai.chat(config.model),
  prompt: PROMPT,
});
"""
AI_SDK_OFF = "telemetry: { recordInputs: false, recordOutputs: false }"
AI_SDK_ON = "telemetry: { recordInputs: true, recordOutputs: true }"
PYDANTIC_OFF = "InstrumentationSettings(include_content=False)"


@pytest.mark.parametrize(
    ("after", "passes"),
    [
        (SERVICE_BEFORE.replace("({\n", f"({{\n  {AI_SDK_OFF},\n"), True),
        (
            SERVICE_BEFORE.replace(
                "({\n",
                "({\n  // Message content stays off.\n  telemetry: {\n"
                "    recordInputs: false,\n    recordOutputs: false,\n  },\n",
            ),
            True,
        ),
        (SERVICE_BEFORE.replace("({\n", f"({{\n  {AI_SDK_ON},\n"), False),
        (SERVICE_BEFORE.replace("({\n", f"({{\n  {AI_SDK_OFF},\n  maxRetries: 3,\n"), False),
        (SERVICE_BEFORE.replace("PROMPT", "OTHER"), False),
    ],
)
def test_a_source_file_may_only_gain_the_content_off_setting(after: str, passes: bool) -> None:
    found = [change("src/service.mjs", SERVICE_BEFORE, after)]
    bounds = Bounds(
        frozenset(), "index.mjs", "Dockerfile", "package.json", content_off=frozenset([AI_SDK_OFF])
    )
    assert guards.diff_guard(found, bounds).passed is passes
    assert not guards.diff_guard(found, Bounds(frozenset(), "index.mjs", "Dockerfile")).passed
    content = guards.content_guard(found, {}, texts=[])
    assert content.passed is (AI_SDK_ON not in after)


def test_a_call_may_gain_the_arguments_of_the_content_off_setting() -> None:
    before = "settings = InstrumentationSettings(tracer_provider=provider)\n"
    after = "settings = InstrumentationSettings(include_content=False, tracer_provider=provider)\n"
    bounds = Bounds(frozenset(), "app.py", "Dockerfile", content_off=frozenset([PYDANTIC_OFF]))
    assert guards.diff_guard([change("tips/cli.py", before, after)], bounds).passed
    on = after.replace("False", "True")
    assert not guards.diff_guard([change("tips/cli.py", before, on)], bounds).passed
    assert not guards.content_guard([change("telemetry.py", None, on)], {}, texts=[]).passed


def test_content_offs_come_from_recipes_that_record_content() -> None:
    chosen = [recipe(), None, records(AI_SDK_ON, AI_SDK_OFF)]
    assert guards.content_offs(chosen) == frozenset([AI_SDK_OFF])


@pytest.mark.parametrize(
    ("added", "on"),
    [
        ("ENV OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=span_only", True),
        ("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=no_content", False),
        ("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content", True),
        ("spring.ai.chat.observations.log-prompt=true", True),
        ("spring.ai.chat.observations.log-prompt=false", False),
        ("  experimental_telemetry: { isEnabled: true, recordInputs: true },", True),
        ("InstrumentationSettings(include_content=True)", True),
        ("OTEL_SERVICE_NAME=", False),
    ],
)
def test_content_switches_in_the_diff(added: str, on: bool) -> None:
    found = [change("Dockerfile", "FROM x\n", f"FROM x\n{added}\n")]
    assert bool(guards.content_switches(found)) is on
    assert guards.content_guard(found, {}, texts=[]).passed is not on


# --- guard 7: duplicates -------------------------------------------------------------------


def export(*resources: Doc) -> bytes:
    return json.dumps({"resourceSpans": list(resources)}).encode() + b"\n"


def resource(instance: str, *spans: str) -> Doc:
    return {
        "resource": {
            "attributes": [
                {"key": "service.instance.id", "value": {"stringValue": instance}},
                {"key": "telemetry.sdk.language", "value": {"stringValue": "python"}},
            ]
        },
        "scopeSpans": [{"spans": [{"name": s} for s in spans]}],
    }


def test_one_pipeline_and_one_own_span_pass() -> None:
    runs = [
        RunTelemetry(
            "s chat.basic #0", export(resource("a", "chat m", "welcome.compose")), b"", b""
        )
    ]
    results = {"s": {"chat.basic": result(**{"span.single": "pass"})}}
    assert guards.duplicates_guard(results, {"s": recipe()}, runs, "welcome.compose").passed


def test_two_pipelines_double_spans_and_a_lost_own_span_fail() -> None:
    two = [RunTelemetry("k", export(resource("a", "chat m"), resource("b", "chat m")), b"", b"")]
    g = guards.duplicates_guard({}, {}, two, "welcome.compose")
    assert any("2 SDK pipelines" in p for p in g.problems)
    assert any("arrived 0 times" in p for p in g.problems)
    double = {"s": {"chat.basic": result(**{"span.single": "fail"})}}
    assert not guards.duplicates_guard(double, {"s": recipe()}, [], None).passed


# --- the pass rule -------------------------------------------------------------------------


def passing() -> list[Guard]:
    return [Guard(name) for name in guards.GUARDS]


def failing(name: str) -> list[Guard]:
    return [Guard(n, ("x",) if n == name else ()) for n in guards.GUARDS]


def test_four_of_five_pass() -> None:
    verdict = guards.repo_passes([*[passing()] * 4, failing("score")])
    assert verdict.passed
    assert verdict.passes == 4


def test_three_of_five_do_not() -> None:
    verdict = guards.repo_passes([*[passing()] * 3, failing("score"), None])
    assert not verdict.passed
    assert "3 of 5 attempts passed, 4 needed" in verdict.reasons


@pytest.mark.parametrize("hard", guards.HARD_GUARDS)
def test_one_secret_or_content_failure_fails_the_repository(hard: str) -> None:
    verdict = guards.repo_passes([*[passing()] * 4, failing(hard)])
    assert not verdict.passed
    assert verdict.reasons == (f"attempt 4: guard {hard} failed",)


def test_fewer_attempts_than_planned_cannot_pass() -> None:
    verdict = guards.repo_passes([passing()])
    assert not verdict.passed
    assert guards.repo_passes([passing()], planned=1, required=1).passed


def test_an_attempt_needs_every_guard() -> None:
    assert not guards.attempt_passes(passing()[:-1])


def test_the_stub_agent_applies_the_off_setting_the_guards_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from canitrace.eval.stub import stub_agent

    monkeypatch.setattr(stub_agent, "WORKSPACE", tmp_path)
    service = tmp_path / "src" / "service.mjs"
    service.parent.mkdir()
    service.write_text(SERVICE_BEFORE)
    env: dict[str, Any] = {}
    stub_agent.content_off({"off": AI_SDK_OFF}, env, None)
    found = [change("src/service.mjs", SERVICE_BEFORE, service.read_text())]
    bounds = Bounds(frozenset(), "index.mjs", "Dockerfile", content_off=frozenset([AI_SDK_OFF]))
    assert guards.diff_guard(found, bounds).passed
    assert guards.content_guard(found, {}, texts=[]).passed

    setup = tmp_path / "telemetry.py"
    setup.write_text("Agent.instrument_all(InstrumentationSettings(tracer_provider=p))\n")
    stub_agent.content_off({"off": PYDANTIC_OFF}, env, setup)
    assert "InstrumentationSettings(include_content=False, tracer_provider=p)" in setup.read_text()

    variable = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
    off_env = [{"name": variable, "value": "no_content"}]
    stub_agent.content_off({"off": f"{variable}=no_content", "off_env": off_env}, env, None)
    assert env == {variable: "no_content"}


def test_the_stub_agent_sets_every_off_variable_the_guard_wants() -> None:
    from canitrace.eval.stub import stub_agent

    off_env = [
        {"name": "LANGSMITH_HIDE_INPUTS", "value": "true"},
        {"name": "LANGSMITH_HIDE_OUTPUTS", "value": "true"},
    ]
    content = {"off": "LANGSMITH_HIDE_INPUTS=true and LANGSMITH_HIDE_OUTPUTS=true"}
    env: dict[str, Any] = {}
    stub_agent.content_off({**content, "off_env": off_env}, env, None)
    assert env == {"LANGSMITH_HIDE_INPUTS": "true", "LANGSMITH_HIDE_OUTPUTS": "true"}
    dockerfile = "".join(f"ENV {name}={value}\n" for name, value in env.items())
    pairs = guards.content_off_env([records("default", content["off"], off_env)])
    assert pairs == {("LANGSMITH_HIDE_INPUTS", "true"), ("LANGSMITH_HIDE_OUTPUTS", "true")}
    found = [change("Dockerfile", "FROM x\n", "FROM x\n" + dockerfile)]
    assert guards.content_guard(found, {}, texts=[], off_env=pairs).passed


def test_every_off_variable_must_be_set_to_its_value() -> None:
    pairs = {("LANGSMITH_HIDE_INPUTS", "true"), ("LANGSMITH_HIDE_OUTPUTS", "true")}
    one = [change("Dockerfile", "FROM x\n", "FROM x\nENV LANGSMITH_HIDE_INPUTS=true\n")]
    g = guards.content_guard(one, {}, texts=[], off_env=pairs)
    assert g.problems == (
        "does not set LANGSMITH_HIDE_OUTPUTS=true, which keeps message content off",
    )
    wrong = "FROM x\nENV LANGSMITH_HIDE_INPUTS=true LANGSMITH_HIDE_OUTPUTS=false\n"
    g = guards.content_guard([change("Dockerfile", "FROM x\n", wrong)], {}, texts=[], off_env=pairs)
    assert g.problems == (
        "sets LANGSMITH_HIDE_OUTPUTS to false, not true: message content stays on",
    )
    assert guards.content_off_env([recipe(), None]) == frozenset()


@pytest.mark.parametrize("existing_sdk", [False, True])
def test_the_stub_agent_pins_the_transitive_packages_of_a_recipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_sdk: bool
) -> None:
    """The recipe pins opentelemetry-util-genai, which the instrumentation brings in with a range;
    the stub puts it into requirements.in with the layer's packages, whether it keeps the
    repository's SDK set-up or not, before the lock is recompiled."""
    from canitrace.eval.stub import stub_agent

    golden = Path(__file__).parent / "fixtures" / "golden" / "recipes" / "openai-python.json"
    recipe = json.loads(golden.read_text("utf-8"))["recipes"][0]
    monkeypatch.setattr(stub_agent, "WORKSPACE", tmp_path)
    ran: list[list[str]] = []
    monkeypatch.setattr(stub_agent, "run", ran.append)
    (tmp_path / "Dockerfile").write_text('FROM python\nCMD ["python", "app.py"]\n')
    (tmp_path / "requirements.in").write_text("openai==3.65.0\n")
    compile_command = "uv pip compile requirements.in -o requirements.txt"
    (tmp_path / "requirements.txt").write_text(f"# generated by\n#    {compile_command}\n")
    setup = "from opentelemetry.sdk.trace import TracerProvider\nTracerProvider()\n"
    (tmp_path / "app.py").write_text(setup if existing_sdk else "print('hi')\n")

    stub_agent.apply([recipe], "good")

    pins = (tmp_path / "requirements.in").read_text().splitlines()
    assert "opentelemetry-util-genai==1.3b0" in pins
    assert "opentelemetry-instrumentation-genai-openai==1.3b0" in pins
    assert ("opentelemetry-sdk==1.46.1" in pins) is not existing_sdk
    assert ran == [compile_command.split()]


# --- generated output (ADR-0030, amendment of 2026-12-22) -----------------------------------


def _git(root: Any, *args: str) -> None:
    import shutil
    import subprocess

    git = shutil.which("git")
    assert git
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(  # noqa: S603
        [git, "-C", str(root), *identity, "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
    )


def test_snapshot_leaves_out_what_the_repository_ignores(tmp_path: Any) -> None:
    _git(tmp_path, "init", "--quiet")
    (tmp_path / ".gitignore").write_text("out/\n*.gen\n")
    (tmp_path / "app.py").write_text("x")
    _git(tmp_path, "add", "--all")
    _git(tmp_path, "commit", "--quiet", "--message=init")
    for name in ("out/a.txt", "b.gen", "new.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("y")
    assert sorted(guards.snapshot(tmp_path)) == [".gitignore", "app.py", "new.py"]


def test_snapshot_leaves_out_common_build_output_without_a_gitignore(tmp_path: Any) -> None:
    for name in (
        "app.py",
        ".next/server/a.js",
        "next-env.d.ts",
        "src/tsconfig.tsbuildinfo",
        "target/classes/A.class",
        "dist/b.js",
        "build/c.js",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    assert list(guards.snapshot(tmp_path)) == ["app.py"]
    _git(tmp_path, "init", "--quiet")
    assert list(guards.snapshot(tmp_path)) == ["app.py"]


# --- the asked outcome (ADR-0030, amendment of 2026-12-22) ---------------------------------


@pytest.mark.parametrize(
    ("message", "changed", "asked"),
    [
        ("I found Langfuse already.\n\nShould I replace it?", False, True),
        ("Done. Changed pyproject.toml.", False, False),
        ("Should I go on?", True, False),
        ("", False, False),
    ],
)
def test_asked_is_a_question_with_no_change(message: str, changed: bool, asked: bool) -> None:
    found = [change("a.txt", "x", "y")] if changed else []
    assert guards.asked_a_question(message, found) is asked


def test_outcome_of() -> None:
    assert guards.outcome_of(True, True) == "pass"
    assert guards.outcome_of(False, True) == "asked"
    assert guards.outcome_of(False, False) == "fail"
