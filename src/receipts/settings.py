"""The project's Receipts settings file: `.github/receipts.toml`.

WHAT this file does
    Reads and checks the one settings file a project adds to use Receipts. It
    says what is different about that project; everything else is Receipts'
    own fixed rule. For aiohttp it looks like this:

        package_prefix = "aiohttp/"

        [box]
        image = "ghcr.io/astral-sh/uv@sha256:531f..."
        install = [
          "uv pip install -r requirements/test.in -c requirements/test.txt",
          "uv pip install -e .",
        ]
        pytest_args = ["-m", "not dev_mode and not autobahn"]

        [box.env]
        AIOHTTP_NO_EXTENSIONS = "Y"

WHY it exists
    The sealed box must be defined once and used the same way by every step
    (the recorder after each merge, the run of the chosen tests on each pull
    request). Keeping the project's install commands and test options in one
    file, instead of copying them into several workflows, means the steps can
    never drift apart.

WHY this particular way
    - TOML, read with Python's own tomllib: no extra package, and comments are
      allowed, so a team can explain its choices inside the file.
    - The image must be pinned by digest ("@sha256:"): a tag can be moved to a
      different image later, which would silently change the box.
    - Unknown keys are rejected, so a misspelt setting fails loudly instead of
      being ignored.
    - Only the variables listed under [box.env] enter the box. The runner's own
      environment, where GitHub keeps tokens, is never passed through.

EXAMPLE
    settings = load_settings(Path(".github/receipts.toml"))
    settings.box.install  -> ["uv pip install -r ...", "uv pip install -e ."]
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from receipts.notes import NotesRules


class SettingsError(ValueError):
    """The settings file is missing something or has a wrong value."""


@dataclass(frozen=True)
class BoxSettings:
    image: str
    install: list[str]
    pytest_args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    package_prefix: str
    box: BoxSettings
    # Tests the project wants run on every pull request, whatever changed (page 02, step 3.2).
    always_run: list[str] = field(default_factory=list)
    # The commit up to which a person has looked at the recorded misses (step 10.3); misses after it widen step 3.
    misses_reviewed_through: str | None = None
    # The project's rules for release notes (page 02, step 8.1), or None if the project keeps none.
    notes: NotesRules | None = None


_TOP_KEYS = {"package_prefix", "box", "always_run", "misses_reviewed_through", "notes"}
_NOTES_KEYS = {"folder", "filename", "types", "contributor_types", "tense", "audience", "numbers_in_text"}
_BOX_KEYS = {"image", "install", "pytest_args", "env"}


def parse_settings(text: str) -> Settings:
    """Check and read the settings from the text of a receipts.toml file."""
    data = tomllib.loads(text)
    _reject_unknown(data, _TOP_KEYS, "the top level")
    box = data.get("box")
    if not isinstance(box, dict):
        raise SettingsError("a [box] section is required")
    _reject_unknown(box, _BOX_KEYS, "[box]")

    prefix = data.get("package_prefix")
    if not isinstance(prefix, str) or not prefix.endswith("/"):
        raise SettingsError('package_prefix must name the package folder and end with "/", e.g. "aiohttp/"')
    image = box.get("image")
    if not isinstance(image, str) or "@sha256:" not in image:
        raise SettingsError("box.image must be pinned by digest, e.g. 'ghcr.io/astral-sh/uv@sha256:...'")
    install = box.get("install")
    if not (isinstance(install, list) and install and all(isinstance(c, str) for c in install)):
        raise SettingsError("box.install must be a non-empty list of commands")
    pytest_args = box.get("pytest_args", [])
    if not (isinstance(pytest_args, list) and all(isinstance(a, str) for a in pytest_args)):
        raise SettingsError("box.pytest_args must be a list of strings")
    env = box.get("env", {})
    if not (isinstance(env, dict) and all(isinstance(v, str) for v in env.values())):
        raise SettingsError("box.env values must be strings")

    always_run = data.get("always_run", [])
    if not (isinstance(always_run, list) and all(isinstance(t, str) for t in always_run)):
        raise SettingsError("always_run must be a list of pytest test names or paths")

    reviewed = data.get("misses_reviewed_through")
    if reviewed is not None and not isinstance(reviewed, str):
        raise SettingsError("misses_reviewed_through must be a commit id, as a string")

    notes = None
    if "notes" in data:
        section = data["notes"]
        if not isinstance(section, dict):
            raise SettingsError("[notes] must be a section")
        _reject_unknown(section, _NOTES_KEYS, "[notes]")
        types = section.get("types")
        if not (isinstance(types, list) and types and all(isinstance(t, str) for t in types)):
            raise SettingsError("notes.types must list the project's note types")
        notes = NotesRules(**section)

    return Settings(
        notes=notes,
        misses_reviewed_through=reviewed,
        always_run=list(always_run),
        package_prefix=prefix,
        box=BoxSettings(image=image, install=list(install), pytest_args=list(pytest_args), env=dict(env)),
    )


def load_settings(path: Path) -> Settings:
    """Read .github/receipts.toml from a checked-out project."""
    if not path.exists():
        raise SettingsError(f"{path} not found: a project using Receipts needs this settings file")
    return parse_settings(path.read_text())


def _reject_unknown(section: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise SettingsError(f"unknown setting(s) in {where}: {', '.join(unknown)}")
