# Agentic Build v2 research and visual review, December 11–14, 2026

**None of the five Starship runs with final reports reached delivery.** One build passed all 18 acceptance tests, yet code review found unreachable map space and a timing mismatch. The latest trial caught a different problem much earlier. The tactical view met the visual reviewer's target, but neither ship was recognizable enough at gameplay scale.

These trials used local revisions of the [General coding workflow](general-coding-workflow.md) following the [December 10 Blender trials](agentic-build-v2-game-art-results-2026-12-10.md). This documentation update records the experiments. The workflow changes described below remain on the development branch.

## What changed in the workflow

- **Research before planning.** HyperQwen identifies which parts of a brief depend on external evidence. The host retrieves documents and images, checks subject coverage and retains the sources for plan revisions. Self-contained requests can skip research with a recorded reason.
- **Separate gameplay and appearance targets.** A named reference can set expectations for either or both. Gameplay targets link to documents and observable acceptance criteria. Appearance targets link to images. Stable IDs carry each target through planning and review even when its display name changes.
- **Check the references and layout first.** The vision reviewer checks subject identity before asset creation. It then compares a rendered mockup with the brief and verified references for perspective, composition and relative scale. The viewport size no longer implies a limit on the world size.
- **Check assets in use.** For visually demanding browser projects, Seal2 builds a representative scene before full implementation. The host replays the same inputs with each registered image hidden in turn and measures which pixels change inside the playfield. A sidebar thumbnail alone cannot satisfy this check.
- **Resume from the last usable evidence.** A missing subject can be searched again while retaining verified sources. A rejected contract can reuse completed research. An interrupted visual review can reuse the saved capture.

## Five runs with final reports

| Date | Trial | Reported time | Where it stopped |
| --- | --- | ---: | --- |
| Dec 11 | Initial end-to-end run | 1h 37m | Four checks still failed after three rounds without progress. |
| Dec 11 | Research before planning and first playable comparison | 2h 35m | All 18 acceptance tests and lint passed. Review found that the right side of the map was unreachable and that firing intervals varied despite a fixed timing requirement. |
| Dec 11 | Early scene review | 31m | Both attempts fell short on visual resemblance, including the silhouettes and background. |
| Dec 14 | Validated references | 41m | The three images passed identity checks. The scene still had a faint grid, unclear ship shapes and an undivided shield display. |
| Dec 14 | Layout and playfield verification | 49m | The second scene passed six of eight visual checks. Materials and detail blocked approval. |

Times are rounded from each run's `report.md`. The workflow and stopping point changed between trials, so these times cannot establish an end-to-end speedup.

## What the latest replay showed

After a contract retry, the run reused its research, verified all three visual references and passed layout review. The independent test author froze 17 acceptance tests. The artist then had two attempts to produce a representative scene.

| Evidence | First scene | Revised scene |
| --- | ---: | ---: |
| Frames where hiding the Galaxy image changed playfield pixels | 0 of 9 | 8 of 9 |
| Frames where hiding the Vor'cha image changed playfield pixels | 0 of 9 | 8 of 9 |
| Visual checks passed | 2 of 8 | 6 of 8 |

The first scene passed perspective and coherence. The revision also passed composition, relative scale, lighting and depth. The automated reviewer judged the tactical view comparable to the *Star Trek Armada* reference. It still found too little visible hull structure on the Galaxy and too little shape and material detail on the Vor'cha.

The run stopped after **49m 15s**. Full implementation never began, so the 17 frozen tests have no full-game result. The scene review provides no player rating or evidence about map traversal, combat pacing or control quality.

## What to check next

The replay shows why asset visibility and visual fidelity need separate checks. The next useful trial would hold the approved layout and camera fixed, revise the models and materials, then repeat the same captures at normal viewing size. Any build that clears scene review still needs functional tests and a playtest.

For the local workflow revision used in the latest run, a focused rerun of the engine, General API, regression, reference and visual contract suites recorded **52 passes and two skips**. The skipped tests require a configured Docker browser image. These counts cover the workflow itself.
