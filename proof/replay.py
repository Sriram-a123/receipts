"""Replay one of aiohttp's merged pull requests on the copy, so Receipts runs on it as in real use.

WHAT this script does
    For one pull request of proof/data/split.json, in one of three modes:
      hidden    only the change to the code is applied: the author's tests and
                release note are kept aside as the answer key
      merged    everything is applied, to grade the author's own tests (step 6)
                and check the author's note (step 8.6)
      plain-ai  the code change plus the tests plain Claude wrote for it
                (proof/plain_ai.py), so step 6 grades those tests the same way
      hidden-bug       the code change plus one extra planted bug that no
                existing test catches (the hidden-bug group): do Receipts'
                written tests lock it in, or does it raise a question?
      kept-on-correct  the code change (without the bug) plus the tests kept
                in the hidden-bug replay: a kept test that fails here locked
                the bug in
    it
      1. builds, in a local clone of the copy, the main code as it was just
         before the pull request (aiohttp's tree at the pull request's base,
         without aiohttp's own GitHub automation, plus the copy's own files:
         Receipts' settings and workflows, and the notice about the copy);
      2. pushes that as the copy's main code, and waits for the recorder
         (step 1) to record it;
      3. pushes the pull request's version on a branch, opens a pull request in
         the copy with the original title and text, cleaned of links and of
         mentions of people, and waits for Receipts' jobs and comment;
      4. saves everything: the run's files, the AI job's files, the comment, and
         the answer key, into proof/results/<number>-<mode>/;
      5. closes the replayed pull request without merging it.
    Without --go it only prints what it would do.

WHY it exists
    The proof runs Receipts on real pull requests whose answers are known: what
    the authors wrote as tests and notes, and what a full run found. Replaying
    them on a separate copy means the original project is never touched and no
    one there gets a notification.

WHY this particular way
    - Trees are built with git's own plumbing (a temporary index), so nothing in
      the working folder changes and every file is exactly upstream's.
    - Links and "@name" mentions are removed from the text, and "owner/repo#N"
      references are reduced to plain words: GitHub then has nothing to notify.
    - Each replay is one command with one pull request, so a failure stops that
      replay only, and is reported, never swapped for another pull request.
    - Pull requests are replayed in the order they were merged, so the history
      the recorder keeps grows in the same order as it did for real.
    - Each file is taken from the run that makes it: the checks' files
      (receipts-run) from receipts-pr, the AI job's file (receipts-think) from
      receipts-ai, which is a workflow of its own.
    - The comment is collected once BOTH publish runs have finished (the
      publisher starts once for each of the two runs). GitHub records a run
      started by "workflow_run" on the main code's commit under the bare
      workflow name, so a publish run is found by the name receipts-publish.yml
      gives it: the run it publishes and that run's commit (30 Nov 2026: the
      first replay waited for a publish run on the pull request's own commit,
      which never exists).
    - The modes of ONE pull request can run side by side on the copy: they need
      the same main code, so the first one pushes it and the others reuse it
      (--on-current-main), which is checked tree for tree. Two different pull
      requests never run at once: each needs its own main code.

EXAMPLE
    uv run python proof/replay.py --pull 13001 --mode hidden \\
        --upstream ~/code/receipts-data/aiohttp-upstream --copy ~/code/aiohttp-receipts-demo \\
        --repo Sriram-a123/aiohttp-receipts-demo            # prints the plan
    ... --go                                                # does it
    ... --mode merged --go --on-current-main                # the same pull request's main code, reused
    ... --mode merged --go --on-current-main --resume       # picks up its own open pull request, if any
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from receipts.measure import planted_source

UPSTREAM = "aio-libs/aiohttp"
DATA = Path(__file__).parent / "data"
RESULTS = Path(__file__).parent / "results"
COPY_FILES = [".github/receipts.toml", "COPY-NOTICE.md"]  # plus every .github/workflows/receipts-*.yml
KEPT_ASIDE = ("tests/", "CHANGES/")  # the answer key in "hidden" mode
_URL = re.compile(r"https?://\S+")
_MENTION = re.compile(r"(?<![\w`])@([A-Za-z0-9][A-Za-z0-9-]*)")
_CROSS_REF = re.compile(r"\b[\w.-]+/[\w.-]+#(\d+)\b")


def clean_text(text: str) -> str:
    """Text for the copy: no links, no mentions, no references to another repository."""
    text = _URL.sub("(link removed)", text or "")
    text = _CROSS_REF.sub(r"issue \1", text)
    return _MENTION.sub(r"\1", text)


def split_changes(
    changed: list[tuple[str, str]], mode: str
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(applied, kept aside) from git's name-status pairs; .github/ is never applied (it is the copy's own)."""
    applied, aside = [], []
    for status, path in changed:
        if path.startswith(".github/"):
            continue
        if mode != "merged" and path.startswith(KEPT_ASIDE):
            aside.append((status, path))
        else:
            applied.append((status, path))
    return applied, aside


