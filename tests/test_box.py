"""Tests for the sealed box's commands and the project's settings file.

WHAT is tested, and WHY
    The box is what makes it safe to run anyone's pull request, so its rules
    are checked one by one on the exact docker commands Receipts builds:
    - the test run has "--network none"; the install run does not (it must
      download packages);
    - both run as the runner's normal user, never root (root broke 3 aiohttp
      tests that expect "permission denied", and is less safe);
    - both get a fresh in-memory home folder at the runner's home path, with
      the checkout mounted at its own path inside it;
    - nothing from the runner's environment enters the box: only HOME, the
      packaging cache folder and the variables named in the settings file.
    The settings file must reject an image that is not pinned by digest and
    any setting it does not know.
    The aiohttp settings used here are the ones the copy of aiohttp uses.
"""

from __future__ import annotations

import shlex

import pytest

from receipts.box import Layout, freeze_command, install_command, pytest_command
from receipts.settings import SettingsError, parse_settings

AIOHTTP_SETTINGS = """
package_prefix = "aiohttp/"

[box]
image = "ghcr.io/astral-sh/uv@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca"
install = [
  "uv pip install -r requirements/test.in -c requirements/test.txt",
  "uv pip install -e .",
]
pytest_args = ["-m", "not dev_mode and not autobahn"]

[box.env]
AIOHTTP_NO_EXTENSIONS = "Y"
"""

LAYOUT = Layout(uid=1001, gid=118, home="/home/runner", workdir="/home/runner/work/copy/copy")


def _env_values(command: list[str]) -> list[str]:
    return [command[i + 1] for i, part in enumerate(command) if part == "-e"]


def test_settings_for_aiohttp():
    settings = parse_settings(AIOHTTP_SETTINGS)
    assert settings.package_prefix == "aiohttp/"
    assert settings.box.env == {"AIOHTTP_NO_EXTENSIONS": "Y"}
    assert settings.box.pytest_args == ["-m", "not dev_mode and not autobahn"]


@pytest.mark.parametrize(
    "broken",
    [
        AIOHTTP_SETTINGS.replace(
            "@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca", ":latest"
        ),
        AIOHTTP_SETTINGS + "\nextra_setting = 1\n",
        AIOHTTP_SETTINGS.replace('package_prefix = "aiohttp/"', 'package_prefix = "aiohttp"'),
    ],
    ids=["image-not-pinned", "unknown-setting", "prefix-without-slash"],
)
def test_settings_refuse_mistakes(broken):
    with pytest.raises(SettingsError):
        parse_settings(broken)


def test_the_test_run_has_no_network_and_the_install_run_does():
    box = parse_settings(AIOHTTP_SETTINGS).box
    run = pytest_command(box, ["--junitxml=junit.xml"], layout=LAYOUT)
    install = install_command(box, layout=LAYOUT)
    freeze = freeze_command(box, layout=LAYOUT)
    assert run[run.index("--network") + 1] == "none"
    assert freeze[freeze.index("--network") + 1] == "none"
    assert "--network" not in install


def test_box_runs_as_the_runner_user_with_a_fresh_home_and_the_same_paths():
    box = parse_settings(AIOHTTP_SETTINGS).box
    for command in (install_command(box, layout=LAYOUT), pytest_command(box, [], layout=LAYOUT)):
        assert command[command.index("--user") + 1] == "1001:118"
        assert command[command.index("--tmpfs") + 1] == "/home/runner:uid=1001,gid=118,mode=0755"
        assert command[command.index("-v") + 1] == f"{LAYOUT.workdir}:{LAYOUT.workdir}"
        assert command[command.index("-w") + 1] == LAYOUT.workdir


def test_only_named_variables_enter_the_box(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "must-never-enter-the-box")
    box = parse_settings(AIOHTTP_SETTINGS).box
    command = pytest_command(box, [], layout=LAYOUT)
    names = sorted(value.split("=", 1)[0] for value in _env_values(command))
    assert names == ["AIOHTTP_NO_EXTENSIONS", "HOME", "UV_CACHE_DIR"]
    assert "must-never-enter-the-box" not in " ".join(command)


def test_pytest_arguments_reach_pytest_as_given():
    box = parse_settings(AIOHTTP_SETTINGS).box
    command = pytest_command(box, ["--junitxml=junit.xml", "tests/test_web_response.py"], layout=LAYOUT)
    script = command[-1]
    assert script == (
        ". .venv/bin/activate && pytest -m 'not dev_mode and not autobahn' -o junit_family=xunit1 "
        "--continue-on-collection-errors --junitxml=junit.xml tests/test_web_response.py"
    )


