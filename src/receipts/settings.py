"""The project's Receipts settings file: `.github/receipts.toml`.

WHAT this file does
    Reads and checks the one settings file a project adds to use Receipts
    (`receipts setup` proposes it, for a person to correct). It says what is
    different about the project, and what the team has switched off or changed
    (page 02, "What a team can switch off or change"). For aiohttp:

        package_prefix = "aiohttp/"
        always_run = []                         # tests that run on every pull request
        run_everything = ["pyproject.toml", "requirements/", ...]   # a change here: every test runs
        no_tests_read = ["docs/", "CHANGES/", "*.rst", ...]        # a change here: no test runs

        [box]
        image = "ghcr.io/astral-sh/uv@sha256:531f..."
        install = ["uv pip install -r requirements/test.in -c requirements/test.txt", "uv pip install -e ."]
        pytest_args = ["-m", "not dev_mode and not autobahn"]
        [box.env]
        AIOHTTP_NO_EXTENSIONS = "Y"

        [notes]   ... the project's rules for release notes (receipts.notes)
        [comment] when = "always"            # or "when_needed", or "never" (log only)
        [parts]   tests_for_this_change = true, failures = true, release_note = true, explanations = true
        [choice]  level = "function"         # or "file", or "every test"
        [limits]  planted_bugs = 40, size_for_writing = 400
        [ai]      small_model, writer_model, budget_per_pull_request, budget_per_day, rounds, turns, disclosure
        [start]   label = "", paths = [], drafts = true, outsiders = true

WHY it exists
    The sealed box must be defined once and used the same way by every step,
    and every switch a team has must live in one place a person can read.

WHY this particular way
    - TOML, read with Python's own tomllib: no extra package, and comments are
      allowed, so a team can explain its choices inside the file.
    - Every key is checked by name and by type; an unknown key, or a value of
      the wrong type ("false" as a string), stops with a message naming it,
      instead of being ignored or guessed at.
    - The image must be pinned by digest ("@sha256:"): a tag can be moved.
    - Only the variables listed under [box.env] enter the box.
    - Every default below is page 02's own number or choice, so a project
      that writes nothing but [box] gets exactly the design.

EXAMPLE
    settings = load_settings(Path(".github/receipts.toml"))
    settings.box.install  -> ["uv pip install -r ...", "uv pip install -e ."]
    settings.comment_when -> "always"
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from receipts.notes import NotesRules

COMMENT_WHEN = ("always", "when_needed", "never")  # page 02, 9.5
LEVELS = ("function", "file", "every test")  # page 02, 10.3: the three levels of step 3's choice


class SettingsError(ValueError):
    """The settings file is missing something or has a wrong value."""


@dataclass(frozen=True)
class BoxSettings:
    image: str
    install: list[str]
    pytest_args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Parts:
    """Each part of the comment can be switched off; a part that is off is also not worked out."""

    tests_for_this_change: bool = True  # steps 6 and 7
    failures: bool = True  # step 5 (the reruns and verdicts)
    explanations: bool = True  # step 5.4, the AI's explanation of a caused failure
    release_note: bool = True  # step 8


@dataclass(frozen=True)
class Limits:
    planted_bugs: int = 40  # page 02, 6.2: at most 40 for the whole pull request
    size_for_writing: int = 400  # page 02, step 7: above this many changed lines of code, nothing is written


@dataclass(frozen=True)
class AISettings:
    small_model: str = "claude-sonnet-5-5"  # page 02: every small call
    writer_model: str = "claude-opus-5-5"  # page 02: the test-writing agent of 7.2
    budget_per_pull_request: float = 2.0  # page 02: the hard limit for one pull request
    budget_per_day: float = (
        10.0  # page 02 names a daily limit without a number; this is ten pull requests' worth
    )
    rounds: int = 2  # page 02, 7.3: one more round at most, so two in all
    turns: int = 25  # page 02, 7.2: 25 rounds of the agent
    disclosure: str = ""  # page 02, 7.6: the line a project asks for when AI was used (empty: none)


@dataclass(frozen=True)
class Start:
    """Who and what starts Receipts on a pull request (page 02, "What a team can switch off or change")."""

    label: str = ""  # if set: only pull requests that carry this label
    paths: list[str] = field(default_factory=list)  # if set: only when a changed file is under one of these
    drafts: bool = True  # unfinished (draft) pull requests too
    outsiders: bool = True  # pull requests from people who cannot write to the repository (never the AI job)


@dataclass(frozen=True)
class Settings:
    package_prefix: str
    box: BoxSettings
    # Tests the project wants run on every pull request, whatever changed (page 02, step 3.2).
    always_run: list[str] = field(default_factory=list)
    # Files or folders ("name/") or patterns ("*.lock") whose change means every test runs (page 02, setup).
    run_everything: list[str] = field(default_factory=list)
    # Files or folders or patterns that no test reads (documentation): a change there chooses no test.
    no_tests_read: list[str] = field(default_factory=list)
    # The commit up to which a person has looked at the recorded misses (step 10.3); misses after it widen step 3.
    misses_reviewed_through: str | None = None
    # The project's rules for release notes (page 02, step 8.1), or None if the project keeps none.
    notes: NotesRules | None = None
    comment_when: str = "always"
    parts: Parts = field(default_factory=Parts)
    level: str = "function"
    limits: Limits = field(default_factory=Limits)
    ai: AISettings = field(default_factory=AISettings)
    start: Start = field(default_factory=Start)


_TOP_KEYS = {"package_prefix", "box", "always_run", "run_everything", "no_tests_read", "misses_reviewed_through",
             "notes", "comment", "parts", "choice", "limits", "ai", "start"}  # fmt: skip
_NOTES_TYPES = {"folder": str, "filename": str, "types": list, "contributor_types": list, "tense": str,
                "audience": str, "numbers_in_text": bool}  # fmt: skip
_BOX_KEYS = {"image", "install", "pytest_args", "env"}


def _strings(value: Any, name: str, *, allow_empty: bool = True) -> list[str]:
    if not (isinstance(value, list) and all(isinstance(v, str) and v for v in value)):
        raise SettingsError(f"{name} must be a list of non-empty strings")
    if not allow_empty and not value:
        raise SettingsError(f"{name} must not be empty")
    return list(value)


def _typed(section: dict[str, Any], where: str, defaults: Any) -> dict[str, Any]:
    """Check each key of a section against the type of its default (bool is never accepted for a number)."""
    values = {}
    for key, value in section.items():
        default = getattr(defaults, key)
        expected = type(default)
        if expected is float and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        if expected is list:
            value = _strings(value, f"{where}.{key}")
        elif type(value) is not expected:
            raise SettingsError(f"{where}.{key} must be a {expected.__name__}, not {value!r}")
        if expected in (int, float) and value < 0:
            raise SettingsError(f"{where}.{key} cannot be negative")
        values[key] = value
    return values


def _section(data: dict[str, Any], name: str, cls: type) -> Any:
    if name not in data:
        return cls()
    section = data[name]
    if not isinstance(section, dict):
        raise SettingsError(f"[{name}] must be a section")
    _reject_unknown(section, set(cls.__dataclass_fields__), f"[{name}]")
    return cls(**_typed(section, name, cls()))


def parse_settings(text: str) -> Settings:
    """Check and read the settings from the text of a receipts.toml file."""
    data = tomllib.loads(text)
    _reject_unknown(data, _TOP_KEYS, "the top level")
    box = data.get("box")
    if not isinstance(box, dict):
        raise SettingsError("a [box] section is required")
    _reject_unknown(box, _BOX_KEYS, "[box]")

    prefix = data.get("package_prefix")
    if not isinstance(prefix, str) or not prefix.endswith("/") or prefix == "/":
        raise SettingsError('package_prefix must name the package folder and end with "/", e.g. "aiohttp/"')
    image = box.get("image")
    if not isinstance(image, str) or "@sha256:" not in image:
        raise SettingsError("box.image must be pinned by digest, e.g. 'ghcr.io/astral-sh/uv@sha256:...'")
    install = _strings(box.get("install"), "box.install", allow_empty=False)
    pytest_args = _strings(box.get("pytest_args", []), "box.pytest_args")
    env = box.get("env", {})
    if not (isinstance(env, dict) and all(isinstance(v, str) for v in env.values())):
        raise SettingsError("box.env values must be strings")

    reviewed = data.get("misses_reviewed_through")
    if reviewed is not None and not isinstance(reviewed, str):
        raise SettingsError("misses_reviewed_through must be a commit id, as a string")

    notes = None
    if "notes" in data:
        section = data["notes"]
        if not isinstance(section, dict):
            raise SettingsError("[notes] must be a section")
        _reject_unknown(section, set(_NOTES_TYPES), "[notes]")
        for key, value in section.items():
            if type(value) is not _NOTES_TYPES[key]:
                raise SettingsError(f"notes.{key} must be a {_NOTES_TYPES[key].__name__}, not {value!r}")
        _strings(section.get("types"), "notes.types", allow_empty=False)
        _strings(section.get("contributor_types", []), "notes.contributor_types")
        notes = NotesRules(**section)

    comment = data.get("comment", {})
    if not isinstance(comment, dict):
        raise SettingsError("[comment] must be a section")
    _reject_unknown(comment, {"when"}, "[comment]")
    when = comment.get("when", "always")
    if when not in COMMENT_WHEN:
        raise SettingsError(f"comment.when must be one of {', '.join(COMMENT_WHEN)}, not {when!r}")
    choice = data.get("choice", {})
    if not isinstance(choice, dict):
        raise SettingsError("[choice] must be a section")
    _reject_unknown(choice, {"level"}, "[choice]")
    level = choice.get("level", "function")
    if level not in LEVELS:
        raise SettingsError(f"choice.level must be one of {', '.join(LEVELS)}, not {level!r}")

    return Settings(
        package_prefix=prefix,
        box=BoxSettings(image=image, install=install, pytest_args=pytest_args, env=dict(env)),
        always_run=_strings(data.get("always_run", []), "always_run"),
        run_everything=_strings(data.get("run_everything", []), "run_everything"),
        no_tests_read=_strings(data.get("no_tests_read", []), "no_tests_read"),
        misses_reviewed_through=reviewed,
        notes=notes,
        comment_when=when,
        parts=_section(data, "parts", Parts),
        level=level,
        limits=_section(data, "limits", Limits),
        ai=_section(data, "ai", AISettings),
        start=_section(data, "start", Start),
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
