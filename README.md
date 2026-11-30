# Receipts

**Receipts checks a pull request and posts one comment in which every line is backed by a run.**

When a developer opens a pull request, Receipts:

- chooses only the tests the change can affect, and says why each one was chosen;
- decides, for every failed test, whether the change caused it or the test is flaky, by running it
  again, alone and on the old code;
- plants small bugs in the changed lines to find what no test checks, and writes the missing tests,
  keeping a test only if a run proves it is useful;
- drafts the release note, checking every sentence against its source;
- posts all of this as one comment on the pull request.

AI writes words and tests. Runs decide every verdict, and every AI sentence is checked before it is shown.

> **Status: all ten steps are written, and the whole code has been reviewed against the design.** The steps
> without AI run on every pull request of the copy of aiohttp below. The AI job (steps 5.4, 7 and 8) is
> written and tested with stand-in answers; it is switched off, and makes no real AI call, until the way to
> test it with Claude is agreed. The proof's scripts are written; the proof has not run yet. What is left is
> testing: the AI job with real calls, then the proof.

## The ten steps

| Step | When | What it does | AI? |
|---|---|---|---|
| 1. Record | after every merge | Runs all tests on the main code; saves which tests run which function (the test map), the last 50 results (the history) and the installed packages | No |
| 2. Find what changed | on each pull request | Which files, functions and lines changed | No |
| 3. Choose tests | on each pull request | Tests that run the changed functions, plus fixed rules for what the map cannot see, plus tests that always run | No |
| 4. Run the chosen tests | on each pull request | Inside a sealed box: no network, no secrets | No |
| 5. Investigate each failed test | on each pull request | Reruns decide the verdict; the exact edit that broke it; an explanation tested by two small calls | Wording only |
| 6. Measure how well the change is tested | on each pull request | Plants small bugs in the changed lines; a bug no test catches is a gap | No |
| 7. Write missing tests | on each pull request | An AI agent with five narrow tools and no shell writes tests for the gaps; a run must prove each one | Yes |
| 8. Write the release note | on each pull request | Drafted in the project's own format; every sentence checked against its source | Yes |
| 9. Post one comment | on each pull request | A separate job that never runs the pull request's code posts the comment | No |
| 10. Record again and count misses | after the merge | A skipped test that the change broke is a miss; misses widen the next choice | No |

## Safety

- The job that runs pull-request code holds no secrets and cannot write to GitHub.
- Pull-request code runs only inside the sealed box: no network while tests run, no special powers, a
  read-only system, limits on memory, processes and time. The box can write the checkout's files but never
  its `.git` folder, so nothing it writes can run later outside the box; the old code it is compared with
  lives outside the checkout, out of its reach.
- The AI job holds the model credential outside the sealed box, and its agent has no shell. Two steps run
  side by side, and each AI call holds its share of the budget before it starts, so two calls can never
  count on the same money; a call whose cost is unknown counts as all it held.
- Only the posting job can write, and it never runs pull-request code.
- Settings that decide whether Receipts runs, and how its comment appears, come from the main code, never
  from the pull request.
- Everything posted is scanned for secrets first. If Receipts itself fails, its check is neutral and
  never blocks a merge.

## The proof

Receipts is proven on [a plain copy of aiohttp](https://github.com/Sriram-a123/aiohttp-receipts-demo),
replaying real pull requests merged after the AI's training cutoff, whose outcomes are already known.
Its answers are compared with what really happened, with the developers' own work, and with the same
AI used plainly. The groups of pull requests are fixed before any run: `proof/data/`.

## Layout

| Folder | Holds |
|---|---|
| `src/receipts/` | The tool |
| `proof/` | Scripts that collect the proof's data and fix its groups (`make_split.py`), replay pull requests on the copy (`replay.py`), build the cases with a known cause (`verdict_cases.py`), run the side-by-side with plain Claude (`plain_ai.py`), judge release notes blind (`judge_notes.py`), check the test map with 200 planted bugs (`planted_200.py`), and score the results (`score.py`, `results_table.py`) |
| `tests/` | Tests of the tool, using recorded real data |

## Licence

MIT. The copy of aiohttp keeps aiohttp's own Apache-2.0 licence.

## The proof's results

<!-- proof-results:start -->
### Five pull requests, three sets of tests

Five merged aiohttp pull requests, drawn by a fixed seed before any run (`proof/data/split.json`), each replayed three times on a copy of aiohttp: with the author's own tests, with Receipts writing the tests (the author's tests and note held back), and with the tests plain Claude Code wrote for the same change. The planted bugs are the same in all three; a bug counts for a set of tests when one of that set's own tests catches it, or the existing tests already do.

| Pull request | Planted bugs | Existing tests alone | With the author's tests | With Receipts' tests | With plain Claude's tests |
|---|---|---|---|---|---|
| 13001 | 4 | 4 of 4 | 4 of 4 (1 test(s)) | 4 of 4 (wrote 1, kept 1) | 4 of 4 (1 test(s)) |
| 13176 | 1 | 0 of 1 | 0 of 1 (1 test(s)) | 0 of 1 (wrote 5, kept 0) | 0 of 1 (3 test(s)) |
| 13393 | 36 | 23 of 36 | 29 of 36 (21 test(s)) | 23 of 36 (wrote 11, kept 1) | 23 of 36 (it wrote no tests) |
| 13509 | 15 | 1 of 15 | 15 of 15 (9 test(s)) | no tests: a test fails because of this change: that failure comes first, and the writing waits | 13 of 15 (2 test(s)) |
| 13821 | 8 | 2 of 8 | 6 of 8 (14 test(s)) | no tests: a test fails because of this change: that failure comes first, and the writing waits | 4 of 8 (3 test(s)) |

| Pull request | The author's note | Receipts' note | AI cost: Receipts | AI cost: plain Claude | Tests Receipts ran | Failures it missed | Minutes to its comment |
|---|---|---|---|---|---|---|---|
| 13001 | bugfix | drafted (bugfix) | $0.22 | $0.08 | 198 of 4,551 | 0 | 19 |
| 13176 | feature | drafted (bugfix) | $0.63 | $0.06 | 2,639 of 4,584 | 0 | 23 |
| 13393 | breaking, bugfix | drafted (bugfix) | $1.16 | $0.09 | 4,728 of 4,728 | 0 | 38 |
| 13509 | bugfix | none drafted | $0.04 | $0.10 | 2,331 of 4,690 | 0 | 20 |
| 13821 | bugfix | none drafted | $0.03 | $0.07 | 4,842 of 4,842 | 0 | 11 |

Why Receipts wrote no tests on 13509 and 13821: there the author's pull request also changed existing tests, in the same files as the tests that failed: 13509 (tests/test_multipart.py); 13821 (tests/test_web_request.py). Those changes are held back with the author's other tests, so the old tests fail on the change. Receipts reported the failure and, by its rule that a failure caused by the change comes first, wrote no tests.

Worked out from the saved replays by `proof/compare.py`.

The whole proof (the 99 pull requests of `proof/data/split.json`) has not been run yet; the groups were fixed before any run.
<!-- proof-results:end -->