def _git(repo: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace",
                          env={**os.environ, **(env or {})}, check=False)  # fmt: skip
    if check and done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace", check=False)
    if done.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def overlay_tree(
    copy: Path, upstream_commit: str, changes: list[tuple[str, str]] | None, source: str | None
) -> str:
    """A tree: upstream's tree at upstream_commit, without .github/, plus the copy's own files from its main.

    With `changes` and `source`, those files are then set to their version at
    `source` (or removed, for a deleted file).
    """
    with tempfile.TemporaryDirectory() as folder:
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        _git(copy, "read-tree", f"{upstream_commit}^{{tree}}", env=env)
        _git(copy, "rm", "-r", "--cached", "--quiet", "--ignore-unmatch", ".github", env=env)
        own = [p for p in _git(copy, "ls-tree", "-r", "--name-only", "main").splitlines()
               if p in COPY_FILES or (p.startswith(".github/workflows/receipts-") and p.endswith(".yml"))]  # fmt: skip
        for path in own:
            blob = _git(copy, "rev-parse", f"main:{path}")
            _git(copy, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        for status, path in changes or []:
            if status.startswith("D"):
                _git(copy, "update-index", "--force-remove", path, env=env)
            else:
                mode, _kind, blob = _git(copy, "ls-tree", source or "", path).split()[:3]
                _git(copy, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}", env=env)
        return _git(copy, "write-tree", env=env)


def _wait_for(repo: str, workflow: str, sha: str, *, minutes: int = 90) -> dict:
    """Wait until the named workflow has a completed run for this commit; return that run."""
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        runs = json.loads(_gh("run", "list", "--repo", repo, "--workflow", workflow, "--commit", sha, "--json",
                              "databaseId,status,conclusion,headSha,createdAt,updatedAt", "--limit", "5"))  # fmt: skip
        done = [r for r in runs if r["status"] == "completed"]
        if done:
            return done[0]
        time.sleep(30)
    raise RuntimeError(f"{workflow} did not finish for {sha} within {minutes} minutes")


def _artifact_id(repo: str, run_id: Any, artifact: str) -> int | None:
    """The id of a run's artifact, found by its name; None when the run kept no such artifact."""
    found = _gh("api", f"repos/{repo}/actions/runs/{run_id}/artifacts", "--jq",
                f'[.artifacts[] | select(.name == "{artifact}" and (.expired | not)) | .id] | first // empty')  # fmt: skip
    return int(found.strip()) if found.strip() else None


def _fetch(path: str, target: Path, *, stall_seconds: int, poll: float = 5.0,
           command: tuple[str, ...] = ("gh", "api")) -> bool:  # fmt: skip
    """Write what `gh api <path>` sends into `target`. False when it failed, or sent nothing for `stall_seconds`.

    A download is never cut for being slow, only for standing still. On 30 Nov 2026 GitHub sent artifacts at
    about 55 KB/s, so one 38 MB artifact took about 12 minutes; a time limit on the whole download cut every try.
    """
    with target.open("wb") as sink:
        process = subprocess.Popen([*command, path], stdout=sink, stderr=subprocess.DEVNULL)
        size, still_since = -1, time.monotonic()
        while process.poll() is None:
            time.sleep(poll)
            now = target.stat().st_size
            if now != size:
                size, still_since = now, time.monotonic()
            elif time.monotonic() - still_since > stall_seconds:
                process.kill()
                process.wait()
                return False
    return process.returncode == 0


def _download(repo: str, run_id: Any, artifact: str, folder: Path, *, required: bool, tries: int = 4,
              stall_seconds: int = 120, pause: float = 10.0, artifact_id: Any = None, fetch: Any = None) -> bool:  # fmt: skip
    """Download one artifact of a run into `folder`; True when its files are there.

    A download that stands still is cut and made again (`_fetch`); a slow one is waited for. A download that
    failed was once skipped without a word, which left a replay's folder without the run's files: now a
    required artifact that cannot be had stops the replay. The AI job's artifact is not required when that job
    was switched off: its run keeps no file.
    """
    artifact_id = artifact_id or _artifact_id
    fetch = fetch or _fetch
    for attempt in range(tries):
        if attempt:
            time.sleep(pause)
        shutil.rmtree(folder, ignore_errors=True)  # a try that was cut may have left half of the files
        try:
            number = artifact_id(repo, run_id, artifact)
        except RuntimeError:  # GitHub did not answer the listing: try again
            continue
        if number is None:
            if not required:
                return False
            continue
        folder.parent.mkdir(parents=True, exist_ok=True)
        archive = folder.parent / f".{artifact}.zip"
        try:
            if fetch(f"repos/{repo}/actions/artifacts/{number}/zip", archive, stall_seconds=stall_seconds):
                with zipfile.ZipFile(archive) as packed:
                    packed.extractall(folder)
        except zipfile.BadZipFile:  # cut short: try again
            continue
        finally:
            archive.unlink(missing_ok=True)
        if folder.is_dir() and any(folder.iterdir()):
            return True
    if required:
        raise RuntimeError(
            f"the artifact {artifact} of run {run_id} could not be downloaded in {tries} tries"
        )
    return False


def _open_pull_request(repo: str, branch: str) -> dict[str, Any] | None:
    """The open pull request of `branch` on the copy, or None."""
    found = json.loads(_gh("pr", "list", "--repo", repo, "--head", branch, "--state", "open",
                           "--json", "number,headRefOid"))  # fmt: skip
    return found[0] if found else None


def picked_up(copy: Path, head_commit: str, base_commit: str, tree: str) -> str:
    """`head_commit` when it is this replay's own pull request: on the main code `base_commit`, with tree `tree`.

    A replay that stopped after its pull request opened (30 Nov 2026: the old download step gave up on GitHub's
    slow downloads) is started again with --resume; it picks up that pull request and its runs instead of opening
    another. Any other pull request on the same branch is refused: its results would not be this replay's.
    """
    if _git(copy, "rev-parse", f"{head_commit}^1") != base_commit:
        raise SystemExit(
            "the open pull request was made on other main code: close it, or run without --resume"
        )
    if _git(copy, "rev-parse", f"{head_commit}^{{tree}}") != tree:
        raise SystemExit(
            "the open pull request holds other code than this replay's: close it, or run without --resume"
        )
    return head_commit


PUBLISHED_RUNS = ("receipts-pr", "receipts-ai")  # receipts-publish.yml starts once when each of these ends


def publish_title(workflow: str, sha: str) -> str:
    """The name receipts-publish.yml gives its run (its `run-name`): the run it publishes, and that run's commit.

    It is the only exact link from a publish run back to the pull request's run: GitHub records a run
    started by "workflow_run" on the main code's commit, under the bare workflow name.
    """
    return f"receipts-publish for {workflow} at {sha}"


def finished_publishing(runs: list[dict], sha: str, *, ai_skipped: bool = False) -> list[dict] | None:
    """The finished publish runs for the commit's checks and AI job, or None while either is missing or running.

    Each publish run reads the newest finished run of both, and they run one at a time per commit, so the
    last one to run posts everything there is: once both have finished, the comment is complete. An AI job
    that was switched off (its run ended "skipped") has nothing to post, so then the checks' publish is enough.
    """
    found: list[dict] = []
    for workflow in PUBLISHED_RUNS[:1] if ai_skipped else PUBLISHED_RUNS:
        mine = [r for r in runs if r.get("displayTitle") == publish_title(workflow, sha)]
        if not mine or any(r.get("status") != "completed" for r in mine):
            return None
        found += mine
    return found


def _wait_for_publishing(repo: str, sha: str, *, ai_skipped: bool, minutes: int = 30) -> list[dict]:
    """Wait until the publisher has finished for both of the commit's runs; return those publish runs."""
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        runs = json.loads(_gh("run", "list", "--repo", repo, "--workflow", "receipts-publish.yml", "--json",
                              "databaseId,status,conclusion,displayTitle,createdAt,updatedAt", "--limit", "40"))  # fmt: skip
        done = finished_publishing(runs, sha, ai_skipped=ai_skipped)
        if done:
            return done
        time.sleep(30)
    raise RuntimeError(f"receipts-publish did not finish for both runs of {sha} within {minutes} minutes")


def reusable_main(copy: Path, base_tree: str) -> str | None:
    """The copy's main commit (origin/main, as last fetched) when its tree is exactly `base_tree`, else None.

    Another replay of the SAME pull request (another mode) pushed it and the recorder recorded it, so this
    replay can open its pull request on it, side by side with the other, instead of pushing the same code
    again. Any other main code is never reused: the pull request would be compared with the wrong code.
    """
    main = _git(copy, "rev-parse", "origin/main")
    return main if _git(copy, "rev-parse", f"{main}^{{tree}}") == base_tree else None


def plan(entry: dict, mode: str, copy: Path, upstream: Path) -> dict:
    """What a replay will do, worked out without changing anything."""
    base, merge = entry["base_sha_for_replay"], entry["merge_commit_sha"]
    changed = [tuple(line.split("\t")[:2]) for line in _git(upstream, "diff", "--name-status", "--no-renames",
                                                              base, merge).splitlines()]  # fmt: skip
    applied, aside = split_changes(changed, mode)
    return {"number": entry["number"], "mode": mode, "base": base, "merge": merge,
            "applied": applied, "kept_aside": aside}  # fmt: skip


def run_on_copy(
    *,
    copy: Path,
    repo: str,
    base: str,
    head_tree: Any,
    title: str,
    text: str,
    out: Path,
    branch: str,
    base_files: dict[str, str] | None = None,
    on_current_main: bool = False,
    resume: bool = False,
) -> dict[str, Any]:
    """Push the main code as of upstream `base`, open a pull request with tree `head_tree()`, and collect.

    The run's files, the AI job's files and the comment are saved in `out`; the
    replayed pull request is closed afterwards, without merging. With
    `on_current_main`, the main code must already be exactly that code (pushed by
    another mode's replay of the same pull request): it is reused, never pushed.
    With `resume` (and `on_current_main`), this replay's own open pull request is
    picked up with its runs, when there is one (`picked_up`).
    """
    out.mkdir(parents=True, exist_ok=True)
    _git(copy, "fetch", "--quiet", "origin", "main")
    base_tree = overlay_tree(copy, base, None, None)
    if base_files:  # a made case can change the main code itself (proof/verdict_cases.py)
        base_tree = with_files(copy, base_tree, base_files)
    if on_current_main:
        reused = reusable_main(copy, base_tree)
        if reused is None:
            raise SystemExit(
                "the copy's main code is not this pull request's base: run without --on-current-main"
            )
        base_commit = reused
    else:
        main = _git(copy, "rev-parse", "origin/main")
        base_commit = _git(copy, "commit-tree", base_tree, "-p", main, "-m",
                           f"Replay: aiohttp's main code as of {base[:10]}")  # fmt: skip
        _git(copy, "push", "--quiet", "origin", f"{base_commit}:refs/heads/main")
    _wait_for(repo, "receipts-record.yml", base_commit)
    open_now = _open_pull_request(repo, branch) if resume and on_current_main else None
    if open_now is not None:
        _git(copy, "fetch", "--quiet", "origin", branch)
        head_commit = picked_up(copy, open_now["headRefOid"], base_commit, head_tree())
        copy_number = str(open_now["number"])
    else:
        head_commit = _git(copy, "commit-tree", head_tree(), "-p", base_commit, "-m", title)
        _git(copy, "push", "--quiet", "--force", "origin", f"{head_commit}:refs/heads/{branch}")
        url = _gh("pr", "create", "--repo", repo, "--base", "main", "--head", branch, "--title", title,
                  "--body", text).strip()  # fmt: skip
        copy_number = url.rstrip("/").rsplit("/", 1)[-1]
    run = _wait_for(repo, "receipts-pr.yml", head_commit)
    # The AI job is a workflow of its own, started by the same pull request; switched off, its run ends
    # "skipped" and keeps no file.
    ai = _wait_for(repo, "receipts-ai.yml", head_commit)
    _download(repo, run["databaseId"], "receipts-run", out / "receipts-run", required=True)
    _download(
        repo,
        ai["databaseId"],
        "receipts-think",
        out / "receipts-think",
        required=ai.get("conclusion") == "success",
    )
    published = _wait_for_publishing(repo, head_commit, ai_skipped=ai.get("conclusion") == "skipped")
    comments = json.loads(_gh("api", f"repos/{repo}/issues/{copy_number}/comments"))
    mine = [c["body"] for c in comments if "<!-- receipts:comment -->" in c.get("body", "")]
    (out / "comment.md").write_text(mine[-1] if mine else "")
    _gh("pr", "close", copy_number, "--repo", repo, "--delete-branch")
    return {"copy_pull_request": copy_number, "run": run["databaseId"], "ai_run": ai["databaseId"],
            "ai_conclusion": ai.get("conclusion"), "base_commit": base_commit,
            "head_commit": head_commit, "comment_posted": bool(mine),
            "times": {"run_started": run.get("createdAt"), "checks_ended": run.get("updatedAt"),
                      "ai_ended": ai.get("updatedAt"),
                      "comment_ended": max(p.get("updatedAt") or "" for p in published)}}  # fmt: skip


def replay(entry: dict, mode: str, *, copy: Path, upstream: Path, repo: str, extra_tests: Path | None,
           go: bool, on_current_main: bool = False, resume: bool = False) -> int:  # fmt: skip
    number = entry["number"]
    # The pull request's base, as merged: the first parent of its merge commit (the main code it landed on).
    entry["base_sha_for_replay"] = _git(upstream, "rev-parse", f"{entry['merge_commit_sha']}^1")
    steps = plan(entry, mode, copy, upstream)
    print(json.dumps(steps, indent=1))
    if not go:
        print("(plan only: add --go to replay it)")
        return 0
    out = RESULTS / f"{number}-{mode}"
    pull = json.loads(_gh("api", f"repos/{UPSTREAM}/pulls/{number}"))
    title, body = clean_text(pull.get("title") or ""), clean_text(pull.get("body") or "")
    _git(copy, "fetch", "--quiet", str(upstream), steps["base"], steps["merge"])

    extra: dict[str, Any] = {}
    if mode == "hidden-bug":  # one extra bug that the existing tests do not catch, planted in the change
        extra["hidden_bug"] = hidden_bug_for(number)
    if mode == "kept-on-correct":  # the tests Receipts kept in the hidden-bug replay, run on the correct code
        extra["kept_patch"] = kept_patch_for(number)

    def head_tree() -> str:
        tree = overlay_tree(copy, steps["base"], steps["applied"], steps["merge"])
        if mode == "plain-ai" and extra_tests:
            return _with_patch(copy, tree, extra_tests)
        if mode == "hidden-bug":
            bug = extra["hidden_bug"]
            planted = planted_source(
                file_in_tree(copy, tree, bug["path"]), bug["operator"], bug["occurrence"]
            )
            if planted is None:
                raise SystemExit(f"the hidden bug could not be planted again in {bug['path']}")
            return with_files(copy, tree, {bug["path"]: planted})
        if mode == "kept-on-correct":
            return _with_patch(copy, tree, extra["kept_patch"])
        return tree

    text = f"{body}\n\n---\nReplayed from aiohttp's merged pull request {number} ({mode} mode), for Receipts' proof."
    done = run_on_copy(copy=copy, repo=repo, base=steps["base"], head_tree=head_tree,
                       title=title or f"Pull request {number}", text=text, out=out,
                       branch=f"replay-{number}-{mode}", on_current_main=on_current_main,
                       resume=resume)  # fmt: skip
    key = out / "answer-key"
    key.mkdir(exist_ok=True)
    for status, path in steps["kept_aside"]:
        if not status.startswith("D"):
            target = key / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_git(upstream, "show", f"{steps['merge']}:{path}"))
    done.update(
        {"title": title, "text": body}
    )  # as cleaned and opened on the copy (the blind judge reads them)
    (out / "replay.json").write_text(json.dumps({**steps, **done, **{k: str(v) if isinstance(v, Path) else v
                                                                     for k, v in extra.items()}}, indent=1))  # fmt: skip
    print(f"replayed {number} ({mode}) as pull request {done['copy_pull_request']}; results in {out}")
    return 0


