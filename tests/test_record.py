"""Tests for step 1 (the recorder) and the line-to-function rule it shares with step 2.

The fixture folder tests/fixtures/sample_last_modified holds a REAL recording,
made on 28 Nov 2026 by running aiohttp's 12 "last_modified" tests from
tests/test_web_response.py with aiohttp's own coverage settings (one coverage
label per test). It contains:
    coverage.sqlite          the coverage file that run wrote
    junit.xml                the test report of the same run (host name redacted)
    aiohttp/web_response.py  aiohttp's source file at commit 1290e69 (Apache-2.0)

WHAT is tested, and WHY
    - The getter and the setter of StreamResponse.last_modified must get
      different names; otherwise a change to the setter would choose the
      getter's tests too.
    - The test map must list the tests that really ran the setter, and must not
      list a test for a function it never ran.
    - Names built from the test report must equal the names in the test map;
      otherwise step 5 could never find a test's history.
"""

from __future__ import annotations

from pathlib import Path

from receipts.code_map import MODULE, enclosing_function, function_spans
from receipts.record import (
    HISTORY_LENGTH,
    add_to_history,
    build_test_map,
    context_to_node_id,
    lookup_tests,
    read_junit,
)

SAMPLE = Path(__file__).parent / "fixtures" / "sample_last_modified"
SETTER = "aiohttp/web_response.py::StreamResponse.last_modified#setter"
GETTER = "aiohttp/web_response.py::StreamResponse.last_modified"


def _line_of(source: str, text: str) -> int:
    return next(number for number, line in enumerate(source.splitlines(), start=1) if text in line)


def test_function_names_for_a_property_getter_and_setter():
    source = (SAMPLE / "aiohttp" / "web_response.py").read_text()
    spans = function_spans(source)
    getter_line = _line_of(source, "def last_modified(self) -> datetime.datetime | None")
    setter_line = _line_of(source, "@last_modified.setter")
    assert enclosing_function(spans, getter_line) == "StreamResponse.last_modified"
    assert enclosing_function(spans, setter_line) == "StreamResponse.last_modified#setter"
    assert enclosing_function(spans, 1) == MODULE


def test_nested_and_async_functions():
    source = (
        "class A:\n"  # 1
        "    async def run(self):\n"  # 2
        "        def helper():\n"  # 3
        "            return 1\n"  # 4
        "        return helper()\n"  # 5
        "X = 1\n"  # 6
    )
    spans = function_spans(source)
    assert enclosing_function(spans, 4) == "A.run.<locals>.helper"
    assert enclosing_function(spans, 5) == "A.run"
    assert enclosing_function(spans, 6) == MODULE


def test_context_labels_become_node_ids():
    assert context_to_node_id("tests/test_x.py::test_y[a|b]|run") == "tests/test_x.py::test_y[a|b]"
    assert context_to_node_id("tests/test_x.py::test_y|setup") == "tests/test_x.py::test_y"
    assert context_to_node_id("") is None


def test_test_map_from_a_real_recording():
    test_map = build_test_map(SAMPLE / "coverage.sqlite", SAMPLE, package_prefix="aiohttp/")
    setter_tests = lookup_tests(test_map, SETTER)
    assert "tests/test_web_response.py::test_last_modified_string" in setter_tests
    assert "tests/test_web_response.py::test_last_modified_reset" in setter_tests
    # The test that only reads the initial value never sets it.
    assert "tests/test_web_response.py::test_last_modified_initial" not in setter_tests
    assert "tests/test_web_response.py::test_last_modified_initial" in lookup_tests(test_map, GETTER)
    # Only the one source file present in the fixture is mapped; the rest are reported, not guessed.
    assert all(key.startswith("aiohttp/web_response.py::") for key in test_map["functions"])
    assert "aiohttp/web_request.py" in test_map["missing_sources"]
    assert len(test_map["tests"]) == 12


def test_report_names_match_map_names():
    results = read_junit(SAMPLE / "junit.xml")
    test_map = build_test_map(SAMPLE / "coverage.sqlite", SAMPLE, package_prefix="aiohttp/")
    assert len(results) == 12
    assert set(results.values()) == {"passed"}
    assert set(results) == set(test_map["tests"])


def test_history_keeps_failures_and_only_the_last_50_runs():
    history: list[dict] = []
    for number in range(HISTORY_LENGTH + 5):
        results = {
            "tests/a.py::test_ok": "passed",
            "tests/a.py::test_flaky": "failed" if number % 2 == 0 else "passed",
        }
        history = add_to_history(history, {"commit": f"c{number}", "results": results})
    assert len(history) == HISTORY_LENGTH
    assert history[0]["commit"] == "c5"  # the five oldest runs were dropped
    assert history[-1]["not_passed"] == {"tests/a.py::test_flaky": "failed"}
    assert history[-1]["totals"] == {"failed": 1, "passed": 1}


def test_record_command_writes_the_map_and_carries_the_history_forward(tmp_path):
    """The command the after-merge workflow runs: two runs in a row must give a history of two."""
    import gzip
    import json

    from receipts.cli import main

    common = [
        "record",
        "--coverage", str(SAMPLE / "coverage.sqlite"),
        "--junit", str(SAMPLE / "junit.xml"),
        "--root", str(SAMPLE),
        "--package-prefix", "aiohttp/",
    ]  # fmt: skip
    assert main([*common, "--commit", "first", "--out", str(tmp_path / "r1")]) == 0
    history_in = tmp_path / "r1" / "history.json"
    assert (
        main([*common, "--commit", "second", "--history-in", str(history_in), "--out", str(tmp_path / "r2")])
        == 0
    )

    history = json.loads((tmp_path / "r2" / "history.json").read_text())
    assert [run["commit"] for run in history] == ["first", "second"]
    with gzip.open(tmp_path / "r2" / "test-map.json.gz", "rt") as handle:
        test_map = json.load(handle)
    assert test_map["commit"] == "second"
    assert SETTER in test_map["functions"]


def test_record_command_refuses_coverage_that_names_no_test(tmp_path, capsys):
    """Tests ran (the REAL JUnit report), but the coverage was not recorded per test: no map is written.

    30 Nov 2026: the recorder accepted such a file from the replays of aiohttp's older versions, and every later
    step read the empty map as "no test runs this code". The coverage file here is made by coverage.py itself.
    """
    import runpy

    import coverage

    from receipts.cli import main

    (tmp_path / "aiohttp").mkdir()
    module = tmp_path / "aiohttp" / "plain.py"
    module.write_text("VALUE = 1\n")
    recorder = coverage.Coverage(data_file=str(tmp_path / "plain.coverage"), include=[str(module)])
    recorder.start()
    runpy.run_path(str(module))
    recorder.stop()
    recorder.save()
    code = main(["record", "--coverage", str(tmp_path / "plain.coverage"), "--junit", str(SAMPLE / "junit.xml"),
                 "--root", str(tmp_path), "--package-prefix", "aiohttp/", "--commit", "c", "--out", str(tmp_path / "r")])  # fmt: skip
    assert code == 1
    assert "the coverage was not recorded per test" in capsys.readouterr().out
    assert not (tmp_path / "r" / "test-map.json.gz").exists()
