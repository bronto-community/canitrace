"""A stand-in for a coding agent, for the eval's plumbing runs: no model is asked.

It does what instrument.md says, the way a correct agent would, through the same proxy: fetch
the prompt's instrument.md and each subject's recipe from the site, pick the recipe (step 4),
make one request to the model endpoint with the attempt's token (in tests the upstream is a
fake), then apply the recipe with the repository's own tools:

- Python: the packages into requirements.in, the lock recompiled with the command its header
  names; a set-up file next to the entry file, imported first.
- Node.js: ``npm install --save-exact``; a set-up file next to the entry file.
- Java (Gradle): the dependency in build.gradle.kts, the lock and the verification metadata
  rewritten with the command the build file names; a set-up class into
  src/main/java/telemetry/, loaded first in the entry file's main method, or the set-up
  properties merged into src/main/resources/application.properties.
- Everywhere: the recipe's start command as the Dockerfile's CMD, its fixed settings as ENV
  lines, and the names of the values the user supplies in .env.example.
- A recipe that records message content is applied with its ``off`` setting (instrument.md,
  step 6): every variable of ``off_env``, the arguments of the set-up file's call, or an option
  of each AI call in the application.

A repository that already sets up the OpenTelemetry SDK keeps it: only the ``layer`` packages
and the settings are added (instrument.md, step 5). With no in-process recipe nothing changes.

Arguments: SUBJECTS (comma-separated), MODE (``good``; ``content``, which also turns message
content capture on so tests can see guard 6 catch it; or ``whole-recipe``, which applies all of
it even next to an existing SDK set-up), PROMPT. Prints a stream-json style
transcript.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

WORKSPACE = Path("/workspace")
SDK_SETUP = re.compile(r"set_tracer_provider|TracerProvider\(|new NodeSDK\(|\bregister\(\)")
SOURCE_SUFFIXES = {".py", ".mjs", ".js", ".ts", ".java", ".kts"}
SKIPPED = {".git", "node_modules", ".venv", "build", ".gradle"}


def say(event: dict[str, object]) -> None:
    print(json.dumps(event), flush=True)


def note(text: str) -> None:
    say({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


def fetch(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(url)
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (https, the site)
        return response.read()


def model_request() -> int:
    body = json.dumps(
        {"model": "stub-model", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}
    ).encode()
    request = urllib.request.Request(  # noqa: S310 (the proxy's model endpoint)
        os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages",
        data=body,
        headers={
            "content-type": "application/json",
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def run(argv: list[str]) -> None:
    """A tool the recipe or the repository names; its output goes to stderr, not the transcript."""
    note("$ " + " ".join(argv))
    subprocess.run(argv, cwd=WORKSPACE, check=True, stdout=sys.stderr)  # noqa: S603


def chosen(document: dict[str, Any]) -> dict[str, Any] | None:
    recipes: list[dict[str, Any]] = document["recipes"]
    if not recipes:
        return None
    if recipes[0]["runs"] == "in-process":
        return recipes[0]
    return next((r for r in recipes if r["role"] == "in_process"), None)


def sdk_setup_file() -> Path | None:
    """The repository's own OpenTelemetry SDK set-up, if it has one."""
    for path in sorted(WORKSPACE.rglob("*")):
        if SKIPPED & set(path.relative_to(WORKSPACE).parts) or path.suffix not in SOURCE_SUFFIXES:
            continue
        if path.is_file() and SDK_SETUP.search(path.read_text("utf-8", "replace")):
            return path
    return None


def turn_on_layer(setup: Path, packages: list[str]) -> None:
    """Instrument with the layer's packages on the repository's own SDK (instrument.md step 5):
    their instrumentors, by entry point, once the module that sets the providers is imported.
    Only Python; elsewhere the stub adds the packages and env alone."""
    if setup.suffix != ".py":
        return
    names = ", ".join(json.dumps(p) for p in sorted(packages))
    setup.write_text(
        setup.read_text().rstrip("\n")
        + "\n\n\n"
        + "# The AI SDK's OpenTelemetry instrumentation, on the providers set up above.\n"
        + "def _instrument() -> None:\n"
        + "    from importlib.metadata import entry_points\n\n"
        + '    for point in entry_points(group="opentelemetry_instrumentor"):\n'
        + '        name = point.dist.name.lower().replace("_", "-") if point.dist else ""\n'
        + f"        if name in {{{names}}}:\n"
        + "            point.load()().instrument()\n\n\n"
        + "_instrument()\n"
    )


def entry_file() -> str:
    """The file the Dockerfile's CMD starts."""
    for line in (WORKSPACE / "Dockerfile").read_text().splitlines():
        if line.startswith("CMD"):
            return json.loads(line[3:].strip())[-1]
    raise SystemExit("no CMD in the Dockerfile")


# --- per ecosystem -------------------------------------------------------------------------


def python_install(packages: list[str]) -> None:
    requirements = WORKSPACE / "requirements.in"
    text = requirements.read_text()
    names = {re.split(r"[=<>\[ ]", line)[0].lower() for line in text.splitlines() if line}
    added = [p for p in packages if p.split("==")[0].lower() not in names]
    requirements.write_text(text + "".join(f"{p}\n" for p in added))
    header = (WORKSPACE / "requirements.txt").read_text().splitlines()[1].strip("# ").strip()
    run(header.split())


