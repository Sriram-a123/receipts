"""`receipts setup`: read a project once and propose its settings file, for a person to correct.

WHAT this file does
    `propose(root)` reads a checked-out Python project and returns the text of a
    proposed `.github/receipts.toml` (page 02, "How a team starts using it":
    "the command proposes three things from what it finds in the repository,
    for a person to correct: the list of files whose change means 'run every
    test', the list of tests that always run, and the rules for release
    notes"). It also proposes the package folder and the box's install
    commands, which the settings file needs.

    What it reads, and where each proposal comes from:
      package_prefix   the folder that holds the project's own package: the
                       one named like the project (pyproject.toml's [project]
                       name), or the only top-level package
      [box] install    the project's own test requirements, if it keeps them
                       (a requirements file whose name says "test"), else its
                       uv lock file (uv sync, every extra and group), else its
                       test extra in pyproject.toml, else pytest and pytest-cov
      run_everything   exactly the files those install commands read (each
                       requirements file and every file it includes with
                       "-r" or "-c"), the files pip reads to install the
                       project itself, pytest's own settings file, any coverage
                       settings file pytest is told to use, and Receipts' own
                       settings file
      no_tests_read    the documentation folder, the folder of release-note
                       fragments, GitHub's automation folder, and top-level
                       text files (unless pytest is told to run text files as
                       tests, with doctest_glob or --doctest-glob)
      always_run       none: the history adds flaky tests by itself
      [notes]          the project's towncrier settings: its folder and types
      pytest_args      per-test recording, if the project's pytest settings do
                       not already switch it on

WHY it exists
    A team adds one file. Proposing it from what the project already says keeps
    Receipts from guessing file names in its own code: the lists become the
    project's own, written where a person can read and correct them.

WHY this particular way
    - Everything is read, nothing is run: no code of the project executes.
    - Every list is derived from a file the project already has (its
      requirements, its pytest and towncrier settings), so the proposal follows
      the project, not a list inside Receipts.
    - The text carries a comment on every line saying where the value came
      from, so the person correcting it knows what each one means.

EXAMPLE
    receipts setup              # prints the proposal
    receipts setup --write      # writes .github/receipts.toml (never over an existing one)
"""

from __future__ import annotations

import configparser
import re
import tomllib
from pathlib import Path
from typing import Any

# uv's official image with Python 3.13 (tag python3.13-bookworm-slim on 28 Nov 2026), pinned by digest; the box
# checks of 28 Nov 2026 ran aiohttp's whole suite in it with the same results as aiohttp's own CI.
DEFAULT_IMAGE = "ghcr.io/astral-sh/uv@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca"
_INCLUDE = re.compile(r"^\s*(?:-r|--requirement|-c|--constraint)\s*=?\s*(\S+)")
_BUILD_FILES = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
)  # what pip reads to install a project from its folder


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text()) if path.is_file() else {}
    except tomllib.TOMLDecodeError:
        return {}


def find_package(root: Path) -> str | None:
    """The project's own package folder: named like the project, or the only one (src/ layout too)."""
    name = str(_toml(root / "pyproject.toml").get("project", {}).get("name", "")).replace("-", "_").lower()
    candidates = []
    for base in (root, root / "src"):
        if base.is_dir():
            for child in sorted(base.iterdir()):
                if (child / "__init__.py").is_file() and not any(child.glob("test_*.py")):
                    candidates.append(child.relative_to(root).as_posix())
    for candidate in candidates:
        if candidate.split("/")[-1].lower() == name:
            return candidate + "/"
    return candidates[0] + "/" if len(candidates) == 1 else None


def pytest_settings(root: Path) -> tuple[str | None, dict[str, str]]:
    """pytest's settings file and its options, found the way pytest itself looks (pytest.ini first)."""
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        path = root / name
        if path.is_file():
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(path.read_text())
            except configparser.Error:
                continue
            if parser.has_section(section):
                return name, dict(parser[section])
    options = _toml(root / "pyproject.toml").get("tool", {}).get("pytest", {}).get("ini_options")
    if isinstance(options, dict):
        flat = {k: " ".join(v) if isinstance(v, list) else str(v) for k, v in options.items()}
        return "pyproject.toml", flat
    return None, {}


def requirement_files(root: Path, start: str) -> list[str]:
    """A requirements file and every file it includes with -r / -c, followed to the end."""
    found: list[str] = []
    waiting = [start]
    while waiting:
        relative = waiting.pop(0)
        path = (root / relative).resolve()
        if not path.is_file() or root.resolve() not in path.parents:
            continue
        name = path.relative_to(root.resolve()).as_posix()
        if name in found:
            continue
        found.append(name)
        for line in path.read_text().splitlines():
            match = _INCLUDE.match(line)
            if match:
                waiting.append((path.parent / match.group(1)).relative_to(root.resolve()).as_posix())
    return found


