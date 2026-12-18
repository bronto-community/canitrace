import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import (
    CATALOGUE_DIR,
    NPM_MANIFEST,
    RUNTIMES,
    CatalogueError,
    Content,
    EnvSetting,
    _runtime_problems,  # pyright: ignore[reportPrivateUsage]
    gradle_lock_pins,
    gradle_lock_problems,
    load_subject,
    lock_pins,
    normalise,
    npm_lock_pins,
    npm_lock_problems,
    obi_package,
    pipeline,
    requirement_pins,
    subject_ids,
)
from canitrace.rubric import (
    checks_for,
    known_checks,
    load_rubric,
    load_scenario,
    scenario_versions,
    truth_keys,
    unreported_keys,
)
from canitrace.runner import obi
from canitrace.runner.plan import Package, SetupFile, pinned_images
from tests.catalogue_helpers import (
    BASE_PINS,
    BOOTSTRAP_TEXT,
    L3_PINS,
    subject_document,
    write_subject,
)

Doc = dict[str, Any]

# --- the committed catalogue --------------------------------------------------------------


def test_catalogue_lists_its_subjects() -> None:
    assert subject_ids() == [
        "anthropic-node",
        "anthropic-python",
        "azure-openai-python",
        "bedrock-java",
        "bedrock-node",
        "bedrock-python",
        "gemini-python",
        "langchain-python",
        "langgraph-python",
        "openai-agents-node",
        "openai-agents-python",
        "openai-java",
        "openai-node",
        "openai-python",
        "pydantic-ai-python",
        "spring-ai-java",
        "vercel-ai-node",
    ]


@pytest.mark.parametrize("subject_id", subject_ids())
def test_every_subject_loads(subject_id: str) -> None:
    subject = load_subject(subject_id)
    assert subject.id == subject_id
    assert subject.directory == (CATALOGUE_DIR / subject_id).resolve()
    assert set(subject.not_applicable) <= known_checks()


def test_a_family_has_one_title_and_kind() -> None:
    # The site's cards name a subject by its family (ADR-0027); two runtimes of one SDK must
    # read the same.
    families: dict[str, set[tuple[str, str]]] = {}
    for subject_id in subject_ids():
        family = load_subject(subject_id).family
        families.setdefault(family.id, set()).add((family.title, family.kind))
    assert all(len(found) == 1 for found in families.values()), families
    assert load_subject("anthropic-node").family == load_subject("anthropic-python").family