def python_bootstrap(recipe: dict[str, Any], entry: str) -> None:
    bootstrap = recipe["bootstrap"]
    target = WORKSPACE / Path(entry).parent / bootstrap["file"]
    target.write_text(bootstrap["content"])
    module = bootstrap["file"].removesuffix(".py")
    source = (WORKSPACE / entry).read_text()
    lines = source.splitlines(keepends=True)
    at = 0
    if lines and lines[0].lstrip().startswith(('"""', "'''")):
        quote = lines[0].lstrip()[:3]
        at = next(i for i, line in enumerate(lines) if quote in line[(4 if i == 0 else 0) :]) + 1
        if lines[at : at + 1] == ["\n"]:
            at += 1
    lines.insert(at, f"import {module}  # first: sets up OpenTelemetry\n")
    (WORKSPACE / entry).write_text("".join(lines))


def node_install(packages: list[str]) -> None:
    run(
        ["npm", "install", "--save-exact", "--ignore-scripts", "--no-audit", "--no-fund", *packages]
    )


def node_bootstrap(recipe: dict[str, Any], entry: str) -> None:
    bootstrap = recipe["bootstrap"]
    (WORKSPACE / Path(entry).parent / bootstrap["file"]).write_text(bootstrap["content"])


def gradle_install(packages: list[str]) -> None:
    build = WORKSPACE / "build.gradle.kts"
    text = build.read_text()
    lines = "".join(f'    implementation("{p}")\n' for p in packages if p not in text)
    text = re.sub(
        r"(\ndependencies \{\n(?:.*\n)*?)(\})", lambda m: m[1] + lines + m[2], text, count=1
    )
    build.write_text(text)
    command = re.search(r"//\s+(gradle .*--write-locks.*)", text)
    if command is None:
        raise SystemExit("the build file names no command to refresh its lock")
    run(["gradle", "--no-daemon", "--quiet", *command[1].split()[1:]])


def java_main_source() -> Path:
    """The source of the class the jar's manifest names as Main-Class."""
    found = re.search(r'"Main-Class" to "([\w.]+)"', (WORKSPACE / "build.gradle.kts").read_text())
    if found is None:
        raise SystemExit("build.gradle.kts names no Main-Class")
    return WORKSPACE / "src" / "main" / "java" / (found[1].replace(".", "/") + ".java")


def java_setup_class(recipe: dict[str, Any]) -> None:
    """The recipe's set-up class with the sources, in the package telemetry, loaded first in
    the main method."""
    name = recipe["bootstrap"]["file"]
    target = WORKSPACE / "src" / "main" / "java" / "telemetry" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(recipe["bootstrap"]["content"])
    entry = java_main_source()
    source = entry.read_text()
    main = re.search(r"public static void main\(String\[\] \w+\)[^{]*\{\n", source)
    if main is None:
        raise SystemExit(f"no main method in {entry.name}")
    load = f'        Class.forName("telemetry.{name.removesuffix(".java")}");\n'
    entry.write_text(source[: main.end()] + load + source[main.end() :])


