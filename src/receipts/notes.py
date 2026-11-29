"""Step 8, the release note: the rules, the type by rule, and the fixed checks (no AI).

WHAT this file does
    - `NotesRules`: the project's own rules for release notes, read from the
      [notes] section of .github/receipts.toml (page 02, step 8.1: learned once
      when Receipts is set up, and written there for a person to correct).
    - `type_by_rule(kinds, interface_diff, rules)`: decides by rule whether a note
      is needed and narrows its type (step 8.3): a removed public name forces
      "breaking", a new one forces "feature"; documentation, tests or CI files
      only need no note; otherwise the AI may choose among the remaining types,
      giving its reason.
    - `existing_notes(paths, rules)`: the notes the pull request already adds
      (step 8.6 checks those instead of drafting one).
    - `fixed_checks(text, note_type, rules, known_names)`: the checks that need
      no AI (step 8.5): the type exists in the project's rules, no issue or pull
      request number is written in the text (the project's tool adds those), and
      every code name written ``like_this`` exists in the change or the public
      interface.
    - `towncrier_accepts(...)`: the project's own tool must accept the note; it
      is run in draft mode on a temporary copy, so no file of the project changes.

WHY it exists
    The note tells users what changed, in the project's own format. The rules and
    the checks keep the AI's draft inside what the project already asks of every
    contributor, and inside what the facts support.

WHY this particular way
    - The rules come from the project's own files (aiohttp: [tool.towncrier] in
      pyproject.toml and CHANGES/README.rst), copied into Receipts' settings so a
      person can read and correct them in one place.
    - Rules decide what can be decided without judgment (a removed name IS a
      breaking change); the AI only chooses inside what the rules leave open.
    - A code name in the note that exists nowhere is the most common way a note
      becomes untrue, and it can be checked without any AI. Only names that
      point at the project's own Python objects are checked: the target of a
      Python role (:py:meth:`...`, :class:`...`) or a literal that is a dotted
      name (``StreamResponse.last_modified``), whose first part is one of the
      project's names. Other roles (:user:, :issue:, :file:), values ("gzip"),
      lines of code, file names, Python's own names (None, datetime) and other
      packages' names are not the project's and are left alone: on aiohttp's
      185 real notes, the earlier rule (every role and every literal) called 253
      of 380 names "nowhere".

EXAMPLE
    type_by_rule({"code"}, {"added": [], "removed": ["aiohttp.web.X"], "reshaped": []}, rules)
    -> {"needed": True, "forced_type": "breaking", ...}
"""

from __future__ import annotations

import ast
import builtins
import keyword
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

NO_NOTE_KINDS = {"no_tests_read", "test", "test_data", "shared_setup"}  # receipts.changes kinds no user sees
_NUMBER_IN_TEXT = re.compile(r"(#\d+|\b(issue|pull request|PR)\s*#?\d+)", re.IGNORECASE)
# Sphinx's roles for Python objects, with or without the "py:" domain; any other role names no code.
_PY_ROLE = re.compile(
    r":(?:py:)?(?:class|meth|func|attr|mod|exc|data|obj|const|deco|type|property|method|function|attribute"
    r"|exception|module):`([^`]+)`"
)
_LITERAL = re.compile(r"``([^`]+)``")
_DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
# Python's own names are never the project's: built-in names, keywords, and the standard library's modules.
PYTHON_NAMES = frozenset(dir(builtins)) | frozenset(keyword.kwlist) | frozenset(sys.stdlib_module_names)


@dataclass(frozen=True)
class NotesRules:
    folder: str = "CHANGES/"
    filename: str = "{issue}.{type}.rst"
    types: list[str] = field(default_factory=list)
    contributor_types: list[str] = field(default_factory=list)  # types meant for contributors, not users
    tense: str = "past"
    audience: str = "users"
    numbers_in_text: bool = False  # the project's tool adds issue numbers itself


def type_by_rule(kinds: set[str], interface_diff: dict[str, list[str]], rules: NotesRules) -> dict[str, Any]:
    """Whether a note is needed, and which types are left for the AI to choose from."""
    if kinds and kinds <= NO_NOTE_KINDS:
        return {
            "needed": False,
            "forced_type": None,
            "allowed": [t for t in rules.types if t in rules.contributor_types],
            "reason": "only tests, or files on the project's no_tests_read list, changed",
        }
    # A removed public name forces "breaking", a new one "feature", where the project has that type; a
    # project without it (towncrier's defaults have "removal", no "breaking") leaves the choice to the AI,
    # told what changed.
    if interface_diff.get("removed"):
        why = f"a public name was removed: {interface_diff['removed'][0]}"
        if "breaking" in rules.types:
            return {"needed": True, "forced_type": "breaking", "allowed": ["breaking"], "reason": why}
    elif interface_diff.get("added"):
        why = f"a public name was added: {interface_diff['added'][0]}"
        if "feature" in rules.types:
            return {"needed": True, "forced_type": "feature", "allowed": ["feature"], "reason": why}
    else:
        why = "no public name was added or removed"
    forced_elsewhere = (
        {"breaking", "feature"}
        if not (interface_diff.get("removed") or interface_diff.get("added"))
        else set()
    )
    user_types = [t for t in rules.types if t not in rules.contributor_types and t not in forced_elsewhere]
    return {"needed": True, "forced_type": None, "allowed": user_types,
            "reason": f"{why}: the type is chosen among the rest, with a reason"}  # fmt: skip


