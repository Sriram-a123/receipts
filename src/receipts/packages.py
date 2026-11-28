"""Step 5.1, "Compare the installed packages" (no AI).

WHAT this file does
    - `parse_freeze(text)`: the installed packages from `uv pip freeze` output.
    - `moved(before, after)`: every package whose version changed, appeared or
      disappeared between the last good full run on the main code (step 1.4's
      packages.txt) and this run.
    - `sentence(...)`: the comment's words, e.g. "package multidict moved from
      version 6.4.3 to 6.5.0; no file in this pull request changes dependencies".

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


def sentence(changes: list[dict[str, str | None]], dependencies_changed: bool) -> str:
    if not changes:
        return ""
    parts = []
    for change in changes[:5]:
        if change["before"] is None:
            parts.append(f"package {change['package']} appeared (version {change['after']})")
        elif change["after"] is None:
            parts.append(f"package {change['package']} disappeared (was version {change['before']})")
        else:
            parts.append(
                f"package {change['package']} moved from version {change['before']} to {change['after']}"
            )
    more = f" and {len(changes) - 5} more" if len(changes) > 5 else ""
    tail = ("this pull request changes dependency files" if dependencies_changed
            else "no file in this pull request changes dependencies")  # fmt: skip
    return "; ".join(parts) + more + f"; {tail}"
