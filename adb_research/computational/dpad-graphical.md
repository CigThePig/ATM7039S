# Worked example · Packaged graphical D-pad tester

Can the graphical package represent independent holds and releases using the same Linux input baseline? The decision was whether the owner could move from the existing text trial to a useful graphical trial after one offline check at the actual program boundary.

## Independent expectations

The [original demonstration](dpad.md#independent-expectation) pins the shipped Koriki RG35XX v1.0 module SHA-256 `4427aa573dd5771f08f67fe39ab666c9ffc1c84b55e6767453acab3e68f90554`. The little-endian rows and sampling instructions are in the [legacy witness](evidence/legacy-witness.txt). The row flag is used with the low raw level as the asserted state. These values come from the release witness before checking the new screen.

| Direction | GPIO | Low level should emit | High level after press should emit |
| --- | --- | --- | --- |
| Up | 86 / C22 | `EV_KEY(544,1)` | `EV_KEY(544,0)` |
| Down | 89 / C25 | `EV_KEY(545,1)` | `EV_KEY(545,0)` |
| Left | 88 / C24 | `EV_KEY(546,1)` | `EV_KEY(546,0)` |
| Right | 87 / C23 | `EV_KEY(547,1)` | `EV_KEY(547,0)` |

For each plateau, the independently commanded low pins determine which labeled tiles are lit and say **HELD**. Edges increment only their direction's counter. High pins appear **RELEASED**. After one tap per direction the counters start below at 1 press and 1 release (1/1).

| Plateau | Lit tiles | Up press/release | Right press/release |
| --- | --- | --- | --- |
| After taps | None | 1/1 | 1/1 |
| Hold C22 | Up | 2/1 | 1/1 |
| Keep C22 low for 600 ms | Up | 2/1 | 1/1 |
| Lower C23 as well | Up and Right | 2/1 | 2/1 |
| Raise C22 with C23 still low | Right | 2/2 | 2/1 |
| Raise C23 and finish | None | 2/2 | 2/2 |

## Combined check and counterexample

The [PR #12 verification](https://github.com/CigThePig/ATM7039S/blob/modern-linux-bringup/linux/part3/input/graphical-verification.md) binds package `p3-input-gfx-3205875a908bb` and the source revision. Its [exact build](https://github.com/CigThePig/ATM7039S/actions/runs/47573738045/job/145842223796) extracted the actual packaged ARM PID 1. The generic ARM kernel ran the GPIO callback, polled keys, input core, evdev, wait syscall, VT and simplefb/fbdev mapping. The host inspected the rendered pixels and decoded the actual labels, states and edge counts with the repository's bitmap font. The expected state table was independent of the renderer and compiled DT. The virtual GPIO and framebuffer RAM, CPU/GIC/timer, and serial console substitute for handheld hardware; the test covers the framebuffer writes through real Linux interfaces. Recovery, scanout, panel and pad mechanics require physical evidence.

The normal control matched all twelve edges, the stable hold, both directions during overlap, the partial release, and the final all-released screen with zero repeats and loss. The existing ARM parser fixture exercised dropped events and held-state resynchronization. Those fixtures cover parser behavior under synthetic loss.

The wrong-map run changed only the test DT, interchanging Up and Right codes. On the first press, lowering C22 yielded `EV_KEY(547,1)` in place of `EV_KEY(544,1)`. The pixels said Right **HELD** with press count 1 and Up **RELEASED** with press count 0. The checkpoint rejected the map before a later release could hide the error in the final held state. [Packaged results and negative control](https://github.com/CigThePig/ATM7039S/blob/modern-linux-bringup/evidence/linux/part3-dpad-graphical.json)

The first local screen comparison also caught an error in the observer. The glyph-row extractor expected a hex byte immediately after the opening brace, while the shared font has a space there. Color sampling was already working. Correcting the extractor to consume all 128 glyphs made the pixel text check usable. The packaged trial ran after that correction.

## Decision

Use the [original L0-INPUT control](https://github.com/CigThePig/ATM7039S/blob/modern-linux-bringup/baremetal/recovery/L0-INPUT-PHYSICAL-TEST-GUIDE.md) first and the [graphical follow-on](https://github.com/CigThePig/ATM7039S/blob/modern-linux-bringup/baremetal/recovery/L0-INPUT-GFX-PHYSICAL-TEST-GUIDE.md) after restoring the spare. The overlap test distinguishes UI handling from the question of whether this pad can physically produce the exact intermediate release. The result also leaves actual scanout, inherited pin settings and recovery from this screen for the owner trial. This was an offline comparison with no new owner boots.
