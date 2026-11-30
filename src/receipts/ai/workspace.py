"""Step 7.2's five tools, as plain Python: what the test-writing agent can do, and nothing else.

WHAT this file does
    `Workspace` holds one pull request's checked-out code, its open gaps, and the
    tests the agent has written so far. Its five methods are the agent's only
    powers (receipts.ai.agent hands them to the model through MCP):

      read_file(path, start, end)   read the project's code, numbered, only
                                    inside this one checkout
      search_code(text)             find a plain piece of text in the project's
                                    Python files (no patterns, so a search can
                                    never run away)
      list_gaps()                   the gaps still open: planted bugs no test
                                    catches, changed lines no test runs, claims
                                    no test proves yet
      add_test(file, code, pins_down, target)
                                    add one test function to a COPY of an
                                    existing test file (or replace one of its
                                    own earlier tests of the same name)
      check()                       run the tests written so far, in the sealed
                                    box, and report for each: did it load, did
                                    it pass, its result on the old code, which
                                    gaps it now closes

WHY it exists
    An AI agent can do exactly what its tools let it do. These five cannot run a
    command, change the project's code, change an existing test, or reach the
    internet: the only file they write is the copy, and every run happens in the
    sealed box through the runner given to the workspace.

WHY this particular way
    - The agent reads only the files git tracks (and the copy files it wrote
      itself): installed packages, Receipts' scratch folders, the old code's
      checkout and anything else untracked stay out of reach, with no list of
      folder names to keep up to date. Paths are resolved, so a link cannot
      lead outside the checkout.
    - Each tool returns plain text with fixed limits on its size, so a huge file
      or a huge search result cannot flood the agent's context.
    - The runs are given as functions (`Runner`), so the tools are tested here
      without a box, and the AI job plugs in the real box.

EXAMPLE
    ws = Workspace(root=Path("."), gaps=[...], runner=runner)
    ws.add_test("tests/test_web_response.py", "def test_x():\\n    assert ...", "It pins down ...", "g1")
    print(ws.check())
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from receipts.gates import Candidate, parse_candidate
from receipts.measure import CANNOT_LOAD, OWN_CHECK, PASSES, outcome_of

# No size limits of Receipts' own on a tool's answer: Claude Code's documented limit for an MCP tool's answer
# applies (it warns above 10,000 tokens and cuts above its maximum), and the agent can ask for part of a file.
# The tests it may write: one per open gap at most (each test is written for a gap; page 02, 7.2), so the
# gates' runs after it stops are bounded by step 6's own limits.


def tracked_files(root: Path) -> frozenset[str]:
    """The project's own files: exactly what git tracks (no installed packages, no scratch, no secrets)."""
    done = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    return (
        frozenset(name for name in done.stdout.split("\0") if name) if done.returncode == 0 else frozenset()
    )


@dataclass
class Runner:
    """The runs `check` needs, each in the sealed box. Results map a test's name to a failure text (None = passed)."""

    on_new: Callable[[list[Candidate]], dict[str, str | None]]
    on_old: Callable[[list[Candidate]], dict[str, str | None]]
    lines_run: Callable[[list[Candidate]], dict[str, set[tuple[str, int]]]]
    catches: Callable[[list[Candidate], dict[str, Any]], set[str]]  # names that fail with this planted bug