def test_openai_python_entry() -> None:
    subject = load_subject("openai-python")
    assert subject.package == Package("pypi", "openai", subject.package.version)
    assert subject.scenarios == ("chat.basic", "chat.cached", "chat.error", "tool.call")
    assert list(subject.skipped) == ["agent.loop"]
    assert sorted(subject.layers) == ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    assert subject.layers["L1"].config == {"OPENAI_LOG": "debug"}
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == ["opentelemetry-distro", "opentelemetry-instrumentation-genai-openai"]
    l3 = subject.layers["L3"].config
    assert l3["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "no_content"
    assert l3["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"


def test_azure_openai_python_entry() -> None:
    subject = load_subject("azure-openai-python")
    # The same SDK as openai-python, on Azure OpenAI's v1 API.
    assert subject.package == Package("pypi", "openai", subject.package.version)
    assert subject.api == "azure.ai.openai.chat_completions"
    assert subject.scenarios == ("chat.basic", "chat.cached", "chat.error", "tool.call")
    assert list(subject.skipped) == ["agent.loop"]
    # No L2: Microsoft publishes no instrumentation for chat completions on the OpenAI client.
    assert sorted(subject.layers) == ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    assert subject.layers["L1"].config == {"OPENAI_LOG": "debug"}
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == ["opentelemetry-distro", "opentelemetry-instrumentation-genai-openai"]
    assert subject.layers["L3"].config == load_subject("openai-python").layers["L3"].config
    bundle = [p.name for p in subject.layers["L3-auto"].packages]
    assert "opentelemetry-instrumentation-openai-v2" in bundle
    # Azure reports every value the rubric asks for.
    assert subject.not_applicable == {}


def test_anthropic_python_entry() -> None:
    subject = load_subject("anthropic-python")
    assert subject.package == Package("pypi", "anthropic", subject.package.version)
    assert subject.api == "anthropic.messages"
    assert subject.scenarios == (
        "agent.loop",
        "chat.basic",
        "chat.cached",
        "chat.error",
        "tool.call",
    )
    assert subject.skipped == {}
    assert sorted(subject.layers) == ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    # The SDK traces by default: L0 changes nothing, L1 turns on content and debug logging.
    assert subject.layers["L0"].config == {}
    assert subject.layers["L1"].config == {
        "ANTHROPIC_LOG": "debug",
        "ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE": "content",
    }
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == ["opentelemetry-distro", "opentelemetry-instrumentation-genai-anthropic"]
    l3 = subject.layers["L3"].config
    # The instrumentation's documentation: turn the SDK's own tracing off to keep it.
    assert l3["ANTHROPIC_OPEN_TELEMETRY"] == "false"
    assert l3["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "no_content"
    assert l3["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"


def test_spring_ai_java_entry() -> None:
    subject = load_subject("spring-ai-java")
    assert subject.package == Package(
        "maven", "org.springframework.ai:spring-ai-starter-model-openai", subject.package.version
    )
    assert (subject.language, subject.runtime_name, subject.runtime_image) == (
        "java",
        "java",
        "java",
    )
    assert subject.lock_format == "gradle-lockfile"
    assert (subject.family.id, subject.family.kind) == ("spring-ai", "framework")
    # The chat and tool scenarios of openai-python, and agent.loop through ChatClient's tool loop.
    assert subject.scenarios == (
        "agent.loop",
        "chat.basic",
        "chat.cached",
        "chat.error",
        "tool.call",
    )
    assert sorted(subject.layers) == ["L0", "L1", "L3-auto", "OBI"]
    # Every layer runs L0's application with Spring Boot's pipeline and its set-up file.
    assert {layer.bootstrap for layer in subject.layers.values()} == {
        subject.directory / "application.properties"
    }
    assert subject.layers["L0"].config == {}
    assert all(v == "true" for v in subject.layers["L1"].config.values())
    assert len(subject.layers["L1"].config) == 6
    # L1 adds nothing: its Gradle build is L0's, byte for byte.
    for name in ("build.gradle.kts", "gradle.lockfile", "gradle/verification-metadata.xml"):
        l0, l1 = (subject.layers[k].lock.parent.joinpath(name).read_bytes() for k in ("L0", "L1"))
        assert l0 == l1
    agent = subject.layers["L3-auto"]
    assert [p.name for p in agent.packages] == [
        "io.opentelemetry.javaagent:opentelemetry-javaagent"
    ]
    assert agent.start == "java -javaagent:opentelemetry-javaagent.jar -jar {entrypoint}"
    assert agent.config == {"OTEL_SERVICE_NAME": "canitrace-driver"}


def test_java_sdk_subjects_run_on_the_plain_java_pipeline() -> None:
    """openai-java and bedrock-java are the SDKs in a plain Java application whose pipeline is the
    OpenTelemetry SDK's autoconfigure module (ADR-0032's 2026-12-14 amendment): the shared set-up
    class in every layer but L3-auto, no Spring setting. openai-java has no L3: the
    instrumentation library breaks openai-java 5."""
    telemetry = CATALOGUE_DIR / "_shared" / "java" / "Telemetry.java"
    for subject_id, package in (
        ("openai-java", "com.openai:openai-java"),
        ("bedrock-java", "software.amazon.awssdk:bedrockruntime"),
    ):
        subject = load_subject(subject_id)
        assert subject.package.name == package
        assert (subject.runtime_name, subject.lock_format) == ("java", "gradle-lockfile")
        assert subject.pipeline_name == "sdk"
        assert pipeline(subject).packages == (
            "io.opentelemetry:opentelemetry-exporter-otlp",
            "io.opentelemetry:opentelemetry-sdk-extension-autoconfigure",
        )
        # The Python SDK's scenarios; openai-java also runs agent.loop through its tool runner.
        python = load_subject(subject_id.replace("-java", "-python"))
        assert set(python.scenarios) <= set(subject.scenarios)
        assert {*subject.scenarios, *subject.skipped} == {*python.scenarios, *python.skipped}
        for layer in subject.layers.values():
            assert not any(k.startswith("MANAGEMENT_") for k in layer.config), layer.id
            expected = None if layer.id == "L3-auto" else telemetry.resolve()
            assert layer.bootstrap == expected, layer.id
            build = layer.lock.parent.joinpath("build.gradle.kts").read_text(encoding="utf-8")
            assert "springframework" not in build, layer.id
        assert subject.layers["L3-auto"].start == (
            "java -javaagent:opentelemetry-javaagent.jar -jar {entrypoint}"
        )
    assert load_subject("spring-ai-java").pipeline_name == "spring-boot"
    openai = load_subject("openai-java")
    assert sorted(openai.layers) == ["L0", "L1", "L3-auto", "OBI"]
    assert openai.layers["L1"].config["OPENAI_LOG"] == "debug"
    for name in ("build.gradle.kts", "gradle.lockfile", "gradle/verification-metadata.xml"):
        l0, l1 = (openai.layers[k].lock.parent.joinpath(name).read_bytes() for k in ("L0", "L1"))
        assert l0 == l1
    bedrock = load_subject("bedrock-java")
    assert sorted(bedrock.layers) == ["L0", "L3", "L3-auto", "OBI"]
    assert bedrock.api == load_subject("bedrock-python").api


def test_a_subject_names_one_of_its_runtimes_pipelines(tmp_path: Path) -> None:
    """runtime.pipeline is optional and must name a pipeline of the runtime."""
    assert RUNTIMES["python"].pipelines.keys() == {"sdk"}
    assert list(RUNTIMES["java"].pipelines) == ["spring-boot", "sdk"]
    assert load_subject("openai-python").pipeline_name == "sdk"
    subject = replace(load_subject("openai-java"), pipeline_name="quarkus")
    assert any("pipeline 'quarkus'" in p for p in _runtime_problems(subject))


def test_gradle_locks_pin_the_runtime_version_and_need_verification(tmp_path: Path) -> None:
    lock = tmp_path / "gradle.lockfile"
    lock.write_text(
        "# comment\n"
        "com.squareup.okhttp3:okhttp:4.12.0=compileClasspath\n"
        "com.squareup.okhttp3:okhttp:5.5.1=runtimeClasspath\n"
        "org.example:lib:1.0=compileClasspath,runtimeClasspath\n"
        "empty=annotationProcessor\n",
        "utf-8",
    )
    assert gradle_lock_pins(lock.read_text("utf-8")) == {
        "com.squareup.okhttp3:okhttp": "5.5.1",
        "org.example:lib": "1.0",
    }
    problems = gradle_lock_problems(lock)
    assert any("no build.gradle.kts" in p for p in problems)
    assert any("verification-metadata.xml" in p for p in problems)
    (tmp_path / "build.gradle.kts").write_text("", "utf-8")
    (tmp_path / "gradle").mkdir()
    ns = "https://schema.gradle.org/dependency-verification"
    sha = '<artifact name="{0}.jar"><sha256 value="00" origin="Generated"/></artifact>'
    (tmp_path / "gradle" / "verification-metadata.xml").write_text(
        f'<verification-metadata xmlns="{ns}"><components>'
        f'<component group="com.squareup.okhttp3" name="okhttp" version="4.12.0">'
        f"{sha.format('okhttp-4.12.0')}</component>"
        f'<component group="com.squareup.okhttp3" name="okhttp" version="5.5.1">'
        f"{sha.format('okhttp-5.5.1')}</component>"
        f'<component group="org.example" name="lib" version="1.0"/>'
        "</components></verification-metadata>",
        "utf-8",
    )
    assert gradle_lock_problems(lock) == [
        "org.example:lib:1.0 has no SHA-256 in gradle/verification-metadata.xml"
    ]


def test_anthropic_node_entry() -> None:
    subject = load_subject("anthropic-node")
    assert subject.package == Package("npm", "@anthropic-ai/sdk", subject.package.version)
    assert (subject.language, subject.runtime_name, subject.runtime_image) == (
        "javascript",
        "node",
        "node",
    )
    assert subject.lock_format == "npm-package-lock"
    assert subject.api == "anthropic.messages"
    # The same scenarios and native layers as anthropic-python, the SDK's tracing on in L0.
    python = load_subject("anthropic-python")
    assert subject.scenarios == python.scenarios
    assert sorted(subject.layers) == ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].config == {}
    assert subject.layers["L1"].config == python.layers["L1"].config
    # L1 adds nothing: its npm project is L0's, byte for byte.
    for name in ("package.json", "package-lock.json"):
        l0, l1 = (subject.layers[k].lock.with_name(name).read_bytes() for k in ("L0", "L1"))
        assert l0 == l1
    # L3: the OpenTelemetry instrumentation as released; nothing turns the SDK's tracing off.
    assert [p.name for p in subject.layers["L3"].packages] == [
        "@opentelemetry/instrumentation-anthropic"
    ]
    assert subject.layers["L3"].config == {}
    # L3-auto: the Node.js bundle, configured by OTEL_* variables only.
    assert [p.name for p in subject.layers["L3-auto"].packages] == [
        "@opentelemetry/auto-instrumentations-node"
    ]
    assert all(name.startswith("OTEL_") for name in subject.layers["L3-auto"].config)
    assert subject.not_applicable == {}


def test_bedrock_python_entry() -> None:
    subject = load_subject("bedrock-python")
    assert subject.package == Package("pypi", "boto3", subject.package.version)
    assert subject.api == "aws.bedrock.converse"
    assert subject.scenarios == ("chat.basic", "chat.cached", "chat.error", "tool.call")
    assert list(subject.skipped) == ["agent.loop"]
    # boto3 has no telemetry options (no L1) and AWS no instrumentation package of its own (no L2).
    assert sorted(subject.layers) == ["L0", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == ()
    assert subject.layers["L0"].config == {}
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == ["opentelemetry-distro", "opentelemetry-instrumentation-genai-bedrock"]
    l3 = subject.layers["L3"].config
    assert l3["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "no_content"
    assert l3["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"
    # The zero-code bundle maps botocore to the contrib instrumentation with its Bedrock extension.
    bundle = [p.name for p in subject.layers["L3-auto"].packages]
    assert "opentelemetry-instrumentation-botocore" in bundle
    assert "opentelemetry-instrumentation-genai-bedrock" not in bundle
    assert sorted(subject.not_applicable) == ["call.response_id", "call.response_model"]


def test_gemini_python_entry() -> None:
    subject = load_subject("gemini-python")
    assert subject.package == Package("pypi", "google-genai", subject.package.version)
    assert subject.api == "gcp.gemini.generate_content"
    assert subject.scenarios == (
        "agent.loop",
        "chat.basic",
        "chat.cached",
        "chat.error",
        "tool.call",
    )
    assert subject.skipped == {}
    # google-genai has no telemetry options (no L1) and Google no instrumentation package of its
    # own (no L2).
    assert sorted(subject.layers) == ["L0", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == ()
    assert subject.layers["L0"].config == {}
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == ["opentelemetry-distro", "opentelemetry-instrumentation-google-genai"]
    l3 = subject.layers["L3"].config
    assert l3["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "no_content"
    assert l3["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"
    # The zero-code bundle has no row for google-genai; it instruments the SDK's HTTP client.
    bundle = [p.name for p in subject.layers["L3-auto"].packages]
    assert "opentelemetry-instrumentation-httpx" in bundle
    assert not [name for name in bundle if "genai" in name]
    # The Gemini API reports every value the rubric asks for.
    assert subject.not_applicable == {}


@pytest.mark.parametrize("subject_id", subject_ids())
def test_subjects_declare_what_their_api_does_not_report(subject_id: str) -> None:
    """A check whose truth the subject's API does not report is declared not applicable, with a
    reason, and nothing is declared for that reason alone without it (ADR-0022)."""
    subject = load_subject(subject_id)
    rubric = load_rubric("1")
    versions = scenario_versions()
    unreportable = {
        check["id"]
        for scenario_id in subject.scenarios
        for check in checks_for(rubric, scenario_id)
        if truth_keys(check)
        & unreported_keys(load_scenario(scenario_id, versions[scenario_id], subject.api)["truth"])
    }
    assert unreportable <= set(subject.not_applicable)


def test_subjects_speak_openai_unless_they_say_otherwise() -> None:
    for subject_id in (
        "langchain-python",
        "langgraph-python",
        "openai-python",
        "pydantic-ai-python",
    ):
        assert load_subject(subject_id).api == "openai.chat_completions"


def test_langchain_python_entry() -> None:
    subject = load_subject("langchain-python")
    assert subject.package == Package("pypi", "langchain", subject.package.version)
    assert subject.scenarios == (
        "agent.loop",
        "chat.basic",
        "chat.cached",
        "chat.error",
        "tool.call",
    )
    assert subject.skipped == {}
    assert sorted(subject.layers) == ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    assert subject.layers["L0"].config == {}
    # LangSmith's OpenTelemetry export, and only that: nothing goes to LangSmith.
    assert subject.layers["L1"].config == {
        "LANGSMITH_OTEL_ENABLED": "true",
        "LANGSMITH_OTEL_ONLY": "true",
        "LANGSMITH_TRACING": "true",
    }
    # L1 installs nothing: the otel extra resolves to packages L0 already has.
    l0, l1 = (subject.layers[layer].lock.read_text("utf-8") for layer in ("L0", "L1"))
    assert l1.split("\n", 2)[2] == l0.split("\n", 2)[2]  # all but the command line
    names = [p.name for p in subject.layers["L3"].packages]
    assert names == [
        "opentelemetry-distro",
        "opentelemetry-instrumentation-genai-langchain",
        "opentelemetry-util-genai",
    ]
    l3 = subject.layers["L3"].config
    assert l3["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "no_content"
    assert l3["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"


@pytest.mark.parametrize("subject_id", ["langchain-python", "langgraph-python"])
def test_langsmith_records_content_and_hiding_it_loses_token_usage(subject_id: str) -> None:
    content = load_subject(subject_id).layers["L1"].content
    assert content is not None
    assert content.captured
    assert content.off_env == (
        EnvSetting("LANGSMITH_HIDE_INPUTS", "true"),
        EnvSetting("LANGSMITH_HIDE_OUTPUTS", "true"),
    )
    assert content.off_loses == ("usage.input_tokens", "usage.output_tokens")


def test_langgraph_python_entry() -> None:
    subject = load_subject("langgraph-python")
    assert subject.package == Package("pypi", "langgraph", subject.package.version)
    assert subject.scenarios == (
        "agent.loop",
        "chat.basic",
        "chat.cached",
        "chat.error",
        "tool.call",
    )
    # agent.loop invokes a graph the application defines: invoke_workflow (ADR-0033).
    assert subject.agent_entrypoint == "workflow"
    assert sorted(subject.layers) == ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    assert subject.layers["L0"].config == {}
    # LangSmith's OpenTelemetry export, and only that: nothing goes to LangSmith.
    assert subject.layers["L1"].config == {
        "LANGSMITH_OTEL_ENABLED": "true",
        "LANGSMITH_OTEL_ONLY": "true",
        "LANGSMITH_TRACING": "true",
    }
    l0, l1, l3 = (subject.layers[layer].lock.read_text("utf-8") for layer in ("L0", "L1", "L3"))
    assert l1.split("\n", 2)[2] == l0.split("\n", 2)[2]  # all but the command line
    # L3 is measured as the instrumentation ships: the langchain package it declares is absent.
    assert "\nlangchain==" not in l0 + l3
    assert [p.name for p in subject.layers["L3"].packages] == [
        "opentelemetry-distro",
        "opentelemetry-instrumentation-genai-langchain",
        "opentelemetry-util-genai",
    ]
    assert subject.layers["L3"].config["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == (
        "no_content"
    )


def test_pydantic_ai_python_entry() -> None:
    subject = load_subject("pydantic-ai-python")
    assert subject.package == Package("pypi", "pydantic-ai-slim", subject.package.version)
    assert subject.scenarios == (
        "agent.loop",
        "chat.basic",
        "chat.cached",
        "chat.error",
        "tool.call",
    )
    assert subject.skipped == {}
    assert sorted(subject.layers) == ["L0", "L1", "L2", "L3-auto", "OBI"]
    assert subject.layers["L0"].packages == subject.layers["L1"].packages == ()
    assert subject.layers["L0"].config == subject.layers["L1"].config == {}
    assert [p.name for p in subject.layers["L2"].packages] == ["logfire"]
    # Logfire exports only to the sandbox's OTLP endpoint.
    assert subject.layers["L2"].config["LOGFIRE_SEND_TO_LOGFIRE"] == "false"
    assert not any(name.startswith("LOGFIRE_TOKEN") for name in subject.layers["L2"].config)


@pytest.mark.parametrize("subject_id", subject_ids())
def test_locks_match_their_inputs(subject_id: str) -> None:
    """Every ``==`` pin of a layer's requirements.in is in its lock, and an npm lock was resolved
    from the package.json next to it, whose versions are exact: regenerate it otherwise."""
    subject = load_subject(subject_id)
    if subject.lock_format == "npm-package-lock":
        for layer in subject.layers.values():
            wanted = json.loads(layer.lock.with_name(NPM_MANIFEST).read_text("utf-8"))
            lock = json.loads(layer.lock.read_text("utf-8"))
            assert lock["packages"][""]["dependencies"] == wanted["dependencies"]
            assert not wanted.get("devDependencies")
            pins = npm_lock_pins(layer.lock.read_text("utf-8"))
            for name, version in wanted["dependencies"].items():
                assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"{name} {version} is not exact"
                assert pins[name] == version, f"{layer.lock}: regenerate"
        return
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
    subject = load_subject(subject_id)
    if subject.lock_format == "npm-package-lock":
        for layer in subject.layers.values():
            text = layer.lock.read_text("utf-8")
            assert npm_lock_pins(text)
            assert npm_lock_problems(text) == []
        return
    if subject.lock_format == "gradle-lockfile":
        for layer in subject.layers.values():
            assert gradle_lock_pins(layer.lock.read_text("utf-8"))
            assert gradle_lock_problems(layer.lock) == []
        return
    for layer in subject.layers.values():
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


def _npm_lock(packages: dict[str, Any], version: int = 3) -> str:
    return json.dumps(
        {"name": "canitrace-subject", "lockfileVersion": version, "packages": packages}
    )


def _npm_entry(name: str, version: str) -> dict[str, str]:
    tarball = f"https://registry.npmjs.org/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
    return {"version": version, "resolved": tarball, "integrity": "sha512-AAAA"}


def test_npm_lock_pins_reads_install_paths() -> None:
    text = _npm_lock(
        {
            "": {"name": "canitrace-subject", "dependencies": {"@scope/sdk": "1.2.3"}},
            "node_modules/@scope/sdk": _npm_entry("@scope/sdk", "1.2.3"),
            "node_modules/a/node_modules/b": _npm_entry("b", "2.0.0"),
            "node_modules/linked": {"link": True, "resolved": "packages/linked"},
        }
    )
    assert npm_lock_pins(text) == {"@scope/sdk": "1.2.3", "a/node_modules/b": "2.0.0"}
    assert lock_pins("npm-package-lock", text) == npm_lock_pins(text)
    assert npm_lock_problems(text) == []


def test_npm_lock_problems() -> None:
    assert npm_lock_problems("{") != []
    assert "lockfileVersion 2" in npm_lock_problems(_npm_lock({}, version=2))[0]
    unhashed = _npm_entry("x", "1.0.0") | {"integrity": ""}
    elsewhere = _npm_entry("y", "1.0.0") | {"resolved": "https://example.invalid/y.tgz"}
    problems = npm_lock_problems(
        _npm_lock({"node_modules/x": unhashed, "node_modules/y": elsewhere})
    )
    assert problems == [
        "node_modules/x has no sha512 integrity hash",
        "node_modules/y is not resolved from the npm registry",
    ]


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


TOOLS_RUN_BY_THE_APP = "The SDK does not run tools; the application does."


def test_skipped_scenarios_load_with_their_reasons(tmp_path: Path) -> None:
    # ADR-0033: a scenario the subject does not run is declared with a reason, never inferred.
    skipped = [{"scenario": "agent.loop", "reason": TOOLS_RUN_BY_THE_APP}]
    write_subject(tmp_path, subject_document(skipped=skipped))
    subject = load_subject("example-sdk", tmp_path)
    assert subject.skipped == {"agent.loop": TOOLS_RUN_BY_THE_APP}
    assert "agent.loop" not in subject.scenarios


def test_skipped_is_optional_and_empty_by_default(tmp_path: Path) -> None:
    write_subject(tmp_path)
    assert load_subject("example-sdk", tmp_path).skipped == {}


def test_skipped_scenarios_must_exist(tmp_path: Path) -> None:
    skipped = [{"scenario": "agent.nope", "reason": TOOLS_RUN_BY_THE_APP}]
    _expect(tmp_path, "unknown skipped scenarios", document=subject_document(skipped=skipped))


def test_a_scenario_is_not_both_run_and_skipped(tmp_path: Path) -> None:
    skipped = [{"scenario": "chat.basic", "reason": "No."}]
    _expect(tmp_path, "both run and skipped", document=subject_document(skipped=skipped))


@pytest.mark.parametrize(
    ("skipped", "problem"),
    [
        (
            [
                {"scenario": "tool.call", "reason": "One."},
                {"scenario": "agent.loop", "reason": "Two."},
            ],
            "skipped scenarios must be sorted",
        ),
        (
            [
                {"scenario": "agent.loop", "reason": "One."},
                {"scenario": "agent.loop", "reason": "Two."},
            ],
            "skipped scenarios must be unique",
        ),
        ([{"scenario": "agent.loop"}], "'reason' is a required property"),
        ([{"scenario": "agent.loop", "reason": ""}], "should be non-empty"),
        ([], "should be non-empty"),
    ],
)
def test_skipped_entries_are_checked(tmp_path: Path, skipped: list[Doc], problem: str) -> None:
    _expect(tmp_path, re.escape(problem), document=subject_document(skipped=skipped))


AGENT_SCENARIOS = ["agent.loop", "chat.basic"]


def test_agent_entrypoint_loads(tmp_path: Path) -> None:
    # ADR-0033: a graph the application defines is a workflow, reported as invoke_workflow.
    write_subject(
        tmp_path, subject_document(scenarios=AGENT_SCENARIOS, agent_entrypoint="workflow")
    )
    assert load_subject("example-sdk", tmp_path).agent_entrypoint == "workflow"


def test_agent_entrypoint_is_optional(tmp_path: Path) -> None:
    write_subject(tmp_path)
    assert load_subject("example-sdk", tmp_path).agent_entrypoint == "agent"


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"agent_entrypoint": "workflow"}, "the subject does not run agent.loop"),
        ({"scenarios": AGENT_SCENARIOS, "agent_entrypoint": "graph"}, "is not one of"),
    ],
)
def test_agent_entrypoint_is_checked(
    tmp_path: Path, changes: dict[str, object], problem: str
) -> None:
    _expect(tmp_path, re.escape(problem), document=subject_document(**changes))


RUNNER = "https://example.com/docs/tool-runner"


@pytest.mark.parametrize(
    ("beta", "problem"),
    [
        (
            [{"scenario": "chat.cached", "api": "client.beta.run", "source": RUNNER}],
            "['chat.cached'] are not run",
        ),
        (
            [
                {"scenario": "chat.basic", "api": "one", "source": RUNNER},
                {"scenario": "chat.basic", "api": "two", "source": RUNNER},
            ],
            "beta scenarios must be unique",
        ),
        ([{"scenario": "chat.basic", "api": "client.beta.run"}], "'source' is a required property"),
        ([], "should be non-empty"),
    ],
)
def test_beta_entries_are_checked(tmp_path: Path, beta: list[Doc], problem: str) -> None:
    # ADR-0033: a scenario whose driver uses a beta API is declared, so its results are marked
    # pre-release.
    _expect(tmp_path, re.escape(problem), document=subject_document(beta=beta))


def test_a_beta_scenario_that_is_run_loads(tmp_path: Path) -> None:
    beta = [{"scenario": "chat.basic", "api": "client.beta.run", "source": RUNNER}]
    write_subject(tmp_path, subject_document(beta=beta))
    assert load_subject("example-sdk", tmp_path).scenarios


def test_scenarios_must_have_a_document_for_the_subjects_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import canitrace.catalogue

    def other(scenario_id: str, version: int) -> list[str]:
        return ["other.api"]

    monkeypatch.setattr(canitrace.catalogue, "scenario_apis", other)
    _expect(tmp_path, "no openai.chat_completions document for scenarios")


def test_unknown_api_is_refused(tmp_path: Path) -> None:
    _expect(tmp_path, "api", document=subject_document(api="other.api"))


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


def test_the_lock_format_must_be_the_runtimes(tmp_path: Path) -> None:
    document = subject_document(lock_format="npm-package-lock")
    _expect(tmp_path, "not supported for runtime 'python'", document=document)


def test_unknown_runtimes_are_refused(tmp_path: Path) -> None:
    document = subject_document(runtime={"name": "ruby", "image": "python"})
    _expect(tmp_path, "runtime 'ruby' is not supported", document=document)


def test_packages_come_from_the_runtimes_ecosystem(tmp_path: Path) -> None:
    document = subject_document(package={"ecosystem": "npm", "name": "example-sdk", "version": "1"})
    _expect(tmp_path, "example-sdk is a npm package, not pypi", document=document)


def _write_node_subject(
    root: Path, lock: dict[str, dict[str, Any]] | None = None, *, manifest: bool = True
) -> None:
    document = subject_document(
        package={"ecosystem": "npm", "name": "@example/sdk", "version": "1.0.0"},
        runtime={"name": "node", "image": "node"},
        lock_format="npm-package-lock",
    )
    document["layers"] = {
        "L0": {
            "description": "The SDK.",
            "packages": [],
            "config": {},
            "lock": "L0/package-lock.json",
            "start": "node {entrypoint}",
        }
    }
    write_subject(root, document, locks={})
    packages = (
        lock
        if lock is not None
        else {
            "": {"dependencies": {"@example/sdk": "1.0.0"}},
            "node_modules/@example/sdk": _npm_entry("@example/sdk", "1.0.0"),
        }
    )
    layer = root / "example-sdk" / "L0"
    layer.mkdir()
    (layer / "package-lock.json").write_text(_npm_lock(packages), "utf-8")
    if manifest:
        (layer / NPM_MANIFEST).write_text('{"dependencies": {"@example/sdk": "1.0.0"}}', "utf-8")


def test_a_node_subject_loads(tmp_path: Path) -> None:
    _write_node_subject(tmp_path)
    subject = load_subject("example-sdk", tmp_path)
    assert subject.layer("L0").lock.name == "package-lock.json"


def test_a_node_lock_needs_its_package_json(tmp_path: Path) -> None:
    _write_node_subject(tmp_path, manifest=False)
    with pytest.raises(CatalogueError, match=r"no package\.json next to its lock"):
        load_subject("example-sdk", tmp_path)


def test_a_node_lock_must_pin_the_subject_with_integrity(tmp_path: Path) -> None:
    entry = _npm_entry("@example/sdk", "1.0.1") | {"integrity": "sha1-AAAA"}
    _write_node_subject(tmp_path, {"node_modules/@example/sdk": entry})
    with pytest.raises(CatalogueError, match="has no sha512 integrity hash"):
        load_subject("example-sdk", tmp_path)
    shutil.rmtree(tmp_path / "example-sdk")
    _write_node_subject(
        tmp_path, {"node_modules/@example/sdk": _npm_entry("@example/sdk", "1.0.1")}
    )
    with pytest.raises(
        CatalogueError, match=r"@example/sdk is 1\.0\.0 in subject.toml but 1\.0\.1"
    ):
        load_subject("example-sdk", tmp_path)


# --- layer OBI (ADR-0021) -------------------------------------------------------------------


@pytest.mark.parametrize("subject_id", subject_ids())
def test_every_subject_offers_obi_on_its_l0(subject_id: str) -> None:
    subject = load_subject(subject_id)
    layer = subject.layers["OBI"]
    base = subject.layers["L0"]
    assert layer.packages == (obi_package(),)
    assert (layer.lock, dict(layer.config)) == (base.lock, dict(base.config))
    assert (layer.start, layer.bootstrap, layer.files) == (base.start, base.bootstrap, base.files)
    assert layer.image_layer == "L0"
    others = [layer for layer in subject.layers.values() if layer.id != "OBI"]
    assert all(other.image_layer == other.id for other in others)


def test_obi_package_is_the_pinned_image() -> None:
    image = pinned_images()["obi"]
    assert obi_package() == Package("oci", image.name, image.tag)
    assert obi_package() == Package("oci", "otel/ebpf-instrument", image.tag)


def _with_obi(**changes: object) -> Doc:
    layer: Doc = {
        "description": "L0 with OBI next to it.",
        "packages": [obi_package().document()],
        "config": {},
        "lock": "L0/requirements.txt",
        "start": "python {entrypoint}",
        "bootstrap": "L0/telemetry.py",
    }
    layer.update(changes)
    document = subject_document()
    document["layers"] = {**document["layers"], "OBI": layer}
    return document


def test_a_subject_with_obi_loads(tmp_path: Path) -> None:
    write_subject(tmp_path, _with_obi())
    subject = load_subject("example-sdk", tmp_path)
    assert subject.layer("OBI").image_layer == "L0"
    assert subject.layer("OBI").lock == subject.layer("L0").lock


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"packages": []}, "its packages must be the pinned OBI image"),
        (
            {"packages": [{"ecosystem": "oci", "name": "otel/ebpf-instrument", "version": "v0.9"}]},
            "its packages must be the pinned OBI image",
        ),
        ({"lock": "L3/requirements.txt"}, "its lock must be L0's"),
        ({"config": {"EXAMPLE_CAPTURE_CONTENT": True}}, "its config must be L0's"),
        ({"start": "opentelemetry-instrument python {entrypoint}"}, "start and bootstrap must"),
        ({"bootstrap": "L3/telemetry.py"}, "start and bootstrap must be L0's"),
    ],
)
def test_obi_must_be_l0_plus_the_pinned_image(
    tmp_path: Path, changes: dict[str, object], problem: str
) -> None:
    _expect(tmp_path, problem, document=_with_obi(**changes))


def test_obi_needs_l0(tmp_path: Path) -> None:
    document = _with_obi(lock="L3/requirements.txt")
    del document["layers"]["L0"]
    _expect(tmp_path, "OBI: needs layer L0", document=document, locks={"L3": L3_PINS})


def test_obi_needs_a_runtime_it_can_instrument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(obi, "EXECUTABLES", {"node": "*node*"})
    _expect(tmp_path, "OBI is not set up for runtime 'python'", document=_with_obi())


# --- setup as data (ADR-0029) ---------------------------------------------------------------


def _with_l0(**changes: object) -> Doc:
    document = subject_document()
    document["layers"]["L0"].update(changes)
    return document


def test_a_layer_declares_its_start_and_bootstrap(tmp_path: Path) -> None:
    write_subject(tmp_path)
    subject = load_subject("example-sdk", tmp_path)
    l0, l3 = subject.layer("L0"), subject.layer("L3")
    bootstrap = (tmp_path / "example-sdk" / "L0" / "telemetry.py").resolve()
    assert (l0.start, l0.bootstrap) == ("python {entrypoint}", bootstrap)
    digest = hashlib.sha256(BOOTSTRAP_TEXT.encode()).hexdigest()
    assert l0.files == (SetupFile("subjects/example-sdk/L0/telemetry.py", digest),)
    assert (l3.start, l3.bootstrap, l3.files) == (
        "opentelemetry-instrument python {entrypoint}",
        None,
        (),
    )


def test_a_bootstrap_may_be_shared_by_the_runtimes_subjects(tmp_path: Path) -> None:
    shared = tmp_path / "_shared" / "python"
    shared.mkdir(parents=True)
    (shared / "telemetry.py").write_text(BOOTSTRAP_TEXT, "utf-8")
    write_subject(tmp_path, _with_l0(bootstrap="../_shared/python/telemetry.py"))
    layer = load_subject("example-sdk", tmp_path).layer("L0")
    assert [f.path for f in layer.files] == ["subjects/_shared/python/telemetry.py"]


def test_a_layer_may_declare_the_content_its_setup_file_records(tmp_path: Path) -> None:
    content = {
        "captured": True,
        "setting": "Settings(include_content=True)",
        "off": "Settings(include_content=False)",
    }
    write_subject(tmp_path, _with_l0(content=content))
    declared = load_subject("example-sdk", tmp_path).layer("L0").content
    assert declared == Content(
        captured=True,
        setting="Settings(include_content=True)",
        off="Settings(include_content=False)",
    )


def test_captured_content_declares_its_off_setting(tmp_path: Path) -> None:
    document = _with_l0(content={"captured": True, "setting": "Settings(include_content=True)"})
    _expect(tmp_path, "'off' is a required property", document=document)


def test_content_turned_off_by_variables_lists_them(tmp_path: Path) -> None:
    off = "A_HIDE=true and B_HIDE=true"
    missing = {"captured": True, "setting": "A_HIDE unset", "off": off}
    problem = "L0: content is turned off by variables, but off_env is missing"
    _expect(tmp_path / "missing", problem, document=_with_l0(content=missing))
    wrong = {**missing, "off_env": [{"name": "B_HIDE", "value": "1"}]}
    _expect(tmp_path / "wrong", "L0: off does not say B_HIDE=1", document=_with_l0(content=wrong))
    pairs = [{"name": "A_HIDE", "value": "true"}, {"name": "B_HIDE", "value": "true"}]
    write_subject(tmp_path / "good", _with_l0(content={**missing, "off_env": pairs}))
    declared = load_subject("example-sdk", tmp_path / "good").layer("L0").content
    assert declared is not None
    assert declared.off_env == (EnvSetting("A_HIDE", "true"), EnvSetting("B_HIDE", "true"))


def test_content_is_declared_only_for_a_setup_file(tmp_path: Path) -> None:
    document = subject_document()
    document["layers"]["L3"]["content"] = {"captured": False, "setting": "x"}
    _expect(tmp_path, "L3: content is declared, but there is no set-up file", document=document)


def test_every_layer_declares_its_start(tmp_path: Path) -> None:
    document = subject_document()
    del document["layers"]["L3"]["start"]
    _expect(tmp_path, "'start' is a required property", document=document)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"bootstrap": "../_shared/node/telemetry.py"}, "outside the subject directory"),
        ({"start": "python ./telemetry.py {entrypoint}"}, "python imports its bootstrap"),
        ({"start": "python3 {entrypoint}"}, "must run python once"),
        ({"start": "python {entrypoint} --verbose"}, "does not match"),
    ],
)
def test_a_setup_that_cannot_run_as_declared_is_refused(
    tmp_path: Path, changes: dict[str, object], problem: str
) -> None:
    _expect(tmp_path, problem, document=_with_l0(**changes))