def test_notes_rules_in_settings():
    text = (
        AIOHTTP_SETTINGS
        + """
[notes]
folder = "CHANGES/"
filename = "{issue}.{type}.rst"
types = ["bugfix", "feature", "deprecation", "breaking", "doc", "packaging", "contrib", "misc"]
contributor_types = ["doc", "contrib", "misc"]
"""
    )
    rules = parse_settings(text).notes
    assert rules is not None and rules.folder == "CHANGES/" and "deprecation" in rules.types
    with pytest.raises(SettingsError):
        parse_settings(AIOHTTP_SETTINGS + "\n[notes]\ntypes = []\n")


def test_every_switch_has_the_designs_default():
    settings = parse_settings(AIOHTTP_SETTINGS)
    assert settings.comment_when == "always" and settings.level == "function"
    assert (
        settings.parts.tests_for_this_change and settings.parts.release_note and settings.parts.explanations
    )
    assert (settings.limits.planted_bugs, settings.limits.size_for_writing) == (40, 400)
    assert (settings.ai.budget_per_pull_request, settings.ai.rounds, settings.ai.turns) == (2.0, 2, 25)
    assert settings.ai.writer_model == "claude-opus-5-5" and settings.ai.small_model == "claude-sonnet-5-5"
    assert settings.start.drafts and settings.start.outsiders and settings.start.label == ""


def test_switches_are_read_and_checked_by_name_and_type():
    # Top-level keys must come before the first [section] in TOML, so they go right after package_prefix.
    top = 'package_prefix = "aiohttp/"\nrun_everything = ["pyproject.toml", "requirements/"]\nno_tests_read = ["docs/"]'
    text = (
        AIOHTTP_SETTINGS.replace('package_prefix = "aiohttp/"', top)
        + """
[comment]
when = "when_needed"
[parts]
release_note = false
[choice]
level = "file"
[limits]
planted_bugs = 10
[ai]
budget_per_pull_request = 1
disclosure = "Written with the help of an AI model."
[start]
label = "receipts"
paths = ["aiohttp/"]
"""
    )
    settings = parse_settings(text)
    assert settings.comment_when == "when_needed" and settings.parts.release_note is False
    assert settings.level == "file" and settings.limits.planted_bugs == 10
    assert settings.ai.budget_per_pull_request == 1.0  # a whole number is accepted for money
    assert settings.start.paths == ["aiohttp/"] and settings.run_everything == [
        "pyproject.toml",
        "requirements/",
    ]


@pytest.mark.parametrize(
    "extra",
    [
        '[parts]\nrelease_note = "false"\n',  # a string is not a switch
        "[limits]\nplanted_bugs = 10.5\n",  # a count must be whole
        "[limits]\nplanted_bugs = -1\n",
        "[ai]\nrounds = true\n",  # true is not a number
        '[comment]\nwhen = "sometimes"\n',
        '[choice]\nlevel = "line"\n',
        "[start]\nlabels = []\n",  # misspelt key
        '[notes]\ntypes = ["bugfix"]\nnumbers_in_text = "no"\n',
        'run_everything = "pyproject.toml"\n',  # a list is required
    ],
)
def test_wrong_switches_are_refused_by_name(extra):
    text = AIOHTTP_SETTINGS.replace(
        'package_prefix = "aiohttp/"',
        'package_prefix = "aiohttp/"\n' + extra
        if extra.startswith("run_everything")
        else 'package_prefix = "aiohttp/"',
    )
    if not extra.startswith("run_everything"):
        text += "\n" + extra
    with pytest.raises(SettingsError):
        parse_settings(text)


