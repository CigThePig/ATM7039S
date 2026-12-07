# L0-BENCH: several physical questions in one boot

Every earlier L0 trial shipped as its own four-file package and answered one question per prepare, boot, recover and restore cycle. L0-BENCH replaces that pattern for the questions Linux can reach. It is one opt-in L0 package with a menu of tests. Each test runs on its own, and a failed test leaves the others available. One results screen is the record to photograph. The [owner guide](../../../baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md) covers preparation, the boot and restoration.

The first test set answers the open questions from [PR #13](https://github.com/CigThePig/ATM7039S/pull/13):

| Test | Question | Source |
|---|---|---|
| Controller wiring | Which pad does each of the five shared controls use, and do the A pads read held at idle under L0? | `gamepad-v1.json` rows 0–21; the "observe both groups" recommendation |
| Controller (Koriki rule) | Does the stock selection rule give 17 working controls under L0? | `gamepad_layouts.selecting_events`; `koriki_selection_rule` |
| SD read N, D, S | Is the December 6 digest the 128-byte held-unit effect? | `evidence/tf1-datapath.json` `predictions_for_next_trial` |

## What changed from the tested packages

L0-BENCH is the L0-GAMEPAD build with three reviewed additions. The recovery stage, boot route, Part 3 layout, controller screens and kernel base are unchanged.

1. **All 22 Koriki rows.** [`0003-linux-atm7039s-koriki-gpio.patch`](0003-linux-atm7039s-koriki-gpio.patch) adds an `anbernic,rg35xx-atm7039s-koriki-gpio` layout to the existing input-only GPIO driver. It also allows C7–C9, C20 and C21, which Koriki reads at every boot. The pads stay input-only: direction is still set only through `direction_input`. The [bench DT](atm7039s-rg35xx-l0-bench.dts) includes the gamepad tree unchanged. It switches the provider to this layout and gives the five alternate rows their own codes (`BTN_TRIGGER_HAPPY1`–`5`). Userspace therefore sees both groups separately.
2. **The Koriki rule in userspace.** [`init.c`](init.c) tracks all 22 rows itself and applies the rule on every completed input frame until it decides. If Menu, Vol+ and Vol- on the A pads all read asserted, it drops the A group. Otherwise, if C7, C8 and C9 all read asserted, it drops the C group. Until it decides, both groups stay live. It records the first levels it sees, because the December 6 question is whether the A pads read held at idle. Linux 6.12's `gpio-keys-polled` polls once at open and then reports every key as pressed (initial state -1) until the next poll 20 ms later. The bench therefore waits 200 ms after open and discards those events. It then takes its first snapshot, so neither the recorded levels nor the rule's first decision come from that artifact. In the frame where the rule decides, the five shared controls read released, as in Koriki. The page derives a 17-control frame and draws it with the unchanged L0-GAMEPAD controller screen. The files in `../input/` are not modified, so the pinned packages still reproduce.
3. **A read-only SD2 bench driver.** [`tf1-bench.c`](tf1-bench.c) is the L0-TF1 diagnostic with the same command, DMA, IRQ, preflight and cleanup code. Probe only maps resources, requests the IRQ disabled, allocates the DMA page and registers `/dev/atm7039s-tf1`, mode 0600. It performs no SD access. Each one-byte write (`N`, `D` or `S`) runs one variant from an SD2 reset:

   | Variant | Commands after identification | PR #13 prediction |
   |---|---|---|
   | N | CMD17 | `correct` |
   | D | ACMD51 (8-byte SCR), CMD17 | `dec6` |
   | S | ACMD51, CMD17, CMD17 | `dec6`, then `held128` |

   For each data transfer, the driver records the SD_STATE word before and after. It hashes each sector and classifies the digest against the pinned sector, the two PR #13 predictions and three controls: the adjacent sectors and a 32-bit word swap. Reading the device returns the result text, which userspace shows on screen. On any failure, the driver keeps its error state and refuses every later request in that boot with `-EIO`. The DMA page stays assigned until reboot.

The kernel config is the L0-GAMEPAD delta plus `ATM7039S_TF1_BENCH` and `CRYPTO_LIB_SHA256`. L0-TF1's forbidden list still applies, except for `DEVTMPFS`, which the bench needs for the device node, and `BINFMT_SCRIPT`, which the tested gamepad kernel already has. That forbidden list includes no `MMC`, block layer, `DEVMEM`, modules, network, USB, I²C or power reset. The build checks the delta, the linked symbols (no `mmc_add_host`, `register_blkdev` or `write_mem`), that every digest class is linked, the exact DT delta from the gamepad tree, the initramfs and the boot layout.

## Verification (offline; nothing here is physical)

- **Linked driver, synthetic SD2/DMA MMIO** ([`verify_bench.py`](verify_bench.py)). The packaged `vmlinux` runs in Unicorn through its real probe, `write` and `read` entry points. Probe must touch no SD2, DMA0 or CMU register and must register the device as dynamic minor, mode 0600, with both handlers. A *nominal* model delivers each transfer's own payload, so all reads are `correct`. A *held-unit* model hands data over in 128-byte units, and a partly read unit is delivered first by the next transfer. With the December 6 SCR, this model reproduces all three PR #13 digests. The driver classifies N, D and S exactly as predicted, also over repeated runs. Fault runs cover no card, an SCR DMA timeout, a sector IRQ timeout, a CRC error on the second read, stale DMA data and power-off at preflight. In each case, the failing request returns `-EIO`, every later request issues no SD command, and the controller returns to its inherited clock with DMA stopped. Invalid requests are refused without SD access.
- **Generic ARM guest** ([`tests/bench_guest.py`](tests/bench_guest.py)). The packaged DT and init run on QEMU `virt` under real `gpio-keys-polled`, evdev and simplefb, with synthetic pin levels. The *primary* wiring tests 22 of 22 rows, leaves the rule `undecided` with 17 of 17 controls, and keeps the alternate Start pad live. The *alternate* wiring puts the five shared controls on C pads and holds the A pads low. There the rule reports `drop-A` and 17 controls work through the C pads. The A rows show held, and the results page shows their first-poll level as `HELD`. The guest has no SD bench device, so all three SD tests report `unavailable`.
- **Koriki rule cross-check** ([`tests/koriki_rule.py`](tests/koriki_rule.py)). [`tests/koriki_fixture.c`](tests/koriki_fixture.c) includes `init.c` unchanged and runs the bench's ARM rule under `qemu-arm`. The fixture compares every frame's 17 control states with PR #13's `selecting_events`. It covers all 1024 first-poll levels of the ten shared pads, then a release poll. It also covers PR #13's eight wiring scenarios: unwired pads high, low and noisy, A pads stuck low, and controls held at power-on. All 1032 cases (3232 frames) match. Two mutants are caught: no release in the deciding frame, and a wrong A-group trigger.
- **Operator path** (`../tf1/verify_operator.py --profile L0-BENCH`). Preparation requires the exact ZIP named by the request and the read-only check of LBA 4097 on the card. It refuses an altered sector or a skipped check. Restore returns the four original files.

## Verified package

The exact package is `p3-bench-2019ba2390374` from source `e9c5321f6a2fa3d2afd3c155fc5742a3d83dab7a`. The CI artifact and a clean local rebuild produced the same ZIP, SHA-256 `4cbffa220f3c26803e7bfb3a21948519904f50cdd9ed91b98e929d8d48ae70f4`. All checks above ran on that exact build. Original Koriki U-Boot also accepted its four boot files in the firmware-backed replay, and the L0 stage reached the bench kernel's `init_IRQ` with 16 composite checks passing. [Request with archive and boot-file hashes](../../../baremetal/recovery/approval-request-l0-bench.json) · [Source CI](https://github.com/CigThePig/ATM7039S/actions/runs/47885690840) · [Machine-readable evidence](../../../evidence/linux/part3-bench.json)

## Reproduction

```sh
python tools/linux_build.py fetch
python linux/part3/bench/build_bench.py --oracle PR13/adb_research/computational/gamepad-v1.json \
  --predictions PR13/adb_research/computational/evidence/tf1-datapath.json --out build/l0-bench
python linux/part3/bench/verify_bench.py build/l0-bench/kernel-bench/vmlinux /path/to/koriki-v1.0.img \
  --predictions PR13/adb_research/computational/evidence/tf1-datapath.json
python linux/part3/bench/tests/bench_guest.py --zip build/l0-bench/ATM7039S-L0-BENCH.zip \
  --oracle PR13/adb_research/computational/gamepad-v1.json \
  --kernel build/l0-bench/kernel-guest/arch/arm/boot/zImage --out build/l0-bench/guest
```

`PR13` is a checkout of the `adb-research-toolkit` branch. CI uses commit `ac13dfa` (job `l0-bench`).

## Limits

The held-unit model is PR #13's post-observation reading of one photograph. The bench tests that reading; it does not assume it. Unicorn and QEMU establish the linked code paths and the UI. They do not establish SD2 or DMA behavior on this board, the electrical state of the alternate pads, or recovery from every stall. Adding a test means adding a page to `init.c` and, if it needs kernel access, a request to a fail-closed device like this one. The package does not grow a general-purpose hardware interface.
