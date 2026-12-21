"""Recipes (ADR-0027, Phase 4): golden documents per subject, their schema, that every step comes
from the setup data, and the steps on the subject pages."""

import copy
import hashlib
import json
import os
import re
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from canitrace.catalogue import (
    CATALOGUE_DIR,
    Content,
    EnvSetting,
    Subject,
    load_subject,
    lock_key,
    lock_pins,
    normalise,
)
from canitrace.documents import validate
from canitrace.results import Entry, load_results
from canitrace.runner import obi
from canitrace.site import SiteError, build
from canitrace.site.recipe import (
    HARNESS_WORDS,
    RecipeError,
    bootstrap,
    document,
    expect_content,
    lookup,
    recorded,
)
from canitrace.site.steps import yaml_lines
from tests.results_helpers import REPO, copy_results, loaded_results, write_entry

Doc = dict[str, Any]
GOLDEN = REPO / "tests" / "fixtures" / "golden" / "recipes"


@pytest.fixture(scope="module")
def recorded_results(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy of the committed results; they record their setup (ADR-0029)."""
    return copy_results(tmp_path_factory.mktemp("recorded") / "results")


@pytest.fixture(scope="module")
def documents(recorded_results: Path) -> dict[str, Doc]:
    by_subject: dict[str, list[Entry]] = {}
    for entry in loaded_results(recorded_results):
        by_subject.setdefault(entry.subject_id, []).append(entry)
    return {s: document(load_subject(s), group) for s, group in sorted(by_subject.items())}


def _text(doc: Doc) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def test_golden_recipes(documents: dict[str, Doc]) -> None:
    if os.environ.get("CANITRACE_UPDATE_GOLDEN") == "1":
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for old in GOLDEN.glob("*.json"):
            old.unlink()
        for subject, doc in documents.items():
            (GOLDEN / f"{subject}.json").write_text(_text(doc), "utf-8")
    assert sorted(p.stem for p in GOLDEN.glob("*.json")) == sorted(documents)
    for subject, doc in documents.items():
        expected = (GOLDEN / f"{subject}.json").read_text("utf-8")
        assert _text(doc) == expected, "rerun with CANITRACE_UPDATE_GOLDEN=1"


def test_recipes_fit_their_schema(documents: dict[str, Doc]) -> None:
    for doc in documents.values():
        assert validate(copy.deepcopy(doc)) == "recipe"


def test_every_subject_with_a_verdict_has_its_recipes(documents: dict[str, Doc]) -> None:
    for subject, doc in documents.items():
        roles = [(r["role"], r["layer"]) for r in doc["recipes"]]
        if doc["verdict"] is None:
            assert roles == [], subject
            continue
        assert roles[0] == ("recommended", doc["verdict"]["layer"]), subject
        inside = doc["score"]["in_process"]
        expected = [("in_process", inside["layer"])] if inside else []
        assert roles[1:] == expected, subject


# --- every step comes from the setup data ---------------------------------------------------


def _manifests(results: Path, subject: str, layer: str) -> list[Doc]:
    return [
        m
        for e in loaded_results(results)
        if e.subject_id == subject and e.layer == layer
        for m in e.manifests
    ]


def _direct(subject: Subject, lock: Path) -> set[str]:
    """Names in the layer's dependency file and the files it includes, read independently."""
    if subject.lock_format == "npm-package-lock":
        return set(json.loads((lock.parent / "package.json").read_text("utf-8"))["dependencies"])
    if subject.lock_format == "gradle-lockfile":
        # Modules a configuration declares by group:artifact, not the platform(...) BOMs.
        build = (lock.parent / "build.gradle.kts").read_text("utf-8")
        return set(re.findall(r'^\s*\w+\("([^:"]+:[^:"]+)(?::[^"]*)?"\)', build, re.M))
    names: set[str] = set()
    pending = [lock.parent / "requirements.in"]
    while pending:
        path = pending.pop()
        for line in path.read_text("utf-8").splitlines():
            if line.startswith("-r "):
                pending.append((path.parent / line[3:]).resolve())
            elif line and not line.startswith(("#", "-")):
                names.add(normalise(re.split(r"[\[=]", line, maxsplit=1)[0]))
    return names


def _leaves(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, dict):
        found: dict[str, object] = {}
        for key, item in cast(dict[str, object], value).items():
            found |= _leaves(item, f"{prefix}{key}.")
        return found
    return {prefix.rstrip("."): value}


def test_every_step_comes_from_the_setup_data(
    documents: dict[str, Doc], recorded_results: Path
) -> None:
    for subject_id, doc in documents.items():
        subject = load_subject(subject_id)
        for made in doc["recipes"]:
            layer = subject.layer(made["layer"])
            where = f"{subject_id} {layer.id}"
            manifests = _manifests(recorded_results, subject_id, layer.id)
            install = made["install"]
            # Packages: named in the layer's dependency files, at the version its lock has.
            pins = lock_pins(subject.lock_format, layer.lock.read_text("utf-8"))
            direct = {lock_key(subject.lock_format, n) for n in _direct(subject, layer.lock)}
            for package in install["packages"]:
                key = lock_key(subject.lock_format, package["name"])
                assert (key not in direct) == package.get("transitive", False), where
                assert pins[key] == package["version"], where
            assert install["requires"] == manifests[0]["subject"]["package"], where
            assert install["lock"]["sha256"] == manifests[0]["lock"]["sha256"], where
            lock_bytes = (REPO / install["lock"]["path"]).read_bytes()
            assert hashlib.sha256(lock_bytes).hexdigest() == install["lock"]["sha256"], where
            # The command installs exactly the pipeline and layer packages, nothing else.
            installed = [p for p in install["packages"] if p["role"] != "app"]
            if subject.lock_format == "gradle-lockfile":
                # One Gradle dependency line per package; the Java agent is attached, not a
                # classpath dependency, so its line is a comment naming it.
                lines = install["command"].split("\n")
                assert len(lines) == len(installed), where
                for line, package in zip(lines, installed, strict=True):
                    pin = f"{package['name']}:{package['version']}"
                    agent = f"// javaagent, not on the classpath: {pin}"
                    assert line in (f'implementation("{pin}")', agent), where
            else:
                words = install["command"].split(" ")
                template = (
                    ["npm", "install", "--save-exact"]
                    if subject.runtime_name == "node"
                    else ["pip", "install"]
                )
                assert words[: len(template)] == template, where
                assert len(words) - len(template) == len(installed), where
                for package in installed:
                    assert any(package["name"] in w and package["version"] in w for w in words), (
                        where
                    )
            # Environment: the recorded configuration, then the two wiring variables.
            config = manifests[0]["layer"]["config"]
            layer_env = {v["name"]: v["value"] for v in made["env"] if v["origin"] == "layer"}
            assert layer_env == {k: str(v) for k, v in config.items()}, where
            wiring = {v["name"] for v in made["env"] if v["origin"] == "wiring"}
            assert wiring == {"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_SERVICE_NAME"} - set(config)
            # The set-up file: the file measured, byte for byte.
            found = made["bootstrap"]
            if found["needed"]:
                assert [found["source"]] == manifests[0]["layer"]["files"], where
                content = (REPO / found["source"]["path"]).read_bytes()
                assert found["content"].encode("utf-8") == content, where
            else:
                assert "files" not in manifests[0]["layer"], where
            # Start: the recorded command; for OBI the recorded sidecar, minus harness keys.
            start = made["start"]
            app = start["app"] if start["kind"] == "sidecar" else start
            assert app["command"] == manifests[0]["layer"]["start"], where
            if start["kind"] == "sidecar":
                sidecar = manifests[0]["layer"]["sidecar"]
                assert start["image"] == sidecar["image"], where
                assert start["capabilities"] == sorted(sidecar["capabilities"]), where
                measured = _leaves(sidecar["config"])
                shown = _leaves(start["config"])
                assert shown.items() <= measured.items(), where
                assert set(measured) - set(shown) <= set(obi.HARNESS_KEYS + obi.WIRING_KEYS)


OTEL_PREFIXES = {
    "requirements-txt": ("opentelemetry-",),
    "npm-package-lock": ("@opentelemetry/",),
    "gradle-lockfile": ("io.opentelemetry:", "io.opentelemetry."),
}


def test_recipes_pin_the_opentelemetry_packages_their_layer_brought_in(
    documents: dict[str, Doc],
) -> None:
    """Read from the locks independently: every top-level OpenTelemetry package of the layer's
    lock that is neither declared in its dependency files nor in L0's lock at that version is a
    transitive layer package of the recipe, at the lock's version, and nothing else is."""
    for subject_id, doc in documents.items():
        subject = load_subject(subject_id)
        for made in doc["recipes"]:
            layer = subject.layer(made["layer"])
            where = f"{subject_id} {layer.id}"
            pins = lock_pins(subject.lock_format, layer.lock.read_text("utf-8"))
            base_lock = subject.layer("L0").lock
            base = lock_pins(subject.lock_format, base_lock.read_text("utf-8"))
            declared = {lock_key(subject.lock_format, n) for n in _direct(subject, layer.lock)}
            build = layer.lock.parent / "build.gradle.kts"
            if build.is_file():
                declared |= set(re.findall(r'platform\("([^:"]+:[^:"]+)', build.read_text()))
            expected = {
                key: version
                for key, version in pins.items()
                if key.startswith(OTEL_PREFIXES[subject.lock_format])
                and "/node_modules/" not in key
                and key not in declared
                and base.get(key) != version
            }
            found = {
                lock_key(subject.lock_format, p["name"]): p["version"]
                for p in made["install"]["packages"]
                if p.get("transitive")
            }
            assert found == expected, where
            for package in made["install"]["packages"]:
                if package.get("transitive"):
                    assert package["role"] == "layer", where
                    assert package["name"] in made["install"]["command"], where


def test_the_genai_instrumentation_recipes_pin_util_genai(documents: dict[str, Doc]) -> None:
    """The instrumentation-genai packages take any opentelemetry-util-genai below 2, and 1.4b0
    records other token metrics than the 1.3b0 measured (2026-12-16). Their recipes pin it."""
    for subject_id in ("openai-python", "anthropic-python", "azure-openai-python"):
        (made,) = [r for r in documents[subject_id]["recipes"] if r["layer"] == "L3"]
        packages = {p["name"]: p for p in made["install"]["packages"]}
        util = packages["opentelemetry-util-genai"]
        assert util == {
            "name": "opentelemetry-util-genai",
            "version": "1.3b0",
            "role": "layer",
            "pre_release": True,
            "transitive": True,
        }, subject_id
        assert "'opentelemetry-util-genai==1.3b0'" in made["install"]["command"], subject_id
    # Where the layer names it itself, it is a direct requirement as before.
    (langchain,) = documents["langchain-python"]["recipes"]
    util = next(
        p for p in langchain["install"]["packages"] if p["name"] == "opentelemetry-util-genai"
    )
    assert "transitive" not in util


def test_recipes_carry_no_harness_values(documents: dict[str, Doc]) -> None:
    """Nothing a user applies names the harness: not the packages, the set-up file, the start
    command or the sidecar, and an environment value only when marked for the user to replace."""
    for doc in documents.values():
        for made in doc["recipes"]:
            applied = [made["install"], made["bootstrap"], made["start"]]
            applied += [v for v in made["env"] if not v["substitute"]]
            text = json.dumps(applied).lower()
            # Transitive pins are upstream OpenTelemetry packages copied from the measured lock;
            # their names are not ours (e.g. instrumentation-cassandra-driver).
            for package in made["install"]["packages"]:
                if package.get("transitive"):
                    text = text.replace(package["name"].lower(), "")
            assert not [w for w in HARNESS_WORDS if w in text], made["layer"]


def test_a_set_up_file_that_mentions_the_harness_is_refused(tmp_path: Path) -> None:
    subject = load_subject("openai-python")
    layer = subject.layer("L0")
    assert layer.bootstrap is not None
    changed = tmp_path / "telemetry.py"
    changed.write_text(layer.bootstrap.read_text("utf-8") + "# canitrace: count exports\n")
    with pytest.raises(RecipeError, match="mentions"):
        bootstrap(subject, replace(layer, bootstrap=changed))


def test_a_java_set_up_class_goes_with_the_sources() -> None:
    """A plain Java application's set-up is a class compiled with its sources and loaded first
    (ADR-0032's 2026-12-14 amendment); a Spring Boot layer without a set-up file is the starter's
    to set up, and an agent's layer the Java agent's."""
    for subject_id in ("openai-java", "bedrock-java"):
        subject = load_subject(subject_id)
        made = bootstrap(subject, subject.layer("L0"))
        assert made["needed"]
        assert made["file"] == "Telemetry.java"
        assert 'Class.forName("telemetry.Telemetry")' in made["place"]
        assert "AutoConfiguredOpenTelemetrySdk.builder()" in made["content"]
        assert "Java agent" in bootstrap(subject, subject.layer("L3-auto"))["reason"]


def test_no_recipe_from_runs_that_did_not_record_the_setup(recorded_results: Path) -> None:
    subject = load_subject("openai-python")
    manifests = _manifests(recorded_results, "openai-python", "L3")
    assert recorded(subject.layer("L3"), manifests)
    older = copy.deepcopy(manifests)
    del older[1]["layer"]["start"]
    assert not recorded(subject.layer("L3"), older)
    obi_manifests = copy.deepcopy(_manifests(recorded_results, "openai-python", "OBI"))
    assert recorded(subject.layer("OBI"), obi_manifests)
    del obi_manifests[0]["layer"]["sidecar"]["capabilities"]
    assert not recorded(subject.layer("OBI"), obi_manifests)


def test_a_recorded_setup_that_differs_is_refused(tmp_path: Path, recorded_results: Path) -> None:
    root = tmp_path / "results"
    shutil.copytree(recorded_results, root)
    entry = next(
        e for e in load_results(root) if e.subject_id == "openai-python" and e.layer == "L3"
    )
    manifests = copy.deepcopy(list(entry.manifests))
    for manifest in manifests:
        manifest["layer"]["start"] = "python {entrypoint}"
    write_entry(root, entry.result, manifests, list(entry.indexes))
    with pytest.raises(SiteError, match="openai-python L3: the start command or set-up file"):
        build(root, catalogue=CATALOGUE_DIR)


# --- lookup ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ecosystem", "name", "version", "names", "range_", "basis"),
    [
        ("pypi", "Pydantic_AI.slim", "2.79.0", ["pydantic-ai-slim"], ">=2.79.0,<3", "same-major"),
        ("pypi", "x", "0.67b1", ["x"], ">=0.67b1,<0.68", "same-minor"),
        ("npm", "@a/b", "1.18.0", ["@a/b"], ">=1.18.0 <2.0.0", "same-major"),
        ("npm", "c", "0.3.1", ["c"], ">=0.3.1 <0.4.0", "same-minor"),
    ],
)
def test_lookup_names_and_ranges(
    ecosystem: str, name: str, version: str, names: list[str], range_: str, basis: str
) -> None:
    subject = load_subject("anthropic-python")
    changed = replace(subject, package=replace(subject.package, ecosystem=ecosystem, name=name))
    changed = replace(changed, package=replace(changed.package, version=version))
    assert lookup(changed) == {"names": names, "range": range_, "basis": basis, "hint": None}
    curated = replace(changed, lookup_hint="Through X.", lookup_also=("y",))
    assert lookup(curated)["names"] == [*names, "y"]
    assert lookup(curated)["hint"] == "Through X."


