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


@dataclass(frozen=True)
class Layout:
    """Where things are on the runner: the user ids, the home path, the checked-out folder."""

    uid: int
    gid: int
    home: str
    workdir: str

    @classmethod
    def from_runner(cls, workdir: Path | None = None) -> Layout:
        return cls(
            uid=os.getuid(),
            gid=os.getgid(),
            home=os.environ["HOME"],
            workdir=str((workdir or Path.cwd()).resolve()),
        )


def _docker_run(box: BoxSettings, layout: Layout, *, network: bool) -> list[str]:
    """The start of every box command; network=False adds "--network none"."""
    command = ["docker", "run", "--rm"]
    if not network:
        command += ["--network", "none"]
    command += [
        "--user", f"{layout.uid}:{layout.gid}",
        "--tmpfs", f"{layout.home}:uid={layout.uid},gid={layout.gid},mode=0755",
        "-v", f"{layout.workdir}:{layout.workdir}",
        "-w", layout.workdir,
        "-e", f"HOME={layout.home}",
        "-e", f"UV_CACHE_DIR={CACHE_DIR}",
    ]  # fmt: skip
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
    words = ["pytest", *box.pytest_args, *extra_args]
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


def run_box(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """Run one container command; its exit code is returned to the caller unchanged."""
    return subprocess.run(command, check=False, text=True, capture_output=capture)
