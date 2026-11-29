"""Step 8.2, the public interface of the old and the new code, and how it changed (no AI).

WHAT this file does
    `public_interface(root, package)` lists every public name of a Python package
    with its shape: a function's parameters, a class's bases, an attribute's type
    and labels (for example "property, writable"), or what a re-exported name
    points to. `compare(old, new)` says which public names were added, removed
    or reshaped between two versions.

WHY it exists
    The release note's type follows from it by rule (page 02, step 8.3): a public
    name removed means "breaking", a new public name means "feature". It is also
    one of the sources the note's sentences may cite, and it is the first piece of
    checking a release before it goes out.

WHY this particular way
    - griffe reads the code without importing or running it, so a pull request's
      code is never executed to build this list (it can run outside the box).
    - "Public" means no part of the name starts with an underscore, except the
      special methods people call through the class (__init__, __call__).
    - Re-exported names (for example aiohttp.web.Response, which is
      aiohttp.web_response.Response) are kept as names pointing to their target,
      because removing one from a package breaks the users who import it there.
    - Only the shape is compared, never the body: a bug fix inside a function
      reshapes nothing, so the comparison stays silent when the interface did not
      change.

EXAMPLE
    old = public_interface(Path("../aiohttp-receipts-old-code"), "aiohttp")
    new = public_interface(Path("."), "aiohttp")
    compare(old, new) -> {"added": [], "removed": [], "reshaped": []}
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import griffe

CALLABLE_SPECIALS = {"__init__", "__call__"}


def _is_public(name: str) -> bool:
    return not name.startswith("_") or name in CALLABLE_SPECIALS


def _shape(member: Any) -> str:
    if member.is_alias:
        return f"alias of {member.target_path}"
    kind = member.kind.value
    if kind == "function":
        params = []
        for p in member.parameters:
            text = f"{p.kind.value}:{p.name}"
            if p.annotation is not None:
                text += f": {p.annotation}"
            if p.default is not None:
                text += f" = {p.default}"
            params.append(text)
        returns = f" -> {member.returns}" if member.returns is not None else ""
        return f"function({', '.join(params)}){returns}"
    if kind == "class":
        return f"class({', '.join(str(base) for base in member.bases)})"
    if kind == "attribute":
        labels = ", ".join(sorted(member.labels)) if member.labels else ""
        return f"attribute: {member.annotation}" + (f" [{labels}]" if labels else "")
    return kind


def public_interface(root: Path, package: str) -> dict[str, str]:
    """Every public name of the package under root, with its shape."""
    loaded = griffe.load(package, search_paths=[str(root)], allow_inspection=False, resolve_aliases=False)
    names: dict[str, str] = {}

    def walk(obj: Any, path: str) -> None:
        for name, member in obj.members.items():
            if not _is_public(name):
                continue
            full = f"{path}.{name}"
            names[full] = _shape(member)
            if not member.is_alias and member.kind.value in ("module", "class"):
                walk(member, full)

    walk(loaded, package)
    return names


def compare(old: dict[str, str], new: dict[str, str]) -> dict[str, list[str]]:
    """Public names added, removed and reshaped between two versions."""
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "reshaped": sorted(name for name in set(old) & set(new) if old[name] != new[name]),
    }
