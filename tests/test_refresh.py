"""The lock-refresh tool (ADR-0017): version rules, registry answers replayed from recordings,
and the edits of subject.toml, the layers' inputs and their restore. No network."""

import json
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import CATALOGUE_DIR, Subject, load_subject
from canitrace.refresh import (
    Declared,
    Drift,
    RefreshError,
    Registries,
    Resolution,
    apply_refresh,
    declared_packages,
    drift,
    resolve,
)
from canitrace.refresh import __main__ as cli
from canitrace.refresh.edit import (
    EditError,
    set_declared_versions,
    set_gradle_version,
    set_npm_dependency,
    set_requirement_pin,
)
from canitrace.refresh.registry import (
    Project,
    RegistryError,
    Release,
    Response,
    fetch_project,
    parse_npm,
    parse_pypi,
    pom_relocation,
)
from canitrace.refresh.versions import is_prerelease, version_key

FIXTURES = Path(__file__).parent / "fixtures" / "refresh"
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
WEEK = timedelta(days=7)


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def _recorded() -> dict[str, Response]:
    """Every recorded response by URL."""
    responses: dict[str, Response] = {}
    for path in sorted(FIXTURES.glob("*.json")):
        recorded = _fixture(path.name)
        if "body" in recorded:
            responses[recorded["url"]] = Response(json.dumps(recorded["body"]).encode())
        else:
            responses[recorded["metadata_url"]] = Response(recorded["metadata"].encode())
            for url, pom in recorded["poms"].items():
                responses[url] = Response(pom["text"].encode(), pom["headers"])
    return responses


class Replay:
    """A fetch that answers from recordings and counts what was asked."""

    def __init__(self, responses: Mapping[str, Response]) -> None:
        self.responses = dict(responses)
        self.asked: list[str] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> Response:
        self.asked.append(url)
        if url not in self.responses:
            raise RegistryError(f"{url}: not recorded")
        return self.responses[url]


# Versions


@pytest.mark.parametrize(
    ("ecosystem", "older", "newer"),
    [
        ("pypi", "3.65.0", "3.66.0"),
        ("pypi", "3.9.0", "3.10.0"),
        ("pypi", "0.66b3", "0.67b1"),
        ("pypi", "1.3b0", "1.3"),
        ("pypi", "1.3rc1", "1.3"),
        ("pypi", "1.3.dev1", "1.3a1"),
        ("pypi", "1.3", "1.3.post1"),
        ("pypi", "1.44.20", "1.44.21"),
        ("npm", "7.72.0", "7.76.0"),
        ("npm", "0.84.1", "0.302.0"),
        ("npm", "8.0.0-alpha.1", "8.0.0"),
        ("npm", "8.0.0-alpha.2", "8.0.0-beta.1"),
        ("npm", "8.0.0-alpha.2", "8.0.0-alpha.10"),
        ("maven", "2.33.0-alpha", "2.34.0-alpha"),
        ("maven", "2.34.0-alpha", "2.34.0"),
        ("maven", "5.2.0", "5.10.0"),
        ("maven", "2.1.0-M1", "2.1.0-RC1"),
        ("maven", "2.1.0-RC1", "2.1.0"),
        ("maven", "2.60.4", "2.61.1"),
    ],
)
def test_version_order(ecosystem: str, older: str, newer: str) -> None:
    before, after = version_key(ecosystem, older), version_key(ecosystem, newer)
    assert before is not None
    assert after is not None
    assert before < after


def test_equal_versions_compare_equal() -> None:
    assert version_key("pypi", "1.3") == version_key("pypi", "1.3.0")
    assert version_key("maven", "2.1") == version_key("maven", "2.1.0")


