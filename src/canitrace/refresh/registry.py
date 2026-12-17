"""What the three registries publish about a package, read from their public APIs (ADR-0017).

- PyPI: the JSON form of the simple index (PEP 691, with PEP 700's upload times and PEP 792's
  project status), one document per project: every file with its upload time and yanked flag.
  A release's date is its first upload; a release is yanked when every file of it is.
- npm: the registry's package document: every version (with ``deprecated`` when npm marks it),
  its publish time and the ``latest`` dist-tag. A package is deprecated when its latest version
  is.
- Maven Central: the artifact's ``maven-metadata.xml`` for the versions, and a version's POM for
  its date (``Last-Modified``) and relocation, which is how Maven marks a moved artifact. POMs
  are only read for versions newer than the pin, newest first, as the resolution asks for them.

Parsing is separate from fetching, so tests replay recorded responses without the network.
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

USER_AGENT = "canitrace-refresh"
TIMEOUT = 30
PYPI_SIMPLE = "https://pypi.org/simple/{name}/"
PYPI_ACCEPT = "application/vnd.pypi.simple.v1+json"
NPM_REGISTRY = "https://registry.npmjs.org/{name}"
MAVEN_CENTRAL = "https://repo1.maven.org/maven2/{path}"
PYPI_INACTIVE = ("archived", "deprecated", "quarantined")
"""PEP 792 project statuses that say not to start using a project."""


class RegistryError(RuntimeError):
    """A registry could not be read or answered something unexpected."""


@dataclass(frozen=True)
class Response:
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict[str, str])
    """Header names in lower case."""


Fetch = Callable[[str, Mapping[str, str]], Response]
"""GETs a URL with the given request headers."""


def http_fetch(url: str, headers: Mapping[str, str]) -> Response:
    """A GET with urllib, retried twice on errors that may pass."""
    if not url.startswith("https://"):
        raise RegistryError(f"not an https URL: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})  # noqa: S310 (https, a registry)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310 (https, a registry)
                return Response(answer.read(), {k.lower(): v for k, v in answer.headers.items()})
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise RegistryError(f"{url}: not found") from error
            if error.code < 500 or attempt == 2:
                raise RegistryError(f"{url}: HTTP {error.code}") from error
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt == 2:
                raise RegistryError(f"{url}: {error}") from error
        time.sleep(2 * (attempt + 1))
    raise RegistryError(f"{url}: no answer")  # pragma: no cover (the loop returns or raises)


@dataclass(frozen=True)
class Release:
    version: str
    published: datetime | None = None
    yanked: bool = False
    deprecated: str | None = None
    """Why the registry marks this release deprecated (or relocated), if it does."""


@dataclass
class Project:
    ecosystem: str
    name: str
    releases: list[Release]
    deprecated: str | None = None
    """Why the registry marks the whole project deprecated, archived or moved, if it does."""
    latest_tag: str | None = None
    """npm's ``latest`` dist-tag: npm's own answer to what a plain install gets."""
    details: Callable[[Release], Release] | None = None
    """Completes a release whose date is not in the listing (Maven: from its POM)."""
    _completed: dict[str, Release] = field(default_factory=dict[str, Release])

    def complete(self, release: Release) -> Release:
        if self.details is None or release.published is not None:
            return release
        if release.version not in self._completed:
            self._completed[release.version] = self.details(release)
        return self._completed[release.version]


def _timestamp(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _file_version(filename: str) -> str | None:
    """The version in a wheel's or source distribution's file name."""
    if filename.endswith(".whl"):
        parts = filename[: -len(".whl")].split("-")
        return parts[1] if len(parts) >= 5 else None
    for suffix in (".tar.gz", ".zip", ".tar.bz2", ".tgz"):
        if filename.endswith(suffix):
            stem = filename[: -len(suffix)]
            return stem.rsplit("-", 1)[1] if "-" in stem else None
    return None


def _normalised_version(version: str) -> str:
    return version.lower().replace("_", "-")


def parse_pypi(name: str, document: Mapping[str, Any]) -> Project:
    """A project from its PEP 691 JSON simple-index page."""
    uploads: dict[str, list[datetime]] = {}
    yanked: dict[str, list[bool]] = {}
    known = {_normalised_version(v): v for v in document.get("versions", [])}
    for entry in document.get("files", []):
        found = _file_version(str(entry.get("filename", "")))
        version = known.get(_normalised_version(found)) if found else None
        if version is None:
            continue
        if entry.get("upload-time"):
            uploads.setdefault(version, []).append(_timestamp(str(entry["upload-time"])))
        yanked.setdefault(version, []).append(bool(entry.get("yanked")))
    releases = [
        Release(
            version,
            min(uploads[version]) if uploads.get(version) else None,
            yanked=bool(yanked.get(version)) and all(yanked[version]),
        )
        for version in document.get("versions", [])
        if version in yanked
    ]
    status: Mapping[str, Any] = document.get("project-status") or {}
    deprecated = None
    if status.get("status") in PYPI_INACTIVE:
        reason = str(status.get("reason") or "")
        deprecated = f"PyPI marks it {status['status']}" + (f": {reason}" if reason else "")
    return Project("pypi", name, releases, deprecated=deprecated)


def parse_npm(name: str, document: Mapping[str, Any]) -> Project:
    """A package from the npm registry's package document."""
    times: Mapping[str, str] = document.get("time", {})
    versions: Mapping[str, Mapping[str, Any]] = document.get("versions", {})
    releases = [
        Release(
            version,
            _timestamp(times[version]) if version in times else None,
            deprecated=str(manifest["deprecated"]) if manifest.get("deprecated") else None,
        )
        for version, manifest in versions.items()
    ]
    latest = document.get("dist-tags", {}).get("latest")
    deprecated = None
    if latest in versions and versions[latest].get("deprecated"):
        deprecated = f"npm marks its latest version deprecated: {versions[latest]['deprecated']}"
    return Project("npm", name, releases, deprecated=deprecated, latest_tag=latest)