# --- the steps on the pages -----------------------------------------------------------------


def test_yaml_of_a_sidecar_config() -> None:
    config = {
        "discovery": {"instrument": [{"exe_path": "*node*"}], "skip": False},
        "otel_traces_export": {"instrumentations": ["http", "genai"], "protocol": "http/protobuf"},
        "empty": {},
        "n": 3,
        "word": "true",
    }
    assert yaml_lines(config) == [
        "discovery:",
        "  instrument:",
        '    - exe_path: "*node*"',
        "  skip: false",
        "otel_traces_export:",
        "  instrumentations:",
        "    - http",
        "    - genai",
        "  protocol: http/protobuf",
        "empty: {}",
        "n: 3",
        'word: "true"',
    ]


@pytest.fixture(scope="module")
def pages(recorded_results: Path) -> dict[str, str]:
    files = build(recorded_results)
    return {p: d.decode("utf-8") for p, d in files.items() if p.endswith("/index.html")}


def test_steps_on_the_subject_pages(pages: dict[str, str]) -> None:
    anthropic = pages["subjects/anthropic-node/index.html"]
    assert "npm install --save-exact \\\n    @opentelemetry/api@1.10.0" in anthropic
    assert "Add <code>telemetry.mjs</code>" in anthropic
    assert "<pre><code>node --import ./telemetry.mjs app.js</code></pre>" in anthropic
    assert "instead of <code>node app.js</code>." in anthropic
    assert "Run OBI next to it" in anthropic
    assert "otel/ebpf-instrument:v1.0.1@sha256:" in anthropic
    harness = ("log_level", "poll_interval", "min_process_age", "exclude_instrument:")
    for word in (*harness, "batch_timeout", " interval:", "endpoint:", "collector:"):
        assert word not in anthropic, word
    openai = pages["subjects/openai-python/index.html"]
    assert "<pre><code>opentelemetry-instrument python app.py</code></pre>" in openai
    assert "<b>Pre-release.</b> opentelemetry-distro 0.67b1" in openai
    assert "Add <code>" not in openai
    # OBI wins for LangGraph; the best setup inside the process comes with its steps.
    langgraph = pages["subjects/langgraph-python/index.html"]
    assert "How to set it up" in langgraph
    assert "Import it before anything else: import telemetry" in langgraph
    # Pydantic AI's own instrumentation wins: its steps lead the page.
    pydantic = pages["subjects/pydantic-ai-python/index.html"]
    assert "How to set it up" not in pydantic
    assert "Import it before anything else: import telemetry" in pydantic
    for text in pages.values():
        assert "canitrace-driver" not in text


