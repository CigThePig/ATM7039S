# L0-BENCH: several physical questions in one boot

Every earlier L0 trial shipped as its own four-file package and answered one question per prepare, boot, recover and restore cycle. L0-BENCH replaces that pattern for the questions Linux can reach. It is one opt-in L0 package with a menu of tests. Each test runs on its own, and a failed test leaves the others available. One results screen is the record to photograph. The [owner guide](../../../baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md) covers preparation, the boot and restoration.

## Current read-only storage candidate

The CPU0 bench still runs the same controller screens and Koriki selection rule. Its storage menu now tests two distinct 512-byte sectors, LBA 4097 and 4098, from the pinned Koriki image. Both fall in the boot region hashed by the existing Windows preparation check.

| Test | Commands after discovery | What to look for |
| --- | --- | --- |
| N | CMD17 at 4097, then CMD17 at 4098, without SCR | `correct,correct` qualifies consecutive single-block reads in one card session. |
| D | ACMD51 (8-byte SCR), then CMD17 at 4097 | The original post-SCR comparison. Record the digest and SD_STATE even if it differs again. |
| M | CMD18 at 4097 for two blocks, CMD12, then CMD13 | `correct,correct` with `stop status=00000900` qualifies both block positions and verifies that the card returned to ready transfer state. |

The captured [original U-Boot CMD18 setup](../../../research/adb/computational/evidence/sd2-fifo-replay.json) puts the block count in DMA0 `+0x0c` and 512 bytes in `+0x10`. It issues CMD12 in mode 3. Vendor `gl520x_mmc.c` and upstream `owl-mmc.c` corroborate the 512-byte SD buffer cap and R1b stop semantics. The candidate applies that geometry at the previously tested low clock and one-bit mode. A failed or unconfirmed stop holds only SD2 in reset and prevents later requests that boot. A completed transfer with a wrong digest remains visible as a mismatch. Distinct sector hashes detect a repeated first block.

The current candidate is `p3-bench-082c5828237d8`, built at `13f68d97bb6bcb064977b3acbbe07578294cbacd`. The downloaded ZIP passed the exact installer and a simulated spare-card restore. CI cross-built the target and generic guest, ran the ARM controller/menu fixtures and booted the generic UI guest. The linked TF1 fixture passed 18 synthetic scenarios on a local build at that revision, and original Koriki U-Boot replay reached Linux `init_IRQ` on the same local build. Hardware results are pending. [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/48267955643/artifacts/16265329704) · [Exact request and boot hashes](../../../baremetal/recovery/approval-request-l0-bench.json) · [Owner guide](../../../baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md)

The first test set was designed for [OBS-012](../../../baremetal/physical/2026-12-07-linux-L0-bench/README.md):

| Test | Question | Source |
|---|---|---|
| Controller wiring | Which pad does each of the five shared controls use, and do the A pads read held at idle under L0? | `gamepad-v1.json` rows 0–21; the "observe both groups" recommendation |
| Controller (Koriki rule) | Does the stock selection rule give 17 working controls under L0? | `gamepad_layouts.selecting_events`; `koriki_selection_rule` |
| SD read N, D, S | Is the December 6 digest the 128-byte held-unit effect? | `evidence/tf1-datapath.json` `predictions_for_next_trial` |

## What OBS-012 tested

L0-BENCH is the L0-GAMEPAD build with three reviewed additions. The recovery stage, boot route, Part 3 layout, controller screens and kernel base are unchanged.

1. **All 22 Koriki rows.** [`0003-linux-atm7039s-koriki-gpio.patch`](0003-linux-atm7039s-koriki-gpio.patch) adds C7–C9, C20 and C21, which Koriki reads at every boot, to the input-only GPIO driver. The [bench DT](atm7039s-rg35xx-l0-bench.dts) keeps the 17 primary pad mappings and gives the five alternate rows separate button codes. It also gives the primary volume pads button codes because Linux's VT keyboard handler opens devices with `KEY_VOLUMEUP` or `KEY_VOLUMEDOWN` before userspace captures the first poll. The bench still presents both volume controls and can now open its evdev device for the first poll.
2. **The Koriki selection rule.** The bench's GPIO driver mode samples all 22 rows every 20 ms and publishes the first sample, each change and the following sample as whole evdev frames. Stock Linux 6.12 reports individual changed keys and can emit its initial `-1` debounce state at open. A snapshot after a fixed delay cannot recover the first real sample. [`init.c`](init.c) records that sample and checks Menu, Vol+ and Vol- as a group. It drops the A group if all three A pads read asserted, otherwise it drops C if C7–C9 all read asserted. Both layouts remain live while undecided. The shared controls release for the deciding poll and return on the following poll if held. A selection transition does not count as a physical edge, and selecting a group clears earlier results for the five shared controls. If input loss could have hidden a decision, the choice and the five shared controls are unknown. The earlier input packages keep their existing driver and userspace.
3. **A read-only SD2 bench driver.** [`tf1-bench.c`](tf1-bench.c) preserves the L0-TF1 command, DMA, IRQ and cleanup sequence. Probe maps resources, requests the IRQ disabled, allocates the DMA page and registers `/dev/atm7039s-tf1`, mode 0600. Register checks run at the first request. The menu runs N, D, then S once per boot. The kernel rejects duplicate or out-of-order requests before accessing SD or DMA. Each variant starts from an SD2 reset:

   | Variant | Commands after identification | PR #13 prediction |
   |---|---|---|
   | N | CMD17 | `correct` |
   | D | ACMD51 (8-byte SCR), CMD17 | `dec6` |
   | S | ACMD51, CMD17, CMD17 | `dec6`, then `held128` |

   The driver records SD_STATE around each transfer and classifies each sector digest against the pinned Koriki image, the two PR #13 predictions and three controls from the image (adjacent sectors and a 32-bit word swap). A completed transfer can return any class, including `unmatched`. A transport failure preserves the partial result and disables further SD access for that boot. The result pages show the captured text without executing another request. Variant N is the no-SCR control and runs before the other variants. D and S retain the original 1-bit configuration and DMA writes, including channel offset `0x28`, which vendor sources call ACP_ATTRIBUTE. These variants test the Dec 6 hypothesis under that sequence. They do not identify which change in U-Boot's longer post-SCR sequence clears the residue.