START = '"start" = "node {entrypoint}"'


def _declare_node_bootstrap(root: Path, start: str) -> None:
    toml = root / "example-sdk" / "subject.toml"
    (root / "example-sdk" / "L0" / "telemetry.mjs").write_text("export {};\n", "utf-8")
    declared = f'"start" = "{start}", "bootstrap" = "L0/telemetry.mjs"'
    toml.write_text(toml.read_text("utf-8").replace(START, declared), "utf-8")


def test_a_node_start_must_preload_its_bootstrap(tmp_path: Path) -> None:
    _write_node_subject(tmp_path)
    _declare_node_bootstrap(tmp_path, "node {entrypoint}")
    with pytest.raises(CatalogueError, match="must load the bootstrap file and nothing else"):
        load_subject("example-sdk", tmp_path)


def test_a_node_bootstrap_is_preloaded(tmp_path: Path) -> None:
    _write_node_subject(tmp_path)
    _declare_node_bootstrap(tmp_path, "node --import ./telemetry.mjs {entrypoint}")
    layer = load_subject("example-sdk", tmp_path).layer("L0")
    assert [f.path for f in layer.files] == ["subjects/example-sdk/L0/telemetry.mjs"]


def test_a_bootstrap_file_must_exist(tmp_path: Path) -> None:
    write_subject(tmp_path)
    (tmp_path / "example-sdk" / "L0" / "telemetry.py").unlink()
    with pytest.raises(CatalogueError, match=r"L0: no bootstrap file L0/telemetry\.py"):
        load_subject("example-sdk", tmp_path)


@pytest.mark.parametrize("subject_id", subject_ids())
def test_every_layer_starts_as_its_kind_does(subject_id: str) -> None:
    """Zero-code layers start under their launcher with no bootstrap; every other in-process
    layer loads a bootstrap file that sets up the application's OpenTelemetry SDK. On Java the
    agent attaches to L0's application, whose pipeline a dependency starts (ADR-0032), so its
    L3-auto keeps L0's bootstrap; on the plain-Java pipeline a set-up class starts it, and the
    agent's L3-auto has none, as on Node.js (ADR-0032's 2026-12-14 amendment)."""
    subject = load_subject(subject_id)
    for layer in subject.layers.values():
        keeps = subject.runtime_name == "java" and subject.pipeline_name == "spring-boot"
        zero_code = (layer.id == "L3-auto" and not keeps) or (
            subject.runtime_name == "python" and layer.id == "L3"
        )
        assert (layer.bootstrap is None) == zero_code, layer.id
        if subject.runtime_name == "python" and zero_code:
            assert layer.start == "opentelemetry-instrument python {entrypoint}"