def existing_notes(added_paths: list[str], rules: NotesRules) -> list[dict[str, str]]:
    """The notes a pull request adds: their file, issue number and type (by the project's file-name rule)."""
    notes = []
    for path in added_paths:
        if not path.startswith(rules.folder):
            continue
        parts = PurePosixPath(path).name.split(".")
        if len(parts) >= 3 and parts[0]:  # "<issue>.<type>.rst"; a hidden file (".TEMPLATE.rst") is no note
            notes.append({"path": path, "issue": parts[0], "type": parts[1]})
    return notes


def code_names(text: str) -> list[str]:
    """Names in the note that point at Python objects: Python roles' targets, and literals that are dotted names.

    A role may read "title <target>"; a leading "~" or "!" and a trailing "()" are dropped.
    """
    names = []
    for match in _PY_ROLE.finditer(text):
        target = match.group(1).strip()
        if target.endswith(">") and "<" in target:
            target = target[target.rindex("<") + 1 : -1]
        names.append(target.strip().lstrip("~!"))
    names += [match.group(1).strip() for match in _LITERAL.finditer(text)]
    return [name.removesuffix("()") for name in names if _DOTTED.fullmatch(name.removesuffix("()"))]


def defined_names(package_dir: Path) -> set[str]:
    """Every name the package's code defines (read, never run): its modules and folders, its functions,
    classes and methods, module and class constants, and attributes set on self."""
    names: set[str] = set()
    for file in sorted(package_dir.rglob("*.py")):
        names.update(part for part in file.relative_to(package_dir.parent).with_suffix("").parts)
        try:
            tree = ast.parse(file.read_text(errors="replace"))
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
                if isinstance(node, ast.ClassDef):
                    names.update(_assigned(node.body))
            elif (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                  and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):  # fmt: skip
                names.add(node.attr)
        names.update(_assigned(tree.body))
    names.discard("__init__")
    return names


def _assigned(body: list[ast.stmt]) -> set[str]:
    """The names a module's or a class's own statements assign (constants, class attributes)."""
    found = set()
    for statement in body:
        targets = statement.targets if isinstance(statement, ast.Assign) else (
            [statement.target] if isinstance(statement, ast.AnnAssign) else [])  # fmt: skip
        for target in targets:
            for node in ast.walk(target):
                if isinstance(node, ast.Name):
                    found.add(node.id)
    return found


def project_names(package: str, interfaces: list[dict[str, str]], code_dirs: list[Path],
                  files: list[str]) -> set[str]:  # fmt: skip
    """The names the project itself defines, on both sides of a change (what fixed_checks looks names up in).

    interfaces: public name -> shape (receipts.interface) of the old and the new code; a name that is only
    another package's object imported here ("alias of yarl.URL") is that package's, not the project's.
    code_dirs: the package folder of the old and the new code (defined_names). files: the files git tracks,
    whose names count too (a note may name ``reader_py.py``).
    """
    names = {package}
    for interface in interfaces:
        for full, shape in interface.items():
            target = shape[len("alias of ") :] if shape.startswith("alias of ") else ""
            if target and not (target == package or target.startswith(package + ".")):
                continue
            names.update((full, full.split(".")[-1]))
    for folder in code_dirs:
        if folder.is_dir():
            names |= defined_names(folder)
    names |= {PurePosixPath(path).name for path in files}
    return names


def projects_name_problem(name: str, known_names: set[str]) -> bool:
    """True when a name points at the project (its first part is one of the project's names, not Python's
    own) and yet exists nowhere: neither itself nor its last part is a name the project defines."""
    first, last = name.split(".")[0], name.split(".")[-1]
    if first in PYTHON_NAMES or first not in known_names:
        return False  # Python's own name, another package's, or a word: not the project's to check
    return name not in known_names and last not in known_names


def fixed_checks(text: str, note_type: str, rules: NotesRules, known_names: set[str]) -> list[str]:
    """Problems found without any AI; an empty list means the note passes.

    known_names: the project's names (receipts.ai.job.gather_evidence): its public interface on both
    sides of the change, everything its code defines on both sides, and the changed functions.
    """
    problems = []
    if note_type not in rules.types:
        problems.append(f"the type {note_type!r} is not one of the project's types")
    if not rules.numbers_in_text and _NUMBER_IN_TEXT.search(text):
        problems.append("the text names an issue or pull request number; the project's tool adds those")
    for name in dict.fromkeys(code_names(text)):
        if projects_name_problem(name, known_names):
            problems.append(f"the code name {name!r} exists nowhere in the project's code, old or new")
    return problems


def towncrier_accepts(project_root: Path, rules: NotesRules, issue: str, note_type: str, text: str) -> bool:
    """Run the project's own note tool in draft mode on a temporary copy; True if it accepts the note."""
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp)
        shutil.copytree(project_root / rules.folder, copy / rules.folder)
        for name in ("pyproject.toml", "towncrier.toml"):
            if (project_root / name).exists():
                shutil.copyfile(project_root / name, copy / name)
        fragment = copy / rules.folder / rules.filename.format(issue=issue, type=note_type)
        fragment.write_text(text.rstrip() + "\n")
        # Through this Python ("-m"), not by name: installed as a tool (uv tool install), Receipts puts only its
        # own command on the PATH, not those of the packages it depends on.
        done = subprocess.run(
            [sys.executable, "-m", "towncrier", "build", "--draft", "--version", "0.0.0", "--name", "project",
             "--dir", str(copy)],
            capture_output=True, text=True, errors="replace", check=False,
        )  # fmt: skip
        first_words = " ".join(text.split()[:4])
        return done.returncode == 0 and first_words in " ".join(done.stdout.split())
