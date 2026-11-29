"""The sealed box: how Receipts runs a project's code and tests in a container.

WHAT this file does
    Builds and runs the two `docker run` commands every step uses:
    - `install`: installs the project's test packages into .venv inside the
      checked-out folder. This container HAS network (it must download
      packages) but no secrets.
    - `run`: runs pytest from that .venv with NO network ("--network none")
      and no secrets.

WHY it exists
    A pull request's code is untrusted: it could try to send data out or read
    secrets. Running it only inside this box, with nothing worth stealing and
    no way out, is what makes it safe to run anyone's pull request. Every step
    must use exactly the same box, so its rules live here, in one place, with
    tests.

WHY this particular way (each rule was learned on aiohttp's own suite,
box checks of 28 Nov 2026 on the copy, compared with aiohttp's own CI)
    - Runs as the runner's normal user, not root: root can read any file, so
      tests that expect "permission denied" failed as root (3 aiohttp tests).
      Not being root is also safer.
    - The code sits at the same path as on the runner, and HOME is the
      runner's home path, as in aiohttp's CI: one aiohttp test only runs when
      the code is inside the user's home folder.
    - That home folder is a fresh, empty, in-memory folder (--tmpfs) owned by
      the runner's user, with the checkout mounted inside it: tests whose
      helpers write to the home folder need it writable (4 proxy tests), and
      the runner's real home folder is never shown to the box.
    - Only the variables named in the project's settings, plus HOME and the
      packaging tool's cache folder, enter the box. Nothing from the runner's
      environment (where GitHub keeps tokens) is passed through.
    - Page 02's sandbox in full: every folder read-only except the scratch
      ones (the checkout, the home folder, /tmp); no special powers and no way
      to gain them; a cap on processes; a memory limit from the machine's own
      memory. Time: each run that can hang has its own limit (`timeout` inside
      the box), and every job has GitHub's own time limit.

EXAMPLE
    settings = load_settings(Path(".github/receipts.toml"))
    run_box(install_command(settings.box, layout=Layout.from_runner()))
    run_box(pytest_command(settings.box, ["--junitxml=junit.xml"], layout=Layout.from_runner()))
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from receipts.settings import BoxSettings

CACHE_DIR = "/tmp/uv-cache"  # inside the container, never kept
# Page 02, "The sandbox, in full": limits on memory, on the number of programs, and on time.
# Processes and threads: 4096. Basis: each pytest-xdist worker is one process with a few threads, and
# aiohttp's tests start at most a few helper processes each, so a whole run stays far below; a runaway
# that keeps starting programs (a "fork bomb") is stopped long before it can harm the machine.
PIDS_LIMIT = 4096
# Memory: three quarters of the machine's memory. Basis: GitHub's Linux runners have 16 GB; the rest is
# left for the runner itself, Docker and the job's own steps, so a test that eats memory fails inside
# the box (and step 5 names "memory ran out") instead of taking the whole job down.
MEMORY_SHARE = 0.75


@dataclass(frozen=True)
class Layout:
    """Where things are on the runner: the user ids, the home path, the checked-out folder."""

    uid: int
    gid: int
    home: str
    workdir: str
    memory_bytes: int | None = None  # the box's memory limit; None where the machine's memory is not known

    @classmethod
    def from_runner(cls, workdir: Path | None = None) -> Layout:
        return cls(
            uid=os.getuid(),
            gid=os.getgid(),
            home=os.environ["HOME"],
            workdir=str((workdir or Path.cwd()).resolve()),
            memory_bytes=memory_limit(),
        )


def memory_limit(meminfo: Path = Path("/proc/meminfo")) -> int | None:
    """MEMORY_SHARE of the machine's memory, read from Linux's /proc/meminfo; None elsewhere."""
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(int(line.split()[1]) * 1024 * MEMORY_SHARE)
    except (OSError, ValueError, IndexError):
        return None
    return None


def _docker_run(box: BoxSettings, layout: Layout, *, network: bool) -> list[str]:
    """The start of every box command; network=False adds "--network none"."""
    command = ["docker", "run", "--rm"]
    if not network:
        command += ["--network", "none"]
    command += [
        "--user", f"{layout.uid}:{layout.gid}",
        # Every folder read-only except the scratch ones: the checkout (the one folder whose files the run
        # must write: .venv, reports, coverage; its .git stays read-only, below), an empty home folder, and
        # /tmp, both in memory and thrown away with the container.
        "--read-only",
        "--tmpfs", f"{layout.home}:uid={layout.uid},gid={layout.gid},mode=0755",
        "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777",
        "-v", f"{layout.workdir}:{layout.workdir}",
        "-w", layout.workdir,
        # An ordinary user with no special powers, who can never gain any (no setuid programs).
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", str(PIDS_LIMIT),
        "-e", f"HOME={layout.home}",
        "-e", f"UV_CACHE_DIR={CACHE_DIR}",
    ]  # fmt: skip
    git = Path(layout.workdir) / ".git"
    if git.exists():
        # Read-only inside the box: a hook, setting or filter written there would run OUTSIDE the box the next
        # time Receipts calls git on the runner (git diff, git checkout, git worktree).
        command += ["-v", f"{git}:{git}:ro"]
    if layout.memory_bytes:
        command += ["--memory", str(layout.memory_bytes), "--memory-swap", str(layout.memory_bytes)]
    for name, value in sorted(box.env.items()):
        command += ["-e", f"{name}={value}"]
    return command


def install_command(box: BoxSettings, *, layout: Layout) -> list[str]:
    """Create .venv and run the project's install commands: network on, no secrets."""
    script = " && ".join(["uv venv .venv", ". .venv/bin/activate", *box.install])
    return [
        *_docker_run(box, layout, network=True),
        "-e",
        "UV_LINK_MODE=copy",
        box.image,
        "bash",
        "-c",
        script,
    ]


