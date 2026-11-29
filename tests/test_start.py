"""Tests for who and what starts Receipts on a pull request ([start] settings).

WHAT is tested, and WHY
    Each switch of page 02's "Who and what starts it" on its own, read from the
    pull request's own record on GitHub: a label, drafts, outside contributors,
    and folders. The default (nothing set) starts on every pull request.
    - The two events that only touch the pull request's record: adding a label
      starts Receipts only for the [start] label; marking a draft ready starts it
      only when drafts are not checked.
    - `receipts start` reads the [start] settings from the main code, so a pull
      request cannot switch Receipts off for itself, and counts both names of a
      moved file.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from receipts.settings import Start
from receipts.start import should_start

PULL = {"labels": [{"name": "bug"}], "draft": False, "author_association": "CONTRIBUTOR"}


def test_by_default_every_pull_request_starts():
    assert should_start(Start(), PULL, ["docs/x.rst"]) == (True, "starts")


def test_each_switch():
    assert (
        should_start(Start(label="receipts"), PULL, [])[1]
        == 'the pull request does not carry the label "receipts"'
    )
    assert should_start(Start(label="bug"), PULL, [])[0] is True
    assert should_start(Start(drafts=False), {**PULL, "draft": True}, [])[0] is False
    assert should_start(Start(outsiders=False), PULL, [])[0] is False  # a CONTRIBUTOR cannot write here
    assert should_start(Start(outsiders=False), {**PULL, "author_association": "MEMBER"}, [])[0] is True
    assert should_start(Start(paths=["aiohttp/"]), PULL, ["docs/x.rst"])[0] is False
    assert should_start(Start(paths=["aiohttp/"]), PULL, ["aiohttp/web.py"])[0] is True


def test_a_label_starts_receipts_only_when_it_is_the_start_label():
    labeled = {**PULL, "labels": [{"name": "bug"}, {"name": "receipts"}]}
    assert (
        should_start(Start(label="receipts"), labeled, [], action="labeled", added_label="receipts")[0]
        is True
    )
    stays, reason = should_start(Start(label="receipts"), labeled, [], action="labeled", added_label="bug")
    assert stays is False and "the earlier results stand" in reason
    assert (
        should_start(Start(), labeled, [], action="labeled", added_label="bug")[0] is False
    )  # no start label


def test_marking_a_draft_ready_starts_receipts_only_when_drafts_were_skipped():
    assert should_start(Start(drafts=False), PULL, [], action="ready_for_review")[0] is True
    stays, reason = should_start(Start(), PULL, [], action="ready_for_review")
    assert stays is False and "already checked while it was a draft" in reason


SETTINGS = """package_prefix = "pkg/"

[box]
image = "ghcr.io/astral-sh/uv@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca"
install = ["uv pip install -e ."]
"""
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip


def _repo_with_a_pull_request(root: Path, main: dict[str, str], pull: dict[str, str | None]) -> None:
    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=GIT_ENV)

    git("init", "-q", "-b", "main")
    for name, text in main.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", "the main code")
    git("checkout", "-q", "-b", "feature")
    for name, text in pull.items():
        if text is None:  # "old -> new": a move
            old_name, new_name = name.split(" -> ")
            (root / new_name).parent.mkdir(parents=True, exist_ok=True)
            git("mv", old_name, new_name)
            continue
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", "the pull request")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "trial merge", "feature")


def _start(root: Path, monkeypatch, event: dict) -> dict:
    from receipts.cli import main

    (root / "event.json").write_text(json.dumps(event))
    monkeypatch.chdir(root)
    assert main(["start", "--event", "event.json", "--out", "out"]) == 0
    return json.loads((root / "out" / "gate.json").read_text())


def test_a_pull_request_cannot_switch_receipts_off_for_itself(tmp_path, monkeypatch):
    # The main code checks only pull requests in pkg/; this pull request changes pkg/ but also narrows the
    # setting to a folder it does not touch. The main code's setting decides.
    _repo_with_a_pull_request(tmp_path, {".github/receipts.toml": SETTINGS + '\n[start]\npaths = ["pkg/"]\n',
                                         "pkg/a.py": "A = 1\n"},
                              {".github/receipts.toml": SETTINGS + '\n[start]\npaths = ["nowhere/"]\n',
                               "pkg/a.py": "A = 2\n"})  # fmt: skip
    gate = _start(tmp_path, monkeypatch, {"action": "synchronize", "pull_request": PULL})
    assert gate == {"run": True, "reason": "starts"}


def test_a_file_moved_out_of_a_watched_folder_counts_by_its_old_name(tmp_path, monkeypatch):
    main_files = {".github/receipts.toml": SETTINGS + '\n[start]\npaths = ["pkg/"]\n', "pkg/a.py": "A = 1\n"}
    _repo_with_a_pull_request(tmp_path, main_files, {"pkg/a.py -> lib/a.py": None})
    gate = _start(tmp_path, monkeypatch, {"action": "synchronize", "pull_request": PULL})
    assert gate["run"] is True


def test_a_changed_file_with_letters_outside_ascii_counts_for_the_folders_rule(tmp_path, monkeypatch):
    main_files = {".github/receipts.toml": SETTINGS + '\n[start]\npaths = ["pkg/"]\n', "pkg/a.py": "A = 1\n"}
    _repo_with_a_pull_request(tmp_path, main_files, {"pkg/naïve.py": "B = 2\n"})
    assert _start(tmp_path, monkeypatch, {"action": "synchronize", "pull_request": PULL})["run"] is True