def parse_maven_metadata(name: str, text: str) -> Project:
    """An artifact's versions from its ``maven-metadata.xml``; dates come later, from POMs."""
    root = ElementTree.fromstring(text)  # noqa: S314 (Maven Central's metadata, no entities)
    listed = root.find("versioning/versions")
    elements = listed.iter("version") if listed is not None else root.iter("version")
    versions = dict.fromkeys(v.text.strip() for v in elements if v.text and v.text.strip())
    return Project("maven", name, [Release(v) for v in versions])


def pom_relocation(text: str) -> str | None:
    """Where a POM's ``distributionManagement`` relocates the artifact to, if it does."""
    match = re.search(r"<relocation>(.*?)</relocation>", text, re.DOTALL)
    if match is None:
        return None
    parts = {
        tag: value.strip()
        for tag, value in re.findall(r"<(groupId|artifactId|version|message)>(.*?)</\1>", match[1])
    }
    target = ":".join(parts[k] for k in ("groupId", "artifactId", "version") if k in parts)
    message = parts.get("message")
    return "relocated" + (f" to {target}" if target else "") + (f" ({message})" if message else "")


def maven_path(name: str) -> str:
    group, artifact = name.split(":", 1)
    return f"{group.replace('.', '/')}/{artifact}"


def fetch_project(ecosystem: str, name: str, fetch: Fetch = http_fetch) -> Project:
    """What the registry publishes about ``name`` today."""
    if ecosystem == "pypi":
        url = PYPI_SIMPLE.format(name=urllib.parse.quote(name))
        response = fetch(url, {"Accept": PYPI_ACCEPT})
        return parse_pypi(name, json.loads(response.body))
    if ecosystem == "npm":
        url = NPM_REGISTRY.format(name=urllib.parse.quote(name, safe="@"))
        response = fetch(url, {"Accept": "application/json"})
        return parse_npm(name, json.loads(response.body))
    if ecosystem == "maven":
        base = MAVEN_CENTRAL.format(path=maven_path(name))
        response = fetch(f"{base}/maven-metadata.xml", {})
        project = parse_maven_metadata(name, response.body.decode("utf-8"))
        artifact = name.split(":", 1)[1]

        def details(release: Release) -> Release:
            pom = fetch(f"{base}/{release.version}/{artifact}-{release.version}.pom", {})
            modified = pom.headers.get("last-modified")
            published = parsedate_to_datetime(modified) if modified else None
            return replace(
                release,
                published=published,
                deprecated=pom_relocation(pom.body.decode("utf-8", "replace")),
            )

        project.details = details
        return project
    raise RegistryError(f"no registry for ecosystem {ecosystem!r}")