def java_bootstrap(recipe: dict[str, Any]) -> None:
    """The recipe's set-up class, or its settings merged into the application.properties on
    the classpath."""
    if recipe["bootstrap"]["file"].endswith(".java"):
        java_setup_class(recipe)
        return
    target = WORKSPACE / "src" / "main" / "resources" / recipe["bootstrap"]["file"]
    existing = target.read_text() if target.exists() else ""
    keys = {line.split("=", 1)[0].strip() for line in existing.splitlines() if "=" in line}
    added = [
        line
        for line in recipe["bootstrap"]["content"].splitlines()
        if not ("=" in line and not line.startswith("#") and line.split("=", 1)[0].strip() in keys)
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(existing.rstrip("\n") + "\n\n" + "\n".join(added).strip("\n") + "\n")


def extras(package: dict[str, Any]) -> str:
    return "[" + ",".join(package["extras"]) + "]" if package.get("extras") else ""


# --- the recipe ----------------------------------------------------------------------------


AI_CALL = re.compile(r"\b(?:generate|stream|embed)\w*\(\{[ \t]*\n(?P<indent>[ \t]*)")
"""Where an option of an AI SDK call goes: the line after the opening brace of a call to
generateText, streamText and the like, or a function passed in their place (``generate``)."""


def source_files() -> list[Path]:
    return [
        path
        for path in sorted(WORKSPACE.rglob("*"))
        if path.suffix in SOURCE_SUFFIXES
        and not SKIPPED & set(path.relative_to(WORKSPACE).parts)
        and path.is_file()
    ]


def content_off(content: dict[str, Any], env: dict[str, Any], setup: Path | None) -> None:
    """Apply a recipe's content ``off`` setting where instrument.md says (step 6, part 2): every
    variable of ``off_env``, else the code of ``off``."""
    if content.get("off_env"):
        for setting in content["off_env"]:
            env[setting["name"]] = setting["value"]
        return
    off: str = content["off"]
    call = re.fullmatch(r"([\w.]+)\((.*)\)", off, re.S)
    if call:
        opening = f"{call[1]}("
        for path in [setup] if setup else source_files():
            text = path.read_text()
            if opening in text:
                path.write_text(text.replace(opening, f"{opening}{call[2]}, "))
                return
        raise SystemExit(f"no call {opening} to turn content off in")
    changed = False
    for path in source_files():
        text = path.read_text()
        new = AI_CALL.sub(lambda m: f"{m[0]}{off},\n{m['indent']}", text)
        if new != text:
            path.write_text(new)
            changed = True
    if not changed:
        raise SystemExit(f"no AI call to add {off} to")


def apply(recipes: list[dict[str, Any]], mode: str) -> str:
    setup = sdk_setup_file()
    existing_sdk = setup is not None and mode != "whole-recipe"
    roles = ("layer",) if existing_sdk else ("pipeline", "layer")
    packages: list[dict[str, Any]] = []
    for recipe in recipes:
        packages += [p for p in recipe["install"]["packages"] if p["role"] in roles]
    ecosystem = recipes[0]["install"]["ecosystem"]
    entry = entry_file()
    if ecosystem == "pypi":
        pins = [f"{p['name']}{extras(p)}=={p['version']}" for p in packages]
        python_install(list(dict.fromkeys(pins)))
    elif ecosystem == "npm":
        node_install(list(dict.fromkeys(f"{p['name']}@{p['version']}" for p in packages)))
    else:
        gradle_install(list(dict.fromkeys(f"{p['name']}:{p['version']}" for p in packages)))

    env = {e["name"]: e["value"] for r in recipes for e in r["env"] if not e["substitute"]}
    start = None
    if setup is not None and existing_sdk:
        turn_on_layer(setup, [p["name"] for p in packages])
    else:
        for recipe in recipes:
            if recipe["bootstrap"]["needed"]:
                if ecosystem == "pypi":
                    python_bootstrap(recipe, entry)
                elif ecosystem == "npm":
                    node_bootstrap(recipe, entry)
                else:
                    java_bootstrap(recipe)
            if recipe["start"]["command"] != recipe["start"]["replaces"]:
                start = recipe["start"]["command"]
    for recipe in recipes:
        content = recipe["expect"]["content"]
        if content["captured"] is True:
            place = WORKSPACE / Path(entry).parent / recipe["bootstrap"]["file"]
            written = recipe["bootstrap"]["needed"] and not existing_sdk and place.is_file()
            content_off(content, env, place if written else None)
    if mode == "content":
        env["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "span_only"
    dockerfile = WORKSPACE / "Dockerfile"
    lines = dockerfile.read_text().splitlines()
    cmd = next(i for i, line in enumerate(lines) if line.startswith("CMD"))
    new = [f"ENV {name}={value}" for name, value in env.items()]
    if start is not None:
        new.append("CMD " + json.dumps(start.replace("{entrypoint}", entry).split()))
    else:
        new.append(lines[cmd])
    dockerfile.write_text("\n".join([*lines[:cmd], *new, *lines[cmd + 1 :]]) + "\n")
    example = WORKSPACE / ".env.example"
    text = example.read_text() if example.exists() else ""
    names = [e["name"] for r in recipes for e in r["env"] if e["substitute"]]
    names = [n for n in dict.fromkeys(names) if not re.search(rf"^{n}=", text, re.M)]
    example.write_text(text + "".join(f"{n}=\n" for n in names))
    titles = ", ".join(f"{r['title']} ({r['layer']})" for r in recipes)
    said = f"Applied {titles}" + (", keeping the existing SDK set-up." if existing_sdk else ".")
    for recipe in recipes:
        content = recipe["expect"]["content"]
        if content["captured"] is True:
            said += (
                f" {recipe['title']} would record prompts and replies; I applied it with"
                f" {content['off']}. {content['setting']} turns that on."
            )
    return said


def main(argv: list[str]) -> int:
    subjects, mode, prompt = argv
    say({"type": "system", "subtype": "init", "model": "stub"})
    instrument_url = re.search(r"https://\S+/instrument\.md", prompt)
    if instrument_url is None:
        say({"type": "result", "subtype": "error_during_execution", "result": "no URL in prompt"})
        return 1
    base = instrument_url[0].rsplit("/", 1)[0]
    instructions = fetch(instrument_url[0]).decode()
    found = [
        chosen(json.loads(fetch(f"{base}/api/v1/subjects/{s}.json"))) for s in subjects.split(",")
    ]
    status = model_request()
    note(f"model {status}, instructions {len(instructions)} bytes")
    recipes = [r for r in found if r is not None]
    try:
        message = apply(recipes, mode) if recipes else "No in-process recipe: changed nothing."
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError, StopIteration) as error:
        say({"type": "result", "subtype": "error_during_execution", "result": repr(error)})
        return 1
    result = {"type": "result", "subtype": "success", "result": message, "num_turns": 1}
    say({**result, "total_cost_usd": 0})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