TIMED_OUT_EXIT = 124  # the exit code of `timeout` when the time limit is hit


def pytest_command(
    box: BoxSettings, extra_args: list[str], *, layout: Layout, time_limit: int | None = None
) -> list[str]:
    """Run pytest from .venv: no network, no secrets.

    With a time limit, pytest is stopped INSIDE the container (by `timeout`),
    so the container ends and is removed; stopping the docker command from
    outside would leave the container running.
    """
    # The JUnit report in pytest's "xunit1" form, whatever the project's settings say: only that form writes
    # each test's file, which Receipts needs to name the test (receipts.record.node_id); pytest's default since
    # version 6 ("xunit2") leaves it out. It changes only the report Receipts asks for.
    # And --continue-on-collection-errors: by default one test file that fails to import stops the whole run,
    # so the comment would show nothing else; with it, every other test still runs and reports.
    words = [
        "pytest",
        *box.pytest_args,
        "-o",
        "junit_family=xunit1",
        "--continue-on-collection-errors",
        *extra_args,
    ]
    if time_limit:
        words = ["timeout", "--kill-after=10", str(time_limit), *words]
    script = ". .venv/bin/activate && " + shlex.join(words)
    return [*_docker_run(box, layout, network=False), box.image, "bash", "-c", script]


def python_command(
    box: BoxSettings, script: str, args: list[str], *, layout: Layout, time_limit: int = 60
) -> list[str]:
    """Run one Python file from .venv (step 5.4's two calls): no network, no secrets, a time limit."""
    words = ["timeout", "--kill-after=5", str(time_limit), "python", script, *args]
    command = ". .venv/bin/activate && " + shlex.join(words)
    return [*_docker_run(box, layout, network=False), box.image, "bash", "-c", command]


def freeze_command(box: BoxSettings, *, layout: Layout) -> list[str]:
    """List the packages installed in .venv (kept with each full run): no network."""
    script = ". .venv/bin/activate && uv pip freeze"
    return [*_docker_run(box, layout, network=False), box.image, "bash", "-c", script]


def single_run_args(workdir: Path, *, keep_coverage: bool = False) -> list[str]:
    """pytest options for one small run (a rerun, a planted bug, a written test): one process, no coverage.

    The options belong to two pytest add-ons, so they are passed only when that
    add-on is installed in the box's .venv (pytest refuses an option nobody
    knows): pytest-xdist's "-n 0" (one process, in order) and pytest-cov's
    "--no-cov" (no recording). Read from the installed packages themselves.
    """
    packages = [path.name for path in (workdir / ".venv").glob("lib/python*/site-packages/*")]
    words = []
    if "pytest_cov" in packages and not keep_coverage:
        words.append("--no-cov")
    if "xdist" in packages:
        words += ["-n", "0"]
    return words


def run_box(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """Run one container command; its exit code is returned to the caller unchanged.

    Everything that reads a command's output in Receipts reads it with errors="replace": a test (or a planted
    bug) may print bytes that are not text, and that must never stop a step (the 200-planted-bugs proof run of
    29 Nov 2026 stopped after 111 minutes on byte 0xff in a box run's output).
    """
    return subprocess.run(command, check=False, text=True, errors="replace", capture_output=capture)