@pytest.mark.parametrize(
    ("ecosystem", "version", "expected"),
    [
        ("pypi", "0.67b1", True),
        ("pypi", "1.3b0", True),
        ("pypi", "2.0rc1", True),
        ("pypi", "1.0.dev3", True),
        ("pypi", "1.0.post1", False),
        ("pypi", "3.65.0", False),
        ("npm", "8.0.0-alpha.1", True),
        ("npm", "7.72.0", False),
        ("maven", "2.34.0-alpha", True),
        ("maven", "2.1.0-M1", True),
        ("maven", "2.1.0-RC1", True),
        ("maven", "1.0-SNAPSHOT", True),
        ("maven", "2.34.0", False),
        ("maven", "2.60.4", False),
    ],
)
def test_prerelease(ecosystem: str, version: str, expected: bool) -> None:
    assert is_prerelease(ecosystem, version) is expected


# Registries


def test_pypi_release_date_is_its_first_upload() -> None:
    project = fetch_project("pypi", "openai", Replay(_recorded()))
    releases = {r.version: r for r in project.releases}
    assert sorted(releases) == ["3.64.0", "3.65.0", "3.66.0", "3.71.0"]
    assert releases["3.66.0"].published == datetime(2026, 12, 7, 20, 10, 29, 642023, tzinfo=UTC)
    assert not releases["3.66.0"].yanked
    assert project.deprecated is None


def test_pypi_release_is_yanked_only_when_every_file_is() -> None:
    body = _fixture("pypi-openai.json")["body"]
    for entry in body["files"]:
        if "3.66.0" in entry["filename"]:
            entry["yanked"] = True
        if entry["filename"] == "openai-3.71.0.tar.gz":
            entry["yanked"] = "broken sdist"
    releases = {r.version: r for r in parse_pypi("openai", body).releases}
    assert releases["3.66.0"].yanked
    assert not releases["3.71.0"].yanked


@pytest.mark.parametrize("status", ["deprecated", "archived", "quarantined"])
def test_pypi_project_status_marks_the_project(status: str) -> None:
    body = _fixture("pypi-openai.json")["body"]
    body["project-status"] = {"status": status, "reason": "use another"}
    assert parse_pypi("openai", body).deprecated == f"PyPI marks it {status}: use another"


def test_npm_versions_times_and_latest_tag() -> None:
    project = fetch_project("npm", "openai", Replay(_recorded()))
    assert project.latest_tag == "7.76.0"
    published = {r.version: r.published for r in project.releases}
    assert published["7.73.0"] == datetime(2026, 12, 11, 20, 31, 18, 22000, tzinfo=UTC)


def test_npm_deprecated_latest_deprecates_the_package() -> None:
    body = _fixture("npm-openai.json")["body"]
    body["versions"]["7.76.0"]["deprecated"] = "moved to another package"
    project = parse_npm("openai", body)
    assert project.deprecated == "npm marks its latest version deprecated: moved to another package"


def test_maven_reads_poms_only_when_asked() -> None:
    replay = Replay(_recorded())
    name = "io.opentelemetry.instrumentation:opentelemetry-aws-sdk-2.2-autoconfigure"
    project = fetch_project("maven", name, replay)
    assert [r.version for r in project.releases] == ["2.33.0-alpha", "2.34.0-alpha"]
    assert len(replay.asked) == 1
    release = project.complete(project.releases[1])
    assert release.published == datetime(2026, 11, 18, 23, 50, 20, tzinfo=UTC)
    project.complete(project.releases[1])
    assert len(replay.asked) == 2


def test_pom_relocation() -> None:
    pom = (
        "<project><distributionManagement><relocation><groupId>org.new</groupId>"
        "<artifactId>thing</artifactId><message>renamed</message></relocation>"
        "</distributionManagement></project>"
    )
    assert pom_relocation(pom) == "relocated to org.new:thing (renamed)"
    assert pom_relocation("<project/>") is None


# Resolution


def _project(ecosystem: str, name: str) -> Project:
    return fetch_project(ecosystem, name, Replay(_recorded()))


