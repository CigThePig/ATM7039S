# L0-INPUT on the original RG35XX

Start with the [owner trial and exact artifact status](../../../baremetal/recovery/L0-INPUT-PHYSICAL-TEST-GUIDE.md). The [PR #13 D-pad demonstration](../../../research/adb/computational/dpad.md) contains the release-derived key map, before/after logs and the reason for the ARM wait correction.

For the follow-on, see the [graphical verification](graphical-verification.md) and [short graphical owner guide](../../../baremetal/recovery/L0-INPUT-GFX-PHYSICAL-TEST-GUIDE.md).

L0-INPUT is a separate Part 3 build. The kernel uses the existing CPU0 and framebuffer-console baseline plus one input-only GPIO patch and upstream polled keys. A static ARM /init selects the exact D-pad evdev device and shows four directions for 60 seconds. Completion shows the observed counts and waits for the documented POWER exit. The userspace and kernel exclude the Linux PMIC shutdown backend and direct userspace register access. The composite uses the L0 recovery stage and the existing spare-card installer and restore path. [GPIO patch](0001-linux-atm7039s-dpad-gpio.patch) · [Board DT](atm7039s-rg35xx-l0-input.dts) · [Userspace](init.c) · [Access and evidence](verification.md)

## Build and verify

Use the Part 3 Linux toolchain from the [project build lock](../../build-lock.json) and [Research integrity workflow](../../../.github/workflows/validate.yml). The workflow installs LLVM 18, DTC, QEMU ARM system and user mode, and the dev/firmware Python dependencies. Use a clean project checkout and choose a fresh output directory. The pinned upstream Linux source stays clean.

```sh
python tools/linux_build.py fetch
python linux/part3/input/build.py --out build/l0-input
python linux/part3/input/tests/gpio_callbacks.py build/l0-input/kernel-input/vmlinux
python linux/part3/input/tests/guest.py --build build/l0-input
```

The build resolves and checks the precise target Kconfig delta, compiles and compares the DT against CPU0 L0, checks the ARM artifacts and assembles the four boot files using the normal Part 3 layout. The workflow also compiles and runs the focused parser and syscall fixture in QEMU user mode. Its fake poll is useful for queue-loss cases. The real evdev regression loads the actual packaged initramfs in an ARM guest, tests each press and release, and asserts that all keys finish up with one press and one release per direction and no repeats or loss. CI publishes `atm7039s-L0-INPUT-opt-in` after those checks pass. The exact downloaded archive and four boot-file hashes must match the trusted request used by the installer.

Optional firmware-backed check, with the pinned Koriki v1.0 SD2 disk image available locally:

```sh
python linux/part3/input/tests/firmware_replay.py /path/to/firmware-directory build/l0-input
```

The replay exercises U-Boot and the L0 recovery handoff up to Linux `init_IRQ`. GPIO probe and /init are later than that checkpoint. The ARM guest starts with synthetic GPIO RAM, a generic machine, and a graft of the compiled input nodes. It tests Linux device binding and evdev through to the packaged program. Physical pad mux, bias, true DAT behavior, framebuffer visibility and the recovery exit from this screen remain questions for the handheld.

Part 7 shutdown diagnosis and the physically observed L0-DEV fallback are documented in the [Linux baseline](../../README.md). [PR #12](https://github.com/CigThePig/ATM7039S/pull/12) · [PR #13](https://github.com/CigThePig/ATM7039S/pull/13)

## OpenOyster full controller

L0-GAMEPAD replaced the D-pad-only L0-UI package before testing. It adds the 17 primary Koriki GPIO controls to the persistent OpenOyster menu and controller page. The [owner guide](../../../baremetal/recovery/L0-GAMEPAD-PHYSICAL-TEST-GUIDE.md), [exact artifact request](../../../baremetal/recovery/approval-request-l0-gamepad.json), [independent map](https://github.com/CigThePig/ATM7039S/blob/b1c7b3ca6b2421dad3b4333f1069b4c6b9c68f05/adb_research/computational/gamepad.md) and [offline verification](../../../evidence/linux/part3-gamepad.json) are the handoff. The four D-pad directions passed on hardware in the earlier package. The expanded controller test passed 12/17 in [OBS-010](../../../baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-010-l0-gamepad-openoyster-17-primary-controls). [OBS-012](../../../baremetal/physical/2026-12-07-linux-L0-bench/README.md) verified all 17 on the owner’s unit with Koriki’s alternate-pad selection rule.

Build via `build.py --gamepad-oracle <oracle checkout>/adb_research/computational/gamepad-v1.json --out <output>` with the pinned Linux checkout and the Part 3 toolchain. The oracle checkout is pinned to `b1c7b3ca6b2421dad3b4333f1069b4c6b9c68f05`, matching the workflow. The [gamepad CI job](https://github.com/CigThePig/ATM7039S/actions/runs/47691985469/job/146216327721) also exercised the ARM kernel and the exact packaged UI against the independent mapping.