The kernel config is the L0-GAMEPAD delta plus `ATM7039S_TF1_BENCH` and `CRYPTO_LIB_SHA256`. L0-TF1's forbidden list still applies, except for `DEVTMPFS`, which the bench needs for the device node, and `BINFMT_SCRIPT`, which the tested gamepad kernel already has. That forbidden list includes no `MMC`, block layer, `DEVMEM`, modules, network, USB, I²C or power reset. The build checks the delta, the linked symbols (no `mmc_add_host`, `register_blkdev` or `write_mem`), that every digest class is linked, the exact DT delta from the gamepad tree, the initramfs and the boot layout.

## Verification (offline; nothing here is physical)

- **Linked driver on synthetic SD2/DMA MMIO** ([`verify_bench.py`](verify_bench.py)). Unicorn executes the driver from `vmlinux` through its actual probe, write and read handlers. The model verifies per-request register geometry, two independent sector digests, CMD12/CMD13, rejection of duplicate requests and containment after bad CRC, missing IRQ, busy DAT0 or a wrong card state. A repeated first sector exercise confirms the second-sector check. The 128-byte held-unit model is retained as a post-SCR negative control.
- **Generic ARM guest** ([`tests/bench_guest.py`](tests/bench_guest.py)). QEMU runs the packaged GPIO tree and init through the real input and framebuffer drivers with synthetic pins. It checks the primary and alternate wiring, the first sample with both trigger groups asserted, and that viewing or revisiting a result does not run SD requests. The guest has no SD device.
- **ARM userspace fixtures** ([`tests/koriki_rule.py`](tests/koriki_rule.py)). The fixture compares the bench against PR #13's `selecting_events` for all 1,024 first-poll levels, an unchanged poll, a release poll and eight wiring scenarios. A separate menu fixture gives userspace completed and failed SD requests and checks that revisiting results preserves both.
- **Operator CLI** (`../tf1/verify_operator.py --profile L0-BENCH`). A simulated spare supplies the pinned Koriki files and raw region. The verifier exercises prepare and restore of all four files and checks rejection after cancellation, a changed ZIP, an altered sector or a skipped raw check.

## OBS-012 package

The reviewed package was `p3-bench-8e9918a752607` from source `73ce726f3f37ae7d52b36cc834b0bcbcd7d1b5df`, with SHA-256 `05623f9b215083be696eeceb9093d4a7cb7081899ecebb9f6458a06cdf97bbfc`. All four CI boot files matched the local build used for the original Koriki U-Boot replay. That replay reached Linux `init_IRQ` and passed 16 composite checks. The [completed physical session](../../../baremetal/physical/2026-12-07-linux-L0-bench/README.md) recorded 17/17 controller inputs, a correct TF1 read without SCR, corrupted reads after SCR and successful restoration. [Exact CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/47898237255/artifacts/16096545425) · [Tested request and hashes](https://github.com/CigThePig/ATM7039S/blob/d0acecfee13637c1a3f1b2f9b70aa6fa57628a0a/baremetal/recovery/approval-request-l0-bench.json) · [Offline evidence](../../../evidence/linux/part3-bench-review.json)

## Superseded package

The earlier package `p3-bench-2019ba2390374` from source `e9c5321f6a2fa3d2afd3c155fc5742a3d83dab7a` remains an offline evidence record. Its tests covered the userspace rule with idealized polls and did not catch the framing and repeat-run issues above. The original Koriki U-Boot replay for that package reached the bench kernel's `init_IRQ`. [Historical request and hashes](https://github.com/CigThePig/ATM7039S/blob/6e1b77b062c72fb651fb4b0fc6a190e7c2b12572/baremetal/recovery/approval-request-l0-bench.json) · [Source CI](https://github.com/CigThePig/ATM7039S/actions/runs/47885690840) · [Historical evidence](../../../evidence/linux/part3-bench.json)

## Reproduction

```sh
python tools/linux_build.py fetch
python linux/part3/bench/build_bench.py --oracle research/adb/computational/gamepad-v1.json \
  --predictions research/adb/computational/evidence/tf1-datapath.json --out build/l0-bench
python linux/part3/bench/verify_bench.py build/l0-bench/kernel-bench/vmlinux /path/to/koriki-v1.0.img \
  --predictions research/adb/computational/evidence/tf1-datapath.json
python linux/part3/bench/tests/bench_guest.py --zip build/l0-bench/ATM7039S-L0-BENCH.zip \
  --oracle research/adb/computational/gamepad-v1.json \
  --kernel build/l0-bench/kernel-guest/arch/arm/boot/zImage --out build/l0-bench/guest
```

CI uses the same oracle and prediction files. Add `--with-smp` to also build the separate [offline SMP candidate](../../patches/README.md). CI tests its linked startup code against synthetic CMU, SPS and mailbox registers.

## Limits

The held-unit model is PR #13's post-observation reading of one photograph. The bench tests that reading; it does not assume it. Unicorn and QEMU establish the linked code paths and the UI. They do not establish SD2 or DMA behavior on this board, the electrical state of the alternate pads, or recovery from every stall. Adding a test means adding a page to `init.c` and, if it needs kernel access, a request to a fail-closed device like this one. The package does not grow a general-purpose hardware interface.
