# Game graphics and visual refinement · December 8, 2026

**Every model produced its strongest version before its last attempt.** In a shared browser-game scene, Seal2’s retained artwork came from round 8 of 19. HyperQwen peaked at round 14 of 17 and HyperInkling at round 3 of 14. The General workflow now compares each revision with the best saved version and restores the stronger checkpoint before continuing.

HyperInkling remains the implementer. Seal2 handles graphics and UI after implementation. The operator preferred Astra’s graphics and Opus Vanguard’s gameplay in the earlier playtests. Today’s trials asked how much closer a local artist could get with direct image input, measured views and an editable Blender model. [Earlier graphics and gameplay comparison](starship-duel-graphics-2026-12-07.md)

## Same scene, three local artists

The artists started from a shared game checkpoint. The experiment tracked which revisions improved the artwork and replayed the same opening exchange. All three retained builds passed eight checks and measured 60 FPS in Chromium. These checks established that play and rendering still worked. Visual quality required separate review.

| Artist | Rounds tried | Rounds accepted | Model time | Output tokens/s |
| --- | ---: | --- | ---: | ---: |
| Seal2 | 19 | 3, 4, 8 | 264.3 s | 270.1 |
| HyperQwen | 17 | 5, 14 | 831.8 s | 112.9 |
| HyperInkling | 14 | 1, 3 | 703.5 s | 210.0 |

These were exploratory runs with different stopping points. Model time covers generation requests. It excludes the full cost of research, rendering and review. The new workflow uses shorter, configurable limits.

## What changed in the Blender trials

The Galaxy and Vor’cha studies separated silhouette work from lighting and materials. Comparing untextured views with drawings and miniature photographs made it easier to spot errors in the bow, supports and stern. One comparison accidentally brought back an older opponent. The corrected seven-second clip verified all 140 frames at 20 FPS with the selected opponent across 26 headings. General now tracks each subject’s runtime file and checks approved companion assets during replay.

The D’deridex trial tested a more difficult shape with large openings between curved surfaces. The first model passed the build checks and failed visual review. Its side-view height was 14.3% of length and the front openings were closed. After refinement, the height reached **28.0%**, against **28.8%** in the drawing, and both openings were visible. The finished model retained the selected mesh. [Miniature photographs and drawings](https://www.ex-astris-scientia.org/scans/romulans1.htm)

| Session | Model | Session time | Output tokens/s | Outcome |
| --- | --- | ---: | ---: | --- |
| Baseline review | Gemma 4 | 33.8 s | 32.2 | Confirmed the existing scene |
| Reference research | Seal2 | 460.3 s | 187.6 | Found three additional views |
| First model | Seal2 | 898.7 s | 189.6 | Built successfully, missed the wing openings |
| First review | Gemma 4 | 30.9 s | 31.8 | Requested geometry changes |
| Shape correction | Seal2 | 608.2 s | 184.6 | Restored the openings |
| Shape selection | Gemma 4 | 32.0 s | 35.7 | Kept the revised model |
| Materials and lighting | Seal2 | 462.6 s | 182.4 | Preserved the selected geometry |
| Final review | Gemma 4 | 38.1 s | 36.9 | Completed the comparison |

Session times exclude model activation. Seal2 rates use completion tokens divided by aggregate request time. Gemma rates use its reported evaluation time. This was an art-only run in a recognition scene. The host corrected a mirrored reference, supplied measurements, added Pillow to the artist image and helped assemble the sprite atlas.

**The Warbird was a partial success.** In a separate blind test, Seal2 read four random codes and identified its own render among the miniature photos. With additional geometric guidance and surface helpers, it improved the hooked bow, window rows and overlapping panels. The wings still looked too thick, the central opening too small and the relief too pronounced. The operator ended the study there. The final assisted revision was separate from the initial workflow run.

## What General now does automatically

- **Check vision.** The host adds fresh numbers to temporary image copies and checks the artist’s response through the same connection used for editing. The report records when only the reviewer has image access.
- **Measure comparable views.** Given paired silhouette masks, the host measures overlap, proportions and internal openings. It preserves each reference mask across retries. Views without suitable masks rely on visual review.
- **Refine in stages.** The default budget allows three geometry corrections and three finishing attempts. The weakest measured view can trigger another geometry pass below 90% overlap. The report records the selected checkpoint and any exhausted budget.
- **Build reusable geometry.** Blender helpers interpolate cross sections, place details on curved surfaces and create editable meshes. Each project supplies its own coordinates, shapes and materials.

The defaults are engineering choices. The trials did not establish a universal fidelity threshold. A convincing match still depends on the reference angle, mask quality and visual review. [Configuration and asset manifest](general-coding-workflow.md#reference-guided-modeling-and-finishing)

## Verification

The live General connection passed its blind check on the first attempt in 1.44 seconds. Seal2 then identified a red circle and a blue square in order through OpenCode. A scripted castle-gate test interrupted review, resumed from the saved checkpoint, rejected a worse opening and retained the stronger finish. The Blender and Chromium tests exercised real geometry and replay checks.

The broader Agentic Build run finished in 213.6 seconds with **113 passes and two POSIX-only skips on Windows**. The final graphics rerun passed **14 of 14** in 31.2 seconds. Those graphics tests overlap the broader suite. A fully autonomous run on a new complex subject remains unverified.