# --- message content --------------------------------------------------------------------


def test_content_comes_from_the_variable_that_decides_it() -> None:
    config = {"OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "span_only"}
    assert expect_content(config) == {
        "captured": True,
        "setting": "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=span_only",
        "off": "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=no_content",
        "off_env": [
            {"name": "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "value": "no_content"}
        ],
        "scored": False,
    }
    anthropic = {"ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE": "content"}
    assert expect_content(anthropic)["off"] == (
        "ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=metadata_only"
    )
    off = {"OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "no_content"}
    assert expect_content(off)["off"] is None
    assert expect_content(off)["off_env"] is None


def test_content_decided_in_the_setup_file_comes_from_the_catalogue() -> None:
    declared = Content(
        captured=True,
        setting="Settings(include_content=True)",
        off="Settings(include_content=False)",
    )
    assert expect_content({}, declared) == {
        "captured": True,
        "setting": "Settings(include_content=True)",
        "off": "Settings(include_content=False)",
        "off_env": None,
        "scored": False,
    }
    assert expect_content({})["captured"] is None
    assert expect_content({})["off"] is None
    assert expect_content({})["off_env"] is None


def test_content_turned_off_by_variables_lists_every_one() -> None:
    declared = Content(
        captured=True,
        setting="A_HIDE and B_HIDE unset",
        off="A_HIDE=true and B_HIDE=true",
        off_env=(EnvSetting("A_HIDE", "true"), EnvSetting("B_HIDE", "true")),
    )
    found = expect_content({}, declared)
    assert found["off"] == "A_HIDE=true and B_HIDE=true"
    assert found["off_env"] == [
        {"name": "A_HIDE", "value": "true"},
        {"name": "B_HIDE", "value": "true"},
    ]


def test_the_langsmith_recipes_lose_token_usage_with_content_off(documents: dict[str, Doc]) -> None:
    for subject in ("langgraph-python",):
        (l1,) = [r for r in documents[subject]["recipes"] if r["layer"] == "L1"]
        content = l1["expect"]["content"]
        assert [loss["check"] for loss in content["off_loses"]] == [
            "usage.input_tokens",
            "usage.output_tokens",
        ]
        (caveat,) = [c for c in l1["caveats"] if c["kind"] == "content-off"]
        lost = sum(loss["passes"] for loss in content["off_loses"])
        assert f"passes {lost} capability checks fewer than measured" in caveat["text"]


def test_captured_content_without_an_off_setting_is_refused() -> None:
    with pytest.raises(RecipeError, match="no off"):
        expect_content({}, Content(captured=True, setting="Settings(include_content=True)"))


def test_content_decided_twice_is_refused() -> None:
    config = {"ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE": "content"}
    with pytest.raises(RecipeError, match="decided by ANTHROPIC_OPEN_TELEMETRY"):
        expect_content(config, Content(captured=False, setting="x"))