def test_newest_release_outside_the_cooldown() -> None:
    project = _project("pypi", "openai")
    resolution = resolve(project, "3.65.0", NOW, WEEK)
    assert resolution.latest is not None
    assert resolution.latest.version == "3.66.0"
    assert resolution.held is not None
    assert resolution.held.version == "3.71.0"


def test_cooldown_is_configurable() -> None:
    project = _project("pypi", "openai")
    resolution = resolve(project, "3.65.0", NOW, timedelta(0))
    assert resolution.latest is not None
    assert resolution.latest.version == "3.71.0"
    assert resolution.held is None


def test_current_pin_resolves_to_nothing() -> None:
    project = _project("pypi", "openai")
    assert resolve(project, "3.71.0", NOW, timedelta(0)) == Resolution(None)


def test_yanked_releases_are_skipped() -> None:
    body = _fixture("pypi-openai.json")["body"]
    for entry in body["files"]:
        entry["yanked"] = "3.66.0" in entry["filename"] or entry["yanked"]
    resolution = resolve(parse_pypi("openai", body), "3.65.0", NOW, WEEK)
    assert resolution.latest is None
    assert "skipped 1 yanked release(s)" in resolution.notes


def test_a_yanked_pin_is_named() -> None:
    body = _fixture("pypi-openai.json")["body"]
    for entry in body["files"]:
        entry["yanked"] = "3.65.0" in entry["filename"] or entry["yanked"]
    resolution = resolve(parse_pypi("openai", body), "3.65.0", NOW, WEEK)
    assert "the pinned 3.65.0 is yanked" in resolution.notes


def test_deprecated_project_is_not_proposed() -> None:
    body = _fixture("pypi-openai.json")["body"]
    body["project-status"] = {"status": "deprecated"}
    resolution = resolve(parse_pypi("openai", body), "3.65.0", NOW, WEEK)
    assert resolution == Resolution(None, notes=("PyPI marks it deprecated",))


def test_deprecated_npm_version_is_skipped_and_named() -> None:
    body = _fixture("npm-openai.json")["body"]
    body["versions"]["7.73.0"]["deprecated"] = "broken build"
    # 7.76.0 is in a three-day cool-down; 7.73.0 would be next, but npm deprecates it.
    resolution = resolve(parse_npm("openai", body), "7.72.0", NOW, timedelta(days=3))
    assert resolution.latest is None
    assert resolution.held is not None
    assert resolution.held.version == "7.76.0"
    assert "skipped 7.73.0, deprecated: broken build" in resolution.notes


def test_prereleases_only_for_a_prerelease_pin() -> None:
    body = _fixture("npm-openai.json")["body"]
    body["versions"]["8.0.0-alpha.1"] = {"name": "openai", "version": "8.0.0-alpha.1"}
    body["time"]["8.0.0-alpha.1"] = "2026-12-01T00:00:00Z"
    project = parse_npm("openai", body)
    stable = resolve(project, "7.72.0", NOW, timedelta(days=3))
    assert stable.latest is not None
    assert stable.latest.version == "7.73.0"
    pre = resolve(project, "8.0.0-alpha.0", NOW, WEEK)
    assert pre.latest is not None
    assert pre.latest.version == "8.0.0-alpha.1"


def test_npm_stable_pin_stops_at_the_latest_tag() -> None:
    body = _fixture("npm-openai.json")["body"]
    body["versions"]["9.0.0"] = {"name": "openai", "version": "9.0.0"}
    body["time"]["9.0.0"] = "2026-12-01T00:00:00Z"
    resolution = resolve(parse_npm("openai", body), "7.72.0", NOW, timedelta(0))
    assert resolution.latest is not None
    assert resolution.latest.version == "7.76.0"


def test_python_prerelease_pin_moves_to_the_next_beta() -> None:
    project = _project("pypi", "opentelemetry-distro")
    resolution = resolve(project, "0.66b3", NOW, WEEK)
    assert resolution.latest is not None
    assert resolution.latest.version == "0.67b1"


