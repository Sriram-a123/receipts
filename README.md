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
No results yet. The proof runs after the way to test the AI parts with Claude is agreed; the groups of pull requests were fixed before any run (`proof/data/split.json`).
<!-- proof-results:end -->