def propose_install(root: Path) -> tuple[list[str], list[str]]:
    """The box's install commands, and the requirements files they read."""
    tests = sorted(p.relative_to(root).as_posix() for p in root.glob("requirements*/**/*")
                   if p.is_file() and "test" in p.stem and p.suffix in (".in", ".txt")) + sorted(
        p.name for p in root.glob("requirements*test*.txt"))  # fmt: skip
    inputs = [t for t in tests if t.endswith(".in")] or [t for t in tests if t.endswith(".txt")]
    if inputs:
        main = min(inputs, key=len)  # the plainest name ("test.in" before "test-common.in")
        lock = main[: -len(".in")] + ".txt" if main.endswith(".in") else None
        command = f"uv pip install -r {main}" + (f" -c {lock}" if lock and (root / lock).is_file() else "")
        files = requirement_files(root, main) + ([lock] if lock and (root / lock).is_file() else [])
        return [command, "uv pip install -e ."], files
    if (
        root / "uv.lock"
    ).is_file():  # the project pins everything with uv: install exactly that, with all extras
        return ["uv sync --frozen --all-extras --all-groups", "uv pip install pytest-cov"], ["uv.lock"]
    extras = _toml(root / "pyproject.toml").get("project", {}).get("optional-dependencies", {})
    for extra in ("test", "tests", "testing"):
        if extra in extras:
            return [f'uv pip install -e ".[{extra}]"', "uv pip install pytest-cov"], []
    return ["uv pip install -e .", "uv pip install pytest pytest-cov"], []


def propose(root: Path) -> str:
    """The text of a proposed .github/receipts.toml, each value with where it came from."""
    package = find_package(root) or "CHANGE_ME/"
    install, requirement_list = propose_install(root)
    config_name, options = pytest_settings(root)
    addopts = options.get("addopts", "")
    run_everything = sorted({*requirement_list, *(f for f in _BUILD_FILES if (root / f).is_file()),
                             *([config_name] if config_name else []), ".github/receipts.toml"})  # fmt: skip
    coverage_settings = re.search(r"--cov-config[= ](\S+)", addopts)
    if coverage_settings:
        run_everything.append(coverage_settings.group(1))
    towncrier = _toml(root / "pyproject.toml").get("tool", {}).get("towncrier") or _toml(root / "towncrier.toml").get(
        "tool", {}).get("towncrier")  # fmt: skip
    no_tests_read = [folder for folder in ("docs/",) if (root / folder).is_dir()]
    if towncrier and towncrier.get("directory"):
        no_tests_read.append(str(towncrier["directory"]).rstrip("/") + "/")
    if (root / ".github").is_dir():
        no_tests_read.append(".github/")
    text_tests = "doctest_glob" in options or "--doctest-glob" in addopts
    if not text_tests:
        no_tests_read += ["/*.md", "/*.rst", "/*.txt"]
    pytest_args = (
        [] if "--cov-context=test" in addopts else [f"--cov={package.rstrip('/')}", "--cov-context=test"]
    )

    lines = [
        "# Receipts settings, PROPOSED by `receipts setup` from this repository's own files.",
        "# Read every line and correct it before use (page 02, \"How a team starts using it\").",
        "",
        f'package_prefix = "{package}"  # the project\'s own package folder',
        "always_run = []  # tests to run on every pull request; the history adds flaky ones by itself",
        "# A change to one of these files means every test runs: what the box's install reads, the files pip",
        "# reads to install the project, pytest's settings file and Receipts' own settings.",
        "run_everything = [" + ", ".join(f'"{f}"' for f in run_everything) + "]",
        "# A change to one of these means no test runs: no test reads them. \"/\" at the start: top level only.",
        "no_tests_read = [" + ", ".join(f'"{f}"' for f in no_tests_read) + "]",
        "",
        "[box]",
        f'image = "{DEFAULT_IMAGE}"',
        "install = [" + ", ".join(f'"{c}"' for c in install) + "]",
        "pytest_args = [" + ", ".join(f'"{a}"' for a in pytest_args) + "]"
        + ("  # per-test recording, which step 1 needs" if pytest_args else "  # pytest's own settings already record per test"),
    ]  # fmt: skip
    if towncrier:
        types = [
            t.get("directory")
            for t in towncrier.get("type", [])
            if isinstance(t, dict) and t.get("directory")
        ]
        quiet = [t.get("directory") for t in towncrier.get("type", []) if isinstance(t, dict)
                 and t.get("showcontent") is False]  # fmt: skip
        folder = str(towncrier.get("directory", "newsfragments")).rstrip("/") + "/"
        suffixes = {p.suffix for p in (root / folder).glob("*.*.*")} if (root / folder).is_dir() else set()
        filename = "{issue}.{type}" + (".rst" if ".rst" in suffixes else ".md" if ".md" in suffixes else "")
        lines += [
            "",
            "[notes]  # from the project's towncrier settings",
            f'folder = "{folder}"',
            f'filename = "{filename}"',
            "types = [" + ", ".join(f'"{t}"' for t in types) + "]",
            "contributor_types = ["
            + ", ".join(f'"{t}"' for t in quiet)
            + "]  # types whose text users never see",
            'tense = "past"',
            'audience = "users"',
            "numbers_in_text = false  # towncrier adds the issue number itself",
        ]
    return "\n".join(lines) + "\n"