def test_maven_alpha_pin_with_dates_from_poms() -> None:
    name = "io.opentelemetry.instrumentation:opentelemetry-aws-sdk-2.2-autoconfigure"
    project = _project("maven", name)
    resolution = resolve(project, "2.33.0-alpha", NOW, WEEK)
    assert resolution.latest is not None
    assert resolution.latest.version == "2.34.0-alpha"
    assert resolution.latest.published == datetime(2026, 11, 18, 23, 50, 20, tzinfo=UTC)


def test_maven_relocated_release_is_skipped() -> None:
    name = "io.opentelemetry.instrumentation:opentelemetry-aws-sdk-2.2-autoconfigure"
    responses = _recorded()
    url = next(u for u in responses if u.endswith("2.34.0-alpha.pom"))
    responses[url] = Response(
        b"<project><relocation><artifactId>other</artifactId></relocation></project>",
        responses[url].headers,
    )
    project = fetch_project("maven", name, Replay(responses))
    resolution = resolve(project, "2.33.0-alpha", NOW, WEEK)
    assert resolution.latest is None
    assert "skipped 2.34.0-alpha, deprecated: relocated to other" in resolution.notes


# Roles


def _roles(subject_id: str) -> dict[str, Declared]:
    return {p.name: p for p in declared_packages(load_subject(subject_id))}


def test_python_roles() -> None:
    roles = _roles("openai-python")
    assert roles["openai"].role == "subject"
    assert roles["opentelemetry-instrumentation-genai-openai"].role == "layer"
    assert roles["opentelemetry-instrumentation-genai-openai"].moved_in == ("L3",)
    # Released with L0's SDK: L3's distro is paired, L3-auto's is bootstrap's.
    assert roles["opentelemetry-distro"].role == "paired"
    assert roles["opentelemetry-distro"].layers == ("L3", "L3-auto")
    assert roles["opentelemetry-distro"].moved_in == ()
    assert roles["opentelemetry-instrumentation-openai-v2"].role == "bundle"
    assert roles["opentelemetry-sdk"].role == "pipeline"
    assert "otel/ebpf-instrument" not in roles


def test_node_and_java_roles() -> None:
    node = _roles("openai-node")
    assert node["@opentelemetry/auto-instrumentations-node"].role == "layer"
    assert node["@opentelemetry/sdk-node"].role == "pipeline"
    java = _roles("bedrock-java")
    assert java["software.amazon.awssdk:bedrockruntime"].role == "subject"
    assert java["io.opentelemetry.javaagent:opentelemetry-javaagent"].moved_in == ("L3-auto",)
    assert java["io.opentelemetry:opentelemetry-exporter-otlp"].role == "pipeline"


def test_drift_reports_registry_errors_per_package() -> None:
    # No cool-down: the newest recorded release is ahead of whatever openai-python pins.
    found = drift(
        [load_subject("openai-python")], Registries(Replay(_recorded())), NOW, timedelta(0)
    )
    by_name = {d.package.name: d for d in found}
    assert by_name["openai"].proposed
    assert by_name["openai"].latest is not None
    assert by_name["openai"].latest.version == "3.71.0"
    assert by_name["opentelemetry-sdk"].error is not None
    assert not by_name["opentelemetry-distro"].behind


# Edits


def test_set_declared_versions_changes_only_the_named_lines() -> None:
    text = (CATALOGUE_DIR / "openai-python" / "subject.toml").read_text("utf-8")
    old = load_subject("openai-python").package.version
    distro = next(
        p.version
        for p in load_subject("openai-python").layers["L3"].packages
        if p.name == "opentelemetry-distro"
    )
    new = set_declared_versions(
        text, {(None, "openai"): "9.9.9", ("L3", "opentelemetry-distro"): "9.9b9"}
    )
    changed = [(a, b) for a, b in zip(text.splitlines(), new.splitlines(), strict=True) if a != b]
    assert changed == [
        (
            f'package = {{ ecosystem = "pypi", name = "openai", version = "{old}" }}',
            'package = { ecosystem = "pypi", name = "openai", version = "9.9.9" }',
        ),
        (
            f'  {{ ecosystem = "pypi", name = "opentelemetry-distro", version = "{distro}" }},',
            '  { ecosystem = "pypi", name = "opentelemetry-distro", version = "9.9b9" },',
        ),
    ]