def test_the_box_is_read_only_powerless_and_limited():
    """Page 02's sandbox in full: read-only but for the scratch folders, no powers, process and memory limits."""
    layout = Layout(uid=1001, gid=118, home="/home/runner", workdir="/home/runner/work/copy/copy",
                    memory_bytes=12_000_000_000)  # fmt: skip
    for command in (install_command(parse_settings(AIOHTTP_SETTINGS).box, layout=layout),
                    pytest_command(parse_settings(AIOHTTP_SETTINGS).box, [], layout=layout)):  # fmt: skip
        assert "--read-only" in command
        assert command[command.index("--cap-drop") + 1] == "ALL"
        assert command[command.index("--security-opt") + 1] == "no-new-privileges"
        assert command[command.index("--pids-limit") + 1] == "4096"
        assert (
            command[command.index("--memory") + 1]
            == command[command.index("--memory-swap") + 1]
            == "12000000000"
        )
        writable = [command[i + 1].split(":")[0] for i, part in enumerate(command) if part == "--tmpfs"]
        assert writable == ["/home/runner", "/tmp"]


def test_memory_limit_is_three_quarters_of_the_machine(tmp_path):
    from receipts.box import memory_limit

    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16374836 kB\nMemFree:  1 kB\n")  # a GitHub Linux runner's 16 GB
    assert memory_limit(meminfo) == int(16374836 * 1024 * 0.75)
    assert memory_limit(tmp_path / "missing") is None


def test_rerun_options_only_for_the_add_ons_installed(tmp_path):
    """pytest refuses an option no installed add-on knows: '-n 0' needs pytest-xdist, '--no-cov' pytest-cov."""
    from receipts.box import single_run_args

    site = tmp_path / ".venv" / "lib" / "python3.13" / "site-packages"
    site.mkdir(parents=True)
    assert single_run_args(tmp_path) == []  # a project with neither (Receipts' own)
    (site / "pytest_cov").mkdir()
    assert single_run_args(tmp_path) == ["--no-cov"]
    assert single_run_args(tmp_path, keep_coverage=True) == []
    (site / "xdist").mkdir()
    assert single_run_args(tmp_path) == ["--no-cov", "-n", "0"]  # aiohttp's


def test_receipts_calls_itself_through_this_very_python():
    # Installed as a tool, only `receipts` is on the PATH, and another `receipts` could come first; the box
    # runs and the note tool are started through this interpreter instead, so they are always this Receipts.
    import subprocess
    import sys

    from receipts.cli import RECEIPTS

    assert RECEIPTS[:2] == [sys.executable, "-m"]
    done = subprocess.run([*RECEIPTS, "box", "--help"], capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "install" in done.stdout


def test_the_checkouts_git_folder_is_read_only_inside_the_box(tmp_path):
    # A hook, setting or filter written into .git would run outside the box, the next time Receipts calls
    # git on the runner; the box may write the checkout's files, but never its .git.
    from receipts.box import _docker_run

    (tmp_path / ".git").mkdir()
    layout = Layout(uid=1001, gid=118, home="/home/runner", workdir=str(tmp_path))
    command = _docker_run(parse_settings(AIOHTTP_SETTINGS).box, layout, network=False)
    mounts = [command[i + 1] for i, part in enumerate(command) if part == "-v"]
    assert mounts == [f"{tmp_path}:{tmp_path}", f"{tmp_path}/.git:{tmp_path}/.git:ro"]


def test_the_old_code_lives_next_to_the_checkout_never_inside_it(tmp_path):
    from receipts.cli import old_code_dir

    checkout = tmp_path / "copy"
    checkout.mkdir()
    place = old_code_dir(checkout)
    assert place == tmp_path / "copy-receipts-old-code" and checkout not in place.parents


def test_the_report_is_always_in_the_form_that_names_each_tests_file(tmp_path):
    # pytest's default report form since version 6 ("xunit2") leaves out each test's file, and Receipts' own
    # project does not set the older form, so every box run asks for it, after the project's own arguments.
    import subprocess
    import sys

    from receipts.record import read_junit

    command = pytest_command(parse_settings(AIOHTTP_SETTINGS).box, ["--junitxml=r.xml"], layout=LAYOUT)
    words = shlex.split(command[-1].split("&& ", 1)[1])
    assert words[words.index("-o") + 1] == "junit_family=xunit1" and words.index("-o") > words.index("-m")
    (tmp_path / "test_x.py").write_text("def test_a():\n    assert 1 == 2\n")
    for family, expected in (
        ([], {"::test_a": "failed"}),
        (["-o", "junit_family=xunit1"], {"test_x.py::test_a": "failed"}),
    ):
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *family,
                        f"--junitxml={tmp_path / 'r.xml'}", "test_x.py"], cwd=tmp_path, capture_output=True,
                       check=False)  # fmt: skip
        assert read_junit(tmp_path / "r.xml") == expected  # without the option, the name is broken
