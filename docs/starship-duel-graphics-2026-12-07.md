# Starship duel graphics and first-pass playability

**Seal2 won the operator’s graphics comparison. HyperInkling delivered the most complete game before host repairs.** Of the three researched builds, HyperInkling alone let the operator steer, target, use the minimap, toggle repair and warp, finish a duel, and restart on the first pass. Both Seal2 and HyperInkling needed two host corrections. Seal2’s first defect blocked mouse control, while HyperInkling’s first defect surfaced when weapons were tested from the side and stern. This trial supports keeping HyperInkling as the General coding implementer. [General workflow and model roles](general-coding-workflow.md)

## Graphics ranking

The operator ranked the researched local builds **Seal2 first, HyperInkling second, HyperQwen third**. The captures below show Chromium at 1440 × 900 and default battle zoom. Click a frame to see the ships at game scale. The researched HyperInkling frame comes from its unmodified output. The researched Seal2 and HyperQwen frames come from their repaired builds. HyperQwen required a ship-projection fix before its artwork could be judged.

| Rank | Earlier build | After ship and Armada research |
|---|---|---|
| **1 · Seal2** | [![Seal2’s earlier small ships exchanging fire](assets/starship-duel-2026-12-07/seal2-before.png)](assets/starship-duel-2026-12-07/seal2-before.png) | [![Larger Seal2 hulls and several overlapping phaser beams](assets/starship-duel-2026-12-07/seal2-researched.png)](assets/starship-duel-2026-12-07/seal2-researched.png) |
| **2 · HyperInkling** | [![HyperInkling’s earlier blue and orange silhouettes](assets/starship-duel-2026-12-07/hyperinkling-before.png)](assets/starship-duel-2026-12-07/hyperinkling-before.png) | [![HyperInkling’s windowed Galaxy saucer and swept Klingon hull over a named sector landmark](assets/starship-duel-2026-12-07/hyperinkling-researched.png)](assets/starship-duel-2026-12-07/hyperinkling-researched.png) |
| **3 · HyperQwen** | [![HyperQwen’s earlier ships hidden by overlapping impact effects](assets/starship-duel-2026-12-07/hyperqwen-before.png)](assets/starship-duel-2026-12-07/hyperqwen-before.png) | [![HyperQwen’s broad saucer and wedge-shaped Klingon hull visible through shield overlays](assets/starship-duel-2026-12-07/hyperqwen-researched.png)](assets/starship-duel-2026-12-07/hyperqwen-researched.png) |

- **Seal2** drew the clearest hull detail at normal zoom. The larger ships have nacelle lighting and distinct phaser emitters. During a head-on exchange, overlapping beams wash out both bows.
- **HyperInkling** replaced its flat silhouettes with a lit saucer rim, twin nacelles, swept wings and outboard Klingon pods. Named sector landmarks, an interactive minimap and a bottom command strip gave its battlefield an identifiable *Armada* influence. Both hulls still look narrow, and their bright shield rings dominate at close range.
- **HyperQwen** made the biggest improvement in combat readability. The earlier impact clouds hid both ships. The new Galaxy has a recognizable saucer and nacelles, but the Vor’cha still reads as a wedge with little separation between its head, neck and wings.

In a separate reference playtest, the operator preferred Astra’s graphics and Opus Vanguard’s gameplay. Vanguard used original ship designs. Its heavy explorer and agile attack cruiser, tactical movement, repairs and minimap informed the common feedback for the local builds.

## First-pass results and host repairs

| Model | What the original delivered | Host intervention and verified outcome |
|---|---|---|
| **HyperInkling** | A playable duel with a working end screen and restart. Shield hits landed on the correct facings, but every weapon checked only the ship’s forward bearing. The command strip clipped its last rows. | Corrected the firing-angle calculation and let the command strip fit its contents. The Galaxy fired two phasers per facing and paired photons fore and aft. The Vor’cha fired its nose beam forward, pulse banks to the sides and torpedoes aft. A browser duel reached victory and restarted. |
| **Seal2** | Rendered both ships and a tactical HUD. Mouse commands failed because the input handler referenced a missing player property. Restarting also left the second duel unable to reach its end screen. | Connected input to the active player and corrected the replay end-state handler. Course, target lock, warp and hull repair worked, and two consecutive duels reached victory. The Galaxy fired three beams forward and two on each other facing. The Vor’cha fired a beam and pulse weapon forward but lacked a stern weapon. |
| **HyperQwen** | Wrote all requested files, but JavaScript syntax errors prevented launch. | Required the most intervention, including syntax, ship projection, camera and mouse input, particle updates, shield direction and cloak targeting. The repaired build completed a duel and passed the four-facing check. Its Galaxy draws three phaser lines from one mount per facing and fires three photons per salvo. |

This first-pass judgment applies to the researched round. In the earlier round, Seal2 produced a playable duel without host repairs, although its ships were smaller and its Galaxy had only one phaser per facing.

## Conditions and timings

Each model replayed the same 16-file implementation task on one RTX 3090. The player commanded a Galaxy-class heavy explorer against a computer-controlled Vor’cha attack cruiser, using right-click for course and left-click for targeting. The brief called for four shield and weapon facings, automatic weapons, working ship systems, damage control and a minimap.

Before coding, each model chose live searches and source pages for both ship classes and the original *Star Trek: Armada* (2000). The models received text excerpts and diagram captions. Their deployments accepted no image pixels in this trial. Each model’s own synthesis went into its implementation prompt. Earlier builds provide visual baselines. With one researched implementation per model, the comparison does not isolate how much of the change came from research. [Galaxy studio-model reference](https://www.ex-astris-scientia.org/articles/galaxy.htm) · [Vor’cha plans](https://www.cygnus-x1.net/links/lcars/klingon-vorcha-class-attack-cruiser.php) · [Armada reference archive](https://gaming.trekcore.com/armada/downloads/armada.pdf)

| Model and implementation effort | Research time | Research output tokens/s | Implementation time | Implementation output tokens/s |
|---|---:|---:|---:|---:|
| Seal2 · high | 19.5 s | 135.4 | 7m 18s | 209.9 |
| HyperInkling · high | 33.9 s | 151.8 | 11m 53s | 182.2 |
| HyperQwen · medium | 64.6 s + 6.1 s retry | 115.7 / 31.3 | 24m 49s | 87.7 |

HyperQwen found sources on all three topics, then repeated itself while describing the Galaxy. Its retry reused the saved sources and produced one summary per topic. Research wall time includes web retrieval. Throughput uses completion tokens divided by measured model-request time. Implementation time excludes model loading, research, browser testing and host repairs.