@dataclass
class Workspace:
    root: Path
    gaps: list[dict[str, Any]]  # step 6's gaps and step 7.1's claims, each with an "id"
    runner: Runner
    candidates: dict[str, Candidate] = field(default_factory=dict)
    round: int = 1
    results: dict[str, dict[str, Any]] = field(default_factory=dict)  # by test name: what check() found
    closed: dict[str, str] = field(default_factory=dict)  # gap id -> the test that closes it
    log: list[str] = field(default_factory=list)
    files: frozenset[str] | None = None  # the project's own files (git ls-files), read once when first needed
    test_folders: frozenset[str] = frozenset({"tests"})  # where the project's tests live (from the test map)

    # ------------------------------------------------------------ reading

    def _readable(self) -> frozenset[str]:
        if self.files is None:
            self.files = tracked_files(self.root)
        return self.files | {c.copy_file for c in self.candidates.values()}

    def _inside(self, path: str) -> Path:
        """A file the agent may read: one git tracks (or a copy file it wrote), inside the project."""
        root = self.root.resolve()
        target = (root / path).resolve()
        if root not in target.parents:
            raise ValueError("only files inside the project can be read")
        if target.relative_to(root).as_posix() not in self._readable():
            raise ValueError("that file is not one of the project's own files (git does not track it)")
        return target

    def read_file(self, path: str, start: int = 1, end: int | None = None) -> str:
        self.log.append(f"read_file {path} {start}-{end}")
        target = self._inside(path)
        if not target.is_file():
            return f"no such file: {path}"
        lines = target.read_text(errors="replace").splitlines()
        start = max(1, start)
        end = min(len(lines), end or len(lines))
        body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(start, end + 1))
        more = f"\n(file has {len(lines)} lines; read more with start={end + 1})" if end < len(lines) else ""
        return body + more

    def search_code(self, text: str) -> str:
        self.log.append(f"search_code {text!r}")
        if not text.strip():
            return "give a piece of text to search for"
        hits = []
        root = self.root.resolve()
        for name in sorted(n for n in self._readable() if n.endswith(".py")):
            file = root / name
            if not file.is_file():
                continue
            for number, line in enumerate(file.read_text(errors="replace").splitlines(), start=1):
                if text in line:
                    hits.append(f"{name}:{number}: {line.strip()}")
        return "\n".join(hits) or "no match"

    def list_gaps(self) -> str:
        self.log.append("list_gaps")
        open_gaps = [g for g in self.gaps if g["id"] not in self.closed]
        if not open_gaps:
            return "every gap is closed"
        return "\n".join(_describe(g) for g in open_gaps)

    # ------------------------------------------------------------ writing

    def add_test(self, file: str, code: str, pins_down: str, target: str = "") -> str:
        """Add one test function to a copy of an existing test file. Never touches the original."""
        self.log.append(f"add_test {file}")
        source = self._inside(file)
        relative = source.relative_to(self.root.resolve()).as_posix()
        # An existing test file, by the same rule as step 2 (receipts.changes.file_kind): pytest's naming, in
        # one of the folders where the project's tests live.
        folder = relative.rsplit("/", 1)[0] if "/" in relative else "."
        in_tests = any(folder == f or folder.startswith(f + "/") for f in self.test_folders)
        name_ok = source.suffix == ".py" and (
            source.name.startswith("test_") or source.name.endswith("_test.py")
        )
        if not (source.is_file() and name_ok and in_tests):
            return "refused: the file must be an existing test file of the project (test_*.py in its tests' folders)"
        try:
            function = parse_candidate(code)
        except ValueError as error:
            return f"refused: {error}"
        if f"def {function.name}(" in source.read_text():
            return f"refused: {function.name} already exists in {file}; existing tests cannot be changed"
        if function.name not in self.candidates and len(self.candidates) >= len(self.gaps):
            return f"refused: one test per open gap at most ({len(self.gaps)} gaps)"
        self.candidates[function.name] = Candidate(
            name=function.name, source_file=relative, code=code.strip() + "\n",
            pins_down=pins_down.strip(), target=target, round=self.round,
        )  # fmt: skip
        self.results.pop(function.name, None)  # a replaced test is checked again
        # ...and the gaps its earlier version closed open again, until a check says what the new version closes.
        self.closed = {gap: test for gap, test in self.closed.items() if test != function.name}
        self._write_copies()
        return f"added {function.name} to the copy of {relative}; run check to see how it does"

    def _write_copies(self) -> None:
        """Each copy file = the original test file + the candidates written for it."""
        by_copy: dict[str, list[Candidate]] = {}
        for candidate in self.candidates.values():
            by_copy.setdefault(candidate.copy_file, []).append(candidate)
        for copy, members in by_copy.items():
            original = (self.root / members[0].source_file).read_text()
            added = "".join(f"\n\n{c.code}" for c in sorted(members, key=lambda c: c.name))
            (self.root / copy).write_text(original.rstrip("\n") + "\n" + added)

    def remove_copies(self) -> None:
        for candidate in self.candidates.values():
            (self.root / candidate.copy_file).unlink(missing_ok=True)

    # ------------------------------------------------------------ checking

    def check(self) -> str:
        """Run the tests not yet checked: new code, old code, lines run, planted bugs caught."""
        self.log.append("check")
        pending = [c for name, c in self.candidates.items() if name not in self.results]
        if pending:
            new = self.runner.on_new(pending)
            old = self.runner.on_old(pending)
            lines = self.runner.lines_run(pending)
            for candidate in pending:
                self.results[candidate.name] = {
                    "new": new.get(candidate.name, "no result"),
                    "old": old.get(candidate.name, "no result"),
                    "lines": sorted(lines.get(candidate.name, set())),
                    "caught": [],
                }
            passing = [c for c in pending if self.results[c.name]["new"] is None]
            for gap in self.gaps:
                if gap["kind"] == "planted bug not caught":
                    # Tried with every new passing test that runs its line, even when another test caught it already:
                    # the planted bugs a test catches are its own guard receipt (receipts.gates.decide). 30 Nov 2026:
                    # skipping a "closed" bug left a rewritten test, which caught it, with no catch at all.
                    runners = [
                        c for c in passing
                        if (gap["path"], gap["line"]) in {tuple(x) for x in self.results[c.name]["lines"]}
                    ]  # fmt: skip
                    if runners:
                        for name in sorted(self.runner.catches(runners, gap)):
                            self.results[name]["caught"].append(gap["id"])
                            self.closed.setdefault(gap["id"], name)
                elif gap["id"] in self.closed:
                    continue
                elif gap["kind"] == "no test runs this line":
                    for c in passing:
                        if (gap["path"], gap["line"]) in {tuple(x) for x in self.results[c.name]["lines"]}:
                            self.closed[gap["id"]] = c.name
                            break
                elif gap["kind"] == "claim":
                    for c in passing:
                        result = self.results[c.name]
                        if c.target == gap["id"] and outcome_of(result["old"]) == OWN_CHECK:
                            self.closed[gap["id"]] = c.name
                            break
        return self.report()

    def report(self) -> str:
        lines = []
        for name, candidate in sorted(self.candidates.items()):
            result = self.results.get(name)
            if result is None:
                lines.append(f"{name}: not checked yet")
                continue
            new, old = outcome_of(result["new"]), outcome_of(result["old"])
            text = f"{name}: on the new code it {_words(new, result['new'])}; on the old code it {_words(old, result['old'])}"
            closes = sorted(gap for gap, test in self.closed.items() if test == name)
            if closes:
                text += f"; closes {', '.join(closes)}"
            lines.append(text + f" ({candidate.copy_file})")
        open_count = sum(1 for g in self.gaps if g["id"] not in self.closed)
        lines.append(f"gaps still open: {open_count} of {len(self.gaps)}")
        return "\n".join(lines)


def _words(outcome: str, text: str | None) -> str:
    if outcome == PASSES:
        return "passes"
    first = next((line.strip() for line in (text or "").splitlines() if line.strip()), "")
    return f"{'cannot load' if outcome == CANNOT_LOAD else outcome}: {first[:200]}"


def _describe(gap: dict[str, Any]) -> str:
    if gap["kind"] == "planted bug not caught":
        return (f"{gap['id']}: planted bug not caught by any test, line {gap['line']} of {gap['path']}:"
                f" `{gap['before']}` changed to `{gap['after']}`")  # fmt: skip
    if gap["kind"] == "no test runs this line":
        return f"{gap['id']}: no test runs line {gap['line']} of {gap['path']}: `{gap.get('code', '')}`"
    return f"{gap['id']}: claim no test proves yet: {gap.get('claim', '')}"


def numbered_gaps(step_6_gaps: list[dict[str, Any]], claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Step 6's gaps and step 7.1's claims, each with a short id the agent and the comment can refer to."""
    gaps = [{**gap, "id": f"g{n}"} for n, gap in enumerate(step_6_gaps, start=1)]
    gaps += [{**claim, "kind": "claim", "id": f"c{n}"} for n, claim in enumerate(claims, start=1)]
    return gaps