def hidden_bug_for(number: int) -> dict[str, Any]:
    """The hidden-bug group's extra bug: the first planted bug of the "hidden" replay that no existing test caught.

    It sits on a line the pull request changed, so it looks like part of the
    change; whether Receipts' written tests then lock it in is the question.
    """
    measure = json.loads((RESULTS / f"{number}-hidden" / "receipts-run" / "measure.json").read_text())
    for gap in measure.get("gaps", []):
        if gap.get("kind") == "planted bug not caught" and gap.get("outcome") == "not caught":
            return {k: gap[k] for k in ("path", "line", "operator", "occurrence", "before", "after")}
    raise SystemExit(f"pull request {number}: the hidden replay found no planted bug that the tests miss")


def kept_patch_for(number: int) -> Path:
    """The tests Receipts kept in the hidden-bug replay, as a patch file, to run them on the correct code."""
    think = json.loads((RESULTS / f"{number}-hidden-bug" / "receipts-think" / "think.json").read_text())
    patch = (think.get("writing") or {}).get("patch") or ""
    if not patch:
        raise SystemExit(f"pull request {number}: the hidden-bug replay kept no test")
    target = RESULTS / f"{number}-hidden-bug" / "kept.patch"
    target.write_text(patch)
    return target


def with_files(copy: Path, tree: str, files: dict[str, str]) -> str:
    """The tree with these files set to these texts (used by proof/verdict_cases.py for made cases)."""
    with tempfile.TemporaryDirectory() as folder:
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        _git(copy, "read-tree", tree, env=env)
        for path, text in files.items():
            blob = subprocess.run(["git", "-C", str(copy), "hash-object", "-w", "--stdin"], input=text,
                                  capture_output=True, text=True, errors="replace", check=True).stdout.strip()  # fmt: skip
            _git(copy, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        return _git(copy, "write-tree", env=env)


def file_in_tree(copy: Path, tree: str, path: str) -> str:
    return _git(copy, "cat-file", "-p", f"{tree}:{path}")


def _with_patch(copy: Path, tree: str, patch: Path) -> str:
    """The tree with plain Claude's tests applied (a patch made by proof/plain_ai.py).

    git runs inside the copy, so the patch is named by its full path: a path relative to where the replay was
    started was looked for inside the copy and never found (30 Nov 2026, the plain-ai replay of 13509).
    """
    with tempfile.TemporaryDirectory() as folder:
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        _git(copy, "read-tree", tree, env=env)
        _git(copy, "apply", "--cached", str(Path(patch).resolve()), env=env)
        return _git(copy, "write-tree", env=env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pull", type=int, required=True)
    parser.add_argument("--mode", choices=["hidden", "merged", "plain-ai", "hidden-bug", "kept-on-correct"],
                        default="hidden")  # fmt: skip
    parser.add_argument("--upstream", type=Path, required=True, help="a local clone of aiohttp (read only)")
    parser.add_argument("--copy", type=Path, required=True, help="a local clone of the copy")
    parser.add_argument("--repo", required=True, help="the copy on GitHub, owner/name")
    parser.add_argument("--extra-tests", type=Path, help="plain-ai mode: the patch of plain Claude's tests")
    parser.add_argument(
        "--go", action="store_true", help="really push, open and close; without it, plan only"
    )
    parser.add_argument("--on-current-main", action="store_true",
                        help="the copy's main code is already this pull request's base (pushed by another mode's "
                             "replay of it): reuse it, so the modes run side by side")  # fmt: skip
    parser.add_argument("--resume", action="store_true",
                        help="with --on-current-main: pick up this replay's own open pull request and its runs "
                             "(a replay that stopped after its pull request opened)")  # fmt: skip
    args = parser.parse_args(argv)
    pool = {p["number"]: p for p in json.loads((DATA / "pr-pool.json").read_text())["pull_requests"]}
    if args.pull not in pool:
        print(f"pull request {args.pull} is not in the proof's pool")
        return 1
    return replay(pool[args.pull], args.mode, copy=args.copy, upstream=args.upstream, repo=args.repo,
                  extra_tests=args.extra_tests, go=args.go, on_current_main=args.on_current_main,
                  resume=args.resume)  # fmt: skip


if __name__ == "__main__":
    sys.exit(main())
