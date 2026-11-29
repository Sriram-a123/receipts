"""Tests for `receipts setup`: the settings file it proposes from a project's own files.

WHAT is tested, and WHY
    - On aiohttp's REAL files (tests/fixtures/aiohttp_setup): the package folder,
      the install commands (the same two aiohttp's CI uses), the files whose
      change means every test runs (followed through every "-r" include of the
      test requirements), the files no test reads, and the release-note rules
      from towncrier's settings. aiohttp's pytest settings already record per
      test, so no pytest arguments are proposed.
    - The proposal is a valid settings file as it stands.
    - A project with no requirements files and no per-test recording gets the
      plain proposal: pytest and pytest-cov, and per-test recording switched on.
    - A project that runs text files as tests (doctest_glob) is not told that
      its top-level text files are read by no test.
"""

from __future__ import annotations

from pathlib import Path

from receipts.settings import parse_settings
from receipts.setup import propose, requirement_files

AIOHTTP = Path(__file__).parent / "fixtures" / "aiohttp_setup"


def test_the_proposal_for_aiohttp_from_its_real_files():
    settings = parse_settings(propose(AIOHTTP))
    assert settings.package_prefix == "aiohttp/"
    assert settings.box.install == [
        "uv pip install -r requirements/test.in -c requirements/test.txt",
        "uv pip install -e .",
    ]
    assert settings.box.pytest_args == []  # aiohttp's pytest.ini already has --cov-context=test
    assert set(settings.run_everything) >= {
        "requirements/test.in", "requirements/base.in", "requirements/runtime-deps.in",
        "requirements/test-common.in", "requirements/test-common-base.in", "requirements/test.txt",
        "pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", ".coveragerc.toml", ".github/receipts.toml",
    }  # fmt: skip
    assert "requirements/test-ft.in" not in settings.run_everything  # not read by the proposed install
    assert settings.no_tests_read == ["docs/", "CHANGES/", ".github/", "/*.md", "/*.rst", "/*.txt"]
    notes = settings.notes
    assert notes is not None and notes.folder == "CHANGES/" and notes.filename == "{issue}.{type}.rst"
    assert {"bugfix", "feature", "deprecation", "breaking", "doc", "misc"} <= set(notes.types)


def test_requirement_includes_are_followed_to_the_end():
    files = requirement_files(AIOHTTP, "requirements/test.in")
    assert files[0] == "requirements/test.in" and "requirements/runtime-deps.in" in files


def test_a_plain_project(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "tiny-lib"\n')
    (tmp_path / "tiny_lib").mkdir()
    (tmp_path / "tiny_lib" / "__init__.py").write_text("")
    settings = parse_settings(propose(tmp_path))
    assert settings.package_prefix == "tiny_lib/"
    assert settings.box.install == ["uv pip install -e .", "uv pip install pytest pytest-cov"]
    assert settings.box.pytest_args == ["--cov=tiny_lib", "--cov-context=test"]
    assert settings.notes is None


def test_text_files_that_are_tests_are_not_listed_as_read_by_no_test(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --doctest-glob=*.rst\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "__init__.py").write_text("")
    settings = parse_settings(propose(tmp_path))
    assert "/*.rst" not in settings.no_tests_read


def test_the_command_never_writes_over_an_existing_file(tmp_path, capsys):
    from receipts.cli import main

    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "__init__.py").write_text("")
    assert main(["setup", "--root", str(tmp_path), "--write"]) == 0
    written = (tmp_path / ".github" / "receipts.toml").read_text()
    (tmp_path / ".github" / "receipts.toml").write_text("# the team's own\n")
    assert main(["setup", "--root", str(tmp_path), "--write"]) == 1
    assert (tmp_path / ".github" / "receipts.toml").read_text() == "# the team's own\n"
    assert parse_settings(written).package_prefix == "lib/"


def test_a_project_pinned_with_uv(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "lib"\n')
    (tmp_path / "uv.lock").write_text("version = 1\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "__init__.py").write_text("")
    settings = parse_settings(propose(tmp_path))
    assert settings.box.install == ["uv sync --frozen --all-extras --all-groups", "uv pip install pytest-cov"]
    assert "uv.lock" in settings.run_everything
