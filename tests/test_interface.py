"""Tests for step 8.2, the public-interface comparison.

WHAT is tested, and WHY
    - On the REAL copy of aiohttp when it is present on this machine: the
      interface must include StreamResponse.last_modified as a writable property,
      and must leave private modules out (skipped elsewhere, e.g. on GitHub).
    - On two small versions of a package built in a temporary folder: a removed
      public name, a new one, a reshaped function, a re-export that disappears,
      and a body-only change (which must reshape nothing, so a bug fix stays
      silent).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from receipts.interface import compare, public_interface

COPY = Path.home() / "code" / "aiohttp-receipts-demo"


@pytest.mark.skipif(not (COPY / "aiohttp" / "__init__.py").exists(), reason="the copy of aiohttp is not here")
def test_real_aiohttp_interface():
    names = public_interface(COPY, "aiohttp")
    shape = names["aiohttp.web_response.StreamResponse.last_modified"]
    assert shape.startswith("attribute") and "property" in shape and "writable" in shape
    assert not any(
        part.startswith("_") and part not in ("__init__", "__call__") for n in names for part in n.split(".")
    )
    assert len(names) > 1000


def _package(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / "pkg" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_compare_two_versions(tmp_path: Path):
    old = _package(
        tmp_path / "old",
        {
            "__init__.py": "from .core import Thing\n",
            "core.py": "class Thing:\n    def run(self, a: int) -> int:\n        return a\n\n\ndef gone():\n    pass\n\n\ndef fixed(x):\n    return x + 1\n",
        },
    )
    new = _package(
        tmp_path / "new",
        {
            "__init__.py": "",
            "core.py": "class Thing:\n    def run(self, a: int, b: int = 0) -> int:\n        return a + b\n\n\ndef fresh():\n    pass\n\n\ndef fixed(x):\n    return x + 2\n",
        },
    )
    diff = compare(public_interface(old, "pkg"), public_interface(new, "pkg"))
    assert diff["added"] == ["pkg.core.fresh"]
    assert diff["removed"] == ["pkg.Thing", "pkg.core.gone"]  # the re-export and the function
    assert diff["reshaped"] == ["pkg.core.Thing.run"]  # a new parameter
    assert "pkg.core.fixed" not in diff["reshaped"]  # a body-only change reshapes nothing
