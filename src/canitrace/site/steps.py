"""A recipe as numbered steps on a subject page (ADR-0027, level 2): install, configure, add the
set-up file, start, and for OBI the sidecar. Caveats sit in the step they concern.

Everything shown comes from the recipe document (``canitrace.site.recipe``), escaped. Pages write
``app.py`` or ``app.js`` where the document has ``{entrypoint}``; values the sandbox chose for the
user (the service name) and wiring the user supplies (the endpoint) read "yours".
"""

import json
import re
from typing import Any, cast

from canitrace.runner import launcher, obi
from canitrace.site.icons import icon
from canitrace.site.markup import code, esc
from canitrace.site.recipe import ENTRY_FILES

Doc = dict[str, Any]

_PLAIN = re.compile(r"^[A-Za-z][A-Za-z0-9_./-]*$")
_YAML_WORDS = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n"})


def _scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if value is None:
        return "null"
    if isinstance(value, dict):
        return "{}"
    if isinstance(value, list):
        return "[]"
    text = str(value)
    plain = _PLAIN.match(text) and text.lower() not in _YAML_WORDS
    return text if plain else json.dumps(text)


def _nested(value: object) -> list[object] | dict[str, object] | None:
    """The value as a non-empty list or mapping, or None for a scalar or an empty one."""
    if isinstance(value, dict) and value:
        return cast(dict[str, object], value)
    if isinstance(value, list) and value:
        return cast(list[object], value)
    return None


def yaml_lines(value: object, depth: int = 0) -> list[str]:
    """Block-style YAML for JSON-shaped data: keys in their order, strings quoted when needed."""
    pad = "  " * depth
    lines: list[str] = []
    nested = _nested(value)
    if isinstance(nested, dict):
        for key, item in nested.items():
            inner = _nested(item)
            if inner is None:
                lines.append(f"{pad}{key}: {_scalar(item)}")
            else:
                lines.append(f"{pad}{key}:")
                lines += yaml_lines(inner, depth + 1)
    elif isinstance(nested, list):
        for item in nested:
            inner = _nested(item)
            if inner is None:
                lines.append(f"{pad}- {_scalar(item)}")
            else:
                found = yaml_lines(inner, depth + 1)
                lines.append(f"{pad}- {found[0].lstrip()}")
                lines += found[1:]
    else:
        lines.append(f"{pad}{_scalar(value)}")
    return lines


def _command(text: str, runtime: str) -> str:
    return text.replace(launcher.ENTRYPOINT, ENTRY_FILES.get(runtime, "app"))


def _step(glyph: str, heading: str, body: str) -> str:
    return f"<li><div><h3>{icon(glyph)}{heading}</h3>\n{body}</div></li>"


def _pre(text: str) -> str:
    return f"<pre><code>{esc(text)}</code></pre>\n"


def _install_command(install: Doc) -> str:
    if install["ecosystem"] == "maven":
        return install["command"]
    head, _, rest = install["command"].partition(" install ")
    words = rest.split(" ")
    flags = [w for w in words if w.startswith("--")]
    pins = [w for w in words if not w.startswith("--")]
    return " \\\n    ".join([" ".join([head, "install", *flags]), *pins])


def _install(recipe: Doc) -> str:
    install = recipe["install"]
    requires = install["requires"]
    where = " (Gradle dependencies)" if install["ecosystem"] == "maven" else ""
    body = _pre(_install_command(install)) + (
        f'<p class="small muted">Exact versions as measured{where}, next to '
        f"{code(requires['name'])} {esc(requires['version'])}. "
        f"Full lock: {code(install['lock']['path'])}</p>"
    )
    brought = [p for p in install["packages"] if p.get("transitive")]
    if brought:
        listed = ", ".join(code(p["name"]) for p in brought)
        body += (
            f'<p class="small muted">Pinned as well, though the layer\'s packages bring them '
            f"in: {listed}. Their versions decide the telemetry.</p>"
        )
    apps = [p for p in install["packages"] if p["role"] == "app"]
    if apps:
        listed = ", ".join(f"{code(p['name'])} {esc(p['version'])}" for p in apps)
        body += f'<p class="small muted">The measured application also had {listed}.</p>'
    for pre in (c["text"] for c in recipe["caveats"] if c["kind"] == "pre-release"):
        body += f'<p class="note"><b>Pre-release.</b> {esc(pre.partition(": ")[2])}</p>'
    return _step("install", "Install", body)


def _configure(recipe: Doc) -> str:
    rows: list[str] = []
    for variable in recipe["env"]:
        if variable["substitute"] or variable["value"] is None:
            value = '<span class="muted">yours</span>'
        else:
            value = code(variable["value"])
        rows.append(
            f'<tr><th scope="row">{code(variable["name"])}</th><td>{value}</td>'
            f'<td class="muted">{esc(variable.get("note", ""))}</td></tr>'
        )
    table = (
        '<table class="env"><caption class="sr">Environment variables</caption>'
        '<thead><tr><th scope="col">Variable</th><th scope="col">Value</th>'
        f'<th scope="col">What it does</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )
    return _step("configure", "Configure", table)


def _bootstrap(recipe: Doc) -> str:
    found = recipe["bootstrap"]
    if not found["needed"]:
        return ""
    return _step(
        "file",
        f"Add {code(found['file'])}",
        f'<p class="small muted">{esc(found["place"])}</p>\n' + _pre(found["content"].rstrip("\n")),
    )


def _start(recipe: Doc, runtime: str) -> str:
    start = recipe["start"]
    app = start["app"] if start["kind"] == "sidecar" else start
    command = _command(app["command"], runtime)
    replaces = _command(app["replaces"], runtime)
    note = "As before." if command == replaces else f"instead of {code(replaces)}."
    if not recipe["bootstrap"]["needed"]:
        note += f" {esc(recipe['bootstrap']['reason'])}"
    body = _pre(command) + f'<p class="small muted">{note}</p>'
    if runtime == "node" and "--import" in command:
        body += (
            '<p class="note"><b>Next.js edge routes.</b> <code>--import</code> loads the set-up '
            "into the Node.js process only. Routes with <code>export const runtime = "
            '"edge"</code> run in the Edge runtime, which the OpenTelemetry Node.js SDK does not '
            "support, so their calls are not covered. Remove that line to run the route on "
            "Node.js, or use Next.js's own instrumentation hook.</p>"
        )
    return _step("start", "Start", body)


def _sidecar(recipe: Doc) -> str:
    start = recipe["start"]
    if start["kind"] != "sidecar":
        return ""
    capabilities = ", ".join(start["capabilities"])
    endpoints = " and ".join(code(k) for k in obi.WIRING_KEYS)
    text = f"# image\n{start['image']}\n\n# config.yaml\n" + "\n".join(yaml_lines(start["config"]))
    body = (
        '<p class="note"><b>Linux only, privileged.</b> A container next to your application '
        f"that shares its PID namespace and has the capabilities {esc(capabilities)}. You change "
        "the deployment; your code stays as it is.</p>\n"
        + _pre(text)
        + f'<p class="small muted">Add your collector\'s address as {endpoints}.</p>'
    )
    return _step("sidecar", "Run OBI next to it", body)


def steps(recipe: Doc, runtime: str) -> str:
    """The recipe's steps as an ordered list."""
    items = [
        _install(recipe),
        _configure(recipe),
        _bootstrap(recipe),
        _start(recipe, runtime),
        _sidecar(recipe),
    ]
    return f'<ol class="steps">{"".join(i for i in items if i)}</ol>\n'
