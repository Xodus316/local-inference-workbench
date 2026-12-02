# Agentic build trials, November 28–30, 2026

Three successive Wordfreq builds passed their independent checks. The most complete Snake build passed 14 of 15 held-out browser cases. Its Restart button reset the board but left the game waiting for Start. The next trial corrected that rule in the plan, then stopped before implementation because the plan still omitted visible keyboard instructions.

These seven trials evaluated an experimental build workflow on Windows with one RTX 3090. Wordfreq is a Python command-line tool that counts words in a UTF-8 file. Snake is a static browser game tested through real keyboard input and its rendered board. The host checks the agents’ work with build commands, developer tests and independent acceptance tests. Each acceptance test must first fail on a plan-only checkout. A separate offline Chromium verifier checks Snake against the public game requirements.

## Trial results

| Trial | Wordfreq | Snake |
| --- | --- | --- |
| 1 | The planner returned three specs in chat. The host expected a file and stopped before implementation. | Did not run. |
| 2 | The CLI passed 10 acceptance tests and eight direct checks. The host incorrectly accepted a malformed review. A corrected replay rejected it and stopped without a valid verdict. | Did not run. |
| 3 | A fresh review of the trial 2 commit passed. A new build, Wordfreq-3, stopped at plan check when the host failed to extract valid approval JSON from the checker’s replies. | Did not run. |
| 4 | The corrected parser accepted both archived approvals. Wordfreq-4 then passed all 11 acceptance tests and ten direct CLI checks on a clean export. | Snake-1 stopped at plan check after the final revision dropped the requirement to focus the board on Start, Resume and Restart. |
| 5 | No new run. | Snake-2 passed planning but reached its two-hour limit without a game entry point or application JavaScript. The run also showed that the worker could read held-out evaluation material. |
| 6 | Wordfreq-5 passed all 10 acceptance tests and ten direct CLI checks. | Snake-3 stopped at a planning checkpoint when its prompt conflicted with the clean image. Snake-3b used corrected standalone Playwright instructions and produced a game. It passed 14 of 15 held-out cases. Restart was the failure. |
| 7 | Wordfreq-6 passed all 12 acceptance tests and ten direct CLI checks. | Snake-4 corrected the Restart specification but exhausted the two allowed plan revisions. Its final commit held only the spec and Git ignore file. |

## What the latest runs measured

**Wordfreq-6 finished in 47 min 59 s.** Its first implementation passed the build and developer tests. All 12 independent acceptance tests failed on the plan-only checkout, then passed on the implementation and on a clean export of the final commit. Ten direct CLI checks covered word boundaries and sorting, combined options, defaults, empty and wordless files, and error handling. The test author read the implementation entry point. The resulting tests invoked the public CLI and checked its output and exit status.

**Snake-3b reached a playable build in 52 min 38 s.** The first three implementation sessions each exhausted the per-turn output allowance before writing a game file. The fourth wrote the game and reached its 20-minute limit. Three of 39 developer tests failed. Two assertions compared dictionary keys with numeric coordinates, and one expected Start to remain enabled during play. The separate offline verifier identified a game defect that the developer restart test accepted. Restart entered Ready, while the contract required Running. Keyboard steering, food growth, collisions and best-score persistence passed their held-out cases.

**Snake-4 stopped after 21 min 8 s.** The checker flagged the ambiguous Restart rule on plan version 2. Version 3 explicitly required a running game with the initial snake, zero score, one food item and the preserved best score. The checker then promoted the missing on-screen keyboard instructions from minor to blocking. That omission had been present in all three versions. The offline verifier ran all 15 cases against the final commit’s empty static export. All failed because there was no application to exercise.

Trial 7 also introduced two changes intended to get builds past the earlier failure modes. A builder can continue within the same timed attempt after an output-limit turn. If the build succeeds on the last attempt but developer tests fail, independent testing can proceed, and the final gate still requires the developer tests to pass. Scripted CPU tests exercised both paths. Neither live run triggered them. Wordfreq passed on its first attempt, and Snake stopped in planning. On the full repository rerun, 791 tests passed and 10 skipped. An earlier full run had one transient Windows loopback error. All 43 native-adapter tests passed.

For the preceding workflow and its separate Snake delivery, see the [November 27 trial summary](development-summary-2026-11-27.md) and the [November 25 Snake results](snake-end-to-end-2026-11-25.md).
