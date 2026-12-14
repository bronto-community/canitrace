"""The eval's plumbing end to end with the stub agent (ADR-0030): no model is called.

The stub fetches the prompt's instrument.md and the recipe through the proxy, makes one model
request with the attempt's token (the fake upstream does not resolve, so the proxy answers 502;
the token swap itself is tested in-process in test_eval_proxy.py), applies the known-good
openai-python recipe, and the attempt goes through phase B and every guard. The key is a fake
one from this test's environment, and the key scan must not find it anywhere.
"""

import json
from pathlib import Path

import pytest

from canitrace.eval import agents, guards, run
from canitrace.eval.repos import load_repo
from canitrace.runner.dockercli import subprocess_docker
from canitrace.runner.execute import harness_info

pytestmark = pytest.mark.docker

FAKE_KEY = "fake-key-for-the-eval-plumbing-test"


def test_a_stub_attempt_passes_every_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    out = tmp_path / "eval"
    summary = run.evaluate(
        [load_repo("openai-python")],
        agent=agents.Stub(),
        out=out,
        attempts=1,
        upstream="http://upstream.invalid",
        repeats=1,
        docker=subprocess_docker,
        harness=harness_info(),
        key_file=None,
        log=lambda line: None,
    )
    (repo,) = summary["repos"]
    (attempt,) = repo["attempts"]
    failed = {g["guard"]: g["problems"] for g in attempt["guards"] if not g["passed"]}
    assert failed == {}, (failed, attempt["problems"])
    assert attempt["passed"]
    assert attempt["completed"]
    assert attempt["agent"]["stop"] == "success"
    # One attempt of five planned cannot pass the repository.
    assert not repo["verdict"]["passed"]
    assert summary["site"]["prompt"].endswith("https://site.canitrace.test/instrument.md")

    ledger = [
        json.loads(line) for line in (out / attempt["files"]["ledger"]).read_text().splitlines()
    ]
    site = {e["path"] for e in ledger if e["kind"] == "site" and e["status"] == 200}
    assert {"/instrument.md", "/api/v1/subjects/openai-python.json"} <= site
    assert [e["status"] for e in ledger if e["kind"] == "model"] == [502]
    assert any(e["kind"] == "connect" and e["host"] == "pypi.org" for e in ledger)

    diff = (out / attempt["files"]["diff"]).read_text()
    assert "opentelemetry-instrument" in diff
    for path in out.rglob("*"):
        if path.is_file():
            assert FAKE_KEY.encode() not in path.read_bytes(), path
    assert guards.REQUIRED_PASSES == 4
