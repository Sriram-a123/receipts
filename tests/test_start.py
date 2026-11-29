"""Tests for who and what starts Receipts on a pull request ([start] settings).

WHAT is tested, and WHY
    Each switch of page 02's "Who and what starts it" on its own, read from the
    pull request's own record on GitHub: a label, drafts, outside contributors,
    and folders. The default (nothing set) starts on every pull request.
"""

from __future__ import annotations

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
