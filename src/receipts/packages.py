"""Step 5.1, "Compare the installed packages" (no AI).

WHAT this file does
    - `parse_freeze(text)`: the installed packages from `uv pip freeze` output.
    - `moved(before, after)`: every package whose version changed, appeared or
      disappeared between the last good full run on the main code (step 1.4's
      packages.txt) and this run.
    - `describe(drift, by_pull)`: the comment's words, keeping apart what the
      pull request itself moves (the old and the new code installed today, in
      the same box) and what moved underneath everyone since the last good full
      run on the main code (that run's list against the old code today).

WHY it exists
    When a test fails on the old code too, or the verdict is "environment", the
    usual cause is a package that moved underneath everyone. Naming it saves the
    developer an afternoon.

WHY this particular way
    - Names are compared in their normal form (lower case, "-" for "_" and "."),
      as Python's packaging rules say, so "Foo_Bar" and "foo-bar" are one name.
    - Editable installs (the project itself) are left out: their "version" is a
      path, not a release.

EXAMPLE
    moved(parse_freeze("a==1\\n"), parse_freeze("a==2\\n")) -> [{"package": "a", "before": "1", "after": "2"}]
"""

from __future__ import annotations

import re


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_freeze(text: str) -> dict[str, str]:
    packages = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "-e ")):
            continue
        if "==" in line:
            name, _, version = line.partition("==")
        elif " @ " in line:
            name, _, version = line.partition(" @ ")
        else:
            continue
        packages[_normal(name.strip())] = version.strip()
    return packages


def moved(before: dict[str, str], after: dict[str, str]) -> list[dict[str, str | None]]:
    changes = []
    for name in sorted(set(before) | set(after)):
        if before.get(name) != after.get(name):
            changes.append({"package": name, "before": before.get(name), "after": after.get(name)})
    return changes


def _words(change: dict[str, str | None]) -> str:
    if change["before"] is None:
        return f"package {change['package']} appeared (version {change['after']})"
    if change["after"] is None:
        return f"package {change['package']} disappeared (was version {change['before']})"
    return f"package {change['package']} moved from version {change['before']} to {change['after']}"


def describe(drift: list[dict[str, str | None]], by_pull: list[dict[str, str | None]] | None) -> str:
    """The comment's words for the two kinds of move, five packages at most for each.

    by_pull: what the pull request itself moves (the old and the new code, both
    installed today in the same box); None when the old code could not be
    installed, so a move cannot be put on one side or the other.
    drift: what moved underneath everyone since the last good full run on the
    main code (that run's list, against the old code installed today).
    """
    parts = []
    if by_pull:
        more = f" and {len(by_pull) - 5} more" if len(by_pull) > 5 else ""
        parts.append("this pull request moves " + "; ".join(_words(c) for c in by_pull[:5]) + more)
    if drift:
        more = f" and {len(drift) - 5} more" if len(drift) > 5 else ""
        source = ("since the last good full run on the main code, " if by_pull is not None
                  else "since the last good full run on the main code (this pull request or the outside world), ")  # fmt: skip
        parts.append(source + "; ".join(_words(c) for c in drift[:5]) + more)
    return "; ".join(parts)
