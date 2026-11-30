"""The side-by-side with plain Claude (the starter plan of 28 Nov 2026): 5 pull requests, on the subscription.

WHAT this script does
    prepare  for one of the 5 pull requests in proof/data/split.json
             ("plain_ai_comparison"), writes a folder with the code as the
             pull request left it, WITHOUT the author's tests and note (the same
             "hidden" state Receipts sees), and TASK.md with its title and text,
             cleaned of links and mentions. The folder is what plain Claude gets.
    collect  after plain Claude has worked in that folder (see
             proof/plain-ai/plain-ai.yml), takes the tests it wrote as a patch,
             after checking that no credential appears in anything it produced.
             proof/replay.py --mode plain-ai then runs that patch through
             Receipts' step 6, so plain Claude's tests are graded on the same
             planted bugs as Receipts' kept tests.

WHY it exists
    An interviewer's first question will be "couldn't Claude just do this
    alone?". With 5 pull requests this gives examples side by side ("here is
    what plain Claude wrote; here is what Receipts kept"), not a score.

WHY this particular way (the starter plan's safety points)
    - Plain Claude works the normal way, with its own command line, so it runs
      in a private repository's job (its logs visible only to the owner), with
      Claude Code's sandbox on, reaching only Python's package site, with no
      other secret in the job; the job scans everything plain Claude wrote with
      gitleaks (pinned, as in Receipts' publisher) and keeps nothing if it finds
      a secret; the collect step takes only a folder that scan marked.
    - Plain Claude gets the same turn limit as Receipts' own agent (25), so the
      two are compared on equal terms.
    - The exact settings are in proof/plain-ai/settings.json, and are confirmed
      with him before the first run, as agreed ("decide how to be more secure
      when we do it").

EXAMPLE
    uv run python proof/plain_ai.py prepare --pull 13001 --upstream ~/code/receipts-data/aiohttp-upstream \\
        --copy ~/code/aiohttp-receipts-demo --out ~/code/receipts-data/plain-ai
    uv run python proof/plain_ai.py collect --before .../13001/work --after .../13001-after --out proof/results/plain-ai/13001
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
SCANNED = ".secret-scan-passed"  # written by the plain-ai job after gitleaks found nothing in the folder


def tests_patch(before: Path, after: Path) -> str:
    """Every test file plain Claude added or changed, as one unified diff (only under tests/)."""
    chunks = []
    for file in sorted((after / "tests").rglob("*.py")) if (after / "tests").exists() else []:
        relative = file.relative_to(after).as_posix()
        old_file = before / relative
        old = old_file.read_text(errors="replace") if old_file.exists() else ""
        new = file.read_text(errors="replace")
        if old != new:
            chunks.extend(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                               "/dev/null" if not old_file.exists() else f"a/{relative}",
                                               f"b/{relative}"))  # fmt: skip
    return "".join(chunks)


def prepare(pull: int, upstream: Path, copy: Path, out: Path) -> int:
    sys.path.insert(0, str(HERE))
    from replay import UPSTREAM, _gh, _git, clean_text, overlay_tree, plan

    pool = {p["number"]: p for p in json.loads((HERE / "data" / "pr-pool.json").read_text())["pull_requests"]}
    entry = pool[pull]
    entry["base_sha_for_replay"] = _git(upstream, "rev-parse", f"{entry['merge_commit_sha']}^1")
    steps = plan(entry, "hidden", copy, upstream)
    _git(copy, "fetch", "--quiet", str(upstream), steps["base"], steps["merge"])
    tree = overlay_tree(copy, steps["base"], steps["applied"], steps["merge"])
    work = out / str(pull) / "work"
    work.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "-C", str(copy), "archive", "--format=tar", tree], capture_output=True, check=True
    )
    subprocess.run(["tar", "-x", "-C", str(work)], input=archive.stdout, check=True)
    details = json.loads(_gh("api", f"repos/{UPSTREAM}/pulls/{pull}"))
    (work / "TASK.md").write_text(
        f"# {clean_text(details.get('title') or '')}\n\n{clean_text(details.get('body') or '')}\n"
    )
    print(f"prepared {work}")
    return 0


def collect(before: Path, after: Path, out: Path) -> int:
    # The folder comes from the plain-ai job, which scans everything plain Claude wrote with gitleaks (the same
    # pinned secret scanner as Receipts' publisher) and marks the folder only when it found nothing.
    if not (after / SCANNED).is_file():
        print(
            f"refused: {after} was not marked as scanned by the plain-ai job's secret scanner; nothing saved"
        )
        return 1
    patch = tests_patch(before, after)
    out.mkdir(parents=True, exist_ok=True)
    (out / "tests.patch").write_text(patch)
    print(f"{tests_written(patch)} test function(s) written by plain Claude; patch in {out / 'tests.patch'}")
    return 0


def tests_written(patch: str) -> int:
    """How many test functions the patch adds: "def test…" or "async def test…", at any depth (in a class too).

    The count once looked only for "+def test" at the start of a line: of plain Claude's seven tests of 30 Nov
    2026 it found one, because the others are "async def", inside a class, or both.
    """
    return len(re.findall(r"^\+[ \t]*(?:async[ \t]+)?def test", patch, flags=re.MULTILINE))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("prepare")
    one.add_argument("--pull", type=int, required=True)
    one.add_argument("--upstream", type=Path, required=True)
    one.add_argument("--copy", type=Path, required=True)
    one.add_argument("--out", type=Path, required=True)
    two = commands.add_parser("collect")
    two.add_argument("--before", type=Path, required=True)
    two.add_argument("--after", type=Path, required=True)
    two.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        return prepare(args.pull, args.upstream, args.copy, args.out)
    return collect(args.before, args.after, args.out)


if __name__ == "__main__":
    sys.exit(main())
