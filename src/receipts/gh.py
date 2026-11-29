"""Read-only access to GitHub's REST API through the `gh` command.

WHAT this file does
    Gives the rest of Receipts one function, `gh_get`, that reads a GitHub API
    path and returns the parsed JSON. With `paginate=True` it follows GitHub's
    "next page" links and returns every item from every page as one list.

WHY it exists
    The proof tools read public data from GitHub: aiohttp's pull requests and
    its CI runs. They must never write anything, and they must never handle a
    token themselves.

WHY this particular way
    - It calls the `gh` command, which is already signed in on the machine that
      runs it (or uses GITHUB_TOKEN inside GitHub Actions). The token never
      passes through this code, so it cannot end up in a log or a file by
      mistake. The rejected alternative, an HTTP library with a token read from
      the environment, would put the token inside this program.
    - Only GET is ever sent: `gh api` is called without `-X`, and without
      `-f`/`-F` fields, both of which would turn the request into a write.
    - With pagination, `gh` prints one JSON document per page; each page is
      parsed and its items are joined. A page can be a list (most endpoints) or
      an object holding the list under a key (for example the "workflow_runs"
      key of the Actions runs endpoint), so the caller names that key.

EXAMPLE
    files = gh_get("repos/aio-libs/aiohttp/pulls/12345/files", paginate=True)
    runs = gh_get("repos/aio-libs/aiohttp/actions/workflows/ci-cd.yml/runs?branch=master",
                  paginate=True, items_key="workflow_runs")
"""

from __future__ import annotations

import json
import subprocess
from typing import Any


class GitHubReadError(RuntimeError):
    """Raised when `gh api` fails; the message carries GitHub's own error text."""


def _split_json_documents(text: str) -> list[Any]:
    """Parse text that holds several JSON documents written one after another.

    `gh api --paginate` writes one JSON document per page with nothing
    between them, for example `[1,2][3]`. json.loads cannot read that, so the
    documents are decoded one at a time with raw_decode.
    """
    decoder = json.JSONDecoder()
    documents: list[Any] = []
    position = 0
    while position < len(text):
        # Skip the whitespace or newlines that may separate two pages.
        while position < len(text) and text[position].isspace():
            position += 1
        if position >= len(text):
            break
        document, position = decoder.raw_decode(text, position)
        documents.append(document)
    return documents


def join_pages(text: str, items_key: str | None = None) -> list[Any]:
    """Join the items of every page printed by `gh api --paginate` into one list."""
    items: list[Any] = []
    for page in _split_json_documents(text):
        if items_key is not None:
            items.extend(page.get(items_key, []))
        elif isinstance(page, list):
            items.extend(page)
        else:
            items.append(page)
    return items


def gh_get(path: str, *, paginate: bool = False, items_key: str | None = None) -> Any:
    """Read one GitHub API path with a GET request and return the parsed JSON."""
    command = ["gh", "api", "-H", "Accept: application/vnd.github+json", path]
    if paginate:
        command.insert(2, "--paginate")
    completed = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    if completed.returncode != 0:
        raise GitHubReadError(f"gh api {path} failed: {completed.stderr.strip()}")
    if paginate:
        return join_pages(completed.stdout, items_key)
    return json.loads(completed.stdout)


def gh_get_text(path: str) -> str:
    """Read a GitHub API path that answers with plain text, such as a job's log."""
    completed = subprocess.run(
        ["gh", "api", path], capture_output=True, text=True, errors="replace", check=False
    )
    if completed.returncode != 0:
        raise GitHubReadError(f"gh api {path} failed: {completed.stderr.strip()}")
    return completed.stdout
