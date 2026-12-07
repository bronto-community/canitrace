import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import (
    CATALOGUE_DIR,
    CatalogueError,
    load_subject,
    normalise,
    requirement_pins,
    subject_ids,
)
from canitrace.rubric import checks_for, load_rubric
from canitrace.runner.plan import Package
from tests.catalogue_helpers import BASE_PINS, L3_PINS, subject_document, write_subject

Doc = dict[str, Any]

# --- the committed catalogue --------------------------------------------------------------


def test_catalogue_lists_its_subjects() -> None:
    assert "openai-python" in subject_ids()


@pytest.mark.parametrize("subject_id", subject_ids())
def test_every_subject_loads(subject_id: str) -> None:
    subject = load_subject(subject_id)
    assert subject.id == subject_id
    assert subject.directory == (CATALOGUE_DIR / subject_id).resolve()
    rubric_checks = {c["id"] for c in load_rubric("1")["checks"]}
    assert set(subject.not_applicable) <= rubric_checks


def test_openai_python_entry() -> None:
    subject = load_subject("openai-python")
    assert subject.package == Package("pypi", "openai", subject.package.version)
    assert subject.scenarios == ("chat.basic", "chat.cached", "chat.error")
    assert sorted(subject.layers) == ["L0", "L1", "L3"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    assert subject.layers["L1"].config == {"OPENAI_LOG": "debug"}
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == ["opentelemetry-distro", "opentelemetry-instrumentation-genai-openai"]
    l3 = subject.layers["L3"].config
    assert l3["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "no_content"
    assert l3["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"


@pytest.mark.parametrize("subject_id", subject_ids())
def test_locks_match_their_inputs(subject_id: str) -> None:
    """Every ``==`` pin of a layer's requirements.in is in its lock: regenerate it otherwise."""
    subject = load_subject(subject_id)
    for layer in subject.layers.values():
        source = layer.lock.with_suffix(".in")
        if not source.is_file():
            continue
        wanted = requirement_pins(source.read_text("utf-8"))
        locked = requirement_pins(layer.lock.read_text("utf-8"))
        stale = {n: v for n, v in wanted.items() if locked.get(n) != v}
        assert not stale, f"{layer.lock}: regenerate (see {subject_id}/subject.toml)"


@pytest.mark.parametrize("subject_id", subject_ids())
def test_locks_carry_hashes(subject_id: str) -> None:
    for layer in load_subject(subject_id).layers.values():
        text = layer.lock.read_text("utf-8")
        pins = re.findall(r"^[A-Za-z0-9][^\s]*==", text, flags=re.MULTILINE)
        assert pins
        assert text.count("--hash=sha256:") >= len(pins)


# --- parsing locks ------------------------------------------------------------------------


def test_requirement_pins_reads_uv_output() -> None:
    text = (
        "# comment\n"
        "Typing_Extensions==4.16.0 \\\n"
        "    --hash=sha256:00\n"
        "h11==0.16.0 ; sys_platform != 'emscripten' \\\n"
        "-r other.in\n"
        "unpinned>=1\n"
    )
    assert requirement_pins(text) == {"typing-extensions": "4.16.0", "h11": "0.16.0"}


def test_normalise_follows_pep_503() -> None:
    assert normalise("OpenTelemetry_Util.GenAI") == "opentelemetry-util-genai"


# --- validation against the files ---------------------------------------------------------


def test_a_valid_subject_loads(tmp_path: Path) -> None:
    write_subject(tmp_path)
    subject = load_subject("example-sdk", tmp_path)
    assert subject.layer("L3").lock == (tmp_path / "example-sdk/L3/requirements.txt").resolve()
    assert subject.layer("L3").config == {"EXAMPLE_CAPTURE_CONTENT": False}
    assert subject.not_applicable == {"usage.cache_read_input_tokens": "No prompt cache."}


def test_not_applicable_is_narrowed_to_a_scenarios_checks(tmp_path: Path) -> None:
    write_subject(tmp_path)
    subject = load_subject("example-sdk", tmp_path)
    rubric = load_rubric("1")
    cached = [c["id"] for c in checks_for(rubric, "chat.cached")]
    basic = [c["id"] for c in checks_for(rubric, "chat.basic")]
    assert subject.not_applicable_for(cached) == {"usage.cache_read_input_tokens"}
    assert subject.not_applicable_for(basic) == frozenset()


def test_unknown_layer_is_refused(tmp_path: Path) -> None:
    write_subject(tmp_path)
    with pytest.raises(CatalogueError, match="has no layer L2"):
        load_subject("example-sdk", tmp_path).layer("L2")


def test_unknown_subject_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CatalogueError, match="no subject"):
        load_subject("nothing-here", tmp_path)


def _expect(
    tmp_path: Path,
    problem: str,
    document: Doc | None = None,
    locks: Mapping[str, Mapping[str, str]] | None = None,
    *,
    dockerfile: bool = True,
) -> None:
    write_subject(tmp_path, document, locks, dockerfile=dockerfile)
    with pytest.raises(CatalogueError, match=problem):
        load_subject("example-sdk", tmp_path)


def test_schema_problems_are_reported(tmp_path: Path) -> None:
    _expect(tmp_path, "Additional properties", document=subject_document(extra=1))


def test_id_must_match_the_directory(tmp_path: Path) -> None:
    document = subject_document(id="other-sdk")
    write_subject(tmp_path, document)
    (tmp_path / "other-sdk").rename(tmp_path / "example-sdk")
    with pytest.raises(CatalogueError, match="does not match its directory"):
        load_subject("example-sdk", tmp_path)


def test_dockerfile_is_required(tmp_path: Path) -> None:
    _expect(tmp_path, "no Dockerfile", dockerfile=False)


def test_runtime_image_must_be_pinned(tmp_path: Path) -> None:
    document = subject_document(runtime={"name": "python", "image": "unpinned"})
    _expect(tmp_path, "no pinned image", document=document)


def test_scenarios_must_exist(tmp_path: Path) -> None:
    _expect(tmp_path, "unknown scenarios", document=subject_document(scenarios=["chat.nope"]))


def test_lock_must_exist(tmp_path: Path) -> None:
    _expect(tmp_path, "L3: no lock file", locks={"L0": BASE_PINS})


def test_lock_must_pin_the_subject_version(tmp_path: Path) -> None:
    pins = {"L0": BASE_PINS | {"example-sdk": "1.0.1"}, "L3": L3_PINS | {"example-sdk": "1.0.1"}}
    _expect(tmp_path, r"example-sdk is 1\.0\.0 in subject.toml but 1\.0\.1", locks=pins)


def test_lock_must_pin_the_layer_packages(tmp_path: Path) -> None:
    _expect(
        tmp_path,
        "example-instrumentation is 0.1b0 .* but absent",
        locks={"L0": BASE_PINS, "L3": BASE_PINS},
    )


def test_layers_keep_the_pins_of_l0(tmp_path: Path) -> None:
    pins = {"L0": BASE_PINS, "L3": L3_PINS | {"shared-dep": "2.1"}}
    _expect(tmp_path, r"L3: lock changes L0's pins of \['shared-dep'\]", locks=pins)


def test_only_requirements_locks_are_supported(tmp_path: Path) -> None:
    _expect(tmp_path, "not supported", document=subject_document(lock_format="uv-lock"))