def test_set_declared_versions_refuses_an_unknown_declaration() -> None:
    text = (CATALOGUE_DIR / "openai-python" / "subject.toml").read_text("utf-8")
    with pytest.raises(EditError, match="L2: openai"):
        set_declared_versions(text, {("L2", "openai"): "1"})


def test_requirement_pin() -> None:
    text = "# openai==1.0 in a comment\n-r ../L0/requirements.in\nOpenAI==3.65.0  # pin\nx==1\n"
    assert set_requirement_pin(text, "openai", "3.66.0") == (
        "# openai==1.0 in a comment\n-r ../L0/requirements.in\nOpenAI==3.66.0  # pin\nx==1\n",
        True,
    )
    assert set_requirement_pin(text, "missing", "1") == (text, False)
    extras = "pydantic-ai-slim[openai]==2.79.0\n"
    assert set_requirement_pin(extras, "pydantic-ai-slim", "2.80.0") == (
        "pydantic-ai-slim[openai]==2.80.0\n",
        True,
    )


def test_npm_dependency() -> None:
    text = (CATALOGUE_DIR / "openai-node" / "L3" / "package.json").read_text("utf-8")
    new, found = set_npm_dependency(text, "@opentelemetry/instrumentation-openai", "0.25.0")
    assert found
    assert json.loads(new)["dependencies"]["@opentelemetry/instrumentation-openai"] == "0.25.0"
    assert json.loads(new)["dependencies"]["openai"] == "7.72.0"
    assert set_npm_dependency(text, "@opentelemetry/missing", "1")[1] is False


def test_gradle_direct_and_bom_versions() -> None:
    direct = (CATALOGUE_DIR / "openai-java" / "L0" / "build.gradle.kts").read_text("utf-8")
    new, found = set_gradle_version(direct, "com.openai:openai-java", "5.2.0", "5.6.0")
    assert found
    assert 'implementation("com.openai:openai-java:5.6.0")' in new
    bom = (CATALOGUE_DIR / "bedrock-java" / "L0" / "build.gradle.kts").read_text("utf-8")
    new, found = set_gradle_version(
        bom, "software.amazon.awssdk:bedrockruntime", "2.60.4", "2.61.1"
    )
    assert found
    assert 'platform("software.amazon.awssdk:bom:2.61.1")' in new
    assert 'platform("io.opentelemetry:opentelemetry-bom:1.68.0")' in new
    assert set_gradle_version(bom, "org.example:thing", "2.60.4", "3")[1] is False


# Applying a refresh, with the lock step replaced


OLD = load_subject("openai-python").package.version
"""What openai-python pins today; the apply tests move it to ``NEW`` in a copy."""
NEW = "9.9.9"


@pytest.fixture
def catalogue(tmp_path: Path) -> Path:
    root = tmp_path / "subjects"
    for name in ("_shared", "openai-python", "openai-node", "bedrock-java"):
        shutil.copytree(CATALOGUE_DIR / name, root / name)
    return root


def _proposal(subject: Subject, name: str, version: str) -> Drift:
    package = next(p for p in declared_packages(subject) if p.name == name)
    return Drift(subject.id, package, Resolution(Release(version, NOW - WEEK)))


def _files(directory: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


class MoveInLocks:
    """A lock step that rewrites one pin in every layer's lock and records its bootstrap flag."""

    def __init__(self, old: str, new: str) -> None:
        self.old, self.new = old, new
        self.calls: list[bool] = []

    def __call__(self, subject: Subject, root: Path, run_bootstrap: bool) -> None:
        self.calls.append(run_bootstrap)
        for layer in subject.layers.values():
            lock = root / subject.id / layer.lock.relative_to(subject.directory)
            lock.write_text(lock.read_text("utf-8").replace(self.old, self.new), "utf-8")


def test_apply_moves_inputs_locks_and_declarations(catalogue: Path) -> None:
    subject = load_subject("openai-python", catalogue)
    refresher = MoveInLocks(f"openai=={OLD}", f"openai=={NEW}")
    outcome = apply_refresh(
        subject,
        [_proposal(subject, "openai", NEW)],
        root=catalogue,
        lock_refresher=refresher,
    )
    assert outcome.error is None
    assert outcome.moved == {"package: openai": (OLD, NEW)}
    assert f"openai=={NEW}\n" in (catalogue / "openai-python/L0/requirements.in").read_text()
    assert load_subject("openai-python", catalogue).package.version == NEW
    # The subject's own package changes L0, so L3-auto's bootstrap list is regenerated.
    assert refresher.calls == [True]


def test_layer_only_move_skips_the_bootstrap(catalogue: Path) -> None:
    subject = load_subject("openai-python", catalogue)
    name = "opentelemetry-instrumentation-genai-openai"
    refresher = MoveInLocks(f"{name}==1.3b0", f"{name}==1.4b0")
    outcome = apply_refresh(
        subject, [_proposal(subject, name, "1.4b0")], root=catalogue, lock_refresher=refresher
    )
    assert outcome.error is None
    assert outcome.moved == {f"L3: {name}": ("1.3b0", "1.4b0")}
    assert refresher.calls == [False]
    assert f"{name}==1.4b0\n" in (catalogue / "openai-python/L3/requirements.in").read_text()


def test_failed_lock_refresh_restores_the_subject(catalogue: Path) -> None:
    subject = load_subject("openai-python", catalogue)
    before = _files(catalogue / "openai-python")

    def failing(subject: Subject, root: Path, run_bootstrap: bool) -> None:
        (root / subject.id / "L0" / "stray.txt").write_text("x")
        raise RefreshError("uv pip compile failed: no solution")

    outcome = apply_refresh(
        subject, [_proposal(subject, "openai", NEW)], root=catalogue, lock_refresher=failing
    )
    assert outcome.error == "uv pip compile failed: no solution"
    assert _files(catalogue / "openai-python") == before


def test_refresh_that_breaks_the_catalogue_is_restored(catalogue: Path) -> None:
    subject = load_subject("openai-python", catalogue)
    before = _files(catalogue / "openai-python")

    def l0_only(subject: Subject, root: Path, run_bootstrap: bool) -> None:
        lock = root / subject.id / "L0" / "requirements.txt"
        lock.write_text(lock.read_text().replace(f"openai=={OLD}", f"openai=={NEW}"))

    outcome = apply_refresh(
        subject, [_proposal(subject, "openai", NEW)], root=catalogue, lock_refresher=l0_only
    )
    assert outcome.error is not None
    assert outcome.error.startswith("the refreshed subject does not load")
    assert _files(catalogue / "openai-python") == before


@pytest.mark.parametrize(
    ("subject_id", "name", "version", "old", "new", "manifest"),
    [
        (
            "openai-node",
            "openai",
            "7.73.0",
            '"openai": "7.72.0"',
            '"openai": "7.73.0"',
            "package.json",
        ),
        (
            "bedrock-java",
            "software.amazon.awssdk:bedrockruntime",
            "2.61.1",
            "awssdk:bom:2.60.4",
            "awssdk:bom:2.61.1",
            "build.gradle.kts",
        ),
    ],
)
def test_subject_package_moves_in_every_layer(
    catalogue: Path, subject_id: str, name: str, version: str, old: str, new: str, manifest: str
) -> None:
    subject = load_subject(subject_id, catalogue)
    seen: dict[str, str] = {}

    def record(subject: Subject, root: Path, run_bootstrap: bool) -> None:
        for layer in subject.layers:
            if layer != "OBI":
                seen[layer] = (root / subject.id / layer / manifest).read_text("utf-8")
        raise RefreshError("Docker is not run in tests")

    outcome = apply_refresh(
        subject, [_proposal(subject, name, version)], root=catalogue, lock_refresher=record
    )
    assert outcome.error == "Docker is not run in tests"
    assert seen
    assert all(new in text and old not in text for text in seen.values())


# The command line


def test_check_prints_json_and_writes_the_issue_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "Registries", lambda: Registries(Replay(_recorded())))
    body = tmp_path / "issue.md"
    status = cli.main(
        ["openai-python", "--check", "--json", "--cooldown-days", "0", "--issue-body", str(body)]
    )
    document = json.loads(capsys.readouterr().out)
    assert status == 2  # the pipeline packages were not recorded
    assert document["cooldown_days"] == 0
    [subject] = document["subjects"]
    openai = next(p for p in subject["packages"] if p["name"] == "openai")
    assert openai["pinned"] == OLD
    assert openai["latest"]["version"] == "3.71.0"
    assert openai["held"] is None
    assert openai["proposed"] is True
    text = body.read_text("utf-8")
    assert f"| openai-python | `openai` | subject | package | {OLD} | 3.71.0 | 2026-12-16 |" in text
    assert text.rstrip().endswith(f"- [ ] {cli.MONTHLY_ITEM}")


def test_issue_body_without_drift_still_ends_with_the_monthly_item() -> None:
    package = Declared("pypi", "openai", "3.71.0", "subject", ("package",))
    text = cli.issue_body([Drift("openai-python", package, Resolution(None))], NOW, 7)
    assert "No subject is behind." in text
    assert "### Monthly, December 2026" in text
    assert text.rstrip().endswith(f"- [ ] {cli.MONTHLY_ITEM}")


def test_issue_body_needs_check() -> None:
    with pytest.raises(SystemExit):
        cli.main(["--issue-body", "x.md"])


# Pins inside the cool-down


def _too_new_drift() -> Drift:
    package = Declared("pypi", "openai", "3.71.0", "subject", ("package",))
    return Drift("openai-python", package, resolve(_project("pypi", "openai"), "3.71.0", NOW, WEEK))


def test_pin_inside_the_cooldown_is_too_new() -> None:
    resolution = resolve(_project("pypi", "openai"), "3.71.0", NOW, WEEK)
    assert resolution.latest is None
    assert resolution.too_new is not None
    assert resolution.too_new.version == "3.71.0"
    assert _too_new_drift().too_new


def test_pin_outside_the_cooldown_is_not_too_new() -> None:
    project = _project("pypi", "openai")
    assert resolve(project, "3.65.0", NOW, WEEK).too_new is None
    assert resolve(project, "3.71.0", NOW, timedelta(0)).too_new is None


def test_too_new_pin_is_reported_and_fails_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = [_too_new_drift()]
    assert "[too_new]" in cli.format_text(found, 7)
    document = cli.document(found, NOW, 7)
    assert document["summary"]["too_new"] == 1  # type: ignore[index]
    assert document["subjects"][0]["packages"][0]["too_new"] is True  # type: ignore[index]
    assert "too_new" in cli.issue_body(found, NOW, 7)

    def drift(*_args: object, **_kwargs: object) -> list[cli.Drift]:
        return found

    monkeypatch.setattr(cli, "drift", drift)
    monkeypatch.setattr(cli, "Registries", lambda: None)
    assert cli.main(["openai-python", "--check"]) == 1
    assert cli.main(["openai-python"]) == 0
    capsys.readouterr()
